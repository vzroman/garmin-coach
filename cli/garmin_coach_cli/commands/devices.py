"""Device inventory + Device Capability Profiler (S06).

Two layers:

1. Thin getters (`devices list|primary|last-used|settings <id>|solar <id>|
   alarms`) — passthroughs of the garminconnect device endpoints, each run under
   the sweep abort/degrade contract (S32) for resilience.

2. `devices capability [--save]` — the S06 PROFILER. It assembles the
   device-capability profile that garmin-baseline (SP6) consumes:

     - primary_device      (get_primary_training_device + the matching device
                            record from get_devices)
     - inventory           (every device: id, product, version, last sync)
     - freshness           (per-device last-sync age; STALE flag when the most
                            recent sync is older than the staleness threshold)
     - capability_matrix    the METRIC-AVAILABILITY matrix derived from OBSERVED
                            data — which signals actually returned non-null in
                            recent snapshots (memory/garmin/snapshots/*.json).
                            On this account HRV + sleep never appear -> they are
                            reported "not_observed", NOT "supported". This is the
                            spec's "track which metrics are available by
                            observation" responsibility — capability is grounded
                            in what the device DEMONSTRABLY produced, not a
                            hard-coded product feature list.
     - missing_capabilities the observed-absent signals (e.g. HRV, sleep) with a
                            short why-it-matters note, so the coach can explain a
                            null instead of pretending the metric is "fine".

The metric matrix is intentionally derived from the harvested SNAPSHOTS rather
than from live Garmin calls: it answers "what does THIS setup actually deliver"
from evidence already on disk, so it is fully unit-testable offline. The device
inventory/freshness still come from the (mocked, in tests) device getters.

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that piece to "unavailable" and assembly continues;
a 429 (exit 4) or 401 (exit 3) aborts the whole assembly.
"""

from __future__ import annotations

import datetime as _dt
import glob
import json
import os
from typing import Any, Callable

from .. import client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

DEVICE_CAPABILITY_FILE = "device_capability.json"
SNAPSHOT_DIR = "snapshots"

# A device whose most-recent sync is older than this is flagged stale.
STALE_AFTER_DAYS = 3

# How many recent snapshot files to scan for the observed metric matrix.
OBSERVATION_WINDOW = 30

# The readiness/recovery + running signals S06 cares about, with a short
# why-it-matters note used when a signal is observed-absent (missing capability).
TRACKED_METRICS: dict[str, str] = {
    "hrv": "overnight HRV — recovery & autonomic-balance signal for readiness",
    "sleep": "sleep duration/score — primary recovery input",
    "rhr": "resting heart rate — recovery baseline",
    "body_battery": "Body Battery — energy/recovery gauge",
    "stress": "all-day stress — recovery/strain signal",
    "respiration": "respiration rate — recovery/illness signal",
    "spo2": "pulse ox (SpO2) — altitude/illness signal",
    "training_readiness": "Garmin training readiness score",
    "training_status": "training status + VO2max — adaptation anchor",
    "heart_rates": "daily HR series",
    "intensity_minutes": "weekly intensity minutes",
    "activities": "recorded activities — load/volume",
}


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _today(args: Any) -> str:
    return dates.resolve_date(getattr(args, "date", None) or "today")


# ---------------------- observed-metric matrix (offline) ----------------- #


def _snapshot_files() -> list[str]:
    """Recent snapshot file paths, newest first (by filename date)."""
    root = memstore.memory_path(SNAPSHOT_DIR)
    files = sorted(glob.glob(os.path.join(str(root), "*.json")), reverse=True)
    return files[:OBSERVATION_WINDOW]


def _availability_from_snapshot(obj: dict[str, Any]) -> dict[str, str]:
    """Extract a flat metric->status map from one snapshot.

    Harvest daily-sync snapshots carry the per-metric map at top-level
    `data_availability`. Readiness-only snapshots carry the readiness signal
    map at `data_availability` too (the readiness sweep). Either way the
    top-level `data_availability` is the observed-availability map; we also fold
    in any nested readiness_inputs.availability if present.
    """
    avail: dict[str, str] = {}
    top = obj.get("data_availability")
    if isinstance(top, dict):
        for k, v in top.items():
            if isinstance(v, str):
                avail[k] = v
    readiness = obj.get("readiness")
    if isinstance(readiness, dict):
        nested = ((readiness.get("readiness_inputs") or {}).get("availability")
                  if isinstance(readiness.get("readiness_inputs"), dict) else None)
        if isinstance(nested, dict):
            for k, v in nested.items():
                if isinstance(v, str) and k not in avail:
                    avail[k] = v
    return avail


def build_capability_matrix(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive the observed metric-availability matrix from snapshot objects.

    Pure function over a list of parsed snapshot dicts. For each tracked metric
    it counts how many snapshots reported it "available". A metric observed
    available in >=1 snapshot is `supported` (the device DID produce it); a
    metric tracked in snapshots but NEVER available is `not_observed` (absent on
    this setup); a metric that no snapshot mentions at all is `unknown` (never
    sampled). Deterministic and unit-tested directly.
    """
    n = len(snapshots)
    seen: dict[str, int] = {m: 0 for m in TRACKED_METRICS}      # times mentioned
    available: dict[str, int] = {m: 0 for m in TRACKED_METRICS}  # times available

    for snap in snapshots:
        avail = _availability_from_snapshot(snap if isinstance(snap, dict) else {})
        for metric in TRACKED_METRICS:
            status = avail.get(metric)
            if status is None:
                continue
            seen[metric] += 1
            if status == "available":
                available[metric] += 1

    matrix: dict[str, dict[str, Any]] = {}
    missing: list[dict[str, str]] = []
    for metric, why in TRACKED_METRICS.items():
        if seen[metric] == 0:
            capability = "unknown"
        elif available[metric] > 0:
            capability = "supported"
        else:
            capability = "not_observed"
        matrix[metric] = {
            "capability": capability,
            "observed_available": available[metric],
            "observed_total": seen[metric],
        }
        if capability == "not_observed":
            missing.append({"metric": metric, "why_it_matters": why})

    return {
        "snapshots_scanned": n,
        "window": OBSERVATION_WINDOW,
        "matrix": matrix,
        "missing_capabilities": missing,
        "note": (
            "Capability is derived from OBSERVED snapshot data, not a hard-coded "
            "product feature list. 'supported' = the device produced the metric "
            "at least once; 'not_observed' = tracked but never present (e.g. HRV/"
            "sleep on this account); 'unknown' = never sampled in the window."
        ),
    }


def _load_snapshots() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in _snapshot_files():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict):
                out.append(obj)
        except (OSError, json.JSONDecodeError):
            continue
    return out


# ---------------------- device inventory / freshness --------------------- #


def _norm_device(d: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(d, dict):
        return {}
    return {
        "device_id": d.get("deviceId"),
        "product": d.get("productDisplayName") or d.get("displayName") or d.get("productSku"),
        "part_number": d.get("partNumber"),
        "software_version": d.get("softwareVersion"),
        "last_sync_time": (d.get("lastSyncTime") or d.get("lastUploadTime")
                           or d.get("lastUsedDeviceUploadTime")),
    }


def _parse_iso(ts: Any) -> _dt.datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    s = ts.strip().replace("Z", "+00:00")
    for fmt in (None,):  # fromisoformat first
        try:
            dt = _dt.datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            return dt
        except ValueError:
            pass
    # last-ditch: bare YYYY-MM-DD
    try:
        return _dt.datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


def compute_freshness(devices: list[dict[str, Any]], now: _dt.datetime | None = None) -> dict[str, Any]:
    """Per-device sync-age + an overall staleness flag. Pure + unit-tested.

    `devices` is a list of NORMALIZED device dicts (from _norm_device). Returns
    the most-recent sync, each device's age in days, and a `stale` boolean when
    the freshest sync is older than STALE_AFTER_DAYS (or when nothing is known).
    """
    if now is None:
        now = _dt.datetime.now(_dt.timezone.utc)
    per_device: list[dict[str, Any]] = []
    freshest: _dt.datetime | None = None
    for d in devices:
        dt = _parse_iso(d.get("last_sync_time"))
        age_days = round((now - dt).total_seconds() / 86400.0, 1) if dt else None
        per_device.append({
            "device_id": d.get("device_id"),
            "product": d.get("product"),
            "last_sync_time": d.get("last_sync_time"),
            "age_days": age_days,
        })
        if dt and (freshest is None or dt > freshest):
            freshest = dt
    freshest_age = round((now - freshest).total_seconds() / 86400.0, 1) if freshest else None
    stale = freshest_age is None or freshest_age > STALE_AFTER_DAYS
    return {
        "checked_at": now.replace(microsecond=0).isoformat(),
        "most_recent_sync": freshest.isoformat() if freshest else None,
        "most_recent_sync_age_days": freshest_age,
        "stale": stale,
        "stale_threshold_days": STALE_AFTER_DAYS,
        "per_device": per_device,
        "warning": (
            None if not stale else
            (f"no device sync time available — cannot confirm data is current"
             if freshest_age is None else
             f"most recent device sync is {freshest_age} days old (> {STALE_AFTER_DAYS}d) — "
             "metrics may be stale; ask the user to sync their watch")
        ),
    }


# ------------------------------- handlers -------------------------------- #


def _getter_envelope(args: Any, command: str, key: str, fn: Callable[[], Any],
                     label: str) -> dict[str, Any]:
    value, err = sweep.fetch_under_contract(args.account, key, (), fn, cdate=None)
    if err is not None:
        return success_envelope(command, args.account, {label: None},
                                warnings=[f"{label} unavailable (fetch failed: {err})"],
                                partial=True)
    present = value not in (None, {}, [])
    return success_envelope(command, args.account, {label: value},
                            warnings=[] if present else [f"{label} unavailable"],
                            partial=not present)


def cmd_list(args: Any) -> dict[str, Any]:
    client = _client(args)
    return _getter_envelope(args, "devices list", "devices.list", client.get_devices, "devices")


def cmd_primary(args: Any) -> dict[str, Any]:
    client = _client(args)
    return _getter_envelope(args, "devices primary", "devices.primary",
                            client.get_primary_training_device, "primary_training_device")


def cmd_last_used(args: Any) -> dict[str, Any]:
    client = _client(args)
    return _getter_envelope(args, "devices last-used", "devices.last_used",
                            client.get_device_last_used, "device_last_used")


def cmd_settings(args: Any) -> dict[str, Any]:
    client = _client(args)
    did = args.device_id
    return _getter_envelope(args, "devices settings", f"devices.settings.{did}",
                            lambda: client.get_device_settings(did), "device_settings")


def cmd_solar(args: Any) -> dict[str, Any]:
    client = _client(args)
    did = args.device_id
    end = _today(args)
    start = dates.resolve_date(args.start) if getattr(args, "start", None) else end
    return _getter_envelope(args, "devices solar", f"devices.solar.{did}",
                            lambda: client.get_device_solar_data(did, start, end), "device_solar_data")


def cmd_alarms(args: Any) -> dict[str, Any]:
    client = _client(args)
    return _getter_envelope(args, "devices alarms", "devices.alarms",
                            client.get_device_alarms, "device_alarms")


def cmd_capability(args: Any, client: Any = None) -> dict[str, Any]:
    """Assemble the S06 device-capability profile.

    `client` may be supplied by a caller that already authenticated (e.g.
    garmin-baseline folds this profile in over one shared client) to avoid a
    redundant login; otherwise it is created here.
    """
    if client is None:
        client = _client(args)
    warnings: list[str] = []
    availability: dict[str, str] = {}

    # --- device inventory (degrade per-piece) ---
    raw_devices, dev_err = sweep.fetch_under_contract(
        args.account, "devices.list", (), client.get_devices, cdate=None)
    if dev_err is not None or not raw_devices:
        availability["inventory"] = "unavailable"
        warnings.append(f"device inventory unavailable ({dev_err})" if dev_err
                        else "device inventory unavailable")
        norm_devices: list[dict[str, Any]] = []
    else:
        norm_devices = [_norm_device(d) for d in raw_devices if isinstance(d, dict)]
        availability["inventory"] = "available" if norm_devices else "unavailable"

    # --- primary training device ---
    raw_primary, prim_err = sweep.fetch_under_contract(
        args.account, "devices.primary", (), client.get_primary_training_device, cdate=None)
    primary: dict[str, Any] | None = None
    if prim_err is not None or not raw_primary:
        availability["primary_device"] = "unavailable"
        warnings.append(f"primary training device unavailable ({prim_err})" if prim_err
                        else "primary training device unavailable")
    else:
        primary = _extract_primary(raw_primary, norm_devices)
        availability["primary_device"] = "available" if primary else "unavailable"
        if not primary:
            warnings.append("no primary training device identified")

    # --- freshness ---
    freshness = compute_freshness(norm_devices)
    availability["freshness"] = "available" if freshness["most_recent_sync"] else "unavailable"
    if freshness.get("warning"):
        warnings.append(freshness["warning"])

    # --- observed metric matrix (offline, from snapshots) ---
    snapshots = _load_snapshots()
    capability = build_capability_matrix(snapshots)
    availability["capability_matrix"] = "available" if capability["snapshots_scanned"] else "unavailable"
    if not capability["snapshots_scanned"]:
        warnings.append("no snapshots on disk — metric-availability matrix not derived "
                        "(run readiness/harvest --save first)")

    n_avail = sum(1 for v in availability.values() if v == "available")
    confidence = ("high" if n_avail == len(availability)
                  else "medium" if n_avail >= len(availability) * 0.5 else "low")

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-baseline", confidence, availability)
        obj = {
            **header,
            "primary_device": primary,
            "inventory": norm_devices,
            "freshness": freshness,
            "capability_matrix": capability["matrix"],
            "missing_capabilities": capability["missing_capabilities"],
            "observation": {"snapshots_scanned": capability["snapshots_scanned"],
                            "window": capability["window"], "note": capability["note"]},
        }
        path = memstore.memory_path(DEVICE_CAPABILITY_FILE)
        memstore.merge_and_write(path, obj)
        saved_path = str(path)

    data = {
        "primary_device": primary,
        "inventory": norm_devices,
        "freshness": freshness,
        "capability_matrix": capability["matrix"],
        "missing_capabilities": capability["missing_capabilities"],
        "observation": {"snapshots_scanned": capability["snapshots_scanned"],
                        "window": capability["window"], "note": capability["note"]},
        "availability": availability,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
    }
    return success_envelope(
        "devices capability", args.account, data,
        params={"save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=n_avail < len(availability),
    )


def _extract_primary(raw_primary: dict[str, Any],
                     norm_devices: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pull the primary device id out of get_primary_training_device and join it
    to the matching inventory record for product/version/sync detail.
    """
    if not isinstance(raw_primary, dict):
        return None
    # The live payload nests the device id under the capital-P
    # "PrimaryTrainingDevice" dict (PrimaryTrainingDevice.deviceId); older/lower
    # shapes use "primaryTrainingDevice". Tolerate both casings, the nested dict,
    # and a flat top-level id. Be robust to the id being int or str.
    ptd = raw_primary.get("PrimaryTrainingDevice")
    if not isinstance(ptd, dict):
        ptd = raw_primary.get("primaryTrainingDevice")
    candidate_id: Any = None
    product: Any = None
    version: Any = None
    for src in (ptd if isinstance(ptd, dict) else {}, raw_primary):
        if isinstance(src, dict):
            if candidate_id is None:
                candidate_id = (src.get("deviceId") or src.get("primaryTrainingDeviceId")
                                or src.get("primaryDeviceId"))
            if product is None:
                product = (src.get("product") or src.get("productDisplayName")
                           or src.get("displayName"))
            if version is None:
                version = (src.get("version") or src.get("softwareVersion")
                           or src.get("firmwareVersion"))
    matched = next((d for d in norm_devices
                    if str(d.get("device_id")) == str(candidate_id)), None) \
        if candidate_id is not None else None
    if matched:
        return {**matched, "is_primary": True}
    if candidate_id is not None:
        return {"device_id": candidate_id, "is_primary": True,
                "product": product, "version": version,
                "note": "primary id not found in device inventory"}
    return None


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "devices",
        help="Device inventory + capability profiler: list, primary, last-used, "
             "settings, solar, alarms, capability (S06)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    sub.add_parser("list", help="All devices (get_devices)", parents=parents
                   ).set_defaults(_handler=cmd_list)
    sub.add_parser("primary", help="Primary training device (get_primary_training_device)",
                   parents=parents).set_defaults(_handler=cmd_primary)
    sub.add_parser("last-used", help="Most recently used device (get_device_last_used)",
                   parents=parents).set_defaults(_handler=cmd_last_used)

    p_set = sub.add_parser("settings", help="Device settings (get_device_settings)", parents=parents)
    p_set.add_argument("device_id", help="numeric Garmin device id")
    p_set.set_defaults(_handler=cmd_settings)

    p_sol = sub.add_parser("solar", help="Device solar data (get_device_solar_data)", parents=parents)
    p_sol.add_argument("device_id", help="numeric Garmin device id")
    p_sol.add_argument("--start", default=None, help="YYYY-MM-DD (default: today)")
    p_sol.add_argument("--date", default="today", help="end date YYYY-MM-DD | today | yesterday")
    p_sol.set_defaults(_handler=cmd_solar)

    sub.add_parser("alarms", help="Active alarms across devices (get_device_alarms)",
                   parents=parents).set_defaults(_handler=cmd_alarms)

    p_cap = sub.add_parser(
        "capability",
        help="Assemble the device-capability profile: primary + inventory + "
             "freshness + observed metric matrix + missing capabilities (S06)",
        parents=parents,
    )
    p_cap.add_argument("--save", action="store_true",
                       help="Write memory/garmin/device_capability.json (consumed by garmin-baseline)")
    p_cap.set_defaults(_handler=cmd_capability)

    handlers["devices"] = _dispatch_devices
    return handlers


def _dispatch_devices(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "devices requires a subcommand: list | primary | last-used | "
            "settings <id> | solar <id> | alarms | capability"
        )
    return handler(args)

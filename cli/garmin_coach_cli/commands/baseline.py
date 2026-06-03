"""Athlete Baseline Builder (S05) + device-capability fold (S06).

`gcoach baseline build` assembles a FACTUAL starting profile from Garmin history:

  - training_volume   recent volume by sport + longest session per sport +
                      typical weekly duration + consistency (active days / missed
                      patterns) over an N-week window. Reuses the load + goals
                      pure aggregators (compute_load / summarize_activities) over
                      ONE get_activities_by_date pull (chunk-free; the lib already
                      paginates), so we do not duplicate that math.
  - fitness_anchors   VO2max / training-status, lactate threshold, cycling FTP,
                      race predictions, endurance score, hill score, running
                      tolerance. Reuses load._adaptation_metrics for the shared
                      ones and adds lactate/FTP.
  - recovery_baselines RHR / HRV[null] / sleep[null] / stress / Body Battery /
                      training readiness — reuses the readiness rolling-baseline
                      logic. HRV + sleep are observed-absent on this account and
                      are LABELED, never substituted.
  - body_trends       weigh-ins + body composition (weight trend over the window).
  - device_capability the S06 capability profile (primary device + freshness +
                      observed metric matrix + missing capabilities), reused from
                      the devices.cmd_capability assembly.

ONE envelope carries a **data-availability matrix** (every domain + signal), a
**per-domain confidence**, an overall confidence, warnings, and partial. Stale or
absent metrics are labeled explicitly (e.g. HRV/sleep absent -> recovery-domain
confidence "low"); if the history is sparse (few active days / few activities)
the envelope flags `conservative_beginner_planning` so the coach plans
conservatively rather than extrapolating from thin data.

With `--save` it writes memory/garmin/baseline/<date>.json (§7.3): common header +
the baseline report + availability matrix + per-domain confidence + a
training-capacity estimate.

Resilience (S32): every getter runs under the shared sweep abort/degrade
contract — an ordinary null/blip degrades that signal to "unavailable" and the
build continues; a 429 (exit 4) or 401 (exit 3) aborts the whole build so we
never storm a failing endpoint.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from .. import client_factory, dates, errors, memstore, sweep
from ..commands import devices as devices_cmd
from ..commands import goals as goals_cmd
from ..commands import load as load_cmd
from ..jsonio import success_envelope

BASELINE_DIR = "baseline"
DEFAULT_WEEKS = 12

# Sparse-history thresholds: below these the window is too thin to plan from
# aggressively, so we flag conservative-beginner planning.
SPARSE_ACTIVITIES = 8     # fewer than this many activities in the window
SPARSE_ACTIVE_DAYS = 6    # fewer than this many distinct active days


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _window(end: str, weeks: int) -> tuple[str, str]:
    days = weeks * 7
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    s = e - _dt.timedelta(days=days - 1)
    return s.isoformat(), e.isoformat()


def _domain_confidence(avail: dict[str, str]) -> str:
    """Per-domain confidence from its signal-availability sub-map."""
    if not avail:
        return "low"
    n = len(avail)
    got = sum(1 for v in avail.values() if v == "available")
    if got == 0:
        return "low"
    if got == n:
        return "high"
    return "medium" if got >= n * 0.5 else "low"


# ------------------------ pure aggregation pieces ------------------------ #


def compute_training_volume(
    activities: list[dict[str, Any]], weeks: int, end: str
) -> dict[str, Any]:
    """Recent volume by sport + longest session per sport + typical weekly
    duration + consistency, over the window. Pure + unit-tested.

    Builds on goals.summarize_activities (by-sport count/duration/distance) and
    adds per-sport longest session, typical weekly duration, and a consistency
    block (distinct active days, weeks with >=1 activity, missed-week pattern).
    """
    summary = goals_cmd.summarize_activities(activities)
    by_sport = summary["by_sport"]

    # Per-sport longest single session (minutes) + distance (km).
    longest_by_sport: dict[str, dict[str, Any]] = {}
    active_days: set[str] = set()
    weekly_minutes: dict[int, float] = {}
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    start = e - _dt.timedelta(days=weeks * 7 - 1)

    for a in activities:
        if not isinstance(a, dict):
            continue
        sport = goals_cmd._act_type(a)
        dur_s = a.get("duration") or a.get("movingDuration") or 0
        dist_m = a.get("distance") or 0
        minutes = dur_s / 60.0 if isinstance(dur_s, (int, float)) else 0.0
        rec = longest_by_sport.setdefault(sport, {"longest_min": 0.0, "longest_km": None})
        if minutes > rec["longest_min"]:
            rec["longest_min"] = round(minutes, 1)
            rec["longest_km"] = round(dist_m / 1000.0, 2) if isinstance(dist_m, (int, float)) and dist_m else None
        day = load_cmd._activity_day(a)
        if day is not None:
            active_days.add(day.isoformat())
            wk = (day - start).days // 7
            weekly_minutes[wk] = weekly_minutes.get(wk, 0.0) + minutes

    total_minutes = sum(weekly_minutes.values())
    typical_weekly_min = round(total_minutes / weeks, 1) if weeks else None
    weeks_with_activity = sum(1 for v in weekly_minutes.values() if v > 0)
    missed_weeks = weeks - weeks_with_activity

    n_days = weeks * 7
    consistency = {
        "window_weeks": weeks,
        "window_days": n_days,
        "active_days": len(active_days),
        "active_days_pct": round(100.0 * len(active_days) / n_days, 1) if n_days else None,
        "weeks_with_activity": weeks_with_activity,
        "missed_weeks": missed_weeks,
        "typical_weekly_duration_min": typical_weekly_min,
    }

    return {
        "n_activities": summary["n_activities"],
        "by_sport": by_sport,
        "longest_session_by_sport": longest_by_sport,
        "longest_session_overall_min": summary["longest_session_min"],
        "long_sessions": summary["long_sessions"],
        "consistency": consistency,
    }


def assess_sparsity(volume: dict[str, Any]) -> dict[str, Any]:
    """Decide whether the history is too sparse to plan aggressively. Pure."""
    n_acts = volume.get("n_activities") or 0
    active_days = (volume.get("consistency") or {}).get("active_days") or 0
    sparse = n_acts < SPARSE_ACTIVITIES or active_days < SPARSE_ACTIVE_DAYS
    return {
        "sparse_history": sparse,
        "conservative_beginner_planning": sparse,
        "reason": (
            f"only {n_acts} activities / {active_days} active days in window "
            f"(< {SPARSE_ACTIVITIES} activities or < {SPARSE_ACTIVE_DAYS} active days) "
            "— plan conservatively from a beginner baseline; do not extrapolate"
            if sparse else None
        ),
        "n_activities": n_acts,
        "active_days": active_days,
    }


def training_capacity_estimate(
    volume: dict[str, Any], anchors: dict[str, Any], sparsity: dict[str, Any]
) -> dict[str, Any]:
    """A conservative training-capacity estimate from the assembled facts. Pure.

    NOT a prescription — a factual capacity read the coach reasons over: typical
    weekly duration, longest session, primary sport, VO2max anchor, and whether
    sparse history forces a conservative beginner start.
    """
    by_sport = volume.get("by_sport") or {}
    primary_sport = None
    if by_sport:
        primary_sport = max(by_sport, key=lambda s: by_sport[s].get("duration_min", 0))
    ts = anchors.get("training_status") or {}
    return {
        "typical_weekly_duration_min": (volume.get("consistency") or {}).get("typical_weekly_duration_min"),
        "longest_session_min": volume.get("longest_session_overall_min"),
        "primary_sport": primary_sport,
        "vo2max": ts.get("vo2max") if isinstance(ts, dict) else None,
        "conservative_beginner_planning": sparsity["conservative_beginner_planning"],
        "note": (
            "Conservative capacity read from observed history. With sparse "
            "history, start from a beginner base and progress gradually."
            if sparsity["conservative_beginner_planning"]
            else "Capacity grounded in the observed weekly duration + longest "
                 "session + fitness anchors; progress within ~10%/week."
        ),
    }


# ----------------------- fitness-anchor extras (S05) --------------------- #


def _fitness_anchors(args: Any, client: Any, end: str) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Fitness anchors: reuse load._adaptation_metrics (VO2max/status,
    race-predictions, endurance, hill, running-tolerance, lactate-threshold) and
    ADD cycling FTP. Each fetched under the abort/degrade contract."""
    anchors, avail, warnings = load_cmd._adaptation_metrics(args, client, end)

    ftp, ftp_err = sweep.fetch_under_contract(
        args.account, "baseline.cycling_ftp", (), client.get_cycling_ftp, cdate=None)
    if ftp_err is not None:
        avail["cycling_ftp"] = "unavailable"
        warnings.append(f"cycling FTP unavailable (fetch failed: {ftp_err})")
    elif ftp in (None, {}, []):
        avail["cycling_ftp"] = "unavailable"
        warnings.append("cycling FTP unavailable")
    else:
        anchors["cycling_ftp"] = ftp
        avail["cycling_ftp"] = "available"

    return anchors, avail, warnings


# ----------------------- recovery baselines (S05) ------------------------ #


def _recovery_baselines(args: Any, client: Any, end: str) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Recovery baselines reusing the load recovery-index inputs (RHR vs 7-day
    mean, Body Battery, all-day stress, training readiness). HRV + sleep are
    observed-absent on this account -> labeled, never substituted."""
    rec, avail, warnings = load_cmd._recovery_index(args, client, end)
    # _recovery_index already labels hrv/sleep unavailable and returns availability.
    return {
        "inputs": rec["inputs"],
        "recovery_score": rec["score"],
        "note": rec["note"],
    }, avail, warnings


# ------------------------- body trends (S05) ----------------------------- #


def normalize_body_trends(weighins: Any, composition: Any) -> dict[str, Any] | None:
    """Reduce weigh-ins + body-composition to a compact weight trend. Pure.

    weigh-ins payload (get_weigh_ins) carries dailyWeightSummaries / a list of
    measurements with weight in grams. We surface latest + earliest weight in the
    window + delta + count, plus latest body-fat % if present.
    """
    out: dict[str, Any] = {}
    measurements: list[dict[str, Any]] = []
    if isinstance(weighins, dict):
        for key in ("dailyWeightSummaries", "dateWeightList", "allWeightMetrics"):
            arr = weighins.get(key)
            if isinstance(arr, list) and arr:
                measurements = [m for m in arr if isinstance(m, dict)]
                break
    elif isinstance(weighins, list):
        measurements = [m for m in weighins if isinstance(m, dict)]

    def _weight_g(m: dict[str, Any]) -> float | None:
        for k in ("weight", "latestWeight", "value"):
            v = m.get(k)
            if isinstance(v, dict):
                v = v.get("weight")
            if isinstance(v, (int, float)):
                return float(v)
        return None

    def _ts(m: dict[str, Any]) -> Any:
        return m.get("date") or m.get("calendarDate") or m.get("timestampGMT") or m.get("samplePk")

    weights = [(_ts(m), _weight_g(m)) for m in measurements]
    weights = [(t, w) for t, w in weights if w is not None]
    weights.sort(key=lambda x: str(x[0]))
    if weights:
        earliest_g = weights[0][1]
        latest_g = weights[-1][1]
        out["latest_weight_kg"] = round(latest_g / 1000.0, 2)
        out["earliest_weight_kg"] = round(earliest_g / 1000.0, 2)
        out["weight_delta_kg"] = round((latest_g - earliest_g) / 1000.0, 2)
        out["n_weighins"] = len(weights)

    # body composition (latest body-fat %) if available
    if isinstance(composition, dict):
        comp_list = composition.get("dateWeightList") or composition.get("allMetrics")
        bf = None
        if isinstance(comp_list, list) and comp_list:
            last = comp_list[-1] if isinstance(comp_list[-1], dict) else {}
            bf = last.get("bodyFat") or last.get("bodyFatPercentage")
        bf = bf if bf is not None else composition.get("bodyFat")
        if isinstance(bf, (int, float)):
            out["latest_body_fat_pct"] = round(float(bf), 1)

    return out or None


def _body_trends(args: Any, client: Any, start: str, end: str) -> tuple[dict[str, Any] | None, dict[str, str], list[str]]:
    avail: dict[str, str] = {}
    warnings: list[str] = []

    weighins, w_err = sweep.fetch_under_contract(
        args.account, "baseline.weighins", (start, end),
        lambda: client.get_weigh_ins(start, end), cdate=end)
    composition, c_err = sweep.fetch_under_contract(
        args.account, "baseline.body_composition", (start, end),
        lambda: client.get_body_composition(start, end), cdate=end)

    if w_err is not None:
        warnings.append(f"weigh-ins unavailable (fetch failed: {w_err})")
        weighins = None
    if c_err is not None:
        warnings.append(f"body composition unavailable (fetch failed: {c_err})")
        composition = None

    trends = normalize_body_trends(weighins, composition)
    avail["weighins"] = "available" if (trends and trends.get("n_weighins")) else "unavailable"
    avail["body_composition"] = "available" if (trends and trends.get("latest_body_fat_pct") is not None) else "unavailable"
    if avail["weighins"] == "unavailable":
        warnings.append(f"weigh-ins unavailable for {start}..{end}")
    return trends, avail, warnings


# ------------------------------- handler --------------------------------- #


def cmd_build(args: Any) -> dict[str, Any]:
    weeks = max(1, int(getattr(args, "weeks", DEFAULT_WEEKS)))
    end, tz_warning = dates.resolve_date_with_warning(getattr(args, "end", None) or "today")
    start, _ = _window(end, weeks)
    client = _client(args)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    # --- training volume + consistency (ONE activities pull, reused math) ---
    activities, act_err = sweep.fetch_under_contract(
        args.account, "baseline.activities", (start, end),
        lambda: client.get_activities_by_date(start, end), cdate=end)
    domain_avail: dict[str, dict[str, str]] = {}
    if act_err is not None:
        warnings.append(f"activities unavailable for {start}..{end} (fetch failed: {act_err})")
        activities = []
    activities = activities or []
    volume = compute_training_volume(activities, weeks, end)
    domain_avail["training_volume"] = {
        "activities": "available" if activities else "unavailable"
    }
    if not activities:
        warnings.append(f"no activities in {start}..{end} — training-volume baseline empty")

    sparsity = assess_sparsity(volume)
    if sparsity["sparse_history"]:
        warnings.append(sparsity["reason"])

    # --- fitness anchors ---
    anchors, anchor_avail, anchor_warn = _fitness_anchors(args, client, end)
    warnings.extend(anchor_warn)
    domain_avail["fitness_anchors"] = anchor_avail

    # --- recovery baselines ---
    recovery, rec_avail, rec_warn = _recovery_baselines(args, client, end)
    warnings.extend(rec_warn)
    domain_avail["recovery_baselines"] = rec_avail

    # --- body trends ---
    body, body_avail, body_warn = _body_trends(args, client, start, end)
    warnings.extend(body_warn)
    domain_avail["body_trends"] = body_avail

    # --- device capability (S06 fold) ---
    cap_env = devices_cmd.cmd_capability(args, client=client)
    capability = cap_env.get("data") or {}
    for w in cap_env.get("warnings") or []:
        warnings.append(f"[device-capability] {w}")
    domain_avail["device_capability"] = capability.get("availability") or {}

    # --- per-domain confidence + availability matrix ---
    per_domain_confidence = {d: _domain_confidence(av) for d, av in domain_avail.items()}
    # Recovery domain is dominated by HRV+sleep being absent -> floor at low if so.
    if rec_avail.get("hrv") == "unavailable" and rec_avail.get("sleep") == "unavailable":
        if per_domain_confidence.get("recovery_baselines") == "high":
            per_domain_confidence["recovery_baselines"] = "medium"

    availability_matrix = {d: dict(av) for d, av in domain_avail.items()}
    n_avail = sum(1 for av in domain_avail.values() for v in av.values() if v == "available")
    n_total = sum(len(av) for av in domain_avail.values())
    partial = n_avail < n_total

    domain_scores = {"high": 1.0, "medium": 0.5, "low": 0.0}
    overall = (sum(domain_scores[c] for c in per_domain_confidence.values())
               / len(per_domain_confidence)) if per_domain_confidence else 0.0
    confidence = "high" if overall >= 0.8 else "medium" if overall >= 0.45 else "low"

    capacity = training_capacity_estimate(volume, anchors, sparsity)

    baseline_report = {
        "window": {"start": start, "end": end, "weeks": weeks},
        "training_volume": volume,
        "fitness_anchors": anchors,
        "recovery_baselines": recovery,
        "body_trends": body,
        "device_capability": {
            "primary_device": capability.get("primary_device"),
            "freshness": capability.get("freshness"),
            "capability_matrix": capability.get("capability_matrix"),
            "missing_capabilities": capability.get("missing_capabilities"),
        },
        "sparsity": sparsity,
        "training_capacity_estimate": capacity,
    }

    saved_path: str | None = None
    if getattr(args, "save", False):
        # Flatten the domain matrix into the common-header data_availability map.
        flat_avail: dict[str, str] = {}
        for domain, av in domain_avail.items():
            for sig, status in av.items():
                flat_avail[f"{domain}.{sig}"] = status
        header = memstore.common_header("garmin-baseline", confidence, flat_avail)
        obj = {
            **header,
            "date": end,
            "baseline_report": baseline_report,
            "availability_matrix": availability_matrix,
            "per_domain_confidence": per_domain_confidence,
            "training_capacity_estimate": capacity,
            "conservative_beginner_planning": sparsity["conservative_beginner_planning"],
        }
        path = memstore.memory_path(BASELINE_DIR, f"{end}.json")
        memstore.merge_and_write(path, obj)
        saved_path = str(path)

    data = {
        "date": end,
        "baseline_report": baseline_report,
        "availability_matrix": availability_matrix,
        "per_domain_confidence": per_domain_confidence,
        "training_capacity_estimate": capacity,
        "signals_available": n_avail,
        "signals_total": n_total,
        "confidence": confidence,
        "conservative_beginner_planning": sparsity["conservative_beginner_planning"],
        "saved": saved_path is not None,
        "saved_path": saved_path,
        "note": (
            "Factual athlete baseline from Garmin history. HRV + sleep are "
            "observed-absent on this account and are LABELED, not substituted; "
            "the recovery domain's confidence reflects that. Stale device sync is "
            "flagged in device_capability.freshness. Sparse history flags "
            "conservative-beginner planning."
        ),
    }
    return success_envelope(
        "baseline build", args.account, data,
        params={"weeks": weeks, "end": end, "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=partial,
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "baseline",
        help="Athlete baseline builder: training volume + fitness anchors + "
             "recovery baselines + body trends + device capability with a "
             "data-availability matrix + per-domain confidence (S05)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_build = sub.add_parser(
        "build",
        help="Build the factual athlete baseline over the trailing N weeks",
        parents=parents,
    )
    p_build.add_argument("--weeks", type=int, default=DEFAULT_WEEKS,
                         help=f"trailing window in weeks (default {DEFAULT_WEEKS})")
    p_build.add_argument("--end", default="today", help="window end YYYY-MM-DD | today | yesterday")
    p_build.add_argument("--save", action="store_true",
                         help="Write memory/garmin/baseline/<date>.json (§7.3)")
    p_build.set_defaults(_handler=cmd_build)

    handlers["baseline"] = _dispatch_baseline
    return handlers


def _dispatch_baseline(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("baseline requires a subcommand: build")
    return handler(args)

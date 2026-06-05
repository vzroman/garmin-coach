"""S29 Alerting — on-demand classification of notable signals (memory only).

S29 is CROSS-CUTTING, not a standalone selectable skill (PLAN §A Q5 / §2). This
module is a CLI + policy store that existing skills reference: garmin-daily-
readiness surfaces the morning-plan / data-quality alerts, garmin-health-monitor
surfaces urgent-health. There is NO autonomous delivery and NO cron — alerts are
computed ONLY when `gcoach alerts evaluate` is run (Q5).

It evaluates against the LATEST data the coach already has, reading the locally
SAVED snapshots/state under memory/garmin/ (readiness snapshot, health, progress
forecast) rather than re-hitting Garmin — so `evaluate` performs NO network I/O.

Alert classes (S29):
    morning-plan      the day's readiness-driven plan note
    warning           a signal worth easing off / watching
    urgent-health     escalation-worthy health signal (read-only, never diagnose)
    schedule-change   a planned session needs moving/adapting
    data-quality      missing/conflicting inputs lowering confidence
    celebration       a PR / badge / positive milestone

Each alert carries {class, urgency, evidence, recommended_action, suppressed,
suppressed_reason?}. Suppression: per-class enable (policy), a suppression window
(don't re-fire the same alert key within N hours — read from the JSONL log), and
quiet hours (from consent; non-urgent alerts are suppressed inside quiet hours,
urgent-health is NEVER suppressed). Fired (non-suppressed) alerts are appended to
memory/garmin/alerts/log.jsonl for de-dup.

This is POLICY + MEMORY only. It does not write to Garmin.

Subcommands:
    alerts policy show
    alerts policy set --class <name> <on|off>
    alerts policy set --suppression-hours N
    alerts evaluate [--date today|YYYY-MM-DD] [--at <iso>] [--no-log]
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any

from .. import dates, errors, memstore
from ..jsonio import success_envelope, utc_now_iso
from . import consent as consent_mod

ALERTS_DIR = "alerts"
POLICY_FILE = "policy.json"
LOG_FILE = "log.jsonl"

ALERT_CLASSES = (
    "morning-plan",
    "warning",
    "urgent-health",
    "schedule-change",
    "data-quality",
    "celebration",
)
# Urgency by class (informational ranking; urgent-health is never suppressed).
_CLASS_URGENCY = {
    "urgent-health": "urgent",
    "warning": "elevated",
    "schedule-change": "elevated",
    "morning-plan": "normal",
    "data-quality": "low",
    "celebration": "low",
}
DEFAULT_SUPPRESSION_HOURS = 12


# ------------------------------- policy ---------------------------------- #


def _policy_path() -> Path:
    return memstore.memory_path(ALERTS_DIR, POLICY_FILE)


def default_policy() -> dict[str, Any]:
    return {
        **memstore.common_header(
            produced_by="garmin-alerts", confidence="high",
            data_availability={"alerts_policy": "available"},
        ),
        # Every class enabled by default; the user can mute a class.
        "classes": {c: True for c in ALERT_CLASSES},
        "suppression_hours": DEFAULT_SUPPRESSION_HOURS,
        # Quiet hours are not duplicated here — they are read from consent.json so
        # there is one source of truth. This ref records that linkage.
        "quiet_hours_source": "consent.json",
        "delivery": "on-demand-only",
        "note": (
            "On-demand only (PLAN Q5): NO autonomous delivery and NO cron. Alerts "
            "exist only when `gcoach alerts evaluate` runs. urgent-health is never "
            "suppressed by quiet hours or the suppression window."
        ),
    }


def load_policy() -> dict[str, Any]:
    base = default_policy()
    existing = memstore.read_existing(_policy_path())
    if not existing:
        return base
    merged = dict(base)
    classes = dict(base["classes"])
    classes.update({k: bool(v) for k, v in (existing.get("classes") or {}).items() if k in ALERT_CLASSES})
    merged["classes"] = classes
    if isinstance(existing.get("suppression_hours"), (int, float)):
        merged["suppression_hours"] = int(existing["suppression_hours"])
    for k in ("produced_at", "produced_by"):
        if existing.get(k):
            merged[k] = existing[k]
    return merged


def _save_policy(policy: dict[str, Any]) -> None:
    policy["produced_at"] = utc_now_iso()
    policy["produced_by"] = "garmin-alerts"
    memstore.merge_and_write(_policy_path(), policy)


def cmd_policy_show(args: Any) -> dict[str, Any]:
    policy = load_policy()
    consent = consent_mod.load_consent()
    data = {
        "classes": policy["classes"],
        "suppression_hours": policy["suppression_hours"],
        "quiet_hours": consent.get("quiet_hours"),
        "delivery": policy.get("delivery"),
        "note": policy.get("note"),
        "produced_at": policy.get("produced_at"),
    }
    return success_envelope("alerts policy show", args.account, data, source="local")


def cmd_policy_set(args: Any) -> dict[str, Any]:
    policy = load_policy()
    warnings: list[str] = []
    changed: dict[str, Any] = {}

    cls = getattr(args, "cls", None)
    state = getattr(args, "state", None)
    sup = getattr(args, "suppression_hours", None)

    if cls is not None:
        if cls not in ALERT_CLASSES:
            raise errors.BadInputError(f"unknown alert class '{cls}'; choose: {', '.join(ALERT_CLASSES)}")
        if state is None:
            raise errors.BadInputError("--class requires an on|off state argument")
        st = str(state).strip().lower()
        if st not in ("on", "off"):
            raise errors.BadInputError("state must be 'on' or 'off'")
        policy["classes"][cls] = (st == "on")
        changed["class"] = {cls: policy["classes"][cls]}
        if cls == "urgent-health" and st == "off":
            warnings.append("urgent-health muted: it will not be EMITTED, but never rely on muting safety alerts")

    if sup is not None:
        policy["suppression_hours"] = max(0, int(sup))
        changed["suppression_hours"] = policy["suppression_hours"]

    if not changed:
        raise errors.BadInputError("nothing to set: pass --class <name> <on|off> and/or --suppression-hours N")

    _save_policy(policy)
    return success_envelope(
        "alerts policy set", args.account,
        {"changed": changed, "classes": policy["classes"], "suppression_hours": policy["suppression_hours"]},
        warnings=warnings, source="local",
    )


# ------------------------------- log / de-dup ---------------------------- #


def _log_path() -> Path:
    return memstore.memory_path(ALERTS_DIR, LOG_FILE)


def _read_log() -> list[dict[str, Any]]:
    path = _log_path()
    out: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        out.append(obj)
                except json.JSONDecodeError:
                    continue
    except (FileNotFoundError, OSError):
        return []
    return out


def _append_log(entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")


def _recently_fired(key: str, now: _dt.datetime, hours: int, log: list[dict[str, Any]]) -> bool:
    """True if an alert with this key fired within the suppression window."""
    if hours <= 0:
        return False
    cutoff = now - _dt.timedelta(hours=hours)
    for e in log:
        if e.get("key") != key or e.get("suppressed"):
            continue
        ts = e.get("fired_at")
        if not ts:
            continue
        try:
            t = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=_dt.timezone.utc)
        if t >= cutoff:
            return True
    return False


# --------------------------- evidence loaders ---------------------------- #
# Read LATEST saved state — NO network. Each loader returns (obj_or_None).


def _load_snapshot(date: str) -> dict[str, Any]:
    return memstore.read_existing(memstore.memory_path("snapshots", f"{date}.json"))


def _load_health(date: str) -> dict[str, Any]:
    return memstore.read_existing(memstore.memory_path("health", f"{date}.json"))


def _load_forecast() -> dict[str, Any]:
    return memstore.read_existing(memstore.memory_path("progress", "forecast.json"))


def _load_checkin(date: str) -> dict[str, Any]:
    return memstore.read_existing(memstore.memory_path("checkins", f"{date}.json"))


# ------------------------------ classification --------------------------- #


def _candidate_alerts(date: str) -> list[dict[str, Any]]:
    """Build candidate alerts from the LATEST saved state for `date`.

    Pure over the loaded memory; produces alerts with a stable `key` (used for
    de-dup) plus class / evidence / recommended_action. Urgency is filled from
    the class table later. NEVER diagnoses: urgent-health describes the signal
    and recommends escalation, per medical-boundaries.md.
    """
    out: list[dict[str, Any]] = []
    snap = _load_snapshot(date)
    readiness = snap.get("readiness") if isinstance(snap.get("readiness"), dict) else {}
    inputs = readiness.get("readiness_inputs") if isinstance(readiness.get("readiness_inputs"), dict) else {}
    signals = inputs.get("signals") or {}
    baseline = inputs.get("baseline") or {}
    availability = inputs.get("availability") or {}
    suggested = readiness.get("suggested_tier") or {}
    tier = suggested.get("tier")

    # --- morning-plan: the readiness-driven note for the day. --- #
    if tier:
        out.append({
            "key": f"morning-plan:{date}",
            "class": "morning-plan",
            "evidence": {
                "date": date,
                "suggested_tier": tier,
                "reasons": suggested.get("reasons", []),
                "confidence": readiness.get("data_confidence"),
            },
            "recommended_action": {
                "green": "proceed with the planned session",
                "yellow": "ease off — reduce intensity, shorten, or swap to easy",
                "orange": "recovery / easy-only; move the key workout later",
                "red": "rest today; see medical guardrails before training",
            }.get(tier, "review today's readiness and plan accordingly"),
        })

    # --- urgent-health: read-only escalation signals (never a diagnosis). --- #
    spo2 = (signals.get("spo2") or {})
    spo2v = spo2.get("average_spo2") if isinstance(spo2.get("average_spo2"), (int, float)) else spo2.get("lowest_spo2")
    if isinstance(spo2v, (int, float)) and spo2v < 90:
        out.append({
            "key": f"urgent-health:spo2-low:{date}",
            "class": "urgent-health",
            "evidence": {"signal": "spo2", "value": spo2v, "threshold": 90, "date": date},
            "recommended_action": (
                "low SpO2 reading: rest and consult a medical professional, especially if "
                "persistent or with symptoms. Coach, not doctor — this is not a diagnosis."
            ),
        })
    rhr_b = baseline.get("rhr") or {}
    if rhr_b.get("computed") and isinstance(rhr_b.get("delta"), (int, float)) and rhr_b["delta"] >= 10:
        out.append({
            "key": f"urgent-health:rhr-elevated:{date}",
            "class": "urgent-health",
            "evidence": {"signal": "rhr", "delta_bpm": rhr_b["delta"], "vs": "7-day mean", "date": date},
            "recommended_action": (
                "resting HR markedly elevated vs baseline: rest and consider a medical check if "
                "persistent or with symptoms. Not a diagnosis."
            ),
        })

    # --- warning: a single off signal worth easing off. --- #
    bb = signals.get("body_battery") or {}
    if isinstance(bb.get("current_level"), (int, float)) and bb["current_level"] < 25:
        out.append({
            "key": f"warning:body-battery-low:{date}",
            "class": "warning",
            "evidence": {"signal": "body_battery", "value": bb["current_level"], "threshold": 25, "date": date},
            "recommended_action": "Body Battery is low; favour an easier day or extra recovery.",
        })
    st = signals.get("stress") or {}
    if isinstance(st.get("avg_stress"), (int, float)) and st["avg_stress"] >= 50:
        out.append({
            "key": f"warning:stress-elevated:{date}",
            "class": "warning",
            "evidence": {"signal": "stress", "avg_stress": st["avg_stress"], "threshold": 50, "date": date},
            "recommended_action": "All-day stress is elevated; keep training easy and protect sleep.",
        })

    # --- schedule-change: orange/red tier implies adapting today's session. --- #
    if tier in ("orange", "red"):
        out.append({
            "key": f"schedule-change:{tier}:{date}",
            "class": "schedule-change",
            "evidence": {"tier": tier, "date": date, "reasons": suggested.get("reasons", [])},
            "recommended_action": (
                "today's planned session likely needs adapting (move/replace/rest). "
                "Route any calendar change through garmin-workout-builder's gated flow — never auto-write."
            ),
        })

    # --- data-quality: missing/conflicting inputs lower confidence. --- #
    missing = [k for k, v in availability.items() if v != "available"]
    if missing:
        out.append({
            "key": f"data-quality:{date}:{','.join(sorted(missing))}",
            "class": "data-quality",
            "evidence": {"date": date, "unavailable": sorted(missing),
                         "confidence": readiness.get("data_confidence")},
            "recommended_action": (
                "some readiness inputs are unavailable (expected: HRV + sleep on this account). "
                "Lower confidence and lean on the present signals; a brief subjective check-in helps."
            ),
        })
    # No snapshot at all is itself a data-quality alert.
    if not readiness:
        out.append({
            "key": f"data-quality:no-snapshot:{date}",
            "class": "data-quality",
            "evidence": {"date": date, "reason": "no saved readiness snapshot for this date"},
            "recommended_action": "run `gcoach readiness today --save` to populate today's inputs.",
        })

    # --- celebration: a recent PR or freshly-earned badge from forecast/progress. --- #
    forecast = _load_forecast()
    fc = forecast.get("forecast") if isinstance(forecast.get("forecast"), dict) else {}
    rpt = fc.get("race_prediction_trend") or {}
    if rpt.get("computed") and rpt.get("direction") == "improving":
        out.append({
            "key": f"celebration:race-pred-improving:{date}",
            "class": "celebration",
            "evidence": {"race_prediction_trend": "improving", "delta_s": rpt.get("delta_s")},
            "recommended_action": "race-prediction times are improving — acknowledge the progress.",
        })

    return out


def cmd_evaluate(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", "today"))
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    policy = load_policy()
    consent = consent_mod.load_consent()
    at_iso = getattr(args, "at", None)
    in_quiet, qh_warn = consent_mod._in_quiet_hours(consent, at_iso)
    if qh_warn:
        warnings.append(qh_warn)

    # "now" for the suppression-window comparison.
    if at_iso:
        try:
            now = _dt.datetime.fromisoformat(at_iso.replace("Z", "+00:00"))
        except ValueError:
            raise errors.BadInputError(f"invalid --at '{at_iso}'; expected ISO-8601")
        if now.tzinfo is None:
            now = now.replace(tzinfo=_dt.timezone.utc)
    else:
        now = _dt.datetime.now(_dt.timezone.utc)

    log = _read_log()
    sup_hours = int(policy.get("suppression_hours", DEFAULT_SUPPRESSION_HOURS))

    candidates = _candidate_alerts(date)
    results: list[dict[str, Any]] = []
    to_log: list[dict[str, Any]] = []

    for c in candidates:
        cls = c["class"]
        urgency = _CLASS_URGENCY.get(cls, "normal")
        suppressed = False
        reasons: list[str] = []

        # 1. class muted in policy.
        if not policy["classes"].get(cls, True):
            suppressed = True
            reasons.append(f"class '{cls}' disabled in policy")

        # urgent-health is NEVER suppressed by quiet hours / window (but can be
        # explicitly muted above — that path is the user's deliberate choice).
        is_urgent = cls == "urgent-health"

        # 2. quiet hours (non-urgent only).
        if not suppressed and not is_urgent and in_quiet:
            suppressed = True
            reasons.append("inside quiet hours")

        # 3. suppression window: redundant re-fire of the same key.
        if not suppressed and not is_urgent and _recently_fired(c["key"], now, sup_hours, log):
            suppressed = True
            reasons.append(f"already fired within {sup_hours}h (redundant)")

        alert = {
            "class": cls,
            "urgency": urgency,
            "key": c["key"],
            "evidence": c["evidence"],
            "recommended_action": c["recommended_action"],
            "suppressed": suppressed,
        }
        if suppressed:
            alert["suppressed_reason"] = "; ".join(reasons)
        results.append(alert)

        # Log only FIRED (non-suppressed) alerts for de-dup; record suppressed
        # ones too so the log is auditable, but mark them so they don't re-arm
        # the suppression window.
        to_log.append({
            "fired_at": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "key": c["key"],
            "class": cls,
            "urgency": urgency,
            "suppressed": suppressed,
        })

    # Order: urgent first, then by urgency rank, surfaced (non-suppressed) first.
    _rank = {"urgent": 0, "elevated": 1, "normal": 2, "low": 3}
    results.sort(key=lambda a: (a["suppressed"], _rank.get(a["urgency"], 9)))

    if not getattr(args, "no_log", False):
        _append_log(to_log)

    fired = [a for a in results if not a["suppressed"]]
    suppressed_n = len(results) - len(fired)
    data = {
        "date": date,
        "evaluated_at": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "in_quiet_hours": in_quiet,
        "suppression_hours": sup_hours,
        "alerts": results,
        "fired_count": len(fired),
        "suppressed_count": suppressed_n,
        "delivery": "on-demand-only",
        "logged": not getattr(args, "no_log", False),
        "note": (
            "On-demand evaluation against the latest SAVED state (no Garmin call). "
            "urgent-health is never quiet-hour/window suppressed. No autonomous delivery."
        ),
    }
    return success_envelope(
        "alerts evaluate", args.account, data,
        params={"date": date, "at": at_iso}, warnings=warnings,
        partial=False, source="local",
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "alerts",
        help="On-demand alert policy + evaluation (cross-cutting, memory only): policy|evaluate (S29)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_pol = sub.add_parser("policy", help="Show or set the alert policy", parents=parents)
    psub = p_pol.add_subparsers(dest="policy_subcommand", metavar="<subcommand>")
    psub.add_parser("show", help="Show the alert policy", parents=parents).set_defaults(_handler=cmd_policy_show)
    p_set = psub.add_parser("set", help="Enable/disable a class or set the suppression window", parents=parents)
    p_set.add_argument("--class", dest="cls", default=None, help=f"alert class: {', '.join(ALERT_CLASSES)}")
    p_set.add_argument("state", nargs="?", default=None, help="on | off (with --class)")
    p_set.add_argument("--suppression-hours", dest="suppression_hours", type=int, default=None,
                       help="hours before the same alert may re-fire")
    p_set.set_defaults(_handler=cmd_policy_set)

    p_eval = sub.add_parser("evaluate", help="Evaluate alerts against the latest saved state", parents=parents)
    p_eval.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday (default today)")
    p_eval.add_argument("--at", default=None, help="ISO-8601 instant for quiet-hours/suppression (default now)")
    p_eval.add_argument("--no-log", action="store_true", help="do not append fired alerts to the log")
    p_eval.set_defaults(_handler=cmd_evaluate)

    return {"alerts": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("alerts requires a subcommand: policy | evaluate")
    return handler(args)

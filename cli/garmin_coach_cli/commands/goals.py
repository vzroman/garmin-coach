"""Goal grounding inputs for the Goal Intake Interviewer (S04).

S04 is an INTERVIEW skill (garmin-goal-intake): the agent turns a vague goal
into a structured, coachable Goal object (§7.2) and grounds feasibility in the
athlete's Garmin history. This module supplies the READ-ONLY grounding the
interviewer reasons over — it does NOT itself design workouts (that's
daniels-running-planner) and it does NOT write the goal file (the skill writes
memory/garmin/goals/<id>.json after the interview).

Subcommands:
    goals list [--status active|future|past]
        get_goals passthrough (existing Garmin goals/targets).

    training-plans list
        get_training_plans passthrough (any Garmin-side training plan).

    goals context [--end today|YYYY-MM-DD]
        Bundle the read-only feasibility grounding into ONE envelope so the
        interviewer can reason over it in a single call:
          - goals          (active goals)
          - training_plans  (Garmin-side plans, if any)
          - race_predictions (latest 5k/10k/half/marathon estimates)
          - recent_activity (a light 28-day summary: count + by-sport volume +
                            longest session, derived from get_activities_by_date)
          - baseline        (a pointer to baseline/load/profile memory if present
                            — the interviewer reads the files for detail)
        Each piece is fetched under the abort/degrade contract; a missing piece
        is labeled "unavailable", never fabricated.

Race predictions for a SINGLE metric are also reachable via the shared
`gcoach metric race-predictions` accessor (readiness owns the `metric`
namespace). `goals context` bundles it alongside the rest for convenience.

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that piece to "unavailable" and assembly continues;
a 429 (exit 4) or 401 (exit 3) aborts.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from .. import client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

CONTEXT_DAYS = 28
VALID_STATUS = {"active", "future", "past"}
LONG_SESSION_MIN = 90


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _act_type(a: dict[str, Any]) -> str:
    at = a.get("activityType") or {}
    if isinstance(at, dict):
        return at.get("typeKey") or "unknown"
    return "unknown"


def summarize_activities(activities: list[dict[str, Any]]) -> dict[str, Any]:
    """Light recent-activity summary for feasibility grounding. Pure + tested.

    Returns total count, by-sport volume (count/duration_min/distance_km), the
    longest single session (minutes), and how many long (>=90 min) sessions
    there were. Deterministic over a list of get_activities_by_date dicts.
    """
    by_sport: dict[str, dict[str, float]] = {}
    longest_min = 0.0
    long_sessions = 0
    n = 0
    for a in activities:
        if not isinstance(a, dict):
            continue
        n += 1
        sport = _act_type(a)
        rec = by_sport.setdefault(sport, {"count": 0, "duration_min": 0.0, "distance_km": 0.0})
        rec["count"] += 1
        dur_s = a.get("duration") or a.get("movingDuration") or 0
        if isinstance(dur_s, (int, float)):
            minutes = dur_s / 60.0
            rec["duration_min"] += round(minutes, 1)
            if minutes > longest_min:
                longest_min = minutes
            if minutes >= LONG_SESSION_MIN:
                long_sessions += 1
        dist_m = a.get("distance") or 0
        if isinstance(dist_m, (int, float)):
            rec["distance_km"] += round(dist_m / 1000.0, 2)
    for rec in by_sport.values():
        rec["duration_min"] = round(rec["duration_min"], 1)
        rec["distance_km"] = round(rec["distance_km"], 2)
    return {
        "n_activities": n,
        "by_sport": by_sport,
        "longest_session_min": round(longest_min, 1) if longest_min else None,
        "long_sessions": long_sessions,
    }


def _memory_pointer(filename: str) -> dict[str, Any] | None:
    """Light pointer to an existing memory file (existence + key header fields).

    We do NOT inline the whole file — the interviewer reads it for detail. We
    surface enough (produced_at, confidence) to tell the agent it exists and how
    fresh it is.
    """
    path = memstore.memory_path(filename)
    obj = memstore.read_existing(path)
    if not obj:
        return None
    return {
        "path": str(path),
        "produced_by": obj.get("produced_by"),
        "produced_at": obj.get("produced_at"),
        "confidence": obj.get("confidence"),
    }


# ------------------------------- handlers -------------------------------- #


def cmd_goals_list(args: Any) -> dict[str, Any]:
    status = (getattr(args, "status", None) or "active").lower()
    if status not in VALID_STATUS:
        raise errors.BadInputError(
            f"unknown --status '{status}'; choose: {', '.join(sorted(VALID_STATUS))}")
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, f"goals.list.{status}", (status,),
        lambda: client.get_goals(status=status), cdate=None)
    if err is not None:
        return success_envelope("goals list", args.account, {"status": status, "goals": None},
                                params={"status": status},
                                warnings=[f"goals unavailable (fetch failed: {err})"], partial=True)
    present = bool(value)
    return success_envelope(
        "goals list", args.account, {"status": status, "goals": value or []},
        params={"status": status},
        warnings=[] if present else [f"no {status} goals found"], partial=not present)


def cmd_training_plans_list(args: Any) -> dict[str, Any]:
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, "training_plans.list", (),
        client.get_training_plans, cdate=None)
    if err is not None:
        return success_envelope("training-plans list", args.account, {"training_plans": None},
                                warnings=[f"training plans unavailable (fetch failed: {err})"],
                                partial=True)
    present = value not in (None, {}, [])
    return success_envelope(
        "training-plans list", args.account, {"training_plans": value},
        warnings=[] if present else ["no training plans found"], partial=not present)


def cmd_context(args: Any) -> dict[str, Any]:
    """Bundle the read-only goal-feasibility grounding into one envelope."""
    end, tz_warning = dates.resolve_date_with_warning(getattr(args, "end", None) or "today")
    client = _client(args)
    warnings: list[str] = []
    availability: dict[str, str] = {}
    if tz_warning:
        warnings.append(tz_warning)

    start = (_dt.datetime.strptime(end, "%Y-%m-%d").date()
             - _dt.timedelta(days=CONTEXT_DAYS - 1)).isoformat()

    # --- goals ---
    goals, g_err = sweep.fetch_under_contract(
        args.account, "goals.list.active", ("active",),
        lambda: client.get_goals(status="active"), cdate=None)
    if g_err is not None:
        availability["goals"] = "unavailable"
        warnings.append(f"goals unavailable ({g_err})")
        goals = None
    else:
        availability["goals"] = "available" if goals else "unavailable"
        if not goals:
            warnings.append("no active goals on Garmin")

    # --- training plans ---
    plans, p_err = sweep.fetch_under_contract(
        args.account, "training_plans.list", (), client.get_training_plans, cdate=None)
    if p_err is not None:
        availability["training_plans"] = "unavailable"
        warnings.append(f"training plans unavailable ({p_err})")
        plans = None
    else:
        availability["training_plans"] = "available" if plans not in (None, {}, []) else "unavailable"

    # --- race predictions ---
    rp, rp_err = sweep.fetch_under_contract(
        args.account, "load.race_predictions", (), client.get_race_predictions, cdate=None)
    if rp_err is not None:
        availability["race_predictions"] = "unavailable"
        warnings.append(f"race predictions unavailable ({rp_err})")
        race_predictions = None
    else:
        availability["race_predictions"] = "available" if rp not in (None, {}, []) else "unavailable"
        race_predictions = _norm_race_predictions(rp)

    # --- recent activity summary ---
    acts, a_err = sweep.fetch_under_contract(
        args.account, "goals.activities", (start, end),
        lambda: client.get_activities_by_date(start, end), cdate=end)
    if a_err is not None:
        availability["recent_activity"] = "unavailable"
        warnings.append(f"recent activities unavailable ({a_err})")
        recent = None
    else:
        availability["recent_activity"] = "available" if acts else "unavailable"
        recent = summarize_activities(acts or [])
        if not acts:
            warnings.append(f"no activities in {start}..{end}")

    # --- baseline/profile/load pointers (read-only, no fetch) ---
    baseline = {
        "athlete_profile": _memory_pointer("athlete_profile.json"),
        "load_state": _memory_pointer("load_state.json"),
        "device_capability": _memory_pointer("device_capability.json"),
    }
    availability["baseline_memory"] = (
        "available" if any(baseline.values()) else "unavailable")

    n_avail = sum(1 for v in availability.values() if v == "available")
    confidence = ("high" if n_avail >= len(availability) * 0.7
                  else "medium" if n_avail >= len(availability) * 0.4 else "low")

    data = {
        "date_range": {"start": start, "end": end},
        "goals": goals or [],
        "training_plans": plans,
        "race_predictions": race_predictions,
        "recent_activity": recent,
        "baseline": baseline,
        "availability": availability,
        "confidence": confidence,
        "note": (
            "Read-only feasibility grounding for the goal interview. The "
            "garmin-goal-intake skill reasons over this to sanity-check the "
            "user's goal vs current ability; it does NOT design the plan "
            "(daniels-running-planner) and writes the Goal object itself."
        ),
    }
    return success_envelope(
        "goals context", args.account, data,
        params={"end": end}, warnings=warnings,
        partial=n_avail < len(availability))


def _norm_race_predictions(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    keys = {"time5K": "time_5k_s", "time10K": "time_10k_s",
            "timeHalfMarathon": "time_half_s", "timeMarathon": "time_marathon_s"}
    out = {dst: v.get(src) for src, dst in keys.items() if v.get(src) is not None}
    return out or None


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    # goals <list|context>
    p = subparsers.add_parser(
        "goals",
        help="Goal grounding: list, context (read-only feasibility bundle) (S04)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_list = sub.add_parser("list", help="Existing Garmin goals (get_goals)", parents=parents)
    p_list.add_argument("--status", default="active", help="active | future | past (default active)")
    p_list.set_defaults(_handler=cmd_goals_list)

    p_ctx = sub.add_parser(
        "context",
        help="Read-only goal-feasibility grounding bundle (goals + plans + race "
             "predictions + recent activity + baseline pointers)",
        parents=parents,
    )
    p_ctx.add_argument("--end", default="today", help="window end YYYY-MM-DD | today | yesterday")
    p_ctx.set_defaults(_handler=cmd_context)

    handlers["goals"] = _dispatch_goals

    # training-plans list (top-level, mirrors PLAN §1.1)
    pt = subparsers.add_parser(
        "training-plans", help="Garmin training plans: list (get_training_plans) (S04)",
        parents=parents)
    tsub = pt.add_subparsers(dest="subcommand", metavar="<subcommand>")
    tsub.add_parser("list", help="List Garmin training plans", parents=parents
                    ).set_defaults(_handler=cmd_training_plans_list)
    handlers["training-plans"] = _dispatch_training_plans

    return handlers


def _dispatch_goals(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("goals requires a subcommand: list | context")
    return handler(args)


def _dispatch_training_plans(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("training-plans requires a subcommand: list")
    return handler(args)

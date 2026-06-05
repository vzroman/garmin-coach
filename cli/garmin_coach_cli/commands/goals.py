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


def _tp_list_items(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict):
        items = raw.get("trainingPlanList") or raw.get("trainingPlans") or []
    elif isinstance(raw, list):
        items = raw
    else:
        items = []
    return [p for p in items if isinstance(p, dict)]


def _summarize_tp(p: dict[str, Any]) -> dict[str, Any]:
    """Stable identifying fields from a Garmin training-plan list entry (S24)."""
    return {
        "training_plan_id": p.get("trainingPlanId") or p.get("planId") or p.get("id"),
        "name": p.get("trainingPlanName") or p.get("name") or p.get("planName"),
        "type": p.get("trainingPlanType") or p.get("type"),
        "status": p.get("status") or p.get("trainingPlanStatus"),
        "start_date": p.get("startDate") or p.get("planStartDate"),
        "end_date": p.get("endDate") or p.get("planEndDate"),
        "adaptive": bool(p.get("adaptive") or p.get("isAdaptive")),
    }


def cmd_training_plans_list(args: Any) -> dict[str, Any]:
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, "training_plans.list", (),
        client.get_training_plans, cdate=None)
    if err is not None:
        return success_envelope("training-plans list", args.account,
                                {"available": False, "empty": None, "plan_count": None,
                                 "plans": [], "training_plans": None},
                                warnings=[f"training plans unavailable (fetch failed: {err})"],
                                partial=True)
    items = _tp_list_items(value)
    empty = not items
    warnings = ([] if not empty else
                ["no Garmin training plans on this account — nothing to reconcile against; "
                 "the agent plan is unconstrained by an active Garmin plan (S24)"])
    return success_envelope(
        "training-plans list", args.account,
        {"available": not empty, "empty": empty, "plan_count": len(items),
         "plans": [_summarize_tp(p) for p in items],
         # keep the raw passthrough for backward compatibility (S04 callers).
         "training_plans": value},
        warnings=warnings, partial=empty)


def cmd_training_plan_by_id(args: Any) -> dict[str, Any]:
    """gcoach training-plans by-id <plan_id> [--adaptive] — one plan's detail (S24)."""
    pid = getattr(args, "plan_id", None)
    if not pid:
        raise errors.BadInputError("training-plans by-id requires a <plan_id>")
    adaptive = bool(getattr(args, "adaptive", False))
    client = _client(args)
    if adaptive:
        key = "training_plans.adaptive_by_id"
        fn = lambda: client.get_adaptive_training_plan_by_id(pid)  # noqa: E731
    else:
        key = "training_plans.by_id"
        fn = lambda: client.get_training_plan_by_id(pid)  # noqa: E731
    value, err = sweep.fetch_under_contract(args.account, key, (pid,), fn, cdate=None)
    if err is not None:
        return success_envelope(
            "training-plans by-id", args.account,
            {"plan_id": str(pid), "adaptive": adaptive, "available": False, "value": None},
            params={"plan_id": str(pid), "adaptive": adaptive},
            warnings=[f"training plan {pid} unavailable (fetch failed: {err})"], partial=True)
    present = value not in (None, {}, [])
    return success_envelope(
        "training-plans by-id", args.account,
        {"plan_id": str(pid), "adaptive": adaptive, "available": present, "value": value},
        params={"plan_id": str(pid), "adaptive": adaptive},
        warnings=[] if present else [f"no detail for training plan {pid}"], partial=not present)


def _tp_scheduled_items(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict):
        items = raw.get("calendarItems") or raw.get("scheduledWorkouts") or []
    elif isinstance(raw, list):
        items = raw
    else:
        items = []
    return [s for s in items if isinstance(s, dict)]


def cmd_training_plans_scheduled(args: Any) -> dict[str, Any]:
    """gcoach training-plans scheduled --year --month — Garmin-scheduled workouts (S24)."""
    year = getattr(args, "year", None)
    month = getattr(args, "month", None)
    today = _dt.date.today()
    year = today.year if year is None else int(year)
    month = today.month if month is None else int(month)
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, "training_plans.scheduled", (year, month),
        lambda: client.get_scheduled_workouts(year, month), cdate=None)
    if err is not None:
        return success_envelope(
            "training-plans scheduled", args.account,
            {"year": year, "month": month, "available": False, "planned": [], "other_count": 0},
            params={"year": year, "month": month},
            warnings=[f"scheduled workouts unavailable (fetch failed: {err})"], partial=True)
    items = _tp_scheduled_items(value)
    planned: list[dict[str, Any]] = []
    other = 0
    for it in items:
        item_type = str(it.get("itemType") or "").lower()
        # Only genuine PLANNED workouts (not completed activities) are a
        # Garmin/Coach session to reconcile against.
        if item_type == "workout" or it.get("workoutId") is not None:
            planned.append({
                "date": str(it.get("date") or it.get("scheduledDate") or "")[:10],
                "workout_id": it.get("workoutId"),
                "scheduled_workout_id": it.get("scheduledWorkoutId") or it.get("id"),
                "title": it.get("title") or it.get("workoutName"),
                "sport": it.get("sportTypeKey") or it.get("sport"),
                "training_plan_id": it.get("trainingPlanId"),
            })
        else:
            other += 1
    empty = not planned
    return success_envelope(
        "training-plans scheduled", args.account,
        {"year": year, "month": month, "available": not empty,
         "planned_count": len(planned), "planned": planned, "other_count": other},
        params={"year": year, "month": month},
        warnings=[] if not empty else [f"no Garmin-planned workouts scheduled for {year}-{month:02d}"],
        partial=empty)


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

    # training-plans <list|by-id|scheduled> (top-level; S04 list + S24 reconcile reads)
    pt = subparsers.add_parser(
        "training-plans",
        help="Existing Garmin/Coach training plans: list | by-id | scheduled (S04/S24)",
        parents=parents)
    tsub = pt.add_subparsers(dest="subcommand", metavar="<subcommand>")
    tsub.add_parser("list", help="List Garmin training plans (labels empty)", parents=parents
                    ).set_defaults(_handler=cmd_training_plans_list)
    p_tid = tsub.add_parser("by-id", help="One training plan's detail (S24)", parents=parents)
    p_tid.add_argument("plan_id", help="training plan id")
    p_tid.add_argument("--adaptive", action="store_true",
                       help="use the adaptive (Garmin Coach) plan endpoint")
    p_tid.set_defaults(_handler=cmd_training_plan_by_id)
    p_tsc = tsub.add_parser("scheduled", help="Garmin-scheduled workouts for a month (S24)",
                            parents=parents)
    p_tsc.add_argument("--year", type=int, default=None, help="year (default: this year)")
    p_tsc.add_argument("--month", type=int, default=None, help="month 1-12 (default: this month)")
    p_tsc.set_defaults(_handler=cmd_training_plans_scheduled)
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
        raise errors.BadInputError(
            "training-plans requires a subcommand: list | by-id <plan_id> | "
            "scheduled --year --month")
    return handler(args)

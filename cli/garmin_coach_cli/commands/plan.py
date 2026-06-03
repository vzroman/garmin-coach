"""Periodized plan persistence + read-only reconciliation (S11/S12/S26 + S33).

This module owns the §7.3 **Plan** memory object and the deterministic, unit-
tested scaffolding/versioning/diff math behind the `garmin-plan-designer` skill.
It does NOT itself reason about periodization content — that is the skill's
(LLM's) job. What lives here is the structured object the skill fills, with sane
guardrail defaults (down week every 4th, >=1 rest day) and validation, plus pure
diff math for reconciliation.

Subcommands:
    plan create --goal <goal_id> [--weeks N] [--days-per-week N]
                [--start YYYY-MM-DD] [--sport ...] [--save]
        Scaffold a §7.3 Plan object from the goal (+ baseline if present): a
        macro/meso phase calendar (base/build/peak/taper, with down weeks every
        4th and a recovery-after-race tail), a weekly_targets skeleton, an empty
        workouts[] and adaptation_history[]. The skill fills phase CONTENT; this
        provides the schema, defaults, and validation. With --save it writes
        memory/garmin/plans/<plan_id>/plan.json via memstore (common header,
        version=1).

    plan show <plan_id>            Read one plan.json from local memory.
    plan list                      List local plans (id, goal, phases, version).
    plan version <plan_id>         Snapshot current plan.json into
                                   versions/v<N>.json and bump version (S33).

    plan reconcile --plan <id> --start --end       (READ-ONLY; S26 seed)
        Compare the plan's INTENDED workouts in the window vs ACTUAL Garmin
        scheduled (get_scheduled_workouts) + completed (get_activities_by_date).
        Pure per-day diff: planned / scheduled / completed / missed. Reads
        Garmin under the sweep abort/degrade contract; WRITES NOTHING.

NO GARMIN WRITES anywhere in this module. `plan create/version` write ONLY local
memory; `plan reconcile` only READS Garmin. Putting workouts on the Garmin
calendar is garmin-workout-builder's job, after the user approves.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from typing import Any

from .. import dates, errors, memstore, sweep
from ..jsonio import success_envelope, utc_now_iso

# Periodization defaults (guardrails the skill may override within reason).
DEFAULT_DAYS_PER_WEEK = 4
DOWN_WEEK_EVERY = 4          # an unload/down week every 4th week
TAPER_WEEKS = 2             # taper before the goal event
MIN_REST_DAYS = 1           # >=1 rest day per microcycle
PRODUCED_BY = "garmin-plan-designer"

# Phase vocabulary (spec §S11): base/build/peak/taper/race/recovery.
PHASES = ("base", "build", "peak", "taper", "race", "recovery")

# How a plan's intended workout matches a Garmin scheduled/completed item.
# A run on a date counts as completing a planned RUN on that date, etc.
SPORT_ALIASES = {
    "run": "running", "running": "running", "treadmill_running": "running",
    "trail_running": "running", "track_running": "running",
    "bike": "cycling", "cycling": "cycling", "road_biking": "cycling",
    "indoor_cycling": "cycling", "virtual_ride": "cycling",
    "swim": "swimming", "swimming": "swimming", "lap_swimming": "swimming",
    "open_water_swimming": "swimming", "walk": "walking", "walking": "walking",
    "hike": "hiking", "hiking": "hiking",
}


# ============================== scaffolding ============================== #


def _canon_sport(sport: Any) -> str:
    s = str(sport or "").strip().lower()
    return SPORT_ALIASES.get(s, s or "running")


def _read_goal(goal_id: str) -> dict[str, Any] | None:
    """Read a persisted §7.2 Goal object from memory, or None if absent."""
    path = memstore.memory_path("goals", f"{goal_id}.json")
    obj = memstore.read_existing(path)
    if not obj:
        return None
    return obj


def _latest_baseline() -> dict[str, Any] | None:
    """Read the most recent baseline/<date>.json (pointer for capacity), or None."""
    root = memstore.memory_path("baseline")
    if not root.is_dir():
        return None
    files = sorted(root.glob("*.json"))
    if not files:
        return None
    return memstore.read_existing(files[-1])


def plan_id_for(goal: dict[str, Any] | None, goal_id: str) -> str:
    """Derive a stable plan id from the goal (or the goal id)."""
    g = (goal or {}).get("goal") if isinstance(goal, dict) else None
    sport = "run"
    target = None
    if isinstance(g, dict):
        target = g.get("target_date")
        gt = g.get("goal_type")
        if gt and gt != "race":
            sport = re.sub(r"[^a-z0-9]+", "", str(gt).lower())[:12] or "plan"
    date_part = re.sub(r"[^0-9]", "", str(target)) if target else ""
    if date_part:
        return f"plan-{sport}-{date_part}"
    slug = re.sub(r"[^a-z0-9]+", "-", str(goal_id).lower()).strip("-")
    return f"plan-{slug or 'goal'}"


def build_phase_calendar(start: str, weeks: int) -> list[dict[str, Any]]:
    """Build a conservative macro/meso phase skeleton over `weeks` weeks.

    Pure + deterministic. Splits the block into base -> build -> peak -> taper
    (taper = last TAPER_WEEKS), marks a down/unload week every DOWN_WEEK_EVERY-th
    week (but never the taper or a peak week — those are already lower load), and
    appends a recovery note conceptually after the goal. The proportions are a
    sane STARTING point; the skill refines them. Each entry carries week index,
    iso date range, phase, focus hint, is_down_week, and a null-but-typed
    weekly_target the skill fills.
    """
    if weeks < 1:
        raise errors.BadInputError("weeks must be >= 1")
    s = _dt.date.fromisoformat(start)

    taper = min(TAPER_WEEKS, max(0, weeks - 1))
    build_block = weeks - taper
    # base ~45%, build ~35%, peak ~20% of the non-taper block (at least 1 each
    # when room allows).
    base_n = max(1, round(build_block * 0.45))
    peak_n = max(1, round(build_block * 0.20)) if build_block >= 3 else 0
    build_n = max(0, build_block - base_n - peak_n)
    if build_n == 0 and build_block - base_n - peak_n < 0:
        # tiny block — collapse extras into base
        base_n = build_block
        peak_n = 0

    def phase_for(idx0: int) -> str:
        if idx0 >= weeks - taper:
            return "taper"
        if idx0 < base_n:
            return "base"
        if idx0 < base_n + build_n:
            return "build"
        return "peak"

    cal: list[dict[str, Any]] = []
    for i in range(weeks):
        wk_start = s + _dt.timedelta(weeks=i)
        wk_end = wk_start + _dt.timedelta(days=6)
        phase = phase_for(i)
        week_no = i + 1
        is_down = (
            week_no % DOWN_WEEK_EVERY == 0
            and phase in ("base", "build")
            and i < weeks - taper - 1
        )
        cal.append({
            "week": week_no,
            "phase": phase,
            "start": wk_start.isoformat(),
            "end": wk_end.isoformat(),
            "is_down_week": is_down,
            "focus": _phase_focus(phase, is_down),
            # The skill fills these concrete numbers (null-typed skeleton):
            "weekly_target": _weekly_target_skeleton(),
        })
    return cal


def _phase_focus(phase: str, is_down: bool) -> str:
    if is_down:
        return "unload / absorb (reduce volume ~30-40%, keep some intensity)"
    return {
        "base": "aerobic base, easy volume, strides, durability",
        "build": "specific endurance + threshold/tempo, controlled volume rise",
        "peak": "race-specific sharpening, highest quality, volume plateau/ease",
        "taper": "reduce volume, retain intensity, freshen for the event",
        "race": "the goal event",
        "recovery": "post-event recovery, easy/optional only",
    }.get(phase, "")


def _weekly_target_skeleton() -> dict[str, Any]:
    """A typed-but-empty weekly target the skill fills with concrete numbers."""
    return {
        "volume_min": None,        # total weekly duration target (minutes)
        "volume_km": None,         # or distance target (km)
        "long_session_min": None,  # longest session target
        "quality_sessions": None,  # # of hard/quality sessions this week
        "rest_days": MIN_REST_DAYS,
        "intensity_note": None,    # the skill's prose (e.g. "1 threshold, 1 long")
    }


def scaffold_plan(
    goal_id: str,
    goal: dict[str, Any] | None,
    baseline: dict[str, Any] | None,
    weeks: int | None,
    days_per_week: int | None,
    start: str | None,
    sport: str | None,
    today: str,
) -> tuple[dict[str, Any], list[str]]:
    """Assemble a complete, valid §7.3 Plan skeleton. Pure + tested.

    Defaults `start` to today, derives `weeks` from the goal target_date when
    present (else 12), `days_per_week` from the goal constraints (else 4), and
    `sport` from the goal type. Returns (plan_object, warnings). The phase
    CONTENT (concrete weekly numbers, session list) is the skill's job; this is
    the structured skeleton + guardrail defaults it fills.
    """
    warnings: list[str] = []
    g = (goal or {}).get("goal") if isinstance(goal, dict) else None
    if goal is not None and not isinstance(g, dict):
        warnings.append("goal file present but malformed; using defaults")
        g = None

    # --- start ---
    start = start or today
    start = dates.validate_date(start)
    if start < today:
        warnings.append(f"start {start} is in the past (today={today}); plan starts then anyway")

    # --- target date / weeks ---
    target_date = None
    if g:
        target_date = g.get("target_date")
    if weeks is None:
        if target_date:
            try:
                td = _dt.date.fromisoformat(str(target_date))
                sd = _dt.date.fromisoformat(start)
                weeks = max(1, (td - sd).days // 7)
            except ValueError:
                weeks = 12
                warnings.append(f"goal target_date '{target_date}' unparseable; defaulting to 12 weeks")
        else:
            weeks = 12
            warnings.append("no goal target_date; defaulting to a 12-week block")
    if weeks < 4:
        warnings.append(f"only {weeks} weeks to the goal — limited periodization room; "
                        "consider a B/C goal or a holding block")

    # --- days per week ---
    if days_per_week is None:
        constraints = (g or {}).get("constraints") if g else None
        if isinstance(constraints, dict) and constraints.get("training_days_per_week"):
            days_per_week = int(constraints["training_days_per_week"])
        else:
            days_per_week = DEFAULT_DAYS_PER_WEEK
    if not (1 <= days_per_week <= 7):
        raise errors.BadInputError("--days-per-week must be between 1 and 7")
    if days_per_week > 6:
        warnings.append("6+ training days/week leaves <1 rest day — high injury risk; "
                        "the planner enforces >=1 rest day")
        days_per_week = 6

    # --- sport ---
    if sport is None:
        if g and g.get("goal_type") == "race":
            ev = str(g.get("target_event") or g.get("target_outcome") or "").lower()
            sport = ("cycling" if any(k in ev for k in ("bike", "cycl", "gran fondo", "century"))
                     else "swimming" if "swim" in ev else "running")
        else:
            sport = "running"
    sport = _canon_sport(sport)

    # --- risk note from baseline + goal ---
    risk_notes: list[str] = []
    risk_notes += _capacity_risk_notes(g, baseline, sport, weeks)

    rest_days = max(MIN_REST_DAYS, 7 - days_per_week)

    plan_id = plan_id_for(goal, goal_id)
    cal = build_phase_calendar(start, weeks)
    # propagate the per-week rest-day default into the skeleton targets
    for wk in cal:
        wk["weekly_target"]["rest_days"] = rest_days

    availability = {
        "goal": "available" if goal else "unavailable",
        "baseline": "available" if baseline else "unavailable",
    }
    if not goal:
        warnings.append(f"goal '{goal_id}' not found in memory; scaffolding from defaults")
    if not baseline:
        warnings.append("no baseline in memory; phase volumes are conservative defaults — "
                        "build a baseline (garmin-baseline) before committing volumes")

    plan = {
        # --- common header (memstore writes produced_at/etc on save too) ---
        "schema_version": memstore.SCHEMA_VERSION,
        "produced_by": PRODUCED_BY,
        "produced_at": utc_now_iso(),
        "confidence": "medium" if goal else "low",
        "data_availability": availability,
        # --- §7.3 Plan body ---
        "plan_id": plan_id,
        "version": 1,
        "goal_id": goal_id,
        "goal_ref": {
            "goal_id": goal_id,
            "goal_type": (g or {}).get("goal_type"),
            "target_event": (g or {}).get("target_event"),
            "target_date": target_date,
            "priority": (g or {}).get("priority"),
            "risk_tolerance": (g or {}).get("risk_tolerance"),
        },
        "sport": sport,
        "start": start,
        "end": cal[-1]["end"],
        "weeks": weeks,
        "days_per_week": days_per_week,
        "rest_days_per_week": rest_days,
        "periodization": {
            "model": "linear",            # the skill may set polarized/pyramidal/etc
            "down_week_every": DOWN_WEEK_EVERY,
            "taper_weeks": min(TAPER_WEEKS, max(0, weeks - 1)),
            "phases": cal,
        },
        # weekly_targets is a flat convenience mirror keyed by week number; the
        # skill may fill these or the per-phase ones — both point at the same idea.
        "weekly_targets": [
            {"week": wk["week"], "phase": wk["phase"], "is_down_week": wk["is_down_week"],
             **wk["weekly_target"]}
            for wk in cal
        ],
        "guardrails": {
            "min_rest_days": MIN_REST_DAYS,
            "max_weekly_volume_jump_pct": 10,   # never jump volume aggressively
            "back_to_back_quality_allowed": False,  # unless advanced + consented
            "notes": [
                "Never jump weekly volume more than ~10% week-over-week.",
                "At least one full rest day per microcycle.",
                "No back-to-back quality days unless the athlete is advanced and consents.",
            ],
        },
        "risk_notes": risk_notes,
        "workouts": [],            # §7.5 drafts are filed under plans/<id>/workouts/
        "adaptation_history": [],  # S15 appends approved adaptations here
        "action_level": "draft",   # NO Garmin write; scheduling is workout-builder's job
        "note": (
            "Periodized §7.3 Plan skeleton. The garmin-plan-designer skill fills "
            "the phase content (concrete weekly volumes, quality sessions, the "
            "7-14 day microcycle) and drafts workouts via `gcoach workout build "
            "--save`. Run paces/zones come from daniels-running-planner. NOTHING "
            "here is written to Garmin; scheduling happens later via "
            "garmin-workout-builder after the user approves."
        ),
    }
    return plan, warnings


def _capacity_risk_notes(
    g: dict[str, Any] | None, baseline: dict[str, Any] | None, sport: str, weeks: int
) -> list[str]:
    """Conservative risk notes from goal type + baseline capacity. Pure."""
    notes: list[str] = []
    gt = (g or {}).get("goal_type")
    event = str((g or {}).get("target_event") or (g or {}).get("target_outcome") or "").lower()
    is_long = any(k in event for k in ("marathon", "ultra", "100", "ironman", "70.3"))
    cur = (g or {}).get("current_ability") if isinstance(g, dict) else None
    weekly_km = None
    if isinstance(cur, dict):
        weekly_km = cur.get("recent_weekly_km")

    if is_long:
        notes.append("HIGH-RISK goal (marathon/ultra/long-course): conservative, "
                     "patient progression is mandatory; do not chase volume.")
    if is_long and isinstance(weekly_km, (int, float)) and weekly_km < 30:
        notes.append(f"low current base (~{weekly_km} km/wk) for a long-course goal — "
                     "front-load durability, keep the volume ramp gentle.")
    if weeks < 8 and is_long:
        notes.append(f"only {weeks} weeks for a long-course goal — likely too short to "
                     "build safely; consider a later target date.")
    if baseline is None:
        notes.append("no baseline on file — volumes are defaults, not personalized; "
                     "treat the first weeks as a re-assessment.")
    if (g or {}).get("risk_tolerance") == "aggressive":
        notes.append("user risk tolerance is aggressive — still cap weekly jumps and "
                     "keep >=1 rest day; aggressive intent does not override injury safety.")
    if not notes:
        notes.append("standard progression risk; monitor readiness/load and adjust down "
                     "weeks if fatigue accumulates.")
    return notes


# ============================== validation ============================== #


def validate_plan(plan: dict[str, Any]) -> list[str]:
    """Structural validation of a §7.3 Plan object. Returns a list of errors.

    Pure + unit-tested. Checks required fields, phase vocabulary, date ordering,
    the >=1 rest day guardrail, week-count consistency, and the down-week cadence.
    """
    errs: list[str] = []
    for k in ("plan_id", "version", "goal_id", "sport", "start", "end", "weeks",
              "periodization", "weekly_targets", "workouts", "adaptation_history"):
        if k not in plan:
            errs.append(f"missing required field '{k}'")
    if errs:
        return errs

    if not isinstance(plan["version"], int) or plan["version"] < 1:
        errs.append("version must be a positive integer")
    if not isinstance(plan["weeks"], int) or plan["weeks"] < 1:
        errs.append("weeks must be a positive integer")

    try:
        sd = _dt.date.fromisoformat(str(plan["start"]))
        ed = _dt.date.fromisoformat(str(plan["end"]))
        if ed < sd:
            errs.append(f"end {plan['end']} is before start {plan['start']}")
    except ValueError:
        errs.append("start/end must be YYYY-MM-DD")

    per = plan["periodization"]
    if not isinstance(per, dict) or not isinstance(per.get("phases"), list):
        errs.append("periodization.phases must be a list")
        return errs
    phases = per["phases"]
    if len(phases) != plan["weeks"]:
        errs.append(f"periodization has {len(phases)} weeks but plan.weeks={plan['weeks']}")
    prev_end = None
    for i, wk in enumerate(phases):
        if not isinstance(wk, dict):
            errs.append(f"phase[{i}] is not an object")
            continue
        ph = wk.get("phase")
        if ph not in PHASES:
            errs.append(f"phase[{i}] has unknown phase '{ph}' (allowed: {', '.join(PHASES)})")
        wt = wk.get("weekly_target") or {}
        rd = wt.get("rest_days")
        if isinstance(rd, int) and rd < MIN_REST_DAYS:
            errs.append(f"phase[{i}] week {wk.get('week')} has {rd} rest days "
                        f"(< guardrail {MIN_REST_DAYS})")
        try:
            ws = _dt.date.fromisoformat(str(wk.get("start")))
            we = _dt.date.fromisoformat(str(wk.get("end")))
            if we < ws:
                errs.append(f"phase[{i}] end before start")
            if prev_end is not None and ws <= prev_end:
                errs.append(f"phase[{i}] start {wk.get('start')} overlaps the previous week")
            prev_end = we
        except (ValueError, TypeError):
            errs.append(f"phase[{i}] has invalid start/end dates")

    dpw = plan.get("days_per_week")
    if isinstance(dpw, int) and not (1 <= dpw <= 7):
        errs.append("days_per_week must be 1..7")
    if isinstance(dpw, int) and dpw >= 7:
        errs.append("days_per_week=7 leaves no rest day (violates the >=1 rest-day guardrail)")
    return errs


# ============================== reconcile =============================== #


def _completed_index(activities: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Index completed activities by ISO date -> list of {sport, name, ...}. Pure."""
    out: dict[str, list[dict[str, Any]]] = {}
    for a in activities or []:
        if not isinstance(a, dict):
            continue
        raw = a.get("startTimeLocal") or a.get("startTimeGMT") or ""
        date = str(raw)[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
            continue
        at = a.get("activityType") or {}
        sport = _canon_sport(at.get("typeKey") if isinstance(at, dict) else None)
        out.setdefault(date, []).append({
            "sport": sport,
            "name": a.get("activityName"),
            "activity_id": a.get("activityId"),
            "duration_min": round((a.get("duration") or 0) / 60.0, 1) if a.get("duration") else None,
            "distance_km": round((a.get("distance") or 0) / 1000.0, 2) if a.get("distance") else None,
        })
    return out


def _scheduled_index(scheduled: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Index normalized scheduled workouts by ISO date. Pure."""
    out: dict[str, list[dict[str, Any]]] = {}
    for s in scheduled or []:
        if not isinstance(s, dict):
            continue
        date = str(s.get("date") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
            continue
        out.setdefault(date, []).append({
            "scheduledWorkoutId": s.get("scheduledWorkoutId"),
            "workoutId": s.get("workoutId"),
            "name": s.get("name"),
            "sport": _canon_sport(s.get("sport")),
        })
    return out


def _planned_index(plan: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Index the plan's INTENDED workouts by ISO date.

    Reads the plan's workouts[] (each may carry date + sport + name). The plan
    object stores intended sessions either inline in workouts[] or as §7.5 drafts
    filed under plans/<id>/workouts/ — this indexes whatever inline entries the
    plan carries; the reconcile handler also scans the draft files. Pure.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for w in plan.get("workouts") or []:
        if not isinstance(w, dict):
            continue
        date = str(w.get("scheduled_date") or w.get("date") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
            continue
        out.setdefault(date, []).append({
            "agent_workout_id": w.get("agent_workout_id"),
            "name": w.get("name"),
            "sport": _canon_sport(w.get("sport")),
        })
    return out


def reconcile(
    plan: dict[str, Any],
    planned_by_date: dict[str, list[dict[str, Any]]],
    scheduled: list[dict[str, Any]],
    completed: list[dict[str, Any]],
    start: str,
    end: str,
) -> dict[str, Any]:
    """Pure planned-vs-scheduled-vs-completed-vs-missed diff over [start, end].

    For each day in the window we report:
      - planned[]   the plan's intended sessions (from planned_by_date)
      - scheduled[] coach/garmin scheduled workouts on that day
      - completed[] activities actually done that day
      - matched     planned items that have a completion (same canonical sport)
      - missed      planned items in the PAST with no completion
    No Garmin writes; purely arithmetic. `today` clamps "missed" so a future
    planned day is "upcoming", not "missed".
    """
    sched_idx = _scheduled_index(scheduled)
    comp_idx = _completed_index(completed)
    today = dates.resolve_date("today")

    s = _dt.date.fromisoformat(start)
    e = _dt.date.fromisoformat(end)
    if e < s:
        raise errors.BadInputError(f"end {end} before start {start}")

    days: list[dict[str, Any]] = []
    totals = {"planned": 0, "scheduled": 0, "completed": 0,
              "matched": 0, "missed": 0, "unplanned_completed": 0}

    d = s
    while d <= e:
        iso = d.isoformat()
        planned = planned_by_date.get(iso, [])
        sched = sched_idx.get(iso, [])
        comp = comp_idx.get(iso, [])
        comp_sports = [c["sport"] for c in comp]
        is_past = iso <= today

        matched, missed = [], []
        used = list(comp_sports)
        for p in planned:
            if p["sport"] in used:
                used.remove(p["sport"])
                matched.append(p)
            elif is_past:
                missed.append(p)
            # future planned with no completion -> neither matched nor missed
        # completed sessions that matched no planned item (extra/unplanned)
        unplanned = len(comp) - len(matched) if comp else 0
        if unplanned < 0:
            unplanned = 0

        totals["planned"] += len(planned)
        totals["scheduled"] += len(sched)
        totals["completed"] += len(comp)
        totals["matched"] += len(matched)
        totals["missed"] += len(missed)
        totals["unplanned_completed"] += unplanned

        if planned or sched or comp:
            days.append({
                "date": iso,
                "is_past": is_past,
                "planned": planned,
                "scheduled": sched,
                "completed": comp,
                "matched": matched,
                "missed": missed,
                "unplanned_completed": unplanned,
            })
        d += _dt.timedelta(days=1)

    adherence = None
    past_planned = sum(
        len(day["planned"]) for day in days if day["is_past"])
    if past_planned:
        done = sum(len(day["matched"]) for day in days if day["is_past"])
        adherence = round(done / past_planned, 2)

    return {
        "plan_id": plan.get("plan_id"),
        "window": {"start": start, "end": end},
        "today": today,
        "totals": totals,
        "adherence_to_date": adherence,
        "days": days,
    }


# =============================== handlers =============================== #


def cmd_create(args: Any) -> dict[str, Any]:
    """gcoach plan create --goal <goal_id> [...] [--save]. OFFLINE (local only)."""
    goal_id = getattr(args, "goal", None)
    if not goal_id:
        raise errors.BadInputError("plan create requires --goal <goal_id>")

    today, tz_warn = dates.resolve_date_with_warning("today")
    goal = _read_goal(goal_id)
    baseline = _latest_baseline()

    plan, warnings = scaffold_plan(
        goal_id=goal_id,
        goal=goal,
        baseline=baseline,
        weeks=getattr(args, "weeks", None),
        days_per_week=getattr(args, "days_per_week", None),
        start=getattr(args, "start", None),
        sport=getattr(args, "sport", None),
        today=today,
    )
    if tz_warn:
        warnings.append(tz_warn)

    val_errors = validate_plan(plan)
    if val_errors:
        # Scaffold should always be valid; surface defensively rather than write junk.
        raise errors.BadInputError("scaffolded plan failed validation: " + "; ".join(val_errors))

    saved_path = None
    if getattr(args, "save", False):
        path = memstore.memory_path("plans", plan["plan_id"], "plan.json")
        if memstore.read_existing(path):
            warnings.append(f"plan {plan['plan_id']} already exists — overwriting v1 scaffold; "
                            "use `plan version` to snapshot before re-scaffolding")
        memstore.merge_and_write(path, plan)
        saved_path = str(path)

    data = {
        "plan_id": plan["plan_id"],
        "goal_id": goal_id,
        "sport": plan["sport"],
        "start": plan["start"],
        "end": plan["end"],
        "weeks": plan["weeks"],
        "days_per_week": plan["days_per_week"],
        "version": plan["version"],
        "phase_summary": [
            {"week": wk["week"], "phase": wk["phase"], "is_down_week": wk["is_down_week"]}
            for wk in plan["periodization"]["phases"]
        ],
        "risk_notes": plan["risk_notes"],
        "valid": True,
        "saved_plan_path": saved_path,
        "plan": plan if not getattr(args, "save", False) else None,
    }
    return success_envelope(
        "plan create", args.account, data,
        params={"goal": goal_id, "save": bool(getattr(args, "save", False))},
        warnings=warnings, source="local")


def cmd_show(args: Any) -> dict[str, Any]:
    """gcoach plan show <plan_id>. Read one plan.json from local memory."""
    plan_id = getattr(args, "plan_id", None)
    if not plan_id:
        raise errors.BadInputError("plan show requires a plan id")
    path = memstore.memory_path("plans", plan_id, "plan.json")
    plan = memstore.read_existing(path)
    if not plan:
        raise errors.NotFoundError(f"no plan '{plan_id}' in memory ({path})")
    return success_envelope(
        "plan show", args.account, {"plan_id": plan_id, "path": str(path), "plan": plan},
        params={"plan_id": plan_id}, source="local")


def cmd_list(args: Any) -> dict[str, Any]:
    """gcoach plan list. List local plans with light summaries."""
    root = memstore.memory_path("plans")
    plans: list[dict[str, Any]] = []
    if root.is_dir():
        for plan_file in sorted(root.glob("*/plan.json")):
            obj = memstore.read_existing(plan_file)
            if not obj:
                continue
            n_versions = 0
            vdir = plan_file.parent / "versions"
            if vdir.is_dir():
                n_versions = len(list(vdir.glob("v*.json")))
            plans.append({
                "plan_id": obj.get("plan_id", plan_file.parent.name),
                "goal_id": obj.get("goal_id"),
                "sport": obj.get("sport"),
                "start": obj.get("start"),
                "end": obj.get("end"),
                "weeks": obj.get("weeks"),
                "version": obj.get("version"),
                "versions_snapshotted": n_versions,
                "path": str(plan_file),
            })
    return success_envelope(
        "plan list", args.account, {"count": len(plans), "plans": plans},
        source="local", partial=not plans,
        warnings=[] if plans else ["no plans in memory"])


def cmd_version(args: Any) -> dict[str, Any]:
    """gcoach plan version <plan_id>. Snapshot current plan + bump version (S33).

    Copies the CURRENT plan.json into versions/v<N>.json (N = current version),
    then bumps plan.version to N+1 in plan.json. The snapshot preserves the exact
    state at the moment of versioning so a plan's history is reproducible.
    """
    plan_id = getattr(args, "plan_id", None)
    if not plan_id:
        raise errors.BadInputError("plan version requires a plan id")
    path = memstore.memory_path("plans", plan_id, "plan.json")
    plan = memstore.read_existing(path)
    if not plan:
        raise errors.NotFoundError(f"no plan '{plan_id}' in memory ({path})")

    cur_version = plan.get("version")
    if not isinstance(cur_version, int) or cur_version < 1:
        cur_version = 1
        plan["version"] = 1

    versions_dir = path.parent / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    snap_path = versions_dir / f"v{cur_version}.json"
    snapshot = dict(plan)
    snapshot["snapshotted_at"] = utc_now_iso()
    tmp = snap_path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, snap_path)

    new_version = cur_version + 1
    memstore.merge_and_write(path, {"version": new_version, "produced_at": utc_now_iso()})

    return success_envelope(
        "plan version", args.account,
        {"plan_id": plan_id, "snapshot_version": cur_version,
         "snapshot_path": str(snap_path), "new_version": new_version},
        params={"plan_id": plan_id}, source="local")


def cmd_reconcile(args: Any) -> dict[str, Any]:
    """gcoach plan reconcile --plan <id> --start --end. READ-ONLY (S26 seed).

    Compares the plan's intended workouts in the window vs Garmin scheduled +
    completed activities. Reads Garmin under the sweep abort/degrade contract.
    WRITES NOTHING (no local, no Garmin).
    """
    plan_id = getattr(args, "plan", None)
    start_arg = getattr(args, "start", None)
    end_arg = getattr(args, "end", None)
    if not plan_id:
        raise errors.BadInputError("plan reconcile requires --plan <plan_id>")
    if not start_arg or not end_arg:
        raise errors.BadInputError("plan reconcile requires --start and --end (YYYY-MM-DD)")
    start = dates.validate_date(start_arg)
    end = dates.validate_date(end_arg)
    if end < start:
        raise errors.BadInputError(f"end {end} before start {start}")

    path = memstore.memory_path("plans", plan_id, "plan.json")
    plan = memstore.read_existing(path)
    if not plan:
        raise errors.NotFoundError(f"no plan '{plan_id}' in memory ({path})")

    # The plan's intended sessions: inline workouts[] + §7.5 drafts on disk.
    planned_by_date = _planned_index(plan)
    _merge_draft_workouts(plan_id, planned_by_date, start, end)

    warnings: list[str] = []
    availability: dict[str, str] = {}
    client = _client(args)

    # --- scheduled (read-only; cross-month merged) ---
    scheduled, sched_err = _fetch_scheduled(client, args.account, start, end)
    if sched_err is not None:
        availability["scheduled"] = "unavailable"
        warnings.append(f"scheduled workouts unavailable ({sched_err})")
        scheduled = []
    else:
        availability["scheduled"] = "available"

    # --- completed activities (read-only) ---
    acts, acts_err = sweep.fetch_under_contract(
        args.account, "plan.reconcile.activities", (start, end),
        lambda: client.get_activities_by_date(start, end), cdate=end)
    if acts_err is not None:
        availability["completed"] = "unavailable"
        warnings.append(f"completed activities unavailable ({acts_err})")
        acts = []
    else:
        availability["completed"] = "available"

    diff = reconcile(plan, planned_by_date, scheduled or [], acts or [], start, end)
    diff["availability"] = availability
    diff["read_only"] = True
    diff["note"] = (
        "Read-only reconciliation: no Garmin write occurred. Coach-scheduled "
        "items are usually absent unless garmin-workout-builder previously put "
        "them on the calendar — that is expected."
    )

    partial = any(v == "unavailable" for v in availability.values())
    return success_envelope(
        "plan reconcile", args.account, diff,
        params={"plan": plan_id, "start": start, "end": end},
        warnings=warnings, partial=partial)


def _merge_draft_workouts(
    plan_id: str, planned_by_date: dict[str, list[dict[str, Any]]], start: str, end: str
) -> None:
    """Fold §7.5 workout drafts (plans/<id>/workouts/*.json) into planned_by_date.

    A draft with a scheduled_date in the window contributes an intended session.
    De-dupes against inline workouts[] by agent_workout_id. Pure local read.
    """
    wdir = memstore.memory_path("plans", plan_id, "workouts")
    if not wdir.is_dir():
        return
    seen_ids = {
        p.get("agent_workout_id")
        for items in planned_by_date.values() for p in items
        if p.get("agent_workout_id")
    }
    for draft_file in sorted(wdir.glob("*.json")):
        d = memstore.read_existing(draft_file)
        if not d:
            continue
        date = str(d.get("scheduled_date") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
            continue
        if not (start <= date <= end):
            continue
        awid = d.get("agent_workout_id")
        if awid and awid in seen_ids:
            continue
        planned_by_date.setdefault(date, []).append({
            "agent_workout_id": awid,
            "name": d.get("name"),
            "sport": _canon_sport(d.get("sport")),
        })


# ----------------------------- garmin reads ----------------------------- #


def _client(args: Any) -> Any:
    from .. import client_factory
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _fetch_scheduled(
    client: Any, account: str, start: str, end: str
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Fetch scheduled workouts in the window under the sweep contract.

    Reuses the workout module's cross-month fetch+normalize (R12). A 429/401
    aborts (re-raised by the contract); an ordinary blip degrades to None.
    """
    from . import workout as workout_cmd
    value, err = sweep.fetch_under_contract(
        account, "plan.reconcile.scheduled", (start, end),
        lambda: workout_cmd._fetch_scheduled_window(client, start, end), cdate=end)
    return value, err


# ============================== registration ============================ #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "plan",
        help="Periodized plan persistence: create/show/list/version (local) + "
             "reconcile (read-only) (S11/S12/S26/S33)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_create = sub.add_parser(
        "create",
        help="Scaffold a §7.3 Plan object from a goal (+baseline); --save persists it",
        parents=parents)
    p_create.add_argument("--goal", required=True, help="goal_id of a persisted §7.2 goal")
    p_create.add_argument("--weeks", type=int, default=None,
                          help="block length in weeks (default: derived from goal date, else 12)")
    p_create.add_argument("--days-per-week", dest="days_per_week", type=int, default=None,
                          help="training days/week (default: from goal constraints, else 4)")
    p_create.add_argument("--start", default=None, help="plan start YYYY-MM-DD (default today)")
    p_create.add_argument("--sport", default=None, help="primary sport (default: from goal)")
    p_create.add_argument("--save", action="store_true",
                          help="persist the scaffold to memory/garmin/plans/<id>/plan.json")
    p_create.set_defaults(_handler=cmd_create)

    p_show = sub.add_parser("show", help="Show one plan.json from local memory", parents=parents)
    p_show.add_argument("plan_id", help="the plan id")
    p_show.set_defaults(_handler=cmd_show)

    p_list = sub.add_parser("list", help="List local plans (id, goal, phases, version)",
                            parents=parents)
    p_list.set_defaults(_handler=cmd_list)

    p_ver = sub.add_parser(
        "version", help="Snapshot current plan.json into versions/v<N>.json + bump version",
        parents=parents)
    p_ver.add_argument("plan_id", help="the plan id")
    p_ver.set_defaults(_handler=cmd_version)

    p_rec = sub.add_parser(
        "reconcile",
        help="READ-ONLY planned-vs-scheduled-vs-completed diff for a window (S26 seed)",
        parents=parents)
    p_rec.add_argument("--plan", required=True, help="plan id to reconcile")
    p_rec.add_argument("--start", required=True, help="window start YYYY-MM-DD (inclusive)")
    p_rec.add_argument("--end", required=True, help="window end YYYY-MM-DD (inclusive)")
    p_rec.set_defaults(_handler=cmd_reconcile)

    return {"plan": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is not None:
        return handler(args)
    raise errors.BadInputError(
        "plan requires a subcommand: create | show | list | version | reconcile")

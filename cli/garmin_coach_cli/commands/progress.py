"""Long-arc Progress, Achievements & Forecast INPUTS (S25 + S27).

The CLI assembles the DETERMINISTIC long-arc pieces — achievements (personal
records, earned / in-progress badges, challenges) for the motivation/celebration
read (S25), and multi-week/quarter trends (weekly volume, race-prediction trend,
VO2max / endurance / hill / running-tolerance, fitness age) plus a simple
goal-readiness direction for the forecast (S27). The motivational framing,
milestone celebration, plateau/reversal call, and any early goal adjustment are
the AGENT'S job per the garmin-progress SKILL.md.

This is the MONTHS/QUARTERS arc — NOT the weeks/ACWR/overtraining trend (that is
garmin-load), NOT today's readiness (garmin-daily-readiness), and NOT a single
workout (garmin-debrief).

DATA REALITY: badges (60) / personal records (18) / intensity-minutes /
fitness-age / race-prediction trend are RICH and real on this account. Active
Garmin GOALS are EMPTY -> the forecast reports goal-readiness as a DIRECTION
from the fitness trend, and labels the absence of explicit Garmin goals.

Subcommands:
    progress weekly --metric <steps|stress|intensity|distance> --weeks N
        Weekly aggregate trend for one metric.
    progress badges            earned + in-progress badges (achievements).
    progress personal-records  personal records (PRs).
    progress challenges        ad-hoc + badge challenges.
    progress forecast [--weeks N] [--save]
        Multi-week trend assembly (race-pred trend, VO2max, endurance/hill/
        tolerance, fitness age, weekly volume) + a simple goal-readiness
        DIRECTION. --save writes memory/garmin/progress/forecast.json.

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that piece to "unavailable" and assembly continues;
a 429 (exit 4) or 401 (exit 3) aborts.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from .. import client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

PROGRESS_DIR = "progress"
FORECAST_FILE = "forecast.json"
DEFAULT_WEEKS = 12

WEEKLY_METRICS = ("steps", "stress", "intensity", "distance")

# Best-effort Garmin personal-record typeId labels (running). Kept as a HINT —
# the raw typeId + value are always preserved so the agent never over-asserts.
_PR_TYPE_LABELS: dict[int, str] = {
    1: "fastest 1 km",
    2: "fastest 1 mile",
    3: "fastest 5 km",
    4: "fastest 10 km",
    7: "fastest half marathon",
    8: "fastest marathon",
    9: "longest run",
    10: "longest ride",
    12: "fastest 1 km (alt)",
}
# typeIds whose `value` is a TIME in seconds (vs a distance/other).
_PR_TIME_TYPES = {1, 2, 3, 4, 7, 8, 12}


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _window(end: str, days: int) -> tuple[str, str]:
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    s = e - _dt.timedelta(days=days - 1)
    return s.isoformat(), e.isoformat()


def _fmt_hms(seconds: float | int | None) -> str | None:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return None
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


# ------------------------------- weekly ---------------------------------- #


def cmd_weekly(args: Any) -> dict[str, Any]:
    metric = (args.metric or "").lower()
    if metric not in WEEKLY_METRICS:
        raise errors.BadInputError(f"unknown --metric '{args.metric}'; choose: {', '.join(WEEKLY_METRICS)}")
    weeks = max(1, int(getattr(args, "weeks", 6) or 6))
    end, tz_warning = dates.resolve_date_with_warning("today")
    client = _client(args)
    start, _ = _window(end, weeks * 7)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    if metric == "distance":
        key = "progress.weekly.distance"
        fn: Callable[[], Any] = lambda: client.get_progress_summary_between_dates(start, end, metric="distance")
    elif metric == "intensity":
        key = "progress.weekly.intensity"
        fn = lambda: client.get_weekly_intensity_minutes(start, end)
    elif metric == "stress":
        key = "progress.weekly.stress"
        fn = lambda: client.get_weekly_stress(end, weeks)
    else:  # steps
        key = "progress.weekly.steps"
        fn = lambda: client.get_weekly_steps(end, weeks)

    value, err = sweep.fetch_under_contract(args.account, key, (start, end, weeks), fn, cdate=end)
    if err is not None:
        warnings.append(f"weekly {metric} unavailable (fetch failed: {err})")
        return success_envelope("progress weekly", args.account,
                                {"metric": metric, "weeks": weeks, "values": None},
                                params={"metric": metric, "weeks": weeks}, warnings=warnings, partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(f"weekly {metric} unavailable for {start}..{end}")
    return success_envelope(
        "progress weekly", args.account,
        {"metric": metric, "weeks": weeks, "start": start, "end": end, "values": value},
        params={"metric": metric, "weeks": weeks}, warnings=warnings, partial=not present,
    )


# ----------------------------- achievements ------------------------------ #


def _norm_badge(b: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": b.get("badgeName"),
        "key": b.get("badgeKey"),
        "points": b.get("badgePoints"),
        "earned_date": b.get("badgeEarnedDate"),
        "progress": b.get("badgeProgressValue"),
        "target": b.get("badgeTargetValue"),
    }


def cmd_badges(args: Any) -> dict[str, Any]:
    client = _client(args)
    warnings: list[str] = []
    earned, e1 = sweep.fetch_under_contract(args.account, "progress.earned_badges", (), client.get_earned_badges, cdate=None)
    inprog, e2 = sweep.fetch_under_contract(args.account, "progress.in_progress_badges", (), client.get_in_progress_badges, cdate=None)

    earned_list = [_norm_badge(b) for b in (earned or []) if isinstance(b, dict)] if e1 is None else []
    inprog_list = [_norm_badge(b) for b in (inprog or []) if isinstance(b, dict)] if e2 is None else []
    if e1 is not None:
        warnings.append(f"earned badges unavailable (fetch failed: {e1})")
    if e2 is not None:
        warnings.append(f"in-progress badges unavailable (fetch failed: {e2})")

    # Most-recent earned first (for milestone celebration).
    earned_list.sort(key=lambda b: b.get("earned_date") or "", reverse=True)
    # Closest-to-completion in-progress first.
    def _pct(b: dict[str, Any]) -> float:
        p, t = b.get("progress"), b.get("target")
        return (p / t) if isinstance(p, (int, float)) and isinstance(t, (int, float)) and t else 0.0
    inprog_list.sort(key=_pct, reverse=True)

    data = {
        "earned_count": len(earned_list),
        "in_progress_count": len(inprog_list),
        "total_points": sum(b["points"] for b in earned_list if isinstance(b.get("points"), (int, float))),
        "recent_earned": earned_list[:10],
        "nearest_in_progress": inprog_list[:10],
    }
    present = bool(earned_list or inprog_list)
    return success_envelope("progress badges", args.account, data, params={},
                            warnings=warnings, partial=not present)


def _norm_pr(p: dict[str, Any]) -> dict[str, Any]:
    type_id = p.get("typeId")
    value = p.get("value")
    is_time = isinstance(type_id, int) and type_id in _PR_TIME_TYPES
    return {
        "type_id": type_id,
        "label_hint": _PR_TYPE_LABELS.get(type_id, f"type {type_id}") if isinstance(type_id, int) else None,
        "value_raw": value,
        "value_time": _fmt_hms(value) if (is_time and isinstance(value, (int, float))) else None,
        "value_distance_m": value if (not is_time and isinstance(value, (int, float))) else None,
        "activity_name": p.get("activityName"),
        "activity_type": p.get("activityType"),
        "achieved_local": p.get("activityStartDateTimeLocalFormatted") or p.get("prStartTimeGmtFormatted"),
    }


def cmd_personal_records(args: Any) -> dict[str, Any]:
    client = _client(args)
    warnings: list[str] = []
    prs, err = sweep.fetch_under_contract(args.account, "progress.personal_record", (), client.get_personal_record, cdate=None)
    if err is not None:
        warnings.append(f"personal records unavailable (fetch failed: {err})")
        prs = []
    # get_personal_record returns a LIST of PR records on this account.
    items = prs if isinstance(prs, list) else (prs.get("personalRecords") if isinstance(prs, dict) else [])
    records = [_norm_pr(p) for p in (items or []) if isinstance(p, dict) and p.get("status", "ACCEPTED") == "ACCEPTED"]
    present = bool(records)
    if not present and err is None:
        warnings.append("no personal records present")
    return success_envelope(
        "progress personal-records", args.account,
        {"count": len(records), "records": records},
        params={}, warnings=warnings, partial=not present,
    )


def cmd_challenges(args: Any) -> dict[str, Any]:
    client = _client(args)
    warnings: list[str] = []
    adhoc, e1 = sweep.fetch_under_contract(args.account, "progress.adhoc_challenges", (0, 10), lambda: client.get_adhoc_challenges(0, 10), cdate=None)
    badge_ch, e2 = sweep.fetch_under_contract(args.account, "progress.badge_challenges", (1, 10), lambda: client.get_badge_challenges(1, 10), cdate=None)
    if e1 is not None:
        warnings.append(f"ad-hoc challenges unavailable (fetch failed: {e1})")
    if e2 is not None:
        warnings.append(f"badge challenges unavailable (fetch failed: {e2})")

    def _aslist(v: Any) -> list[Any]:
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            return v.get("challenges") or v.get("badgeChallenges") or []
        return []

    adhoc_l = _aslist(adhoc) if e1 is None else []
    badge_l = _aslist(badge_ch) if e2 is None else []
    data = {
        "adhoc_count": len(adhoc_l),
        "badge_challenge_count": len(badge_l),
        "adhoc_challenges": adhoc_l[:10],
        "badge_challenges": badge_l[:10],
    }
    present = bool(adhoc_l or badge_l)
    if not present:
        warnings.append("no active challenges on this account")
    return success_envelope("progress challenges", args.account, data, params={},
                            warnings=warnings, partial=not present)


# ------------------------------- forecast -------------------------------- #


def _intensity_volume_trend(value: Any) -> dict[str, Any]:
    """Direction of weekly (moderate + 2*vigorous) intensity minutes."""
    weeks = []
    for w in (value or []):
        if isinstance(w, dict):
            mod = w.get("moderateValue") or 0
            vig = w.get("vigorousValue") or 0
            if isinstance(mod, (int, float)) and isinstance(vig, (int, float)):
                weeks.append({"week": w.get("calendarDate"), "intensity_min": mod + 2 * vig,
                              "goal": w.get("weeklyGoal")})
    if len(weeks) < 2:
        return {"computed": False, "reason": "fewer than 2 weeks of intensity data", "weeks": weeks}
    first_half = weeks[: len(weeks) // 2]
    second_half = weeks[len(weeks) // 2:]
    fm = sum(w["intensity_min"] for w in first_half) / len(first_half)
    sm = sum(w["intensity_min"] for w in second_half) / len(second_half)
    direction = "rising" if sm > fm * 1.1 else "falling" if sm < fm * 0.9 else "steady"
    return {"computed": True, "direction": direction, "weeks": weeks,
            "first_half_avg": round(fm, 1), "second_half_avg": round(sm, 1)}


def _earliest_windowed_pred(windowed: Any) -> dict[str, Any] | None:
    """Pick the earliest period's prediction from a windowed race-prediction
    payload (a LIST of per-period dicts, each carrying the time* fields + a
    calendarDate). Returns None when nothing usable is present."""
    items: list[dict[str, Any]]
    if isinstance(windowed, list):
        items = [w for w in windowed if isinstance(w, dict)]
    elif isinstance(windowed, dict):
        # Some shapes wrap the list, or the dict itself IS one prediction.
        inner = windowed.get("predictions") or windowed.get("racePredictions")
        items = [w for w in inner if isinstance(w, dict)] if isinstance(inner, list) else [windowed]
    else:
        return None
    items = [w for w in items if any(w.get(f) for f in ("time5K", "time10K", "timeHalfMarathon", "timeMarathon"))]
    if not items:
        return None
    items.sort(key=lambda w: str(w.get("calendarDate") or w.get("fromCalendarDate") or ""))
    return items[0]


def _race_pred_trend(curr: Any, prev: Any) -> dict[str, Any]:
    """Marathon-equivalent prediction now vs the start of the window."""
    fields = ("time5K", "time10K", "timeHalfMarathon", "timeMarathon")
    if not isinstance(curr, dict):
        return {"computed": False, "reason": "current prediction unavailable"}
    out: dict[str, Any] = {"current": {f: curr.get(f) for f in fields if curr.get(f) is not None}}
    if isinstance(prev, dict) and any(prev.get(f) for f in fields):
        deltas = {}
        for f in fields:
            c, p = curr.get(f), prev.get(f)
            if isinstance(c, (int, float)) and isinstance(p, (int, float)):
                deltas[f] = round(c - p)  # negative = faster = improving
        improving = sum(1 for d in deltas.values() if d < 0)
        worsening = sum(1 for d in deltas.values() if d > 0)
        out.update({
            "computed": True,
            "window_start": {f: prev.get(f) for f in fields if prev.get(f) is not None},
            "delta_s": deltas,
            "direction": "improving" if improving > worsening else "regressing" if worsening > improving else "flat",
        })
    else:
        out.update({"computed": False, "reason": "no comparison prediction at window start"})
    return out


def cmd_forecast(args: Any) -> dict[str, Any]:
    weeks = max(2, int(getattr(args, "weeks", DEFAULT_WEEKS) or DEFAULT_WEEKS))
    end, tz_warning = dates.resolve_date_with_warning("today")
    client = _client(args)
    start, _ = _window(end, weeks * 7)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    availability: dict[str, str] = {}
    pieces: dict[str, Any] = {}

    plan: dict[str, tuple[str, Callable[[], Any]]] = {
        "race_predictions_now": ("race.pred_now", lambda: client.get_race_predictions()),
        # Windowed predictions require _type + start + end and return a LIST of
        # per-month predictions; we take the EARLIEST as the window-start anchor.
        "race_predictions_window": ("race.pred_window", lambda: client.get_race_predictions(start, end, "monthly")),
        "training_status": ("forecast.training_status", lambda: client.get_training_status(end)),
        "endurance_score": ("forecast.endurance_score", lambda: client.get_endurance_score(end)),
        "hill_score": ("forecast.hill_score", lambda: client.get_hill_score(end)),
        "running_tolerance": ("forecast.running_tolerance", lambda: client.get_running_tolerance(start, end)),
        "fitnessage": ("forecast.fitnessage", lambda: client.get_fitnessage_data(end)),
        "intensity": ("forecast.intensity", lambda: client.get_weekly_intensity_minutes(start, end)),
        "goals": ("forecast.goals", lambda: client.get_goals("active")),
    }
    for name, (key, fn) in plan.items():
        value, err = sweep.fetch_under_contract(args.account, key, (start, end), fn, cdate=end)
        if err is not None:
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable (fetch failed: {err})")
            continue
        # goals is legitimately empty on this account; record it as such.
        if value in (None, {}, []) and name not in ("goals",):
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for {end}")
            continue
        pieces[name] = value
        availability[name] = "available"

    # --- assemble the trend blocks --- #
    race_trend = _race_pred_trend(pieces.get("race_predictions_now"),
                                  _earliest_windowed_pred(pieces.get("race_predictions_window")))

    ts = pieces.get("training_status") or {}
    vo2 = ((ts.get("mostRecentVO2Max") or {}).get("generic") or {}).get("vo2MaxValue") if isinstance(ts, dict) else None

    es = pieces.get("endurance_score") or {}
    endurance = es.get("overallScore") if isinstance(es, dict) else None
    hs = pieces.get("hill_score") or {}
    hill = hs.get("overallScore") if isinstance(hs, dict) else None

    fa = pieces.get("fitnessage") or {}
    fitnessage = None
    if isinstance(fa, dict):
        fitnessage = {
            "fitness_age": round(fa["fitnessAge"], 1) if isinstance(fa.get("fitnessAge"), (int, float)) else None,
            "previous_fitness_age": round(fa["previousFitnessAge"], 1) if isinstance(fa.get("previousFitnessAge"), (int, float)) else None,
            "chronological_age": fa.get("chronologicalAge"),
            "achievable_fitness_age": round(fa["achievableFitnessAge"], 1) if isinstance(fa.get("achievableFitnessAge"), (int, float)) else None,
        }

    intensity_trend = _intensity_volume_trend(pieces.get("intensity"))

    goals = pieces.get("goals")
    goals_present = isinstance(goals, list) and len(goals) > 0
    if not goals_present:
        warnings.append("no active Garmin goals on this account — goal-readiness reported as a fitness-trend direction only")

    # --- simple goal-readiness DIRECTION (advisory) --- #
    signals: list[int] = []
    reasons: list[str] = []
    if race_trend.get("computed"):
        d = race_trend.get("direction")
        signals.append(1 if d == "improving" else -1 if d == "regressing" else 0)
        reasons.append(f"race-prediction trend {d}")
    if isinstance(fitnessage, dict) and isinstance(fitnessage.get("fitness_age"), (int, float)) and isinstance(fitnessage.get("previous_fitness_age"), (int, float)):
        better = fitnessage["fitness_age"] < fitnessage["previous_fitness_age"]
        worse = fitnessage["fitness_age"] > fitnessage["previous_fitness_age"]
        signals.append(1 if better else -1 if worse else 0)
        reasons.append(f"fitness age {'falling (better)' if better else 'rising (worse)' if worse else 'flat'}")
    if intensity_trend.get("computed"):
        d = intensity_trend.get("direction")
        signals.append(1 if d == "rising" else -1 if d == "falling" else 0)
        reasons.append(f"weekly intensity volume {d}")

    if signals:
        net = sum(signals)
        readiness = "trending_up" if net > 0 else "trending_down" if net < 0 else "holding_steady"
    else:
        readiness = "unknown"
        reasons.append("no usable trend signals")

    goal_readiness = {
        "direction": readiness,
        "reasons": reasons,
        "garmin_goals_present": goals_present,
        "advisory": True,
        "note": ("Direction over the fitness-trend signals that ARE present. No explicit "
                 "Garmin goals on this account, so this is a fitness DIRECTION, not progress "
                 "against a stored target. The garmin-progress SKILL.md owns the verdict + any "
                 "early goal adjustment."),
    }

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability) or 1
    confidence = "high" if n_avail >= n_total * 0.7 else "medium" if n_avail >= n_total * 0.4 else "low"

    forecast = {
        "window": {"start": start, "end": end, "weeks": weeks},
        "race_prediction_trend": race_trend,
        "vo2max": vo2,
        "endurance_score": endurance,
        "hill_score": hill,
        "running_tolerance_available": availability.get("running_tolerance") == "available",
        "fitness_age": fitnessage,
        "intensity_volume_trend": intensity_trend,
        "goal_readiness": goal_readiness,
    }

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-progress", confidence, availability)
        doc = {**header, "forecast": forecast, "confidence": confidence,
               "missing_signals": [k for k, v in availability.items() if v != "available"]}
        path = memstore.memory_path(PROGRESS_DIR, FORECAST_FILE)
        memstore.merge_and_write(path, doc)
        saved_path = str(path)

    data = {
        "forecast": forecast,
        "availability": availability,
        "signals_available": n_avail,
        "signals_total": n_total,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
    }
    return success_envelope(
        "progress forecast", args.account, data,
        params={"weeks": weeks, "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=(n_avail < n_total),
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "progress",
        help="Long-arc progress/achievements/forecast: weekly|badges|personal-records|challenges|forecast (S25+S27)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_wk = sub.add_parser("weekly", help="Weekly aggregate trend for one metric", parents=parents)
    p_wk.add_argument("--metric", required=True, help="steps | stress | intensity | distance")
    p_wk.add_argument("--weeks", type=int, default=12, help="number of trailing weeks (default 12)")
    p_wk.set_defaults(_handler=cmd_weekly)

    sub.add_parser("badges", help="Earned + in-progress badges", parents=parents).set_defaults(_handler=cmd_badges)
    sub.add_parser("personal-records", help="Personal records (PRs)", parents=parents).set_defaults(_handler=cmd_personal_records)
    sub.add_parser("challenges", help="Ad-hoc + badge challenges", parents=parents).set_defaults(_handler=cmd_challenges)

    p_fc = sub.add_parser("forecast", help="Multi-week trend + goal-readiness direction", parents=parents)
    p_fc.add_argument("--weeks", type=int, default=DEFAULT_WEEKS, help=f"trend window in weeks (default {DEFAULT_WEEKS})")
    p_fc.add_argument("--save", action="store_true", help="Write memory/garmin/progress/forecast.json")
    p_fc.set_defaults(_handler=cmd_forecast)

    handlers["progress"] = _dispatch
    return handlers


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "progress requires a subcommand: weekly | badges | personal-records | challenges | forecast"
        )
    return handler(args)

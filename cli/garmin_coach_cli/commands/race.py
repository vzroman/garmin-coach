"""Race Strategy INPUTS (S17).

The CLI turns Garmin's race predictions + recent fitness into the DETERMINISTIC
pieces of a race plan — a realistic goal-time RANGE, even-pace and a mild
negative-split segment plan, plus taper / fueling / race-week scaffolding. The
motivational framing, the final goal pick, and any race-pace WORKOUT design are
the AGENT'S job per the garmin-race-strategy SKILL.md (which hands workout
construction to garmin-workout-builder / daniels for the actual paces).

This is NOT a prediction-trend-over-time analysis (that is garmin-load) and NOT
a training-plan/paces designer (that is daniels-running-planner /
garmin-plan-designer). It plans ONE event.

Subcommands:
    race-predict [--date]
        Current Garmin race predictions (5k/10k/half/marathon) as h:mm:ss.

    race-strategy --distance <5k|10k|hm|m> [--goal hh:mm:ss] [--save]
        LOCAL compute. From the prediction for the chosen distance + recent
        fitness (VO2max / endurance score), derive:
          - a realistic goal-time RANGE (optimistic .. conservative) anchored on
            the Garmin prediction; if the user supplies --goal, classify it vs
            the range (realistic / ambitious / very ambitious / conservative).
          - an even-pace target and a mild negative-split segment plan.
          - taper, fueling, and race-week notes scaled to the distance.
        --save writes memory/garmin/race_plans/<id>.json.

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that signal to "unavailable" and the plan is built
from whatever IS present (the prediction is the anchor); a 429 (exit 4) or 401
(exit 3) aborts.
"""

from __future__ import annotations

from typing import Any, Callable

from .. import client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

RACE_PLANS_DIR = "race_plans"

# Distance key -> (prediction field, metres, label).
_DISTANCES: dict[str, tuple[str, float, str]] = {
    "5k": ("time5K", 5000.0, "5K"),
    "10k": ("time10K", 10000.0, "10K"),
    "hm": ("timeHalfMarathon", 21097.5, "Half Marathon"),
    "m": ("timeMarathon", 42195.0, "Marathon"),
}

# Goal-range half-width as a fraction of the predicted time, per distance.
# Longer races carry more pacing/fueling/heat risk, so the band is wider.
_RANGE_PCT: dict[str, float] = {"5k": 0.02, "10k": 0.025, "hm": 0.03, "m": 0.04}


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _fmt_hms(seconds: float | int | None) -> str | None:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return None
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _fmt_pace(sec_per_km: float | int | None) -> str | None:
    if not isinstance(sec_per_km, (int, float)) or sec_per_km <= 0:
        return None
    s = int(round(sec_per_km))
    m, sec = divmod(s, 60)
    return f"{m}:{sec:02d}"


def parse_goal(goal: str) -> int:
    """Parse 'hh:mm:ss' or 'mm:ss' to seconds. Raises BadInputError."""
    parts = (goal or "").strip().split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError as exc:
        raise errors.BadInputError(f"invalid --goal '{goal}': expected hh:mm:ss or mm:ss") from exc
    if len(nums) == 3:
        h, m, s = nums
    elif len(nums) == 2:
        h, m, s = 0, nums[0], nums[1]
    else:
        raise errors.BadInputError(f"invalid --goal '{goal}': expected hh:mm:ss or mm:ss")
    if m >= 60 or s >= 60 or h < 0 or m < 0 or s < 0:
        raise errors.BadInputError(f"invalid --goal '{goal}': minutes/seconds must be < 60")
    return h * 3600 + m * 60 + s


# ----------------------------- core compute ------------------------------ #


def build_strategy(distance: str, predicted_s: float, goal_s: int | None) -> dict[str, Any]:
    """Pure compute: goal range + pacing + taper/fueling from the prediction.

    `predicted_s` is the Garmin predicted time (seconds) for the chosen
    distance. `goal_s` is the user's optional goal (seconds). Deterministic and
    unit-tested directly.
    """
    field, metres, label = _DISTANCES[distance]
    pct = _RANGE_PCT[distance]
    optimistic = predicted_s * (1 - pct)
    conservative = predicted_s * (1 + pct)

    even_pace = predicted_s / (metres / 1000.0)  # s/km at the predicted time

    # Goal classification vs the range (when supplied).
    goal_assessment: dict[str, Any] | None = None
    if goal_s is not None:
        if goal_s < optimistic * (1 - pct):
            verdict = "very_ambitious"
        elif goal_s < optimistic:
            verdict = "ambitious"
        elif goal_s <= conservative:
            verdict = "realistic"
        else:
            verdict = "conservative"
        goal_pace = goal_s / (metres / 1000.0)
        goal_assessment = {
            "goal_time": _fmt_hms(goal_s),
            "goal_time_s": goal_s,
            "goal_pace_per_km": _fmt_pace(goal_pace),
            "verdict": verdict,
            "delta_vs_prediction_s": round(goal_s - predicted_s),
            "note": {
                "very_ambitious": "well beyond the current Garmin prediction — a stretch; only with everything going right.",
                "ambitious": "faster than the prediction but within reach on a good day.",
                "realistic": "inside the realistic goal range for current fitness.",
                "conservative": "comfortably inside current fitness — room to push harder.",
            }[verdict],
        }

    # Segment plan: pace the race off the GOAL if given, else the prediction.
    target_s = goal_s if goal_s is not None else predicted_s
    target_pace = target_s / (metres / 1000.0)
    segments = _segment_plan(distance, target_pace, target_s, metres)

    return {
        "distance": label,
        "distance_m": metres,
        "prediction_time": _fmt_hms(predicted_s),
        "prediction_time_s": round(predicted_s),
        "even_pace_per_km": _fmt_pace(even_pace),
        "goal_range": {
            "optimistic": _fmt_hms(optimistic),
            "optimistic_s": round(optimistic),
            "conservative": _fmt_hms(conservative),
            "conservative_s": round(conservative),
            "anchor": "garmin_race_prediction",
            "band_pct": pct,
            "note": "Range anchored on the Garmin prediction; widen for heat, hills, or limited race-specific training.",
        },
        "goal_assessment": goal_assessment,
        "target_used": "goal" if goal_s is not None else "prediction",
        "pacing": {
            "target_time": _fmt_hms(target_s),
            "target_pace_per_km": _fmt_pace(target_pace),
            "strategy": "even-to-mild-negative split",
            "segments": segments,
        },
        "taper": _taper_notes(distance),
        "fueling": _fueling_notes(distance, target_s),
        "race_week": _race_week_notes(distance),
    }


def _segment_plan(distance: str, target_pace: float, target_s: float, metres: float) -> list[dict[str, Any]]:
    """Mild negative split: open ~1-1.5% slower than goal pace, finish faster.

    Returns coarse segments appropriate to the distance (halves for 5k/10k,
    thirds for HM, quarters for the marathon).
    """
    if distance in ("5k", "10k"):
        bounds = [(0.0, 0.5, +0.010, "first half — settle, do not bank time"),
                  (0.5, 1.0, -0.010, "second half — wind down the pace, finish strong")]
    elif distance == "hm":
        bounds = [(0.0, 1 / 3, +0.012, "first third — controlled, slightly slower than goal"),
                  (1 / 3, 2 / 3, 0.0, "middle third — lock onto goal pace"),
                  (2 / 3, 1.0, -0.012, "final third — progressive squeeze to the line")]
    else:  # marathon
        bounds = [(0.0, 0.25, +0.015, "0-10k — easy, conservative; protect glycogen"),
                  (0.25, 0.5, +0.005, "10-21k — ease onto goal pace"),
                  (0.5, 0.75, 0.0, "21-32k — hold goal pace, stay fuelled"),
                  (0.75, 1.0, -0.010, "32k-finish — whatever is left; avoid the early-positive-split blowup")]
    segs = []
    km_total = metres / 1000.0
    for lo, hi, adj, desc in bounds:
        seg_pace = target_pace * (1 + adj)
        seg_km = round(km_total * (hi - lo), 2)
        segs.append({
            "from_km": round(km_total * lo, 2),
            "to_km": round(km_total * hi, 2),
            "segment_km": seg_km,
            "target_pace_per_km": _fmt_pace(seg_pace),
            "pace_adjust_pct_vs_goal": round(adj * 100, 1),
            "split_time": _fmt_hms(seg_pace * seg_km),
            "cue": desc,
        })
    return segs


def _taper_notes(distance: str) -> dict[str, Any]:
    table = {
        "5k": {"length_days": "5-7", "note": "short, sharp taper: cut volume ~30-40%, keep a couple of short race-pace touches."},
        "10k": {"length_days": "7", "note": "~1 week taper: reduce volume ~40%, retain some quality (strides / short race-pace)."},
        "hm": {"length_days": "10-14", "note": "1.5-2 week taper: drop volume ~40-50% across two weeks; keep one light race-pace session early in race week."},
        "m": {"length_days": "14-21", "note": "2-3 week taper: peak ~3 weeks out, then progressive volume reduction (~20%, ~40%, ~60%); maintain a little intensity to stay sharp, never add it."},
    }
    return table[distance]


def _fueling_notes(distance: str, target_s: float) -> dict[str, Any]:
    if distance in ("5k", "10k"):
        return {
            "during_race": "no fuel needed; race on a normal pre-race meal 2-3h prior. Hydrate to thirst.",
            "carb_g_per_hour": 0,
            "note": "too short to require in-race carbohydrate.",
        }
    if distance == "hm":
        return {
            "during_race": "optional 1 gel around 45-60 min if pushing hard; sip fluids at aid stations.",
            "carb_g_per_hour": "30-45",
            "note": "borderline duration — practice your fueling in long runs first.",
        }
    return {
        "during_race": "fuel from ~45 min and every ~30-40 min thereafter; do NOT wait until you feel empty.",
        "carb_g_per_hour": "60-90 (gut-trained)",
        "hours_estimate": round(target_s / 3600.0, 1) if target_s else None,
        "note": "carb-load the 2-3 days prior; rehearse exact gels/fluids in long runs. Hitting the wall is a fueling/pacing failure.",
    }


def _race_week_notes(distance: str) -> list[str]:
    common = [
        "Lock in logistics early: travel, kit, pinning the bib, shoe choice you have already raced in (nothing new on race day).",
        "Sleep matters most 2 nights before; one poor night immediately before is normal and not a problem.",
        "Front-load carbohydrate over the last 2-3 days; keep hydration steady, do not over-drink.",
    ]
    if distance == "m":
        common.append("Walk-through your pacing plan and fueling schedule; write splits on your arm or watch.")
    return common


# ------------------------------- handlers -------------------------------- #


def _fetch_predictions(args: Any, client: Any, date: str) -> tuple[dict[str, Any] | None, str | None]:
    return sweep.fetch_under_contract(
        args.account, "race.predictions", (date,), lambda: client.get_race_predictions(), cdate=date,
    )


def cmd_predict(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    pred, err = _fetch_predictions(args, client, date)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    if err is not None or not isinstance(pred, dict):
        warnings.append(f"race predictions unavailable for {date}" + (f" (fetch failed: {err})" if err else ""))
        return success_envelope("race-predict", args.account, {"date": date, "predictions": None},
                                params={"date": date}, warnings=warnings, partial=True)

    out: dict[str, Any] = {}
    for key, (field, metres, label) in _DISTANCES.items():
        secs = pred.get(field)
        if isinstance(secs, (int, float)) and secs > 0:
            out[key] = {
                "label": label,
                "time": _fmt_hms(secs),
                "time_s": secs,
                "pace_per_km": _fmt_pace(secs / (metres / 1000.0)),
            }
    present = bool(out)
    if not present:
        warnings.append(f"no race predictions present for {date}")
    return success_envelope(
        "race-predict", args.account,
        {"date": date, "predictions": out, "calendar_date": pred.get("calendarDate")},
        params={"date": date}, warnings=warnings, partial=not present,
    )


def _fetch_fitness(args: Any, client: Any, date: str) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Recent fitness context for the goal range (VO2max + endurance score)."""
    out: dict[str, Any] = {}
    avail: dict[str, str] = {}
    warnings: list[str] = []
    specs: dict[str, Callable[[], Any]] = {
        "training_status": lambda: client.get_training_status(date),
        "endurance_score": lambda: client.get_endurance_score(date),
    }
    for name, fn in specs.items():
        value, err = sweep.fetch_under_contract(args.account, f"race.{name}", (date,), fn, cdate=date)
        if err is not None or value in (None, {}, []):
            avail[name] = "unavailable"
            warnings.append(f"{name} unavailable for {date}")
            continue
        if name == "training_status" and isinstance(value, dict):
            vo2 = (value.get("mostRecentVO2Max") or {}).get("generic") or {}
            out["vo2max"] = vo2.get("vo2MaxValue")
        elif name == "endurance_score" and isinstance(value, dict):
            out["endurance_score"] = value.get("overallScore")
        avail[name] = "available"
    return out, avail, warnings


def cmd_strategy(args: Any) -> dict[str, Any]:
    distance = (args.distance or "").lower()
    if distance not in _DISTANCES:
        raise errors.BadInputError(f"unknown --distance '{args.distance}'; choose: 5k | 10k | hm | m")
    goal_s = parse_goal(args.goal) if getattr(args, "goal", None) else None

    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    pred, err = _fetch_predictions(args, client, date)
    field = _DISTANCES[distance][0]
    predicted_s = pred.get(field) if (err is None and isinstance(pred, dict)) else None
    availability: dict[str, str] = {"race_predictions": "available" if isinstance(predicted_s, (int, float)) and predicted_s > 0 else "unavailable"}

    if not isinstance(predicted_s, (int, float)) or predicted_s <= 0:
        warnings.append(f"race prediction for {_DISTANCES[distance][2]} unavailable for {date} — cannot anchor a goal range")
        fitness, fit_avail, fit_warn = _fetch_fitness(args, client, date)
        availability.update(fit_avail)
        warnings.extend(fit_warn)
        return success_envelope(
            "race-strategy", args.account,
            {"distance": _DISTANCES[distance][2], "strategy": None, "fitness_context": fitness, "availability": availability},
            params={"distance": distance, "goal": getattr(args, "goal", None)},
            warnings=warnings, partial=True,
        )

    fitness, fit_avail, fit_warn = _fetch_fitness(args, client, date)
    availability.update(fit_avail)
    warnings.extend(fit_warn)

    strategy = build_strategy(distance, float(predicted_s), goal_s)

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability) or 1
    confidence = "high" if availability["race_predictions"] == "available" and n_avail == n_total else "medium"

    plan_id = f"{distance}_{date}"
    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-race-strategy", confidence, availability)
        doc = {
            **header,
            "plan_id": plan_id,
            "date": date,
            "distance": distance,
            "fitness_context": fitness,
            "strategy": strategy,
            "confidence": confidence,
        }
        path = memstore.memory_path(RACE_PLANS_DIR, f"{plan_id}.json")
        memstore.merge_and_write(path, doc)
        saved_path = str(path)

    data = {
        "plan_id": plan_id,
        "date": date,
        "distance": distance,
        "fitness_context": fitness,
        "strategy": strategy,
        "availability": availability,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
        "note": "Pacing/taper/fueling are estimates anchored on the Garmin prediction. "
                "Designing the actual training paces / race-pace workout is daniels-running-planner / garmin-workout-builder.",
    }
    return success_envelope(
        "race-strategy", args.account, data,
        params={"distance": distance, "goal": getattr(args, "goal", None), "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=(n_avail < n_total),
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p_pred = subparsers.add_parser(
        "race-predict", help="Current Garmin race predictions (5k/10k/half/marathon) (S17)", parents=parents)
    p_pred.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_pred.set_defaults(_handler=cmd_predict)
    handlers["race-predict"] = cmd_predict

    p_str = subparsers.add_parser(
        "race-strategy", help="Goal range + pacing + taper/fueling for one event (S17)", parents=parents)
    p_str.add_argument("--distance", required=True, help="5k | 10k | hm | m")
    p_str.add_argument("--goal", default=None, help="optional goal time hh:mm:ss or mm:ss")
    p_str.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_str.add_argument("--save", action="store_true", help="Write memory/garmin/race_plans/<id>.json")
    p_str.set_defaults(_handler=cmd_strategy)
    handlers["race-strategy"] = cmd_strategy

    return handlers

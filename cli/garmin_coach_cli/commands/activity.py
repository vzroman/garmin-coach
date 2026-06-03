"""Post-Workout Debrief & Execution Analyzer INPUTS (S16).

The CLI assembles clean inputs for ONE completed activity and computes the
execution signals that are pure arithmetic — pacing (positive/negative split),
HR drift (1st-half vs 2nd-half avg HR), time-in-zone distribution, cadence /
power consistency. The narrative debrief + adherence read + next-step are the
AGENT'S job per the garmin-debrief SKILL.md. Do NOT over-interpret one workout;
weather/terrain are confounders, not conclusions.

Subcommands:
    activity <last|get|details|splits|typed-splits|split-summaries|weather|
              hr-zones|power-zones|exercise-sets|gear> [<id>] [--date]
        Thin accessors for one activity (or the most-recent via `last`).

    activity debrief [<id>|last] [--save]
        Assemble the S16 debrief inputs in ONE envelope: summary (sport,
        duration, distance, avg/max HR & pace/power), splits + split summaries,
        HR-in-zones, power-in-zones (cycling), weather, exercise-sets (strength),
        gear. Computed signals: pacing split, HR drift, time-in-zone, cadence/
        power consistency. If a scheduled workout exists for the activity's date
        (get_scheduled_workouts) attempt a planned-vs-actual match; else state
        clearly "no scheduled workout to compare — analyzing execution only".
        --save writes memory/garmin/debriefs/<activity_id>.json.

Resilience (S32): each getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that piece to "unavailable" and assembly continues;
a 429 (exit 4) or 401 (exit 3) aborts.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from .. import cache, client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

DEBRIEF_DIR = "debriefs"


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _resolve_activity_id(args: Any, client: Any) -> tuple[str | None, dict[str, Any] | None, list[str]]:
    """Return (activity_id, last_summary_if_fetched, warnings)."""
    warnings: list[str] = []
    aid = getattr(args, "id", None)
    if aid and str(aid).lower() != "last":
        return str(aid), None, warnings
    # `last` (or no id): fetch the most-recent activity.
    last, err = sweep.fetch_under_contract(args.account, "activity.last", (), client.get_last_activity, cdate=None)
    if err is not None or not last:
        warnings.append(f"could not resolve most-recent activity (fetch failed: {err})" if err else "no activities found")
        return None, None, warnings
    return str(last.get("activityId")), last, warnings


def _flatten(summary: dict[str, Any]) -> dict[str, Any]:
    """Normalize either activity shape to one flat dict.

    `get_activities_by_date` / `get_last_activity` return a FLAT activity (fields
    like `duration`, `averageHR`, `activityType` at top level). `get_activity(id)`
    returns a DETAILED shape with the same fields nested under `summaryDTO` and
    the type under `activityTypeDTO`. Flatten the detailed shape so the rest of
    the code (which expects the flat field names) works for both.
    """
    if not isinstance(summary, dict):
        return {}
    sdto = summary.get("summaryDTO")
    if isinstance(sdto, dict):
        flat = dict(sdto)
        flat["activityId"] = summary.get("activityId")
        flat["activityName"] = summary.get("activityName")
        at = summary.get("activityTypeDTO") or summary.get("activityType")
        flat["activityType"] = at
        # detailed cadence/HR key names differ slightly; map to the flat aliases.
        flat.setdefault("averageRunningCadenceInStepsPerMinute", sdto.get("averageRunCadence"))
        flat.setdefault("avgPower", sdto.get("averagePower"))
        return flat
    return summary


def _sport(summary: dict[str, Any]) -> str:
    at = summary.get("activityType") or summary.get("activityTypeDTO") or {}
    if isinstance(at, dict):
        return at.get("typeKey") or "unknown"
    return "unknown"


def _is_cycling(sport: str) -> bool:
    return "cycl" in sport or "bik" in sport


def _is_strength(sport: str) -> bool:
    return "strength" in sport or "training" == sport or sport == "indoor_cardio"


# ----------------------- execution-signal computation -------------------- #


# Minimum laps to even attempt a split-based drift/pace signal.
MIN_SPLITS_FOR_SPLIT_SIGNAL = 3
# Max allowed (max-lap / min-lap) duration ratio before laps are "too uneven"
# to split reliably at a midpoint (a warmup walk + a long run is ~3x here).
MAX_LAP_DURATION_RATIO = 2.5


def _split_items(splits: Any) -> list[dict[str, Any]]:
    if isinstance(splits, dict):
        items = splits.get("lapDTOs") or splits.get("splits") or []
    elif isinstance(splits, list):
        items = splits
    else:
        items = []
    return [s for s in items if isinstance(s, dict)]


def _split_distance_time(splits: Any) -> list[tuple[float, float]]:
    """Extract (distance_m, duration_s) per split/lap from a splits payload."""
    out: list[tuple[float, float]] = []
    for s in _split_items(splits):
        dist = s.get("distance")
        dur = s.get("duration") or s.get("movingDuration") or s.get("elapsedDuration")
        if isinstance(dist, (int, float)) and isinstance(dur, (int, float)) and dist > 0 and dur > 0:
            out.append((float(dist), float(dur)))
    return out


def _lap_uneven_reason(weights: list[float]) -> str | None:
    """Return a guard reason if laps are too few / too uneven to split reliably.

    Splitting by lap COUNT (the old behaviour) gives false signals when a short
    warmup-walk lap is weighted equally with a long run lap. We require:
      - at least MIN_SPLITS_FOR_SPLIT_SIGNAL laps, AND
      - a max/min lap-weight (duration or distance) ratio under
        MAX_LAP_DURATION_RATIO (laps of broadly comparable size).
    """
    n = len(weights)
    if n < 2:
        return "fewer than 2 usable laps"
    if n < MIN_SPLITS_FOR_SPLIT_SIGNAL:
        return f"too few laps ({n} < {MIN_SPLITS_FOR_SPLIT_SIGNAL}) for a reliable split signal"
    lo = min(w for w in weights if w > 0) if any(w > 0 for w in weights) else 0
    hi = max(weights)
    if lo <= 0:
        return "a lap has zero/negative weight"
    ratio = hi / lo
    if ratio > MAX_LAP_DURATION_RATIO:
        return (f"laps too uneven (max/min lap ratio {ratio:.1f} > "
                f"{MAX_LAP_DURATION_RATIO}) — likely a warmup/cooldown lap skews the split")
    return None


def _half_boundary_index(weights: list[float]) -> int:
    """Index of the first lap that lands in the SECOND half by cumulative weight.

    Walk cumulative weight (duration preferred, else distance); the split point
    is the cumulative 50% boundary. A lap straddling the midpoint is assigned to
    the half its CENTRE falls in (nearer-half rule), which avoids double-counting
    and keeps each lap whole. Returns the count of laps in the first half (>=1
    and <= n-1).
    """
    total = sum(weights)
    n = len(weights)
    if total <= 0:
        return n // 2
    target = total / 2.0
    cum = 0.0
    for i, w in enumerate(weights):
        centre = cum + w / 2.0
        cum += w
        if centre > target:
            # lap i's centre is past the midpoint -> it belongs to the 2nd half.
            return max(1, i)
    return n - 1


def compute_pacing(splits: Any) -> dict[str, Any]:
    """Positive vs negative split from per-split pace (s/km).

    Splits at the cumulative 50%-DISTANCE boundary (not lap count) and uses a
    DISTANCE-weighted mean pace per half, so a short warmup lap can't dominate.
    Guards against too-few / too-uneven laps (computed:false + reason).
    """
    pairs = _split_distance_time(splits)
    dists = [d for d, _ in pairs]
    reason = _lap_uneven_reason(dists)
    if reason is not None:
        return {"computed": False, "reason": reason, "n_splits": len(pairs)}

    boundary = _half_boundary_index(dists)
    first = pairs[:boundary]
    second = pairs[boundary:]

    def _wpace(group: list[tuple[float, float]]) -> float | None:
        tot_d = sum(d for d, _ in group)
        tot_t = sum(t for _, t in group)
        if tot_d <= 0:
            return None
        return tot_t / (tot_d / 1000.0)  # distance-weighted s/km

    f_mean = _wpace(first)
    s_mean = _wpace(second)
    if f_mean is None or s_mean is None or f_mean <= 0:
        return {"computed": False, "reason": "could not compute weighted half paces", "n_splits": len(pairs)}
    diff_pct = round(100.0 * (s_mean - f_mean) / f_mean, 1)
    if diff_pct > 3:
        split_type = "positive_split"  # slowed down
    elif diff_pct < -3:
        split_type = "negative_split"  # sped up
    else:
        split_type = "even_split"
    return {
        "computed": True,
        "n_splits": len(pairs),
        "split_method": "cumulative_50pct_distance_weighted",
        "first_half_pace_s_per_km": round(f_mean, 1),
        "second_half_pace_s_per_km": round(s_mean, 1),
        "second_vs_first_pct": diff_pct,
        "split_type": split_type,
    }


def _hr_drift_from_timeseries(details: Any) -> dict[str, Any] | None:
    """Duration-weighted HR drift from a get_activity_details time-series.

    Splits the HR series at the 50%-ELAPSED point. Returns None when the
    payload has no usable (elapsed, HR) samples (caller falls back to laps).
    """
    if not isinstance(details, dict):
        return None
    metrics = details.get("activityDetailMetrics")
    descriptors = details.get("metricDescriptors")
    if not isinstance(metrics, list) or not isinstance(descriptors, list):
        return None
    hr_idx = ts_idx = None
    for d in descriptors:
        if not isinstance(d, dict):
            continue
        key = d.get("key") or d.get("metricsIndexKey")
        if key == "directHeartRate":
            hr_idx = d.get("metricsIndex")
        elif key in ("sumElapsedDuration", "sumDuration", "directTimestamp"):
            if ts_idx is None or key == "sumElapsedDuration":
                ts_idx = d.get("metricsIndex")
    if hr_idx is None or ts_idx is None:
        return None
    samples: list[tuple[float, float]] = []
    for m in metrics:
        if not isinstance(m, dict):
            continue
        vals = m.get("metrics")
        if not isinstance(vals, list) or len(vals) <= max(hr_idx, ts_idx):
            continue
        ts, hr = vals[ts_idx], vals[hr_idx]
        if isinstance(ts, (int, float)) and isinstance(hr, (int, float)) and hr > 0:
            samples.append((float(ts), float(hr)))
    if len(samples) < 4:
        return None
    samples.sort(key=lambda x: x[0])
    t0, t1 = samples[0][0], samples[-1][0]
    if t1 <= t0:
        return None
    mid = t0 + (t1 - t0) / 2.0
    # Duration-weight each sample by the gap to the next sample.
    first_num = first_den = second_num = second_den = 0.0
    for i, (ts, hr) in enumerate(samples):
        dt = (samples[i + 1][0] - ts) if i + 1 < len(samples) else 0.0
        dt = max(dt, 0.0) or 1.0
        if ts < mid:
            first_num += hr * dt
            first_den += dt
        else:
            second_num += hr * dt
            second_den += dt
    if first_den <= 0 or second_den <= 0:
        return None
    f = first_num / first_den
    s = second_num / second_den
    drift = round(s - f, 1)
    return {
        "computed": True,
        "source": "time_series",
        "first_half_avg_hr": round(f, 1),
        "second_half_avg_hr": round(s, 1),
        "drift_bpm": drift,
        "drift_pct": round(100.0 * drift / f, 1) if f else None,
    }


def compute_hr_drift(splits: Any, details: Any = None) -> dict[str, Any]:
    """HR drift = (2nd-half avg HR - 1st-half avg HR).

    Prefers the get_activity_details HR time-series (split at 50%-elapsed,
    duration-weighted). Falls back to laps split at the cumulative 50%-duration
    boundary with a DURATION-weighted mean HR per half. Guards against
    too-few/too-uneven laps so a warmup-walk lap can't manufacture a bogus drift.
    """
    if details is not None:
        ts = _hr_drift_from_timeseries(details)
        if ts is not None:
            return ts

    items = _split_items(splits)
    laps: list[tuple[float, float]] = []  # (duration_s, avg_hr)
    for s in items:
        hr = s.get("averageHR")
        dur = s.get("duration") or s.get("movingDuration") or s.get("elapsedDuration")
        if isinstance(hr, (int, float)) and hr > 0 and isinstance(dur, (int, float)) and dur > 0:
            laps.append((float(dur), float(hr)))
    durations = [d for d, _ in laps]
    reason = _lap_uneven_reason(durations)
    if reason is not None:
        return {"computed": False, "reason": reason, "n_splits": len(laps), "source": "laps"}

    boundary = _half_boundary_index(durations)
    first = laps[:boundary]
    second = laps[boundary:]

    def _whr(group: list[tuple[float, float]]) -> float | None:
        tot = sum(d for d, _ in group)
        if tot <= 0:
            return None
        return sum(hr * d for d, hr in group) / tot  # duration-weighted

    f = _whr(first)
    s = _whr(second)
    if f is None or s is None:
        return {"computed": False, "reason": "could not compute weighted half HR", "n_splits": len(laps), "source": "laps"}
    drift = round(s - f, 1)
    return {
        "computed": True,
        "source": "laps",
        "split_method": "cumulative_50pct_duration_weighted",
        "first_half_avg_hr": round(f, 1),
        "second_half_avg_hr": round(s, 1),
        "drift_bpm": drift,
        "drift_pct": round(100.0 * drift / f, 1) if f else None,
    }


def compute_time_in_zone(hr_zones: Any) -> dict[str, Any]:
    """Normalize HR (or power) time-in-zone payload to a percentage map."""
    if not isinstance(hr_zones, list) or not hr_zones:
        return {"computed": False, "reason": "no zone data"}
    zones = []
    total = 0.0
    for z in hr_zones:
        if not isinstance(z, dict):
            continue
        secs = z.get("secsInZone") or z.get("secs") or 0
        if isinstance(secs, (int, float)):
            zones.append({"zone": z.get("zoneNumber"), "secs": round(secs, 1),
                          "zone_low_bpm": z.get("zoneLowBoundary")})
            total += secs
    if total <= 0:
        return {"computed": False, "reason": "zero total time in zones"}
    for z in zones:
        z["pct"] = round(100.0 * z["secs"] / total, 1)
    return {"computed": True, "total_secs": round(total, 1), "zones": zones}


def compute_consistency(splits: Any, field: str) -> dict[str, Any]:
    """Coefficient of variation of a per-split field (cadence/power).

    Guarded like the drift/pace signals: a warmup-walk lap (very different
    cadence/power) inflates the CV and would read as bogus "inconsistency", so
    we require enough laps of comparable DURATION before computing.
    """
    items = _split_items(splits)
    durations = [
        s.get("duration") or s.get("movingDuration") or s.get("elapsedDuration") or 0
        for s in items
        if isinstance(s.get(field), (int, float)) and s.get(field)
    ]
    durations = [float(d) for d in durations if isinstance(d, (int, float)) and d > 0]
    reason = _lap_uneven_reason(durations)
    if reason is not None:
        return {"computed": False, "reason": reason}
    vals = [s.get(field) for s in items if isinstance(s.get(field), (int, float)) and s.get(field)]
    if len(vals) < 2:
        return {"computed": False, "reason": f"fewer than 2 splits with {field}"}
    m = sum(vals) / len(vals)
    var = sum((v - m) ** 2 for v in vals) / len(vals)
    sd = var ** 0.5
    cv = round(100.0 * sd / m, 1) if m else None
    return {"computed": True, "mean": round(m, 1), "cv_pct": cv,
            "interpretation": "lower CV% = more consistent"}


def _summarize(summary: dict[str, Any]) -> dict[str, Any]:
    summary = _flatten(summary)
    dur = summary.get("duration")
    dist = summary.get("distance")
    avg_speed = summary.get("averageSpeed")  # m/s
    pace = round(1000.0 / avg_speed, 1) if isinstance(avg_speed, (int, float)) and avg_speed > 0 else None
    return {
        "activity_id": summary.get("activityId"),
        "name": summary.get("activityName"),
        "sport": _sport(summary),
        "start_time_local": summary.get("startTimeLocal"),
        "duration_min": round(dur / 60.0, 1) if isinstance(dur, (int, float)) else None,
        "distance_km": round(dist / 1000.0, 2) if isinstance(dist, (int, float)) else None,
        "avg_hr": summary.get("averageHR"),
        "max_hr": summary.get("maxHR"),
        "avg_pace_s_per_km": pace,
        "avg_speed_m_s": avg_speed,
        "avg_power": summary.get("avgPower"),
        "max_power": summary.get("maxPower"),
        "avg_cadence": summary.get("averageRunningCadenceInStepsPerMinute"),
        "elevation_gain_m": summary.get("elevationGain"),
        "calories": summary.get("calories"),
        "aerobic_training_effect": summary.get("aerobicTrainingEffect"),
        "anaerobic_training_effect": summary.get("anaerobicTrainingEffect"),
        "training_effect_label": summary.get("trainingEffectLabel"),
        "total_sets": summary.get("totalSets"),
        "total_reps": summary.get("totalReps"),
    }


def _match_scheduled(args: Any, client: Any, start_local: str | None) -> tuple[dict[str, Any] | None, str]:
    """Best-effort planned-vs-actual: look up scheduled workouts for the month."""
    if not isinstance(start_local, str) or len(start_local) < 10:
        return None, "no activity date to match against a scheduled workout"
    try:
        d = _dt.datetime.strptime(start_local[:10], "%Y-%m-%d").date()
    except ValueError:
        return None, "could not parse activity date"
    sched, err = sweep.fetch_under_contract(
        args.account, "activity.scheduled", (d.year, d.month),
        lambda: client.get_scheduled_workouts(d.year, d.month), cdate=None,
    )
    if err is not None:
        return None, f"scheduled workouts unavailable (fetch failed: {err}) — analyzing execution only"
    items = []
    if isinstance(sched, dict):
        items = sched.get("calendarItems") or sched.get("scheduledWorkouts") or []
    elif isinstance(sched, list):
        items = sched
    target = d.isoformat()
    for it in items:
        if not isinstance(it, dict):
            continue
        if str(it.get("date") or it.get("scheduledDate") or "")[:10] != target:
            continue
        # The calendar mixes COMPLETED activities (itemType=="activity", no
        # workoutId) with genuinely PLANNED workouts. Only the latter give us a
        # real plan to compare against — match on itemType=="workout" or a
        # non-null workoutId so we never "match" the activity to itself.
        item_type = str(it.get("itemType") or "").lower()
        if item_type == "workout" or it.get("workoutId") is not None:
            return it, "matched a scheduled workout on the activity date"
    return None, "no scheduled workout to compare on that date — analyzing execution only"


# ------------------------------- accessors ------------------------------- #


_ACCESSORS: dict[str, tuple[str, Callable[[Any, str], Any]]] = {
    "get": ("get_activity", lambda c, i: c.get_activity(i)),
    "details": ("get_activity_details", lambda c, i: c.get_activity_details(i)),
    "splits": ("get_activity_splits", lambda c, i: c.get_activity_splits(i)),
    "typed-splits": ("get_activity_typed_splits", lambda c, i: c.get_activity_typed_splits(i)),
    "split-summaries": ("get_activity_split_summaries", lambda c, i: c.get_activity_split_summaries(i)),
    "weather": ("get_activity_weather", lambda c, i: c.get_activity_weather(i)),
    "hr-zones": ("get_activity_hr_in_timezones", lambda c, i: c.get_activity_hr_in_timezones(i)),
    "power-zones": ("get_activity_power_in_timezones", lambda c, i: c.get_activity_power_in_timezones(i)),
    "exercise-sets": ("get_activity_exercise_sets", lambda c, i: c.get_activity_exercise_sets(i)),
    "gear": ("get_activity_gear", lambda c, i: c.get_activity_gear(i)),
}


def cmd_accessor(args: Any) -> dict[str, Any]:
    action = args.action
    client = _client(args)
    if action == "last":
        last, err = sweep.fetch_under_contract(args.account, "activity.last", (), client.get_last_activity, cdate=None)
        present = (err is None) and bool(last)
        return success_envelope(
            "activity last", args.account,
            {"activity": _summarize(last) if present else None, "raw": last if present else None},
            params={}, warnings=[] if present else ["no most-recent activity found"], partial=not present,
        )
    if action not in _ACCESSORS:
        raise errors.BadInputError(f"unknown activity action '{action}'")
    aid, _, warnings = _resolve_activity_id(args, client)
    if aid is None:
        return success_envelope(f"activity {action}", args.account, {"value": None},
                                params={"id": getattr(args, "id", None)}, warnings=warnings, partial=True)
    key, fn = _ACCESSORS[action]
    value, err = sweep.fetch_under_contract(args.account, f"activity.{action}", (aid,), lambda: fn(client, aid), cdate=None)
    if err is not None:
        warnings.append(f"{action} unavailable for activity {aid} (fetch failed: {err})")
        return success_envelope(f"activity {action}", args.account, {"activity_id": aid, "value": None},
                                params={"id": aid}, warnings=warnings, partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(f"{action} unavailable for activity {aid}")
    return success_envelope(
        f"activity {action}", args.account, {"activity_id": aid, "value": value},
        params={"id": aid}, warnings=warnings, partial=not present,
    )


def cmd_debrief(args: Any) -> dict[str, Any]:
    client = _client(args)
    aid, last_summary, warnings = _resolve_activity_id(args, client)
    if aid is None:
        return success_envelope("activity debrief", args.account, None,
                                params={"id": getattr(args, "id", None)}, warnings=warnings, partial=True)

    # Summary: reuse the `last` payload if we already have it; else get_activity.
    if last_summary is not None:
        summary_raw = last_summary
    else:
        summary_raw, err = sweep.fetch_under_contract(args.account, "activity.get", (aid,), lambda: client.get_activity(aid), cdate=None)
        if err is not None:
            warnings.append(f"activity summary unavailable for {aid} (fetch failed: {err})")
            summary_raw = {}
    summary_raw = _flatten(summary_raw or {})
    sport = _sport(summary_raw)

    availability: dict[str, str] = {}
    pieces: dict[str, Any] = {}

    # Assemble the per-activity pieces, each under the sweep contract.
    fetch_plan: list[tuple[str, str, Callable[[], Any]]] = [
        ("splits", f"activity.splits", lambda: client.get_activity_splits(aid)),
        ("details", f"activity.details", lambda: client.get_activity_details(aid)),
        ("split_summaries", f"activity.split_summaries", lambda: client.get_activity_split_summaries(aid)),
        ("hr_zones", f"activity.hr_zones", lambda: client.get_activity_hr_in_timezones(aid)),
        ("weather", f"activity.weather", lambda: client.get_activity_weather(aid)),
        ("gear", f"activity.gear", lambda: client.get_activity_gear(aid)),
    ]
    if _is_cycling(sport):
        fetch_plan.append(("power_zones", "activity.power_zones", lambda: client.get_activity_power_in_timezones(aid)))
    if _is_strength(sport):
        fetch_plan.append(("exercise_sets", "activity.exercise_sets", lambda: client.get_activity_exercise_sets(aid)))

    for name, key, fn in fetch_plan:
        value, err = sweep.fetch_under_contract(args.account, key, (aid,), fn, cdate=None)
        if err is not None:
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for activity {aid} (fetch failed: {err})")
            continue
        if value in (None, {}, []):
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for activity {aid}")
            continue
        pieces[name] = value
        availability[name] = "available"

    splits = pieces.get("splits")
    details = pieces.get("details")
    execution = {
        "pacing": compute_pacing(splits),
        "hr_drift": compute_hr_drift(splits, details),
        "time_in_hr_zone": compute_time_in_zone(pieces.get("hr_zones")),
        "cadence_consistency": compute_consistency(splits, "averageRunCadence") if splits else {"computed": False, "reason": "no splits"},
        "power_consistency": compute_consistency(splits, "averagePower") if (_is_cycling(sport) and splits) else {"computed": False, "reason": "not cycling or no splits"},
    }

    planned, plan_note = _match_scheduled(args, client, summary_raw.get("startTimeLocal"))
    warnings.append(plan_note)

    summary = _summarize(summary_raw)
    availability["summary"] = "available" if summary_raw else "unavailable"

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability) or 1
    partial = n_avail < n_total
    confidence = ("high" if summary_raw and availability.get("splits") == "available" and n_avail >= n_total * 0.6
                  else "medium" if summary_raw else "low")

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-debrief", confidence, availability)
        debrief = {
            **header,
            "activity_id": aid,
            "summary": summary,
            "execution_signals": execution,
            "weather": pieces.get("weather"),
            "gear": pieces.get("gear"),
            "exercise_sets": pieces.get("exercise_sets"),
            "scheduled_workout": planned,
            "scheduled_match_note": plan_note,
            "confidence": confidence,
        }
        path = memstore.memory_path(DEBRIEF_DIR, f"{aid}.json")
        memstore.merge_and_write(path, debrief)
        saved_path = str(path)

    data = {
        "activity_id": aid,
        "summary": summary,
        "execution_signals": execution,
        "planned_vs_actual": {"scheduled_workout": planned, "note": plan_note},
        "raw_pieces_available": sorted([k for k, v in availability.items() if v == "available"]),
        "availability": availability,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
        "weather": pieces.get("weather"),
        "splits": splits,
        "split_summaries": pieces.get("split_summaries"),
        "hr_zones": pieces.get("hr_zones"),
        "power_zones": pieces.get("power_zones"),
        "exercise_sets": pieces.get("exercise_sets"),
        "gear": pieces.get("gear"),
    }
    return success_envelope(
        "activity debrief", args.account, data,
        params={"id": aid, "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=partial,
    )


# ------------------------------ registration ----------------------------- #

_ACTIONS = ["last", "get", "details", "splits", "typed-splits", "split-summaries",
            "weather", "hr-zones", "power-zones", "exercise-sets", "gear"]


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "activity",
        help="Per-activity inputs + debrief: last|get|details|splits|...|debrief (S16)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    for action in _ACTIONS:
        sp = sub.add_parser(action, help=f"activity {action} accessor", parents=parents)
        if action != "last":
            sp.add_argument("id", nargs="?", default="last", help="activity id (default: last)")
        sp.set_defaults(_handler=cmd_accessor, action=action)

    p_deb = sub.add_parser("debrief", help="Assemble S16 debrief inputs for one activity (default: last)", parents=parents)
    p_deb.add_argument("id", nargs="?", default="last", help="activity id or 'last' (default: last)")
    p_deb.add_argument("--save", action="store_true", help="Write memory/garmin/debriefs/<id>.json")
    p_deb.set_defaults(_handler=cmd_debrief)

    handlers["activity"] = _dispatch_activity
    return handlers


def _dispatch_activity(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "activity requires a subcommand: last | get | details | splits | "
            "typed-splits | split-summaries | weather | hr-zones | power-zones | "
            "exercise-sets | gear | debrief"
        )
    return handler(args)

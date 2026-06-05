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


# ====================================================================== #
# SP-7 — ACTIVITY STEWARDSHIP: list/types reads + create/rename/retype/    #
#        delete + archive import/upload (S23 + S35). Gated + audited.       #
# ====================================================================== #
#
# Every mutating path is dry-run by default (gate.resolve_write_mode), goes
# preview -> confirm (single-use token; delete also requires the human-echo
# code), and writes an audit event. Two test-artifact disciplines mirror the
# workout SP-C/D + body SP-5 guards:
#
#   - [COACH-TEST] NAME GUARD (create-manual / rename / retype): we only ever
#     create or mutate an activity whose name marks it as a synthetic test
#     artifact. Garmin REJECTS future-dated activities, so the synthetic marker
#     is the `[COACH-TEST]` NAME (not a far-future date). --allow-real is
#     accepted but INERT here (never relaxes the guard).
#
#   - PROVENANCE GUARD (delete): we refuse to delete ANY activity we did not
#     create ourselves. Provenance is proven from the audit log (a create_activity
#     event whose garmin_object_id == this activityId). The account's 433 REAL
#     activities have no such create event, so each is REFUSED — even with
#     --allow-real (which is INERT here). The preview RESOLVES & SHOWS the
#     activity (name/sport/date) before any delete.

import hashlib as _hashlib
import json as _json

from .. import gate
from ..commands import audit as audit_cmd
from ..commands import consent as consent_cmd
from ..jsonio import utc_now_iso as _utc_now_iso

TEST_PREFIX = "[COACH-TEST]"
# Allowed upload/import file extensions (mirror the library's enum).
_IMPORT_EXTS = {"fit", "gpx", "tcx"}


def _digest(obj: Any) -> str:
    canon = _json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _enforce_test_prefix(name: str, args: Any, op: str) -> None:
    """Hard guard: SP-7 only ever creates/mutates `[COACH-TEST]` activities.

    `--allow-real` is accepted but INERT here; it never relaxes the guard.
    """
    if (name or "").startswith(TEST_PREFIX):
        return
    raise errors.BadInputError(
        f"refusing to {op} an activity whose name does not start with "
        f"'{TEST_PREFIX}': {name!r}. SP-7 only ever creates/mutates synthetic "
        f"test artifacts; this protects the account's 433 real activities. "
        f"(--allow-real is inert in this sub-phase.)")


def _norm_activity(a: dict[str, Any]) -> dict[str, Any]:
    """Reduce a raw activity-list entry to the fields callers need."""
    if not isinstance(a, dict):
        return {}
    at = a.get("activityType") or {}
    return {
        "activityId": a.get("activityId"),
        "name": a.get("activityName"),
        "type": at.get("typeKey") if isinstance(at, dict) else at,
        "startTimeLocal": a.get("startTimeLocal"),
        "distance_m": a.get("distance"),
        "duration_s": a.get("duration"),
    }


def _activities_list(payload: Any) -> list[dict[str, Any]]:
    """Normalize either a bare list or {activityList:[...]} into a list."""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("activityList") or payload.get("activities") or []
    else:
        items = []
    return [a for a in items if isinstance(a, dict)]


def _created_activity_ids(account: str) -> set[str]:
    """The set of activityIds WE created (provenance via the audit log).

    A delete is permitted only for an activityId that has a prior create_activity
    OR import_file audit event on this account (both create a new activity WE
    own). None of the 433 real activities has such an event, so each is refused.
    """
    ids: set[str] = set()
    for action in ("create_activity", "import_file"):
        for ev in audit_cmd.query_events(action=action):
            if (ev.get("account") == account
                    and ev.get("object_type") == "activity"
                    and ev.get("garmin_object_id") is not None):
                ids.add(str(ev.get("garmin_object_id")))
    return ids


# ------------------------------- reads ----------------------------------- #


def cmd_list(args: Any) -> dict[str, Any]:
    """gcoach activity list [--limit N] [--type <key>]. READ-only.

    Returns normalized recent activities + a total count + a stable sorted id
    fingerprint (the zero-collateral before/after proof).
    """
    client = _client(args)
    limit = int(getattr(args, "limit", 20) or 20)
    atype = getattr(args, "type", None)
    payload, err = sweep.fetch_under_contract(
        args.account, "activity.list", (0, limit, atype),
        lambda: client.get_activities(0, limit, atype), cdate=None)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"activity list unavailable (fetch failed: {err})")
        items: list[dict[str, Any]] = []
    else:
        items = _activities_list(payload)
    norm = [_norm_activity(a) for a in items]
    data = {
        "count": len(norm),
        "limit": limit,
        "activities": norm,
        "ids": sorted(str(a.get("activityId")) for a in norm),
    }
    return success_envelope("activity list", args.account, data,
                            params={"limit": limit, "type": atype},
                            warnings=warnings, partial=not norm)


def cmd_count(args: Any) -> dict[str, Any]:
    """gcoach activity count. READ-only TOTAL activity count (pages all).

    The before/after exit-gate compares this exact total. Pages get_activities
    until exhausted so the count is the true account total, not a window.
    """
    client = _client(args)
    page = int(getattr(args, "page_size", 100) or 100)
    total = 0
    start = 0
    warnings: list[str] = []
    while True:
        batch, err = sweep.fetch_under_contract(
            args.account, "activity.count", (start, page),
            lambda: client.get_activities(start, page), cdate=None)
        if err is not None:
            warnings.append(f"activity count fetch failed at offset {start}: {err}")
            break
        items = _activities_list(batch)
        total += len(items)
        if len(items) < page:
            break
        start += page
    data = {"total": total}
    return success_envelope("activity count", args.account, data,
                            params={}, warnings=warnings)


def cmd_by_date(args: Any) -> dict[str, Any]:
    """gcoach activity by-date --start --end [--type]. READ-only."""
    start = dates.validate_date(getattr(args, "start", None) or dates.resolve_date("today"))
    end_arg = getattr(args, "end", None)
    end = dates.validate_date(end_arg) if end_arg else None
    atype = getattr(args, "type", None)
    client = _client(args)
    payload, err = sweep.fetch_under_contract(
        args.account, "activity.by_date", (start, end, atype),
        lambda: client.get_activities_by_date(start, end, atype), cdate=None)
    warnings: list[str] = []
    items = [] if err is not None else _activities_list(payload)
    if err is not None:
        warnings.append(f"activities by date unavailable (fetch failed: {err})")
    norm = [_norm_activity(a) for a in items]
    data = {"start": start, "end": end, "count": len(norm), "activities": norm,
            "ids": sorted(str(a.get("activityId")) for a in norm)}
    return success_envelope("activity by-date", args.account, data,
                            params={"start": start, "end": end, "type": atype},
                            warnings=warnings, partial=not norm)


def cmd_fordate(args: Any) -> dict[str, Any]:
    """gcoach activity fordate --date. READ-only activities for one date."""
    date, tz_warn = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    payload, err = sweep.fetch_under_contract(
        args.account, "activity.fordate", (date,),
        lambda: client.get_activities_fordate(date), cdate=date)
    warnings: list[str] = []
    if tz_warn:
        warnings.append(tz_warn)
    present = (err is None) and payload not in (None, {}, [])
    if err is not None:
        warnings.append(f"activities for {date} unavailable (fetch failed: {err})")
    return success_envelope("activity fordate", args.account,
                            {"date": date, "value": payload if present else None},
                            params={"date": date}, warnings=warnings, partial=not present)


def cmd_types(args: Any) -> dict[str, Any]:
    """gcoach activity types. READ-only list of activity types (typeKey/typeId)."""
    client = _client(args)
    payload, err = sweep.fetch_under_contract(
        args.account, "activity.types", (), client.get_activity_types, cdate=None)
    warnings: list[str] = []
    types = _type_list(payload) if err is None else []
    if err is not None:
        warnings.append(f"activity types unavailable (fetch failed: {err})")
    data = {"count": len(types), "types": types}
    return success_envelope("activity types", args.account, data,
                            params={}, warnings=warnings, partial=not types)


def _type_list(payload: Any) -> list[dict[str, Any]]:
    """Normalize the activity-types payload to [{typeKey,typeId,parentTypeId}]."""
    seq = payload if isinstance(payload, list) else (
        payload.get("activityTypes") if isinstance(payload, dict) else None) or []
    out: list[dict[str, Any]] = []
    for t in seq:
        if isinstance(t, dict) and t.get("typeKey"):
            out.append({"typeKey": t.get("typeKey"), "typeId": t.get("typeId"),
                        "parentTypeId": t.get("parentTypeId")})
    return out


def _resolve_type(client: Any, account: str, type_key: str) -> dict[str, Any]:
    """Resolve a typeKey to {typeId,typeKey,parentTypeId} via get_activity_types."""
    payload, err = sweep.fetch_under_contract(
        account, "activity.types", (), client.get_activity_types, cdate=None)
    if err is not None:
        raise errors.BadInputError(f"could not fetch activity types to resolve "
                                   f"'{type_key}' (fetch failed: {err})")
    for t in _type_list(payload):
        if t["typeKey"] == type_key:
            return t
    raise errors.BadInputError(
        f"unknown activity type '{type_key}'; run `gcoach activity types` to list valid keys")


def _resolve_activity(client: Any, account: str, activity_id: str) -> dict[str, Any] | None:
    """Resolve ONE activity (get_activity) so preview/guards can SHOW it."""
    value, err = sweep.fetch_under_contract(
        account, "activity.get", (activity_id,),
        lambda: client.get_activity(activity_id), cdate=None)
    if err is not None or not value:
        return None
    return _flatten(value)


# ----------------------------- create-manual ----------------------------- #


def cmd_create_manual(args: Any) -> dict[str, Any]:
    """gcoach activity create-manual --name --sport --start --duration-min
    --distance-km [--tz] [--preview | --confirm <token>].

    NON-destructive (create_activity). Garmin REJECTS future-dated activities,
    so the synthetic marker is the `[COACH-TEST]` NAME (enforced) + a recent/now
    --start. preview shows the summary + mints a token. confirm verifies the
    token, creates the manual activity, CAPTURES the new activityId, and audits
    it (garmin_object_id = activityId, undo = activity delete, reversible:true).
    """
    name = getattr(args, "name", None)
    sport = getattr(args, "sport", None)
    if not name or not sport:
        raise errors.BadInputError("create-manual requires --name and --sport")
    duration_min = getattr(args, "duration_min", None)
    distance_km = getattr(args, "distance_km", None)
    if duration_min is None:
        raise errors.BadInputError("create-manual requires --duration-min")
    duration_min = int(duration_min)
    distance_km = float(distance_km) if distance_km is not None else 0.0
    tz = getattr(args, "tz", None) or "UTC"
    # default start = now (Garmin rejects future dates; never use far-future).
    start = getattr(args, "start", None) or _dt.datetime.now().replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S.000")
    if "T" not in start:
        start = f"{start}T08:00:00.000"

    # [COACH-TEST] name guard (synthetic-only during testing).
    _enforce_test_prefix(name, args, "create")

    account = args.account
    action = "create_activity"
    digest = _digest({"name": name, "sport": sport, "start": start,
                      "duration_min": duration_min, "distance_km": distance_km, "tz": tz})
    gate_payload = {"name": name, "sport": sport, "start": start, "digest": digest}
    preview = {"name": name, "sport": sport, "start": start, "tz": tz,
               "duration_min": duration_min, "distance_km": distance_km,
               "is_test_artifact": True}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": "re-run with --confirm <token> to create this manual activity (nothing written yet)"}
        return success_envelope("activity create-manual", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    resp = client.create_manual_activity(
        start_datetime=start, time_zone=tz, type_key=sport,
        distance_km=distance_km, duration_min=duration_min, activity_name=name)
    new_id = _extract_activity_id(resp)
    warnings: list[str] = []
    if new_id is None:
        warnings.append("create response did not contain an activityId")

    audit_cmd.append_event({
        "action": action, "account": account, "date": start[:10],
        "garmin_object_id": new_id, "object_type": "activity",
        "value_digest": digest, "name": name, "sport": sport,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok" if new_id is not None else "created_no_id",
        "is_test_artifact": True,
        "undo": {"command": (f"gcoach activity delete --id {new_id} "
                             f"--preview   # then --confirm <tok> --echo <code>"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "activityId": new_id, "name": name, "sport": sport,
            "start": start, "is_test_artifact": True, "audited": True}
    return success_envelope("activity create-manual", account, data,
                            params={"mode": "confirm"}, warnings=warnings)


def _extract_activity_id(resp: Any) -> Any:
    """Pull the new activityId out of a create_manual_activity response."""
    if isinstance(resp, dict):
        return resp.get("activityId") or (resp.get("summaryDTO") or {}).get("activityId")
    if hasattr(resp, "json"):
        try:
            j = resp.json()
            if isinstance(j, dict):
                return j.get("activityId")
        except Exception:  # noqa: BLE001
            return None
    return None


# -------------------------------- rename --------------------------------- #


def cmd_rename(args: Any) -> dict[str, Any]:
    """gcoach activity rename --id --name [--preview | --confirm <token>].

    NON-destructive (edit_activity). Resolves NOW (both modes) to SHOW the
    current name and enforce the [COACH-TEST] guard against the LIVE name (we
    only ever rename a synthetic test activity). preview mints a token; confirm
    sets the new name and audits it (undo = rename back to the old name).
    """
    aid = getattr(args, "id", None)
    new_name = getattr(args, "name", None)
    if aid is None or not new_name:
        raise errors.BadInputError("rename requires --id and --name")
    aid = str(aid)

    account = args.account
    action = "edit_activity"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    client = _client(args)
    current = _resolve_activity(client, account, aid)
    if current is None:
        raise errors.NotFoundError(f"activity {aid} not found; nothing to rename")
    current_name = current.get("activityName")
    # Guard: only rename an activity that IS a synthetic test artifact.
    _enforce_test_prefix(current_name, args, "rename")
    # And the NEW name must also stay a test artifact.
    _enforce_test_prefix(new_name, args, "rename to")

    gate_payload = {"activity_id": aid, "field": "name", "new_value": new_name}
    preview = {"activityId": aid, "field": "name", "current_name": current_name,
               "new_name": new_name}

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": "re-run with --confirm <token> to rename (nothing written yet)"}
        return success_envelope("activity rename", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client.set_activity_name(aid, new_name)

    audit_cmd.append_event({
        "action": action, "account": account,
        "garmin_object_id": aid, "object_type": "activity",
        "value_digest": _digest(gate_payload), "name": new_name,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok", "is_test_artifact": True,
        "field": "name", "old_value": current_name, "new_value": new_name,
        "undo": {"command": (f"gcoach activity rename --id {aid} "
                             f"--name {current_name!r} --preview"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "activityId": aid, "field": "name",
            "old_name": current_name, "new_name": new_name, "audited": True}
    return success_envelope("activity rename", account, data, params={"mode": "confirm"})


# -------------------------------- retype --------------------------------- #


def cmd_retype(args: Any) -> dict[str, Any]:
    """gcoach activity retype --id --type [--preview | --confirm <token>].

    NON-destructive (edit_activity). Resolves NOW to SHOW current type + enforce
    the [COACH-TEST] guard against the LIVE name. Resolves the new typeKey to
    {typeId,parentTypeId} via get_activity_types. confirm sets the type + audits
    (undo = retype back to the old type).
    """
    aid = getattr(args, "id", None)
    new_type = getattr(args, "type", None)
    if aid is None or not new_type:
        raise errors.BadInputError("retype requires --id and --type")
    aid = str(aid)

    account = args.account
    action = "edit_activity"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    client = _client(args)
    current = _resolve_activity(client, account, aid)
    if current is None:
        raise errors.NotFoundError(f"activity {aid} not found; nothing to retype")
    current_name = current.get("activityName")
    current_type = _sport(current)
    # Guard: only retype a synthetic test activity.
    _enforce_test_prefix(current_name, args, "retype")

    type_dto = _resolve_type(client, account, new_type)

    gate_payload = {"activity_id": aid, "field": "type", "new_value": new_type}
    preview = {"activityId": aid, "field": "type", "current_type": current_type,
               "new_type": new_type, "resolved": type_dto, "name": current_name}

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": "re-run with --confirm <token> to retype (nothing written yet)"}
        return success_envelope("activity retype", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client.set_activity_type(aid, type_dto["typeId"], type_dto["typeKey"],
                             type_dto.get("parentTypeId"))

    audit_cmd.append_event({
        "action": action, "account": account,
        "garmin_object_id": aid, "object_type": "activity",
        "value_digest": _digest(gate_payload), "name": current_name,
        "sport": new_type, "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok", "is_test_artifact": True,
        "field": "type", "old_value": current_type, "new_value": new_type,
        "undo": {"command": (f"gcoach activity retype --id {aid} "
                             f"--type {current_type} --preview"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "activityId": aid, "field": "type",
            "old_type": current_type, "new_type": new_type, "audited": True}
    return success_envelope("activity retype", account, data, params={"mode": "confirm"})


# -------------------------------- delete --------------------------------- #


def cmd_delete(args: Any) -> dict[str, Any]:
    """gcoach activity delete --id [--preview | --confirm <token> --echo <code>].

    DESTRUCTIVE (delete_activity). Resolves NOW (both modes) to SHOW the activity
    AND enforce TWO independent guards (both required): (1) the [COACH-TEST] NAME
    guard on the RESOLVED LIVE name, and (2) the PROVENANCE guard (a create_activity
    audit event). The account's 433 real activities are therefore each REFUSED —
    even with --allow-real (INERT), and even if a create_activity audit event were
    FORGED, because their live name is not [COACH-TEST]. preview mints a token +
    echo; confirm deletes via delete_activity and audits (reversible:false).
    """
    aid = getattr(args, "id", None)
    if aid is None:
        raise errors.BadInputError("activity delete requires --id")
    aid = str(aid)

    account = args.account
    action = "delete_activity"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    client = _client(args)
    current = _resolve_activity(client, account, aid)
    if current is None:
        raise errors.NotFoundError(f"activity {aid} not found; nothing to delete")
    resolved_name = current.get("activityName")
    resolved_sport = _sport(current)
    resolved_start = current.get("startTimeLocal")

    # [COACH-TEST] NAME GUARD (defense in depth, SP-7 fix): regardless of audit
    # provenance, refuse to delete unless the RESOLVED LIVE name marks it as a
    # synthetic test artifact. This makes name+provenance BOTH required, so even
    # a FORGED create_activity audit event for a real activity (e.g. "Custom" /
    # "hiit") cannot make it deletable. (--allow-real is inert in this sub-phase.)
    _enforce_test_prefix(resolved_name, args, "delete")

    # PROVENANCE GUARD: only delete an activity WE created.
    ours = aid in _created_activity_ids(account)
    if not ours:
        # --allow-real is INERT here (never relaxes the guard in this sub-phase).
        raise errors.BadInputError(
            f"refusing to delete activity {aid} ({resolved_name!r}, {resolved_sport} "
            f"on {resolved_start}): it was NOT created by the coach (no "
            f"create_activity audit record). Only synthetic [COACH-TEST] activities "
            f"we created may be deleted; this protects the account's 433 real "
            f"activities. (--allow-real is inert in this sub-phase.)")

    gate_payload = {"activity_id": aid, "resolved_name": resolved_name}

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        will_delete = {"activityId": aid, "name": resolved_name,
                       "sport": resolved_sport, "start": resolved_start,
                       "destructive": True}
        minted = gate.mint_token(action, account, gate_payload, destructive=True, preview=will_delete)
        data = {"mode": "preview", "action": action, "destructive": True,
                "will_delete": will_delete, "confirm_token": minted["token"],
                "echo_code": minted["echo_code"], "expires_at": minted["expires_at"],
                "next": ("re-run with --confirm <token> --echo <code> to DELETE this "
                         "activity (irreversible; nothing has been deleted yet)")}
        return success_envelope("activity delete", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    client.delete_activity(aid)

    audit_cmd.append_event({
        "action": action, "account": account, "date": str(resolved_start or "")[:10] or None,
        "garmin_object_id": aid, "object_type": "activity",
        "value_digest": _digest(gate_payload), "name": resolved_name,
        "sport": resolved_sport, "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "deleted", "is_test_artifact": str(resolved_name or "").startswith(TEST_PREFIX),
        "undo": {"command": None, "reversible": False},  # delete is terminal
    })

    data = {"mode": "confirm", "deleted_activity_id": aid, "name": resolved_name,
            "sport": resolved_sport, "audited": True, "reversible": False}
    return success_envelope("activity delete", account, data, params={"mode": "confirm"})


# ----------------------- archive import / upload ------------------------- #


def _validate_import_file(path_arg: str | None) -> tuple[str, str, str]:
    """Validate a FIT/GPX/TCX file path; return (path, ext, sha256)."""
    from pathlib import Path as _Path
    if not path_arg:
        raise errors.BadInputError("import/upload requires --file <path>")
    p = _Path(path_arg)
    if not p.exists() or not p.is_file():
        raise errors.InvalidFileError(f"file not found: {path_arg}")
    ext = p.suffix.lstrip(".").lower()
    if ext not in _IMPORT_EXTS:
        raise errors.BadInputError(
            f"unsupported file extension '{ext}'; allowed: {sorted(_IMPORT_EXTS)}")
    sha = _hashlib.sha256(p.read_bytes()).hexdigest()
    return str(p), ext, sha


def _cmd_archive(args: Any, *, method: str, label: str) -> dict[str, Any]:
    """Shared import/upload handler (import_file). NON-destructive.

    preview validates+shows the file (name + sha256) + mints a token. confirm
    sends it via import_activity/upload_activity, captures the new activityId,
    and audits it (undo = activity delete, reversible:true).
    """
    path, ext, sha = _validate_import_file(getattr(args, "file", None))
    from pathlib import Path as _Path
    filename = _Path(path).name

    account = args.account
    action = "import_file"
    gate_payload = {"filename": filename, "sha256": sha}
    preview = {"filename": filename, "ext": ext, "sha256": sha, "method": method}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": f"re-run with --confirm <token> to {label} this file (nothing written yet)"}
        return success_envelope(f"archive {label}", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    resp = getattr(client, method)(path)
    new_id = _extract_import_activity_id(resp)
    warnings: list[str] = []
    if new_id is None:
        # The import/upload response shape varies (and may be async); resolve the
        # new activity from the most-recent activity so cleanup provenance works.
        try:
            last = client.get_last_activity()
            if isinstance(last, dict):
                new_id = last.get("activityId")
        except Exception:  # noqa: BLE001
            new_id = None
        if new_id is None:
            warnings.append(f"{label} response did not contain an activityId")
        else:
            warnings.append(f"{label} activityId resolved via most-recent activity")

    audit_cmd.append_event({
        "action": action, "account": account,
        "garmin_object_id": new_id, "object_type": "activity",
        "value_digest": sha, "name": filename,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok" if new_id is not None else "imported_no_id",
        "is_test_artifact": True, "method": method,
        "undo": {"command": (f"gcoach activity delete --id {new_id} --preview"
                             if new_id is not None else None),
                 "reversible": new_id is not None},
    })

    data = {"mode": "confirm", "activityId": new_id, "filename": filename,
            "method": method, "audited": True}
    return success_envelope(f"archive {label}", account, data,
                            params={"mode": "confirm"}, warnings=warnings)


def _extract_import_activity_id(resp: Any) -> Any:
    """Pull the new activityId out of an import/upload response (varied shapes)."""
    if not isinstance(resp, dict):
        return None
    # DetailedImportResult shape: {"detailedImportResult": {"successes": [{"internalId": ...}]}}
    dir_ = resp.get("detailedImportResult")
    if isinstance(dir_, dict):
        succ = dir_.get("successes") or []
        if succ and isinstance(succ[0], dict):
            return succ[0].get("internalId") or succ[0].get("activityId")
    succ = resp.get("successes")
    if isinstance(succ, list) and succ and isinstance(succ[0], dict):
        return succ[0].get("internalId") or succ[0].get("activityId")
    return resp.get("activityId")


def cmd_import(args: Any) -> dict[str, Any]:
    """gcoach archive import --file <path>. GATED (import_file). Non-destructive."""
    return _cmd_archive(args, method="import_activity", label="import")


def cmd_upload(args: Any) -> dict[str, Any]:
    """gcoach archive upload --file <path>. GATED (import_file). Non-destructive."""
    return _cmd_archive(args, method="upload_activity", label="upload")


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


# ----------------------- PROMOTED typed wrapper (Phase 4 SP-4) ----------- #
# The genuinely-uncovered FIT/TCX/GPX activity EXPORT (download), promoted from
# `gcoach raw download` into a hand-written, unit-tested typed command labeled
# `confidence:"promoted"`. Read-only: it GETs the original-format file via the
# download-service paths and writes the bytes to --out (OUTSIDE the memory tree),
# reporting size + sha256 only. Parsed by raw_parsers.parse_activity_export.

_EXPORT_PATHS = {
    "fit": "/download-service/files/activity",       # ORIGINAL (zip of the FIT)
    "tcx": "/download-service/export/tcx/activity",
    "gpx": "/download-service/export/gpx/activity",
    "csv": "/download-service/export/csv/activity",
}


def cmd_export(args: Any) -> dict[str, Any]:
    """gcoach activity export <id> --format fit|tcx|gpx|csv --out <file>.

    PROMOTED typed wrapper over the uncovered download-service export (Phase 4).
    Read-only. --out MUST be OUTSIDE memory/garmin (refuse traversal / memory
    tree). The envelope reports format + size + sha256 only (never the bytes) and
    is labeled `confidence:"promoted"`.
    """
    from .. import raw_parsers
    from . import raw as raw_cmd

    fmt = (getattr(args, "format", None) or "fit").lower()
    if fmt not in _EXPORT_PATHS:
        raise errors.BadInputError(f"--format must be one of {sorted(_EXPORT_PATHS)}; got '{fmt}'")
    out = getattr(args, "out", None)
    if not out:
        raise errors.BadInputError("activity export requires --out <file> (outside memory/garmin)")
    out_path = raw_cmd._validate_out(out)  # reuse the proven memory/traversal guard

    client = _client(args)
    aid, _, warnings = _resolve_activity_id(args, client)
    if aid is None:
        return success_envelope("activity export", args.account, None,
                                params={"id": getattr(args, "id", None)}, warnings=warnings, partial=True)
    path = f"{_EXPORT_PATHS[fmt]}/{aid}"
    value, err = sweep.fetch_under_contract(
        args.account, f"activity.export.{fmt}", (aid,), lambda: client.download(path),
        cdate=None, use_cache=False)
    if err is not None:
        warnings.append(f"export failed for activity {aid} ({err}); nothing written")
        return success_envelope("activity export", args.account,
                                {"activity_id": aid, "format": fmt, "written": False, "confidence": "promoted"},
                                params={"id": aid, "format": fmt}, warnings=warnings, partial=True)
    if value in (None, b"", ""):
        warnings.append(f"export returned no bytes for activity {aid}; nothing written")
        return success_envelope("activity export", args.account,
                                {"activity_id": aid, "format": fmt, "written": False, "confidence": "promoted"},
                                params={"id": aid, "format": fmt}, warnings=warnings, partial=True)
    # Hard check: only real bytes get written. Never stringify a non-bytes value
    # and write that — that produced corrupted FIT/TCX/GPX/zip files while
    # confidently reporting a sha256. Fail closed instead.
    if not isinstance(value, (bytes, bytearray)):
        warnings.append(
            f"export for activity {aid} returned non-bytes ({type(value).__name__}); nothing written")
        return success_envelope("activity export", args.account,
                                {"activity_id": aid, "format": fmt, "written": False, "confidence": "promoted"},
                                params={"id": aid, "format": fmt}, warnings=warnings, partial=True)
    raw_bytes = bytes(value)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw_bytes)
    envelope_data = {
        "activity_id": aid, "format": fmt, "written": True,
        "bytes": len(raw_bytes), "sha256": _sha256_bytes(raw_bytes),
        "out": str(out_path),
        "source_endpoint": path, "confidence": "promoted",
        "note": "promoted typed wrapper over the download-service export; size+sha256 only",
    }
    # Self-parse with the confidence-tested parser (fail-closed proof).
    parsed = raw_parsers.parse_activity_export(envelope_data)
    envelope_data["parsed"] = parsed
    return success_envelope("activity export", args.account, envelope_data,
                            params={"id": aid, "format": fmt, "out": str(out_path)},
                            warnings=warnings, partial=False)


def _sha256_bytes(b: bytes) -> str:
    import hashlib
    return hashlib.sha256(b).hexdigest()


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

    # --- PROMOTED typed wrapper (Phase 4 SP-4): FIT/TCX/GPX export --- #
    p_ex = sub.add_parser("export", help="Export the original FIT/TCX/GPX file of an activity (READ, promoted)", parents=parents)
    p_ex.add_argument("id", nargs="?", default="last", help="activity id or 'last' (default: last)")
    p_ex.add_argument("--format", default="fit", help="fit | tcx | gpx | csv (default fit)")
    p_ex.add_argument("--out", required=True, help="output file OUTSIDE memory/garmin")
    p_ex.set_defaults(_handler=cmd_export)

    # --- SP-7 reads: list / count / by-date / fordate / types --- #
    p_ls = sub.add_parser("list", help="Recent activities + id fingerprint (READ)", parents=parents)
    p_ls.add_argument("--limit", type=int, default=20, help="how many recent activities")
    p_ls.add_argument("--type", default=None, help="filter by activity typeKey")
    p_ls.set_defaults(_handler=cmd_list)

    p_cnt = sub.add_parser("count", help="Total activity count (READ; before/after proof)", parents=parents)
    p_cnt.set_defaults(_handler=cmd_count)

    p_bd = sub.add_parser("by-date", help="Activities in a date range (READ)", parents=parents)
    p_bd.add_argument("--start", default=None, help="YYYY-MM-DD")
    p_bd.add_argument("--end", default=None, help="YYYY-MM-DD")
    p_bd.add_argument("--type", default=None, help="filter by activity typeKey")
    p_bd.set_defaults(_handler=cmd_by_date)

    p_fd = sub.add_parser("fordate", help="Activities for one date (READ)", parents=parents)
    p_fd.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_fd.set_defaults(_handler=cmd_fordate)

    p_ty = sub.add_parser("types", help="Valid activity types (READ)", parents=parents)
    p_ty.set_defaults(_handler=cmd_types)

    # --- SP-7 gated writes: create-manual / rename / retype / delete --- #
    p_cm = sub.add_parser("create-manual", help="Create a [COACH-TEST] manual activity [GATED]", parents=parents)
    p_cm.add_argument("--name", required=True, help="activity name (must start with [COACH-TEST])")
    p_cm.add_argument("--sport", required=True, help="activity typeKey (e.g. running, strength_training)")
    p_cm.add_argument("--start", default=None, help="start datetime 'YYYY-MM-DDTHH:MM:SS.000' (default now; Garmin rejects future dates)")
    p_cm.add_argument("--duration-min", dest="duration_min", type=int, required=True, help="duration in minutes")
    p_cm.add_argument("--distance-km", dest="distance_km", type=float, default=0.0, help="distance in km")
    p_cm.add_argument("--tz", default="UTC", help="IANA timezone (default UTC)")
    _add_gate_flags(p_cm)
    p_cm.set_defaults(_handler=cmd_create_manual)

    p_rn = sub.add_parser("rename", help="Rename a [COACH-TEST] activity [GATED]", parents=parents)
    p_rn.add_argument("--id", required=True, help="activity id")
    p_rn.add_argument("--name", required=True, help="new name (must stay [COACH-TEST])")
    _add_gate_flags(p_rn)
    p_rn.set_defaults(_handler=cmd_rename)

    p_rt = sub.add_parser("retype", help="Change a [COACH-TEST] activity's type [GATED]", parents=parents)
    p_rt.add_argument("--id", required=True, help="activity id")
    p_rt.add_argument("--type", required=True, help="new activity typeKey")
    _add_gate_flags(p_rt)
    p_rt.set_defaults(_handler=cmd_retype)

    p_dl = sub.add_parser("delete", help="Delete an activity WE created [GATED, DESTRUCTIVE]", parents=parents)
    p_dl.add_argument("--id", required=True, help="activity id (must be coach-created)")
    _add_gate_flags(p_dl, destructive=True)
    p_dl.set_defaults(_handler=cmd_delete)

    handlers["activity"] = _dispatch_activity

    # --- archive import / upload (separate top-level command group) --- #
    pa = subparsers.add_parser(
        "archive", help="Import/upload a FIT/GPX/TCX activity file (import_file) [GATED]",
        parents=parents)
    asub = pa.add_subparsers(dest="subcommand", metavar="<subcommand>")
    p_imp = asub.add_parser("import", help="Import a file (not re-exported) [GATED]", parents=parents)
    p_imp.add_argument("--file", required=True, help="path to a .fit/.gpx/.tcx file")
    _add_gate_flags(p_imp)
    p_imp.set_defaults(_handler=cmd_import)
    p_up = asub.add_parser("upload", help="Upload a file [GATED]", parents=parents)
    p_up.add_argument("--file", required=True, help="path to a .fit/.gpx/.tcx file")
    _add_gate_flags(p_up)
    p_up.set_defaults(_handler=cmd_upload)
    handlers["archive"] = _dispatch_archive

    return handlers


def _add_gate_flags(p: Any, destructive: bool = False) -> None:
    p.add_argument("--preview", action="store_true", help="preview + mint a confirm token (no write)")
    p.add_argument("--confirm", default=None, help="confirm token from a prior --preview")
    if destructive:
        p.add_argument("--echo", default=None, help="human-echo code shown in the destructive preview")
    p.add_argument("--allow-real", dest="allow_real", action="store_true",
                   help="(INERT in this sub-phase) reserved; never relaxes the synthetic/provenance guard")


def _dispatch_activity(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "activity requires a subcommand: last | get | details | splits | "
            "typed-splits | split-summaries | weather | hr-zones | power-zones | "
            "exercise-sets | gear | debrief | export | list | count | by-date | "
            "fordate | types | create-manual | rename | retype | delete"
        )
    return handler(args)


def _dispatch_archive(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("archive requires a subcommand: import | upload")
    return handler(args)

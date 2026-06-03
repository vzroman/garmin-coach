"""S13 step / target / end-condition builders for Garmin workout payloads.

This module produces CORRECT Garmin step dicts that plug straight into the
typed `garminconnect.workout` models (whose `ExecutableStep`/`RepeatGroup`
allow extra fields, so `targetValueOne`/`targetValueTwo`/`zoneNumber` ride
along) OR into a raw dict payload for the sports with no typed upload method
(multisport / fitness_equipment).

NO NETWORK. NO GARMIN WRITES. Pure dict construction + validation. Zone /
target values (LT HR, LT pace, FTP, easy/race pace) are SUPPLIED BY THE CALLER
(the skill resolves them from athlete_profile / baseline). This module never
fetches from Garmin — it only converts those supplied numbers into the exact
field shapes Garmin's workout-service expects.

Key Garmin facts baked in here (see workout-payloads.md):
- endCondition: time -> seconds; distance -> meters; lap.button -> open.
- targetType: no.target(1), power.zone(2), cadence(3), heart.rate.zone(4),
  speed.zone(5), open(6). Pace is expressed as a SPEED target in m/s
  (targetValueOne/Two), low->high; Garmin shows it back as pace.
- HR / power can be given either as an explicit bpm/watt RANGE
  (targetValueOne/Two) or as a numbered zone (zoneNumber + zone target type).
- Swimming sportTypeId is 4 (not 3) — handled in commands/workout.py via the
  typed SwimmingWorkout model; the sport-id table here mirrors that quirk.
"""

from __future__ import annotations

from typing import Any

# ----------------------------- id tables -------------------------------- #
# Mirror garminconnect.workout (kept local so step_builders works even if the
# typed models are pydantic no-ops). NOTE the swimming quirk: id 4, not 3.

SPORT_TYPE = {
    "running": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
    "cycling": {"sportTypeId": 2, "sportTypeKey": "cycling", "displayOrder": 2},
    # Garmin workout-service expects swimming sportTypeId=4 (3 -> "other").
    "swimming": {"sportTypeId": 4, "sportTypeKey": "swimming", "displayOrder": 3},
    "walking": {"sportTypeId": 4, "sportTypeKey": "walking", "displayOrder": 4},
    "multi_sport": {"sportTypeId": 5, "sportTypeKey": "multi_sport", "displayOrder": 5},
    "fitness_equipment": {"sportTypeId": 6, "sportTypeKey": "fitness_equipment", "displayOrder": 6},
    "hiking": {"sportTypeId": 7, "sportTypeKey": "hiking", "displayOrder": 7},
    "other": {"sportTypeId": 8, "sportTypeKey": "other", "displayOrder": 8},
}

STEP_TYPE = {
    "warmup": {"stepTypeId": 1, "stepTypeKey": "warmup", "displayOrder": 1},
    "cooldown": {"stepTypeId": 2, "stepTypeKey": "cooldown", "displayOrder": 2},
    "interval": {"stepTypeId": 3, "stepTypeKey": "interval", "displayOrder": 3},
    "recovery": {"stepTypeId": 4, "stepTypeKey": "recovery", "displayOrder": 4},
    "rest": {"stepTypeId": 5, "stepTypeKey": "rest", "displayOrder": 5},
    "repeat": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
}

# step "type" names that produce an ExecutableStep (everything except repeat).
EXECUTABLE_STEP_TYPES = {"warmup", "cooldown", "interval", "recovery", "rest"}

END_CONDITION = {
    "distance": {"conditionTypeId": 1, "conditionTypeKey": "distance", "displayOrder": 1, "displayable": True},
    "time": {"conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True},
    "iterations": {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False},
    # lap.button = open-ended step (user presses lap to advance)
    "lap.button": {"conditionTypeId": 1, "conditionTypeKey": "lap.button", "displayOrder": 1, "displayable": True},
}

TARGET_TYPE = {
    "no.target": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1},
    "power.zone": {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone", "displayOrder": 2},
    "cadence": {"workoutTargetTypeId": 3, "workoutTargetTypeKey": "cadence", "displayOrder": 3},
    "heart.rate.zone": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4},
    "speed.zone": {"workoutTargetTypeId": 5, "workoutTargetTypeKey": "speed.zone", "displayOrder": 5},
    "open": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "open", "displayOrder": 6},
}

# Sane bounds for lint / conservative-default warnings.
BOUNDS = {
    "hr_bpm": (60, 230),
    "hr_zone": (1, 5),
    "power_w": (30, 2000),
    "power_zone": (1, 7),
    "cadence": (30, 250),  # rpm (cycling) or spm (running, doubled foot strikes)
    "speed_mps": (0.3, 12.0),  # ~ 56 min/km walk to ~ 1:23 min/km sprint
    "duration_s": (1, 6 * 3600),
    "distance_m": (1, 200_000),
}


class StepBuildError(Exception):
    """Raised for a structurally impossible step spec (bad type/condition)."""


# ----------------------------- end conditions --------------------------- #


def build_end_condition(end: dict[str, Any] | None) -> tuple[dict[str, Any], float | None, list[str]]:
    """Return (endConditionDict, endConditionValue, warnings) for a step `end`.

    `end` is {"type": "time"|"distance"|"lap.button", "value": <number>}.
    - time  -> value is SECONDS
    - distance -> value is METERS
    - lap.button -> open-ended; value ignored
    Missing/invalid end -> conservative default (60s time) + warning (guardrail).
    """
    warnings: list[str] = []
    if not end or not isinstance(end, dict):
        warnings.append("step missing end-condition; defaulting to time/60s")
        return dict(END_CONDITION["time"]), 60.0, warnings

    etype = str(end.get("type") or "").strip().lower()
    if etype not in END_CONDITION:
        raise StepBuildError(
            f"unknown end-condition type {etype!r}; expected time|distance|lap.button")

    if etype == "lap.button":
        # open-ended: Garmin uses lap.button condition with no value
        return dict(END_CONDITION["lap.button"]), None, warnings

    value = end.get("value")
    if not isinstance(value, (int, float)) or value <= 0:
        warnings.append(f"step end {etype} value invalid ({value!r}); defaulting to 60")
        value = 60.0
    value = float(value)

    lo, hi = BOUNDS["duration_s"] if etype == "time" else BOUNDS["distance_m"]
    if value < lo or value > hi:
        warnings.append(
            f"step end {etype} value {value} out of sane bounds [{lo},{hi}]")
    return dict(END_CONDITION[etype]), value, warnings


# ------------------------------- targets -------------------------------- #


def build_target(target: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Resolve a step `target` into (targetTypeDict, extra_fields, warnings).

    `extra_fields` carries the value fields (targetValueOne/Two, zoneNumber)
    that attach to the ExecutableStep alongside its targetType.

    Supported target shapes (all values CALLER-SUPPLIED from athlete zones):
      {"type": "no.target"}                               -> no target (default)
      {"type": "heart.rate.zone", "zone": 3}              -> HR by zone number
      {"type": "heart.rate.zone", "low": 150, "high": 165}-> HR by bpm range
      {"type": "power.zone", "zone": 4}                    -> power by zone
      {"type": "power.zone", "low": 220, "high": 250}     -> power by watt range
      {"type": "pace", "low_mps": 3.2, "high_mps": 3.5}   -> pace as speed.zone
      {"type": "speed.zone", "low_mps":.., "high_mps":..} -> explicit speed range
      {"type": "cadence", "low": 85, "high": 95}          -> cadence range
      {"type": "open"}                                    -> open target

    A missing/unknown target degrades to no.target with a warning (guardrail:
    "conservative default + warn when a target/zone is missing").
    """
    warnings: list[str] = []
    if not target or not isinstance(target, dict):
        return dict(TARGET_TYPE["no.target"]), {}, warnings

    ttype = str(target.get("type") or "").strip().lower()

    if ttype in ("no.target", "no_target", "none", ""):
        if ttype == "":
            warnings.append("target type empty; defaulting to no.target")
        return dict(TARGET_TYPE["no.target"]), {}, warnings

    if ttype == "open":
        return dict(TARGET_TYPE["open"]), {}, warnings

    if ttype in ("heart.rate.zone", "hr", "heart_rate", "hr.zone", "heartrate"):
        return _zone_or_range(
            target, TARGET_TYPE["heart.rate.zone"], "hr_zone", "hr_bpm", "HR", warnings)

    if ttype in ("power.zone", "power", "ftp"):
        return _zone_or_range(
            target, TARGET_TYPE["power.zone"], "power_zone", "power_w", "power", warnings)

    if ttype in ("pace", "speed.zone", "speed"):
        return _speed_target(target, warnings)

    if ttype in ("cadence", "rpm", "spm"):
        return _range_target(
            target, TARGET_TYPE["cadence"], "cadence", "cadence", warnings)

    # unknown -> conservative no.target + warn (do NOT silently drop intent)
    warnings.append(f"unknown target type {ttype!r}; defaulting to no.target")
    return dict(TARGET_TYPE["no.target"]), {}, warnings


def _zone_or_range(
    target: dict[str, Any],
    ttype_dict: dict[str, Any],
    zone_bound_key: str,
    range_bound_key: str,
    label: str,
    warnings: list[str],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """HR or power: prefer an explicit value RANGE; else a numbered zone."""
    low = target.get("low")
    high = target.get("high")
    if low is not None or high is not None:
        return _range_target(target, ttype_dict, range_bound_key, label, warnings)

    zone = target.get("zone")
    if zone is None:
        warnings.append(
            f"{label} target has neither zone nor low/high; defaulting to no.target")
        return dict(TARGET_TYPE["no.target"]), {}, warnings
    lo, hi = BOUNDS[zone_bound_key]
    if not isinstance(zone, int) or zone < lo or zone > hi:
        warnings.append(f"{label} zone {zone!r} out of bounds [{lo},{hi}]")
    return dict(ttype_dict), {"zoneNumber": int(zone)}, warnings


def _range_target(
    target: dict[str, Any],
    ttype_dict: dict[str, Any],
    bound_key: str,
    label: str,
    warnings: list[str],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """An explicit low/high value range -> targetValueOne/Two (low->high)."""
    low = target.get("low")
    high = target.get("high")
    if low is None and high is None:
        warnings.append(f"{label} range empty; defaulting to no.target")
        return dict(TARGET_TYPE["no.target"]), {}, warnings
    # single-sided -> mirror to a tight range so Garmin still gets two values
    if low is None:
        low = high
    if high is None:
        high = low
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        warnings.append(f"{label} range non-numeric ({low!r},{high!r}); defaulting to no.target")
        return dict(TARGET_TYPE["no.target"]), {}, warnings
    lo_b, hi_b = BOUNDS[bound_key]
    if low > high:
        low, high = high, low
    for v in (low, high):
        if v < lo_b or v > hi_b:
            warnings.append(f"{label} value {v} out of sane bounds [{lo_b},{hi_b}]")
    return dict(ttype_dict), {
        "targetValueOne": float(low),
        "targetValueTwo": float(high),
    }, warnings


def _speed_target(
    target: dict[str, Any], warnings: list[str]
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Pace / speed -> speed.zone target with targetValueOne/Two in m/s.

    Accepts low_mps/high_mps (already meters-per-second). low->high (slowest
    speed first); Garmin renders it back as a pace range. If only a single
    speed is supplied, it is mirrored to both bounds.
    """
    low = target.get("low_mps", target.get("low"))
    high = target.get("high_mps", target.get("high"))
    if low is None and high is None:
        warnings.append("pace/speed target has no low_mps/high_mps; defaulting to no.target")
        return dict(TARGET_TYPE["no.target"]), {}, warnings
    if low is None:
        low = high
    if high is None:
        high = low
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        warnings.append("pace/speed values non-numeric; defaulting to no.target")
        return dict(TARGET_TYPE["no.target"]), {}, warnings
    if low > high:
        low, high = high, low
    lo_b, hi_b = BOUNDS["speed_mps"]
    for v in (low, high):
        if v < lo_b or v > hi_b:
            warnings.append(f"speed {v} m/s out of sane bounds [{lo_b},{hi_b}]")
    return dict(TARGET_TYPE["speed.zone"]), {
        "targetValueOne": float(low),
        "targetValueTwo": float(high),
    }, warnings


# ------------------------------ pace helpers ---------------------------- #


def pace_min_per_km_to_mps(min_per_km: float) -> float:
    """Convert a pace (minutes per km) to speed in m/s. Pure helper for callers."""
    if min_per_km <= 0:
        raise StepBuildError("pace min/km must be positive")
    return 1000.0 / (min_per_km * 60.0)


def pace_seconds_per_km_to_mps(sec_per_km: float) -> float:
    """Convert a pace (seconds per km) to speed in m/s."""
    if sec_per_km <= 0:
        raise StepBuildError("pace sec/km must be positive")
    return 1000.0 / sec_per_km


# --------------------------- step assembly ------------------------------ #


def build_executable_step(
    step_type_name: str,
    step_order: int,
    end: dict[str, Any] | None,
    target: dict[str, Any] | None,
    *,
    sport: str = "running",
) -> tuple[dict[str, Any], list[str]]:
    """Assemble one ExecutableStep dict (warmup/interval/recovery/cooldown/rest).

    Returns (step_dict, warnings). The dict matches the field names the typed
    `ExecutableStep` model serializes (it allows the extra target value fields),
    so it round-trips through both the typed path and the raw-dict path.
    """
    name = step_type_name.strip().lower()
    if name not in EXECUTABLE_STEP_TYPES:
        raise StepBuildError(
            f"{name!r} is not an executable step type ({sorted(EXECUTABLE_STEP_TYPES)})")

    end_cond, end_val, w1 = build_end_condition(end)
    target_dict, extra, w2 = build_target(target)

    step: dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepOrder": step_order,
        "stepType": dict(STEP_TYPE[name]),
        "endCondition": end_cond,
        "targetType": target_dict,
    }
    if end_val is not None:
        step["endConditionValue"] = end_val
    step.update(extra)

    # swimming steps may carry a strokeType; default to "any stroke" (0) so the
    # payload is well-formed for the swimming sport.
    if sport == "swimming":
        step.setdefault("strokeType", {"strokeTypeId": 0, "displayOrder": 0})

    return step, w1 + w2


def build_repeat_group(
    step_order: int,
    iterations: int,
    child_steps: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """Assemble a RepeatGroup dict wrapping already-built child step dicts."""
    warnings: list[str] = []
    if not isinstance(iterations, int) or iterations < 1:
        warnings.append(f"repeat iterations {iterations!r} invalid; defaulting to 1")
        iterations = 1
    if not child_steps:
        warnings.append("repeat group has no child steps")
    group = {
        "type": "RepeatGroupDTO",
        "stepOrder": step_order,
        "stepType": dict(STEP_TYPE["repeat"]),
        "numberOfIterations": iterations,
        "workoutSteps": child_steps,
        "endCondition": dict(END_CONDITION["iterations"]),
        "endConditionValue": float(iterations),
        "smartRepeat": False,
    }
    return group, warnings


def estimate_step_duration_secs(step: dict[str, Any], sport: str = "running") -> float:
    """Best-effort duration estimate for ONE executable step (for summary/lint).

    - time end-condition -> the seconds value directly.
    - distance end-condition -> distance / assumed speed (from a pace/speed
      target if present, else a conservative default speed per sport).
    - lap.button / open -> a small nominal estimate (can't know).
    """
    end = step.get("endCondition") or {}
    key = end.get("conditionTypeKey")
    val = step.get("endConditionValue")

    if key == "time" and isinstance(val, (int, float)):
        return float(val)

    if key == "distance" and isinstance(val, (int, float)):
        speed = _assumed_speed_mps(step, sport)
        return float(val) / speed if speed > 0 else 0.0

    # lap.button / open / unknown -> nominal
    return 60.0


def _assumed_speed_mps(step: dict[str, Any], sport: str) -> float:
    """Pick a speed for distance->time conversion."""
    tt = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    if tt == "speed.zone":
        one = step.get("targetValueOne")
        two = step.get("targetValueTwo")
        vals = [v for v in (one, two) if isinstance(v, (int, float)) and v > 0]
        if vals:
            return sum(vals) / len(vals)
    # conservative defaults (m/s): easy running ~2.8 (~6:00/km), cycling ~7,
    # walking ~1.3, swimming ~0.8.
    return {
        "running": 2.8,
        "cycling": 7.0,
        "walking": 1.3,
        "hiking": 1.1,
        "swimming": 0.8,
    }.get(sport, 2.5)

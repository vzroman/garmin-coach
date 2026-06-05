"""Unit tests for the S13 workout-payload compiler (SP-A, OFFLINE).

Covers build->validate round-trips for:
  - a running interval workout (warmup + 4x(800m hard / 400m recovery via a
    repeat group) + cooldown, with HR-zone and pace targets),
  - a cycling power workout,
  - a raw multi-sport and a raw fitness-equipment payload,
and asserts:
  - payload shapes match garminconnect.workout expectations (sport ids, step
    ids, target/end-condition ids, contiguous stepOrder, repeat group shape),
  - the swimming sportTypeId=4 quirk,
  - the structural lint REJECTS malformed specs (bad step order, empty name,
    duration mismatch, unknown target),
  - conservative defaults + warnings when a target/end is missing.

NO network. The compiler is pure; nothing here touches Garmin. pydantic
round-trip assertions are guarded so the suite still passes if pydantic is
absent (the CLI's raw path is exercised instead).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, step_builders  # noqa: E402
from garmin_coach_cli.commands import workout  # noqa: E402

try:  # detect pydantic + real typed models the same way the CLI does
    import pydantic  # noqa: F401
    from garminconnect.workout import BaseWorkout

    HAVE_PYDANTIC = hasattr(BaseWorkout, "model_dump")
except Exception:  # pragma: no cover
    HAVE_PYDANTIC = False


# ------------------------------- fixtures ------------------------------- #


@pytest.fixture
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", retries=2, json=True, spec=None, save=False, plan=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _write(tmp_path, name, obj) -> str:
    p = tmp_path / name
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)


RUN_INTERVALS = {
    "name": "W06 Tue - 4x800m Threshold",
    "sport": "running",
    "plan_id": "plan_demo",
    "steps": [
        {"type": "warmup", "end": {"type": "time", "value": 600},
         "target": {"type": "heart.rate.zone", "zone": 2}},
        {"type": "repeat", "iterations": 4, "children": [
            {"type": "interval", "end": {"type": "distance", "value": 800},
             "target": {"type": "pace", "low_mps": 3.4, "high_mps": 3.6}},
            {"type": "recovery", "end": {"type": "distance", "value": 400},
             "target": {"type": "heart.rate.zone", "zone": 1}},
        ]},
        {"type": "cooldown", "end": {"type": "time", "value": 600},
         "target": {"type": "no.target"}},
    ],
}

CYCLING_POWER = {
    "name": "FTP 3x8min",
    "sport": "cycling",
    "steps": [
        {"type": "warmup", "end": {"type": "time", "value": 900},
         "target": {"type": "power.zone", "low": 120, "high": 160}},
        {"type": "repeat", "iterations": 3, "children": [
            {"type": "interval", "end": {"type": "time", "value": 480},
             "target": {"type": "power.zone", "low": 230, "high": 250}},
            {"type": "recovery", "end": {"type": "time", "value": 240},
             "target": {"type": "power.zone", "zone": 2}},
        ]},
        {"type": "cooldown", "end": {"type": "time", "value": 600},
         "target": {"type": "no.target"}},
    ],
}

MULTISPORT = {
    "name": "Brick - run/bike",
    "sport": "multi_sport",
    "steps": [
        {"type": "interval", "end": {"type": "time", "value": 1200},
         "target": {"type": "heart.rate.zone", "zone": 3}},
        {"type": "interval", "end": {"type": "time", "value": 1800},
         "target": {"type": "power.zone", "low": 180, "high": 210}},
    ],
}

FITNESS_EQUIPMENT = {
    "name": "Treadmill tempo",
    "sport": "fitness_equipment",
    "steps": [
        {"type": "warmup", "end": {"type": "time", "value": 300}, "target": {"type": "no.target"}},
        {"type": "interval", "end": {"type": "time", "value": 1200},
         "target": {"type": "heart.rate.zone", "zone": 4}},
        {"type": "cooldown", "end": {"type": "time", "value": 300}, "target": {"type": "no.target"}},
    ],
}


# --------------------------- step_builders unit ------------------------- #


def test_end_condition_time_distance_open():
    cond, val, w = step_builders.build_end_condition({"type": "time", "value": 600})
    assert cond["conditionTypeId"] == 2 and cond["conditionTypeKey"] == "time"
    assert val == 600.0 and w == []

    cond, val, w = step_builders.build_end_condition({"type": "distance", "value": 800})
    assert cond["conditionTypeId"] == 1 and cond["conditionTypeKey"] == "distance"
    assert val == 800.0

    cond, val, w = step_builders.build_end_condition({"type": "lap.button"})
    assert cond["conditionTypeKey"] == "lap.button" and val is None


def test_end_condition_missing_defaults_with_warning():
    cond, val, w = step_builders.build_end_condition(None)
    assert cond["conditionTypeKey"] == "time" and val == 60.0
    assert any("missing end-condition" in m for m in w)


def test_end_condition_unknown_type_raises():
    with pytest.raises(step_builders.StepBuildError):
        step_builders.build_end_condition({"type": "calories", "value": 100})


def test_target_hr_zone_and_range():
    td, extra, w = step_builders.build_target({"type": "heart.rate.zone", "zone": 3})
    assert td["workoutTargetTypeId"] == 4 and extra["zoneNumber"] == 3 and w == []

    td, extra, w = step_builders.build_target({"type": "heart.rate.zone", "low": 150, "high": 165})
    assert td["workoutTargetTypeKey"] == "heart.rate.zone"
    assert extra["targetValueOne"] == 150.0 and extra["targetValueTwo"] == 165.0


def test_target_power_and_pace_and_cadence():
    td, extra, _ = step_builders.build_target({"type": "power.zone", "low": 230, "high": 250})
    assert td["workoutTargetTypeId"] == 2 and extra["targetValueOne"] == 230.0

    td, extra, _ = step_builders.build_target({"type": "pace", "low_mps": 3.4, "high_mps": 3.6})
    assert td["workoutTargetTypeKey"] == "speed.zone"
    assert extra["targetValueOne"] == 3.4 and extra["targetValueTwo"] == 3.6

    td, extra, _ = step_builders.build_target({"type": "cadence", "low": 85, "high": 95})
    assert td["workoutTargetTypeId"] == 3 and extra["targetValueOne"] == 85.0


def test_target_missing_and_unknown_degrade_with_warning():
    td, extra, w = step_builders.build_target(None)
    assert td["workoutTargetTypeKey"] == "no.target" and extra == {}

    td, extra, w = step_builders.build_target({"type": "vo2max"})
    assert td["workoutTargetTypeKey"] == "no.target"
    assert any("unknown target type" in m for m in w)

    td, extra, w = step_builders.build_target({"type": "heart.rate.zone"})
    assert td["workoutTargetTypeKey"] == "no.target"
    assert any("neither zone nor low/high" in m for m in w)


def test_target_range_swapped_and_out_of_bounds():
    # swapped low/high gets reordered
    td, extra, w = step_builders.build_target({"type": "heart.rate.zone", "low": 170, "high": 140})
    assert extra["targetValueOne"] == 140.0 and extra["targetValueTwo"] == 170.0
    # out of bounds -> warning
    _, extra, w = step_builders.build_target({"type": "heart.rate.zone", "low": 300, "high": 320})
    assert any("out of sane bounds" in m for m in w)


def test_pace_conversion_helpers():
    assert abs(step_builders.pace_min_per_km_to_mps(5.0) - (1000 / 300)) < 1e-9
    assert abs(step_builders.pace_seconds_per_km_to_mps(300) - (1000 / 300)) < 1e-9


# ---------------------------- compile / build --------------------------- #


def test_compile_running_intervals_shape():
    result, warnings = workout.compile_workout(RUN_INTERVALS)
    assert result["sport"] == "running"
    assert result["sport_path"] == "typed"
    payload = result["payload"]
    assert payload["workoutName"] == "W06 Tue - 4x800m Threshold"
    assert payload["sportType"]["sportTypeId"] == 1

    steps = payload["workoutSegments"][0]["workoutSteps"]
    # warmup, repeat, cooldown
    assert len(steps) == 3
    assert steps[0]["stepType"]["stepTypeKey"] == "warmup"
    assert steps[0]["stepOrder"] == 1
    assert steps[0]["zoneNumber"] == 2

    repeat = steps[1]
    assert repeat["stepType"]["stepTypeKey"] == "repeat"
    assert repeat["numberOfIterations"] == 4
    assert repeat["endCondition"]["conditionTypeKey"] == "iterations"
    children = repeat["workoutSteps"]
    assert len(children) == 2
    assert children[0]["stepType"]["stepTypeKey"] == "interval"
    assert children[0]["endCondition"]["conditionTypeKey"] == "distance"
    assert children[0]["endConditionValue"] == 800.0
    assert children[0]["targetType"]["workoutTargetTypeKey"] == "speed.zone"
    assert children[0]["targetValueOne"] == 3.4

    # contiguous global stepOrder: warmup(1), repeat(2), int(3), rec(4), cool(5)
    orders = []
    workout._collect_orders(payload["workoutSegments"], orders)
    assert sorted(orders) == [1, 2, 3, 4, 5]

    # estimated duration is computed and positive
    assert result["estimated_duration_secs"] > 0


def test_compile_cycling_power_shape():
    result, _ = workout.compile_workout(CYCLING_POWER)
    payload = result["payload"]
    assert payload["sportType"]["sportTypeId"] == 2
    steps = payload["workoutSegments"][0]["workoutSteps"]
    warmup = steps[0]
    assert warmup["targetType"]["workoutTargetTypeKey"] == "power.zone"
    assert warmup["targetValueOne"] == 120.0 and warmup["targetValueTwo"] == 160.0
    # recovery inside repeat uses a power zone number
    rec = steps[1]["workoutSteps"][1]
    assert rec["zoneNumber"] == 2


def test_compile_cycling_power_from_derived_ftp_zones():
    """S34 workflow: FTP 216 W -> Coggan zones -> cycling power-target build."""
    from garmin_coach_cli.commands import multisport
    zones = {z["zone"]: z for z in multisport.derive_power_zones(216)}
    z4, z2 = zones[4], zones[2]
    spec = {
        "sport": "cycling", "name": "FTP 4x5min @ Z4",
        "steps": [
            {"type": "warmup", "end": {"type": "time", "value": 600},
             "target": {"type": "power.zone", "low": z2["low_w"], "high": z2["high_w"]}},
            {"type": "repeat", "iterations": 4, "children": [
                {"type": "interval", "end": {"type": "time", "value": 300},
                 "target": {"type": "power.zone", "low": z4["low_w"], "high": z4["high_w"]}},
                {"type": "recovery", "end": {"type": "time", "value": 180},
                 "target": {"type": "no.target"}}]},
            {"type": "cooldown", "end": {"type": "time", "value": 600},
             "target": {"type": "no.target"}}],
    }
    result, _ = workout.compile_workout(spec)
    errs, _ = workout.lint_payload(result)
    assert errs == []
    assert result["payload"]["sportType"]["sportTypeId"] == 2
    interval = result["payload"]["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
    # Z4 of FTP216 = 197..227 W
    assert interval["targetValueOne"] == 197.0 and interval["targetValueTwo"] == 227.0


def test_compile_strength_circuit_fitness_equipment():
    """S36 strength draft: a work/rest circuit modeled as fitness_equipment."""
    spec = {
        "sport": "fitness_equipment", "name": "Strength A - lower body",
        "steps": [
            {"type": "warmup", "end": {"type": "time", "value": 300}, "target": {"type": "no.target"}},
            {"type": "repeat", "iterations": 3, "children": [
                {"type": "interval", "end": {"type": "time", "value": 60}, "target": {"type": "no.target"}},
                {"type": "rest", "end": {"type": "time", "value": 90}, "target": {"type": "no.target"}}]},
            {"type": "cooldown", "end": {"type": "time", "value": 300}, "target": {"type": "no.target"}}],
    }
    result, _ = workout.compile_workout(spec)
    errs, _ = workout.lint_payload(result)
    assert errs == []
    assert result["sport_path"] == "raw"
    assert result["payload"]["sportType"]["sportTypeId"] == 6
    # 300 warmup + 3*(60+90) + 300 cooldown = 1050s
    assert result["estimated_duration_secs"] == 1050


def test_compile_swimming_sport_id_quirk():
    spec = {"sport": "swimming", "name": "swim",
            "steps": [{"type": "interval", "end": {"type": "distance", "value": 400},
                       "target": {"type": "no.target"}}]}
    result, _ = workout.compile_workout(spec)
    # the swimming sportTypeId quirk: 4, NOT 3
    assert result["payload"]["sportType"]["sportTypeId"] == 4
    assert result["payload"]["sportType"]["sportTypeKey"] == "swimming"
    step = result["payload"]["workoutSegments"][0]["workoutSteps"][0]
    assert step["strokeType"]["strokeTypeId"] == 0


def test_compile_raw_multisport_path():
    result, _ = workout.compile_workout(MULTISPORT)
    assert result["sport_path"] == "raw"
    # raw sports never use the typed upload model
    assert result["used_typed_model"] is False
    payload = result["payload"]
    assert payload["sportType"]["sportTypeId"] == 5
    assert payload["sportType"]["sportTypeKey"] == "multi_sport"
    assert "workoutSegments" in payload and "estimatedDurationInSecs" in payload


def test_compile_raw_fitness_equipment_path():
    result, _ = workout.compile_workout(FITNESS_EQUIPMENT)
    assert result["sport_path"] == "raw"
    assert result["used_typed_model"] is False
    assert result["payload"]["sportType"]["sportTypeId"] == 6


def test_auto_name_and_test_prefix():
    spec = {"sport": "running", "is_test_artifact": True,
            "steps": [{"type": "interval", "end": {"type": "time", "value": 60},
                       "target": {"type": "no.target"}}]}
    result, warnings = workout.compile_workout(spec)
    assert result["name"].startswith("[COACH-TEST]")
    assert any("auto-named" in w for w in warnings)


def test_compile_unknown_sport_rejected():
    with pytest.raises(errors.BadInputError):
        workout.compile_workout({"sport": "kayaking", "steps": [
            {"type": "interval", "end": {"type": "time", "value": 60}}]})


def test_compile_empty_steps_rejected():
    with pytest.raises(errors.BadInputError):
        workout.compile_workout({"sport": "running", "steps": []})


def test_compile_unknown_step_type_rejected():
    with pytest.raises(step_builders.StepBuildError):
        workout.compile_workout({"sport": "running", "steps": [
            {"type": "sprintz", "end": {"type": "time", "value": 60}}]})


def test_compile_repeat_without_children_rejected():
    with pytest.raises(step_builders.StepBuildError):
        workout.compile_workout({"sport": "running", "steps": [
            {"type": "repeat", "iterations": 4, "children": []}]})


# ------------------------------ validate / lint ------------------------- #


def test_validate_running_intervals_ok(tmp_path):
    spec_path = _write(tmp_path, "run.json", RUN_INTERVALS)
    env = workout.cmd_validate(_args(spec=spec_path))
    assert env["ok"] is True
    assert env["data"]["valid"] is True
    assert env["data"]["errors"] == []
    if HAVE_PYDANTIC:
        assert env["data"]["pydantic_validated"] is True


def test_validate_cycling_and_raw_ok(tmp_path):
    for name, spec in (("cyc.json", CYCLING_POWER), ("ms.json", MULTISPORT),
                       ("fe.json", FITNESS_EQUIPMENT)):
        env = workout.cmd_validate(_args(spec=_write(tmp_path, name, spec)))
        assert env["data"]["valid"] is True, (name, env["data"]["errors"])


def test_lint_rejects_empty_name(tmp_path):
    spec = {"name": "   ", "sport": "running",
            "steps": [{"type": "interval", "end": {"type": "time", "value": 60},
                       "target": {"type": "no.target"}}]}
    # empty name auto-fills, so to truly test empty-name lint we bypass build
    result, _ = workout.compile_workout(
        {"sport": "running", "steps": [{"type": "interval", "end": {"type": "time", "value": 60}}]})
    result["payload"]["workoutName"] = "   "
    errs, _ = workout.lint_payload(result)
    assert any("workoutName is empty" in e for e in errs)


def test_lint_rejects_name_too_long(tmp_path):
    long_name = "X" * (workout.MAX_NAME_LEN + 5)
    spec = {"name": long_name, "sport": "running",
            "steps": [{"type": "interval", "end": {"type": "time", "value": 60},
                       "target": {"type": "no.target"}}]}
    env = workout.cmd_validate(_args(spec=_write(tmp_path, "long.json", spec)))
    assert env["data"]["valid"] is False
    assert any("exceeds Garmin limit" in e for e in env["data"]["errors"])


def test_lint_rejects_bad_step_order():
    result, _ = workout.compile_workout(RUN_INTERVALS)
    # corrupt a stepOrder to break contiguity
    result["payload"]["workoutSegments"][0]["workoutSteps"][0]["stepOrder"] = 99
    errs, _ = workout.lint_payload(result)
    assert any("not contiguous" in e for e in errs)


def test_lint_rejects_duration_mismatch():
    result, _ = workout.compile_workout(RUN_INTERVALS)
    result["payload"]["estimatedDurationInSecs"] = 5
    errs, _ = workout.lint_payload(result)
    assert any("step durations" in e for e in errs)


def test_lint_rejects_out_of_bounds_target():
    result, _ = workout.compile_workout(RUN_INTERVALS)
    # push HR target far out of bounds
    warmup = result["payload"]["workoutSegments"][0]["workoutSteps"][0]
    warmup["targetType"] = dict(step_builders.TARGET_TYPE["heart.rate.zone"])
    warmup.pop("zoneNumber", None)
    warmup["targetValueOne"] = 400.0
    warmup["targetValueTwo"] = 450.0
    errs, _ = workout.lint_payload(result)
    assert any("out of sane bounds" in e for e in errs)


def test_lint_rejects_bad_repeat_iterations():
    result, _ = workout.compile_workout(RUN_INTERVALS)
    result["payload"]["workoutSegments"][0]["workoutSteps"][1]["numberOfIterations"] = 0
    errs, _ = workout.lint_payload(result)
    assert any("iterations invalid" in e for e in errs)


def test_validate_unknown_target_warns_but_degrades(tmp_path):
    spec = {"name": "weird", "sport": "running",
            "steps": [{"type": "interval", "end": {"type": "time", "value": 600},
                       "target": {"type": "lactate-o-meter"}}]}
    env = workout.cmd_validate(_args(spec=_write(tmp_path, "weird.json", spec)))
    # unknown target degrades to no.target (still valid) but warns
    assert env["data"]["valid"] is True
    assert any("unknown target type" in w for w in env["warnings"])


def test_validate_malformed_json_errors(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(errors.InvalidFileError):
        workout.cmd_validate(_args(spec=str(p)))


# ------------------------------- save draft ----------------------------- #


def test_build_save_draft(_mem, tmp_path):
    spec_path = _write(tmp_path, "run.json", RUN_INTERVALS)
    env = workout.cmd_build(_args(spec=spec_path, save=True, plan="plan_demo"))
    assert env["ok"] is True
    saved = env["data"]["saved_draft_path"]
    assert saved is not None
    obj = json.loads(Path(saved).read_text())
    assert obj["approval_status"] == "draft"
    assert obj["garmin_workout_id"] is None
    assert obj["garmin_scheduled_workout_id"] is None
    assert obj["plan_id"] == "plan_demo"
    assert obj["produced_by"] == "garmin-workout-builder"
    assert obj["payload"]["workoutName"] == "W06 Tue - 4x800m Threshold"
    # filed under plans/<plan_id>/workouts/
    assert "/plans/plan_demo/workouts/" in saved


def test_build_save_draft_unassigned_plan(_mem, tmp_path):
    spec = dict(RUN_INTERVALS)
    spec.pop("plan_id", None)
    spec_path = _write(tmp_path, "run2.json", spec)
    env = workout.cmd_build(_args(spec=spec_path, save=True, plan=None))
    assert any("unassigned" in w for w in env["warnings"])
    assert "/plans/unassigned/workouts/" in env["data"]["saved_draft_path"]


# --------------------------- dispatcher safety -------------------------- #


def test_deferred_write_subcommands_refused():
    # SP-C made upload/get/list/delete live; SP-D made schedule list/add/remove
    # live; SP-F made apply-window live; only `download` remains deferred.
    for sub in ("download",):
        args = SimpleNamespace(subcommand=sub, _handler=None,
                               account="default", retries=2)
        with pytest.raises(errors.BadInputError) as exc:
            workout._dispatch(args)
        assert "deferred" in str(exc.value)


def test_schedule_bare_requires_subcommand():
    # `workout schedule` with no schedule subcommand asks for list|add|remove
    # (it is no longer a deferred stub).
    args = SimpleNamespace(subcommand="schedule", _handler=None,
                           account="default", retries=2)
    with pytest.raises(errors.BadInputError) as exc:
        workout._dispatch(args)
    assert "list | add | remove" in str(exc.value)


def test_dispatch_requires_subcommand():
    args = SimpleNamespace(subcommand=None, _handler=None, account="default", retries=2)
    with pytest.raises(errors.BadInputError):
        workout._dispatch(args)


# --------------------------- typed round-trip --------------------------- #


@pytest.mark.skipif(not HAVE_PYDANTIC, reason="pydantic not installed")
def test_typed_model_roundtrip_matches_library():
    """The compiled running payload must reconstruct the typed RunningWorkout."""
    from garminconnect.workout import RunningWorkout

    result, _ = workout.compile_workout(RUN_INTERVALS)
    model = RunningWorkout(**result["payload"])
    rebuilt = model.to_dict()
    assert rebuilt["sportType"]["sportTypeId"] == 1
    assert rebuilt["workoutSegments"][0]["workoutSteps"][1]["numberOfIterations"] == 4
    # the extra target value fields survive the typed round-trip (extra=allow)
    child = rebuilt["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
    assert child["targetValueOne"] == 3.4

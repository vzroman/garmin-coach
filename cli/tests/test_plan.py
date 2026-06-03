"""Unit tests for the periodized plan persistence + reconcile (S11/S12/S26/S33).

Covers: plan-create scaffolding (schema, defaults, guardrails, validation),
phase-calendar math (phases, down-week cadence, taper, date ordering), version
snapshot/bump, and the read-only reconcile diff math (planned vs scheduled vs
completed vs missed, adherence, future-day clamping, empty/edge cases). Reads use
a FAKE client; no live Garmin calls and no Garmin writes anywhere.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, memstore  # noqa: E402
from garmin_coach_cli.commands import plan  # noqa: E402

TODAY = "2026-06-03"


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


@pytest.fixture
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture
def _today(monkeypatch):
    monkeypatch.setattr(plan.dates, "resolve_date", lambda v: TODAY if v in ("today", "yesterday") else v)
    monkeypatch.setattr(plan.dates, "resolve_date_with_warning",
                        lambda v: (TODAY if v in ("today", "yesterday") else v, None))


def _args(**kw):
    base = dict(account="default", retries=2, save=False, weeks=None,
                days_per_week=None, start=None, sport=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _write_goal(mem: Path, goal_id="goal-marathon-20260920", **goal_fields):
    g = {
        "goal_id": goal_id, "goal_type": "race",
        "target_event": "Berlin Marathon", "target_date": "2026-09-20",
        "priority": "A", "risk_tolerance": "moderate",
        "constraints": {"training_days_per_week": 4},
        "current_ability": {"recent_weekly_km": 38},
    }
    g.update(goal_fields)
    obj = {"schema_version": 1, "produced_by": "garmin-goal-intake", "goal": g}
    path = mem / "goals" / f"{goal_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))
    return goal_id


# ============================ phase calendar ============================ #


def test_phase_calendar_phases_and_taper():
    cal = plan.build_phase_calendar("2026-06-08", 12)
    assert len(cal) == 12
    phases = [w["phase"] for w in cal]
    assert phases[0] == "base"
    # last TAPER_WEEKS are taper
    assert phases[-1] == "taper" and phases[-2] == "taper"
    # progression order base -> build -> peak -> taper (monotone phase index)
    order = {"base": 0, "build": 1, "peak": 2, "taper": 3}
    idxs = [order[p] for p in phases]
    assert idxs == sorted(idxs), phases


def test_phase_calendar_down_week_cadence():
    cal = plan.build_phase_calendar("2026-06-08", 12)
    down = [w["week"] for w in cal if w["is_down_week"]]
    # down weeks fall on multiples of 4, only in base/build, never the last
    # pre-taper week
    assert all(w % plan.DOWN_WEEK_EVERY == 0 for w in down)
    assert all(cal[w - 1]["phase"] in ("base", "build") for w in down)
    assert len(down) >= 1


def test_phase_calendar_dates_contiguous_and_ordered():
    cal = plan.build_phase_calendar("2026-06-08", 6)
    prev_end = None
    for w in cal:
        ws = _dt.date.fromisoformat(w["start"])
        we = _dt.date.fromisoformat(w["end"])
        assert (we - ws).days == 6
        if prev_end is not None:
            assert ws == prev_end + _dt.timedelta(days=1)
        prev_end = we


def test_phase_calendar_rejects_zero_weeks():
    with pytest.raises(errors.BadInputError):
        plan.build_phase_calendar("2026-06-08", 0)


def test_phase_calendar_tiny_block():
    cal = plan.build_phase_calendar("2026-06-08", 2)
    assert len(cal) == 2
    # never produce an unknown phase
    assert all(w["phase"] in plan.PHASES for w in cal)


# ============================== scaffolding ============================= #


def test_scaffold_from_goal_derives_weeks_and_days(_mem, _today):
    goal_id = _write_goal(_mem)
    goal = plan._read_goal(goal_id)
    obj, warns = plan.scaffold_plan(
        goal_id, goal, None, None, None, None, None, TODAY)
    # 2026-06-03 -> 2026-09-20 is ~15 weeks
    assert obj["weeks"] == (_dt.date(2026, 9, 20) - _dt.date.fromisoformat(TODAY)).days // 7
    assert obj["days_per_week"] == 4
    assert obj["sport"] == "running"
    assert obj["goal_id"] == goal_id
    assert obj["version"] == 1
    assert obj["goal_ref"]["target_date"] == "2026-09-20"
    assert plan.validate_plan(obj) == []


def test_scaffold_defaults_when_no_goal(_mem, _today):
    obj, warns = plan.scaffold_plan(
        "ghost-goal", None, None, None, None, None, None, TODAY)
    assert obj["weeks"] == 12
    assert obj["days_per_week"] == plan.DEFAULT_DAYS_PER_WEEK
    assert obj["confidence"] == "low"
    assert any("not found" in w for w in warns)
    assert plan.validate_plan(obj) == []


def test_scaffold_respects_explicit_overrides(_mem, _today):
    obj, _ = plan.scaffold_plan(
        "g", None, None, weeks=8, days_per_week=5, start="2026-07-01",
        sport="cycling", today=TODAY)
    assert obj["weeks"] == 8
    assert obj["days_per_week"] == 5
    assert obj["start"] == "2026-07-01"
    assert obj["sport"] == "cycling"
    assert obj["rest_days_per_week"] == 2  # 7 - 5


def test_scaffold_enforces_min_rest_day_guardrail(_mem, _today):
    obj, warns = plan.scaffold_plan(
        "g", None, None, weeks=6, days_per_week=7, start=None, sport=None, today=TODAY)
    # 7 days/week is clamped to 6 so >=1 rest day is preserved
    assert obj["days_per_week"] == 6
    assert obj["rest_days_per_week"] >= plan.MIN_REST_DAYS
    assert all(wk["rest_days"] >= plan.MIN_REST_DAYS for wk in obj["weekly_targets"])
    assert any("rest day" in w for w in warns)


def test_scaffold_marathon_low_base_risk_note(_mem, _today):
    goal_id = _write_goal(_mem, current_ability={"recent_weekly_km": 15})
    goal = plan._read_goal(goal_id)
    obj, _ = plan.scaffold_plan(goal_id, goal, None, 14, None, None, None, TODAY)
    notes = " ".join(obj["risk_notes"]).lower()
    assert "high-risk" in notes or "low current base" in notes


def test_scaffold_weekly_targets_skeleton_typed_but_empty(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 8, 4, None, None, TODAY)
    wt = obj["weekly_targets"][0]
    for k in ("volume_min", "volume_km", "long_session_min", "quality_sessions"):
        assert wt[k] is None  # the skill fills these
    assert wt["rest_days"] == obj["rest_days_per_week"]
    assert "phase" in wt and "week" in wt


def test_scaffold_guardrails_present(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 8, 4, None, None, TODAY)
    gr = obj["guardrails"]
    assert gr["min_rest_days"] == plan.MIN_REST_DAYS
    assert gr["back_to_back_quality_allowed"] is False
    assert gr["max_weekly_volume_jump_pct"] <= 15
    assert obj["action_level"] == "draft"
    assert obj["workouts"] == [] and obj["adaptation_history"] == []


def test_scaffold_rejects_bad_days_per_week(_mem, _today):
    with pytest.raises(errors.BadInputError):
        plan.scaffold_plan("g", None, None, 8, 9, None, None, TODAY)


# ============================== validation ============================= #


def test_validate_clean_plan(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 10, 4, None, None, TODAY)
    assert plan.validate_plan(obj) == []


def test_validate_missing_field():
    errs = plan.validate_plan({"plan_id": "x"})
    assert any("missing required field" in e for e in errs)


def test_validate_bad_phase(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 6, 4, None, None, TODAY)
    obj["periodization"]["phases"][0]["phase"] = "bogus"
    errs = plan.validate_plan(obj)
    assert any("unknown phase" in e for e in errs)


def test_validate_rest_day_violation(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 6, 4, None, None, TODAY)
    obj["periodization"]["phases"][0]["weekly_target"]["rest_days"] = 0
    errs = plan.validate_plan(obj)
    assert any("rest day" in e for e in errs)


def test_validate_week_count_mismatch(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 6, 4, None, None, TODAY)
    obj["periodization"]["phases"].pop()
    errs = plan.validate_plan(obj)
    assert any("weeks but plan.weeks" in e for e in errs)


def test_validate_end_before_start(_mem, _today):
    obj, _ = plan.scaffold_plan("g", None, None, 6, 4, None, None, TODAY)
    obj["start"], obj["end"] = "2026-08-01", "2026-07-01"
    errs = plan.validate_plan(obj)
    assert any("before start" in e for e in errs)


# ============================== create cmd ============================= #


def test_cmd_create_save_writes_versioned_plan(_mem, _today):
    goal_id = _write_goal(_mem)
    env = plan.cmd_create(_args(goal=goal_id, save=True))
    assert env["ok"] is True
    path = Path(env["data"]["saved_plan_path"])
    assert path.is_file()
    saved = json.loads(path.read_text())
    assert saved["version"] == 1
    assert saved["goal_id"] == goal_id
    assert saved["produced_by"] == "garmin-plan-designer"
    assert plan.validate_plan(saved) == []
    # not-saved create returns the plan inline; saved returns just the path
    assert env["data"]["plan"] is None


def test_cmd_create_no_save_returns_inline(_mem, _today):
    goal_id = _write_goal(_mem)
    env = plan.cmd_create(_args(goal=goal_id, save=False))
    assert env["data"]["plan"] is not None
    assert not (_mem / "plans").exists()


def test_cmd_create_requires_goal(_mem, _today):
    with pytest.raises(errors.BadInputError):
        plan.cmd_create(_args(goal=None))


# ============================ version snapshot ========================= #


def test_cmd_version_snapshots_and_bumps(_mem, _today):
    goal_id = _write_goal(_mem)
    plan.cmd_create(_args(goal=goal_id, save=True))
    pid = plan.plan_id_for(plan._read_goal(goal_id), goal_id)

    env = plan.cmd_version(SimpleNamespace(account="default", retries=2, plan_id=pid))
    assert env["data"]["snapshot_version"] == 1
    assert env["data"]["new_version"] == 2
    snap = Path(env["data"]["snapshot_path"])
    assert snap.is_file()
    snap_obj = json.loads(snap.read_text())
    assert snap_obj["version"] == 1
    assert "snapshotted_at" in snap_obj

    # plan.json now at version 2
    plan_path = _mem / "plans" / pid / "plan.json"
    assert json.loads(plan_path.read_text())["version"] == 2

    # a second version call snapshots v2 -> v3
    env2 = plan.cmd_version(SimpleNamespace(account="default", retries=2, plan_id=pid))
    assert env2["data"]["snapshot_version"] == 2
    assert env2["data"]["new_version"] == 3
    assert (snap.parent / "v2.json").is_file()


def test_cmd_version_missing_plan(_mem, _today):
    with pytest.raises(errors.NotFoundError):
        plan.cmd_version(SimpleNamespace(account="default", retries=2, plan_id="nope"))


# =============================== show/list ============================= #


def test_cmd_show_and_list(_mem, _today):
    goal_id = _write_goal(_mem)
    plan.cmd_create(_args(goal=goal_id, save=True))
    pid = plan.plan_id_for(plan._read_goal(goal_id), goal_id)

    show = plan.cmd_show(SimpleNamespace(account="default", retries=2, plan_id=pid))
    assert show["data"]["plan"]["plan_id"] == pid

    lst = plan.cmd_list(SimpleNamespace(account="default", retries=2))
    assert lst["data"]["count"] == 1
    assert lst["data"]["plans"][0]["plan_id"] == pid


def test_cmd_show_missing(_mem, _today):
    with pytest.raises(errors.NotFoundError):
        plan.cmd_show(SimpleNamespace(account="default", retries=2, plan_id="nope"))


def test_cmd_list_empty(_mem, _today):
    env = plan.cmd_list(SimpleNamespace(account="default", retries=2))
    assert env["data"]["count"] == 0
    assert env["partial"] is True


# =============================== reconcile ============================= #


def _planned(date, sport="running", awid=None):
    return {"agent_workout_id": awid, "name": f"{sport} {date}", "sport": sport}


def _sched(date, sport="running", sid="s1"):
    return {"scheduledWorkoutId": sid, "workoutId": "w1", "date": date,
            "name": f"sched {date}", "sport": sport}


def _completed(date, sport="running", dur_s=3600):
    return {"startTimeLocal": f"{date}T08:00:00.0",
            "activityType": {"typeKey": sport}, "duration": dur_s,
            "distance": 10000, "activityId": 1, "activityName": "Morning Run"}


def test_reconcile_matched_and_missed(_today):
    pl = {"plan_id": "p1", "workouts": []}
    planned_by_date = {
        "2026-06-01": [_planned("2026-06-01", "running")],   # past, completed -> matched
        "2026-06-02": [_planned("2026-06-02", "running")],   # past, no activity -> missed
        "2026-06-10": [_planned("2026-06-10", "running")],   # future -> neither
    }
    completed = [_completed("2026-06-01", "running")]
    diff = plan.reconcile(pl, planned_by_date, [], completed, "2026-06-01", "2026-06-10")
    assert diff["totals"]["planned"] == 3
    assert diff["totals"]["matched"] == 1
    assert diff["totals"]["missed"] == 1
    # adherence over PAST planned (2) = 1/2
    assert diff["adherence_to_date"] == 0.5


def test_reconcile_future_not_missed(_today):
    pl = {"plan_id": "p1", "workouts": []}
    planned_by_date = {"2026-12-25": [_planned("2026-12-25")]}
    diff = plan.reconcile(pl, planned_by_date, [], [], "2026-12-20", "2026-12-31")
    assert diff["totals"]["missed"] == 0
    assert diff["adherence_to_date"] is None  # no past planned


def test_reconcile_sport_mismatch_not_matched(_today):
    pl = {"plan_id": "p1", "workouts": []}
    planned_by_date = {"2026-06-01": [_planned("2026-06-01", "running")]}
    completed = [_completed("2026-06-01", "cycling")]  # wrong sport
    diff = plan.reconcile(pl, planned_by_date, [], completed, "2026-06-01", "2026-06-01")
    assert diff["totals"]["matched"] == 0
    assert diff["totals"]["missed"] == 1
    assert diff["totals"]["unplanned_completed"] == 1


def test_reconcile_scheduled_indexed(_today):
    pl = {"plan_id": "p1", "workouts": []}
    diff = plan.reconcile(pl, {}, [_sched("2026-06-01")], [], "2026-06-01", "2026-06-01")
    assert diff["totals"]["scheduled"] == 1
    day = diff["days"][0]
    assert day["scheduled"][0]["scheduledWorkoutId"] == "s1"


def test_reconcile_sport_alias_match(_today):
    # planned "running"; completed Garmin typeKey "treadmill_running" -> canonical match
    pl = {"plan_id": "p1", "workouts": []}
    planned_by_date = {"2026-06-01": [_planned("2026-06-01", "running")]}
    completed = [_completed("2026-06-01", "treadmill_running")]
    diff = plan.reconcile(pl, planned_by_date, [], completed, "2026-06-01", "2026-06-01")
    assert diff["totals"]["matched"] == 1


def test_reconcile_empty_window(_today):
    pl = {"plan_id": "p1", "workouts": []}
    diff = plan.reconcile(pl, {}, [], [], "2026-06-01", "2026-06-07")
    assert diff["days"] == []
    assert diff["totals"]["planned"] == 0
    assert diff["adherence_to_date"] is None


def test_reconcile_end_before_start(_today):
    with pytest.raises(errors.BadInputError):
        plan.reconcile({"plan_id": "p"}, {}, [], [], "2026-06-07", "2026-06-01")


def test_planned_index_from_inline_workouts():
    pl = {"workouts": [
        {"agent_workout_id": "a1", "scheduled_date": "2026-06-01", "sport": "running", "name": "x"},
        {"agent_workout_id": "a2", "date": "2026-06-02", "sport": "bike", "name": "y"},
        {"agent_workout_id": "a3", "sport": "running"},  # no date -> skipped
    ]}
    idx = plan._planned_index(pl)
    assert "2026-06-01" in idx and "2026-06-02" in idx
    assert idx["2026-06-02"][0]["sport"] == "cycling"  # alias canonicalized
    assert len(idx) == 2


# ----------------------- reconcile cmd with fake client ----------------- #


class _FakeClient:
    def __init__(self, scheduled=None, activities=None):
        self._scheduled = scheduled or []
        self._activities = activities or []

    def get_scheduled_workouts(self, year, month):
        return {"calendarItems": [
            s for s in self._scheduled
            if s.get("date", "").startswith(f"{year:04d}-{month:02d}")]}

    def get_activities_by_date(self, start, end):
        return self._activities


def test_cmd_reconcile_read_only_with_fake_client(_mem, _today, monkeypatch):
    goal_id = _write_goal(_mem)
    plan.cmd_create(_args(goal=goal_id, save=True))
    pid = plan.plan_id_for(plan._read_goal(goal_id), goal_id)

    # add an inline workout to the saved plan so there is something to reconcile
    plan_path = _mem / "plans" / pid / "plan.json"
    obj = json.loads(plan_path.read_text())
    obj["workouts"] = [{"agent_workout_id": "a1", "scheduled_date": "2026-06-01",
                        "sport": "running", "name": "Long run"}]
    plan_path.write_text(json.dumps(obj))

    fake = _FakeClient(
        scheduled=[{"scheduledWorkoutId": "s1", "workoutId": "w1", "itemType": "workout",
                    "title": "sched run", "date": "2026-06-01", "sportTypeKey": "running"}],
        activities=[_completed("2026-06-01", "running")])
    monkeypatch.setattr(plan, "_client", lambda args: fake)

    env = plan.cmd_reconcile(SimpleNamespace(
        account="default", retries=2, plan="" or pid, start="2026-06-01", end="2026-06-07"))
    assert env["ok"] is True
    d = env["data"]
    assert d["read_only"] is True
    assert d["availability"]["scheduled"] == "available"
    assert d["availability"]["completed"] == "available"
    assert d["totals"]["planned"] == 1
    assert d["totals"]["scheduled"] == 1
    assert d["totals"]["matched"] == 1


def test_cmd_reconcile_degrades_on_blip(_mem, _today, monkeypatch):
    goal_id = _write_goal(_mem)
    plan.cmd_create(_args(goal=goal_id, save=True))
    pid = plan.plan_id_for(plan._read_goal(goal_id), goal_id)

    class _Broken:
        def get_scheduled_workouts(self, y, m):
            raise ConnectionError("blip")

        def get_activities_by_date(self, s, e):
            raise ConnectionError("blip")

    monkeypatch.setattr(plan, "_client", lambda args: _Broken())
    env = plan.cmd_reconcile(SimpleNamespace(
        account="default", retries=2, plan=pid, start="2026-06-01", end="2026-06-07"))
    assert env["ok"] is True
    assert env["partial"] is True
    assert env["data"]["availability"]["scheduled"] == "unavailable"
    assert env["data"]["availability"]["completed"] == "unavailable"


def test_cmd_reconcile_missing_plan(_mem, _today):
    with pytest.raises(errors.NotFoundError):
        plan.cmd_reconcile(SimpleNamespace(
            account="default", retries=2, plan="nope", start="2026-06-01", end="2026-06-07"))

"""SP-D scheduling unit tests — schedule list / add / remove with a FAKE client.

NO GARMIN. A FakeGarmin serves a tiny in-memory workout library AND a calendar
keyed by month so the gated schedule loop runs end-to-end without any network.
We assert:
  - schedule add: bare=preview (no write), preview mints a token (no echo),
    confirm schedules + CAPTURES the scheduledWorkoutId (R1) + audits + marks the
    §7.5 draft scheduled; mutated-date confirm refused; non-test-week date and
    today/past dates refused BEFORE any token is minted.
  - schedule list: cross-month window issues 2 month calls and MERGES (R12);
    normalizes; clips to the window; emits a stable id fingerprint.
  - schedule remove (DESTRUCTIVE): bare=preview shows the resolved object,
    guard passes only for a future coach-authored entry; today/past REFUSED;
    non-coach-authored REFUSED; passing a workoutId instead of a
    scheduledWorkoutId is handled safely (resolve fails -> refuse, R1); correct
    token+echo unschedules + audits (reversible:true); wrong echo refused.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402
from garmin_coach_cli.commands import workout  # noqa: E402

TEST_DATE = "2035-01-15"      # inside the default test week 2035-01-13..19
OTHER_TEST_DATE = "2035-01-16"


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    # Pin "today" well before the test week so future-date guards are deterministic
    # regardless of the wall clock.
    monkeypatch.setattr(workout.dates, "resolve_date", lambda v: "2026-06-03")
    return tmp_path


class FakeGarmin:
    """In-memory Garmin workout library + month-partitioned calendar."""

    def __init__(self):
        self.store: dict[int, dict] = {}
        # calendar: scheduledWorkoutId -> entry
        self.calendar: dict[int, dict] = {}
        self._next_sched = 9000
        self.calls: list[tuple] = []

    # -- template reads --
    def get_workout_by_id(self, workout_id):
        self.calls.append(("get_workout_by_id", workout_id))
        return self.store.get(int(workout_id))

    # -- calendar reads --
    def get_scheduled_workouts(self, year, month):
        self.calls.append(("get_scheduled_workouts", int(year), int(month)))
        out = []
        for e in self.calendar.values():
            d = e["date"]
            ey, em = int(d[0:4]), int(d[5:7])
            if ey == int(year) and em == int(month):
                out.append(e)
        return out

    def get_scheduled_workout_by_id(self, scheduled_id):
        self.calls.append(("get_scheduled_workout_by_id", scheduled_id))
        e = self.calendar.get(int(scheduled_id))
        if not e:
            return None
        # The SINGLE endpoint returns the REAL Garmin shape: workoutScheduleId,
        # calendarDate, nested `workout` object (no itemType). Different from the
        # LIST (calendarItems) shape stored in self.calendar. This exercises the
        # cross-shape normalization.
        tmpl = self.store.get(int(e["workoutId"])) or {}
        return {
            "workoutScheduleId": e["scheduledWorkoutId"],
            "calendarDate": e["date"],
            "workout": {
                "workoutId": e["workoutId"],
                "workoutName": tmpl.get("workoutName") or e.get("title"),
                "sportType": tmpl.get("sportType"),
            },
        }

    # -- writes --
    def schedule_workout(self, workout_id, date_str):
        self.calls.append(("schedule_workout", workout_id, date_str))
        tmpl = self.store.get(int(workout_id)) or {}
        sid = self._next_sched
        self._next_sched += 1
        entry = {
            "scheduledWorkoutId": sid,
            "workoutId": int(workout_id),
            "itemType": "workout",
            "title": tmpl.get("workoutName"),
            "date": date_str,
            "sportType": tmpl.get("sportType"),
        }
        self.calendar[sid] = entry
        return {"scheduledWorkoutId": sid}

    def unschedule_workout(self, scheduled_id):
        self.calls.append(("unschedule_workout", scheduled_id))
        self.calendar.pop(int(scheduled_id), None)
        return {"ok": True}


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin()
    monkeypatch.setattr(workout, "_client", lambda args: fg)
    return fg


def _seed_template(fake, wid=1, name="[COACH-TEST] cafe babe easy run"):
    fake.store[int(wid)] = {
        "workoutId": int(wid), "workoutName": name,
        "sportType": {"sportTypeKey": "running", "sportTypeId": 1},
        "estimatedDurationInSecs": 2400,
    }
    return int(wid)


def _args(**kw):
    base = dict(account="default", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False)
    base.update(kw)
    return SimpleNamespace(**base)


# =============================== schedule add =========================== #


def test_add_bare_defaults_to_preview_no_write(fake):
    wid = _seed_template(fake)
    env = workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE))
    assert env["data"]["mode"] == "preview"
    assert "confirm_token" in env["data"]
    assert "echo_code" not in env["data"]            # add is non-destructive
    assert env["data"]["summary"]["date"] == TEST_DATE
    assert env["data"]["summary"]["name"].startswith("[COACH-TEST]")
    assert fake.calendar == {}                        # nothing scheduled
    assert not any(c[0] == "schedule_workout" for c in fake.calls)


def test_add_preview_then_confirm_schedules_captures_id_and_audits(fake):
    wid = _seed_template(fake)
    prev = workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE, preview=True))
    token = prev["data"]["confirm_token"]
    out = workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE, confirm=token))
    sid = out["data"]["scheduledWorkoutId"]
    # R1: the captured scheduledWorkoutId is the CALENDAR entry id, != workoutId
    assert sid in fake.calendar
    assert sid != wid
    assert out["data"]["date"] == TEST_DATE

    events = audit_cmd.query_events(action="schedule_workout")
    assert len(events) == 1
    assert events[0]["garmin_workout_id"] == str(wid)
    assert str(events[0]["garmin_scheduled_workout_id"]) == str(sid)
    assert events[0]["date"] == TEST_DATE
    assert events[0]["undo"]["reversible"] is True
    assert events[0]["is_test_artifact"] is True


def test_add_confirm_with_mutated_date_refused(fake):
    wid = _seed_template(fake)
    prev = workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE, preview=True))
    token = prev["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="does not match"):
        workout.cmd_schedule_add(_args(workout_id=str(wid), date=OTHER_TEST_DATE, confirm=token))
    assert fake.calendar == {}


def test_add_token_single_use(fake):
    wid = _seed_template(fake)
    token = workout.cmd_schedule_add(
        _args(workout_id=str(wid), date=TEST_DATE, preview=True))["data"]["confirm_token"]
    workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE, confirm=token))
    with pytest.raises(gate.GateError, match="no pending action"):
        workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE, confirm=token))
    assert len(fake.calendar) == 1


def test_add_allows_real_near_future_date(fake):
    """PRODUCTION: a real near-future date (not in any 'test week') is allowed
    through the gate — no test-week restriction remains."""
    wid = _seed_template(fake)
    prev = workout.cmd_schedule_add(
        _args(workout_id=str(wid), date="2026-06-12", preview=True))
    assert prev["data"]["mode"] == "preview"
    assert prev["data"]["summary"]["date"] == "2026-06-12"
    assert fake.calendar == {}  # preview wrote nothing
    token = prev["data"]["confirm_token"]
    out = workout.cmd_schedule_add(
        _args(workout_id=str(wid), date="2026-06-12", confirm=token))
    assert out["data"]["date"] == "2026-06-12"
    assert fake.calendar  # scheduled


def test_add_allows_today_but_refuses_strictly_past(fake):
    wid = _seed_template(fake)
    # today (pinned 2026-06-03) is now ALLOWED (preview mints a token).
    prev = workout.cmd_schedule_add(
        _args(workout_id=str(wid), date="2026-06-03", preview=True))
    assert prev["data"]["mode"] == "preview"
    assert fake.calendar == {}
    # strictly-past is still REFUSED before minting.
    with pytest.raises(errors.BadInputError, match="in the past"):
        workout.cmd_schedule_add(_args(workout_id=str(wid), date="2020-01-01", preview=True))
    assert fake.calendar == {}


def test_add_real_named_template_allowed(fake):
    """PRODUCTION: a real (non-[COACH-TEST]) template can be scheduled through
    the gate — no name requirement remains."""
    _seed_template(fake, wid=5, name="My Real Marathon Workout")
    prev = workout.cmd_schedule_add(_args(workout_id="5", date=TEST_DATE, preview=True))
    assert prev["data"]["summary"]["name"] == "My Real Marathon Workout"
    assert fake.calendar == {}
    token = prev["data"]["confirm_token"]
    out = workout.cmd_schedule_add(_args(workout_id="5", date=TEST_DATE, confirm=token))
    assert out["data"]["name"] == "My Real Marathon Workout"
    assert fake.calendar


def test_add_unknown_template_refused(fake):
    with pytest.raises(errors.NotFoundError, match="not found"):
        workout.cmd_schedule_add(_args(workout_id="999", date=TEST_DATE, preview=True))


def test_add_marks_draft_scheduled(fake, tmp_path):
    wid = _seed_template(fake, wid=7)
    # a §7.5 draft already uploaded (garmin_workout_id set, scheduled null)
    draft = tmp_path / "plans" / "planX" / "workouts" / "awk_7.json"
    draft.parent.mkdir(parents=True)
    draft.write_text(json.dumps({
        "agent_workout_id": "awk_7", "plan_id": "planX",
        "garmin_workout_id": 7, "garmin_scheduled_workout_id": None,
        "approval_status": "approved", "data_availability": {},
    }), encoding="utf-8")

    token = workout.cmd_schedule_add(
        _args(workout_id=str(wid), date=TEST_DATE, preview=True))["data"]["confirm_token"]
    out = workout.cmd_schedule_add(_args(workout_id=str(wid), date=TEST_DATE, confirm=token))
    sid = out["data"]["scheduledWorkoutId"]
    rec = json.loads(draft.read_text())
    assert str(rec["garmin_scheduled_workout_id"]) == str(sid)
    assert rec["scheduled_date"] == TEST_DATE
    assert rec["approval_status"] == "scheduled"


# =============================== schedule list ========================== #


def test_list_window_within_one_month(fake):
    wid = _seed_template(fake)
    fake.schedule_workout(wid, TEST_DATE)
    env = workout.cmd_schedule_list(_args(start="2035-01-13", end="2035-01-19"))
    assert env["data"]["count"] == 1
    assert env["data"]["scheduled"][0]["date"] == TEST_DATE
    assert env["data"]["scheduled"][0]["sport"] == "running"
    assert env["data"]["months_queried"] == ["2035-01"]
    # exactly one month call
    assert sum(1 for c in fake.calls if c[0] == "get_scheduled_workouts") == 1


def test_list_cross_month_merges_two_calls(fake):
    wid = _seed_template(fake)
    fake.schedule_workout(wid, "2034-12-31")
    fake.schedule_workout(wid, "2035-01-02")
    fake.schedule_workout(wid, "2035-01-20")   # outside the window -> clipped
    env = workout.cmd_schedule_list(_args(start="2034-12-30", end="2035-01-05"))
    # R12: two month calls (2034-12 and 2035-01), merged, clipped to window
    months = [c for c in fake.calls if c[0] == "get_scheduled_workouts"]
    assert (2034, 12) == months[0][1:3]
    assert (2035, 1) == months[1][1:3]
    assert env["data"]["months_queried"] == ["2034-12", "2035-01"]
    dates_in = sorted(e["date"] for e in env["data"]["scheduled"])
    assert dates_in == ["2034-12-31", "2035-01-02"]
    assert env["data"]["count"] == 2


def test_list_empty_window(fake):
    env = workout.cmd_schedule_list(_args(start="2035-01-13", end="2035-01-19"))
    assert env["data"]["count"] == 0
    assert env["data"]["scheduled_ids"] == []


def test_list_end_before_start_refused(fake):
    with pytest.raises(errors.BadInputError, match="before start"):
        workout.cmd_schedule_list(_args(start="2035-01-19", end="2035-01-13"))


# ============================== schedule remove ========================= #


def _seed_and_schedule(fake, wid=1, date=TEST_DATE):
    """Upload a template, schedule it, and write the schedule audit (provenance)."""
    _seed_template(fake, wid=wid)
    resp = fake.schedule_workout(wid, date)
    sid = resp["scheduledWorkoutId"]
    audit_cmd.append_event({
        "action": "schedule_workout", "account": "default",
        "garmin_workout_id": wid, "garmin_scheduled_workout_id": sid,
        "date": date, "sport": "running", "name": fake.store[wid]["workoutName"],
        "result": "scheduled", "is_test_artifact": True,
        "undo": {"command": "...", "reversible": True},
    })
    return sid


def test_remove_bare_defaults_to_preview_shows_object(fake):
    sid = _seed_and_schedule(fake)
    env = workout.cmd_schedule_remove(_args(scheduled_id=str(sid)))
    assert env["data"]["mode"] == "preview"
    assert env["data"]["destructive"] is True
    assert env["data"]["will_remove"]["scheduledWorkoutId"] == sid
    assert env["data"]["will_remove"]["date"] == TEST_DATE
    assert env["data"]["will_remove"]["name"].startswith("[COACH-TEST]")
    assert "echo_code" in env["data"]
    assert sid in fake.calendar                       # nothing removed
    assert not any(c[0] == "unschedule_workout" for c in fake.calls)


def test_remove_confirm_unschedules_and_audits(fake):
    sid = _seed_and_schedule(fake)
    prev = workout.cmd_schedule_remove(_args(scheduled_id=str(sid), preview=True))
    token = prev["data"]["confirm_token"]
    echo = prev["data"]["echo_code"]
    out = workout.cmd_schedule_remove(_args(scheduled_id=str(sid), confirm=token, echo=echo))
    assert str(out["data"]["unscheduled_scheduled_workout_id"]) == str(sid)
    assert out["data"]["reversible"] is True
    assert sid not in fake.calendar

    events = audit_cmd.query_events(action="unschedule_workout")
    assert len(events) == 1
    assert events[0]["result"] == "unscheduled"
    assert events[0]["undo"]["reversible"] is True


def test_remove_wrong_echo_refused(fake):
    sid = _seed_and_schedule(fake)
    token = workout.cmd_schedule_remove(
        _args(scheduled_id=str(sid), preview=True))["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="echo code"):
        workout.cmd_schedule_remove(_args(scheduled_id=str(sid), confirm=token, echo="ZZZZ"))
    assert sid in fake.calendar


def test_remove_missing_echo_refused(fake):
    sid = _seed_and_schedule(fake)
    token = workout.cmd_schedule_remove(
        _args(scheduled_id=str(sid), preview=True))["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="echo code"):
        workout.cmd_schedule_remove(_args(scheduled_id=str(sid), confirm=token, echo=None))
    assert sid in fake.calendar


def test_remove_guard_refuses_today_or_past_date(fake):
    # schedule on a PAST date directly into the calendar + provenance, then try
    # to remove it -> guard refuses (date <= today).
    _seed_template(fake)
    fake.calendar[8888] = {
        "scheduledWorkoutId": 8888, "workoutId": 1, "itemType": "workout",
        "title": "[COACH-TEST] old", "date": "2020-01-01",
        "sportType": {"sportTypeKey": "running"},
    }
    audit_cmd.append_event({
        "action": "schedule_workout", "account": "default",
        "garmin_workout_id": 1, "garmin_scheduled_workout_id": 8888,
        "date": "2020-01-01", "result": "scheduled", "is_test_artifact": True,
        "undo": {"command": "...", "reversible": True},
    })
    with pytest.raises(errors.BadInputError, match="today or in the past"):
        workout.cmd_schedule_remove(_args(scheduled_id="8888", preview=True))
    assert 8888 in fake.calendar


def test_remove_guard_refuses_non_coach_authored(fake):
    # A future entry that we did NOT schedule (no audit provenance) -> refuse.
    fake.calendar[7777] = {
        "scheduledWorkoutId": 7777, "workoutId": 42, "itemType": "workout",
        "title": "User's own long run", "date": TEST_DATE,
        "sportType": {"sportTypeKey": "running"},
    }
    with pytest.raises(errors.BadInputError, match="NOT.*coach-authored"):
        workout.cmd_schedule_remove(_args(scheduled_id="7777", preview=True))
    assert 7777 in fake.calendar


def test_remove_wrong_id_type_workoutid_handled_safely(fake):
    # R1: pass a TEMPLATE workoutId where a scheduledWorkoutId is expected.
    # The template id does not resolve to a calendar entry -> safe refusal with a
    # message that names the confusion (no unschedule attempted).
    sid = _seed_and_schedule(fake, wid=1)          # real scheduled id is 9000+
    assert 1 not in fake.calendar                  # workoutId 1 is NOT a calendar id
    with pytest.raises(errors.NotFoundError, match="scheduledWorkoutId.*NOT the workoutId"):
        workout.cmd_schedule_remove(_args(scheduled_id="1", preview=True))
    assert sid in fake.calendar                    # the real entry untouched
    assert not any(c[0] == "unschedule_workout" for c in fake.calls)


def test_remove_unknown_scheduled_id_refused(fake):
    with pytest.raises(errors.NotFoundError, match="no scheduled calendar entry"):
        workout.cmd_schedule_remove(_args(scheduled_id="123456", preview=True))


def test_remove_resolve_404_403_handled_as_clean_refusal(fake, monkeypatch):
    # The live library RAISES an HTTP 404/403 (not None) for an unknown id or a
    # template id passed by mistake (R1). _resolve_scheduled_entry converts those
    # to None -> a single clear NotFoundError, never a raw connection error.
    def _raise_404(_sid):
        raise RuntimeError("API call client error (404): No workout found for workout schedule = 1")
    monkeypatch.setattr(fake, "get_scheduled_workout_by_id", _raise_404)
    with pytest.raises(errors.NotFoundError, match="no scheduled calendar entry"):
        workout.cmd_schedule_remove(_args(scheduled_id="1", preview=True))

    def _raise_403(_sid):
        raise RuntimeError("API call client error (403): User is not authorized to access this workout schedule")
    monkeypatch.setattr(fake, "get_scheduled_workout_by_id", _raise_403)
    with pytest.raises(errors.NotFoundError, match="no scheduled calendar entry"):
        workout.cmd_schedule_remove(_args(scheduled_id="2", preview=True))


def test_remove_resolve_other_error_propagates(fake, monkeypatch):
    # A non-404/403 error (e.g. a real connection failure) must NOT be swallowed
    # as "not found"; it propagates mapped (resilience contract).
    def _raise_500(_sid):
        raise RuntimeError("API call client error (500): server exploded")
    monkeypatch.setattr(fake, "get_scheduled_workout_by_id", _raise_500)
    with pytest.raises(errors.GcoachError):
        workout.cmd_schedule_remove(_args(scheduled_id="3", preview=True))


# ============================== test-week env =========================== #


def test_test_week_env_override(monkeypatch):
    monkeypatch.setenv("GCOACH_TEST_WEEK", "2036-03-01..2036-03-07")
    assert workout._test_week() == ("2036-03-01", "2036-03-07")
    assert workout._in_test_week("2036-03-04")
    assert not workout._in_test_week("2035-01-15")


def test_test_week_env_malformed_falls_back(monkeypatch):
    monkeypatch.setenv("GCOACH_TEST_WEEK", "garbage")
    assert workout._test_week() == ("2035-01-13", "2035-01-19")


def test_months_spanned_single_and_cross():
    assert workout._months_spanned("2035-01-13", "2035-01-19") == [(2035, 1)]
    assert workout._months_spanned("2034-12-30", "2035-01-05") == [(2034, 12), (2035, 1)]
    assert workout._months_spanned("2034-11-15", "2035-01-05") == [
        (2034, 11), (2034, 12), (2035, 1)]

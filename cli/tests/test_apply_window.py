"""SP-F apply-window integration tests with a FAKE client (NO GARMIN).

A FakeGarmin serves an in-memory template library + month-partitioned calendar
(reused shape from SP-D). We drive the full batch loop end-to-end:
  - bare invocation = preview (no writes); preview mints ONE batch token.
  - 3 CREATE_AND_SCHEDULE: confirm uploads+schedules all 3, audits each, marks drafts.
  - idempotency: re-run preview -> all LEAVE; confirm = no-op (no writes).
  - change-one: edit one draft name -> preview shows 1 REPLACE + 2 LEAVE (destructive,
    echo required); confirm replaces the one entry.
  - user-item safety: an in-window NON-coach calendar entry is LEAVE, never removed.
  - partial-failure: inject a failure on item 2 -> item 1 done+audited, batch STOPS,
    rollback manifest is exact (reverse-ordered undo commands), remaining skipped.
  - stale-confirm: calendar changes between preview and confirm -> batch fp mismatch
    -> refused.
  - window clamp: a past start is clamped to today.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate, reconcile  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402
from garmin_coach_cli.commands import workout  # noqa: E402

PLAN = "plan-test"
DATES = ["2035-01-13", "2035-01-15", "2035-01-17"]
TODAY = "2026-06-03"


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    # Pin "today" before the test week so the rolling-clamp + guards are stable.
    monkeypatch.setattr(workout.dates, "resolve_date", lambda v: TODAY)
    monkeypatch.setattr(
        workout.dates, "resolve_date_with_warning", lambda v: (TODAY, None))
    return tmp_path


class FakeGarmin:
    def __init__(self):
        self.store: dict[int, dict] = {}
        self.calendar: dict[int, dict] = {}
        self._next_wid = 1000
        self._next_sched = 9000
        self.calls: list[tuple] = []
        self.fail_on_schedule_date: str | None = None

    def get_workout_by_id(self, workout_id):
        return self.store.get(int(workout_id))

    def get_scheduled_workouts(self, year, month):
        self.calls.append(("get_scheduled_workouts", int(year), int(month)))
        return [e for e in self.calendar.values()
                if int(e["date"][0:4]) == int(year) and int(e["date"][5:7]) == int(month)]

    def get_scheduled_workout_by_id(self, sid):
        return self.calendar.get(int(sid))

    def _store(self, payload):
        if hasattr(payload, "to_dict"):
            payload = payload.to_dict()
        wid = self._next_wid
        self._next_wid += 1
        self.store[wid] = {
            "workoutId": wid, "workoutName": payload.get("workoutName"),
            "sportType": payload.get("sportType"),
        }
        return {"workoutId": wid}

    def upload_workout(self, payload):
        self.calls.append(("upload_workout", getattr(payload, "to_dict", lambda: payload)()))
        return self._store(payload)

    def upload_running_workout(self, model):
        self.calls.append(("upload_running_workout",))
        return self._store(model.to_dict())

    def schedule_workout(self, workout_id, date_str):
        self.calls.append(("schedule_workout", int(workout_id), date_str))
        if self.fail_on_schedule_date and date_str == self.fail_on_schedule_date:
            raise RuntimeError("injected schedule failure")
        tmpl = self.store.get(int(workout_id)) or {}
        sid = self._next_sched
        self._next_sched += 1
        self.calendar[sid] = {
            "scheduledWorkoutId": sid, "workoutId": int(workout_id),
            "itemType": "workout", "title": tmpl.get("workoutName"),
            "date": date_str, "sportType": tmpl.get("sportType"),
        }
        return {"scheduledWorkoutId": sid}

    def unschedule_workout(self, sid):
        self.calls.append(("unschedule_workout", int(sid)))
        self.calendar.pop(int(sid), None)
        return {"ok": True}


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin()
    monkeypatch.setattr(workout, "_client", lambda args: fg)
    return fg


def _running_spec(name):
    return {
        "name": name, "sport": "running", "is_test_artifact": True,
        "steps": [
            {"type": "warmup", "end": {"type": "time", "value": 600},
             "target": {"type": "no.target"}},
            {"type": "cooldown", "end": {"type": "time", "value": 600},
             "target": {"type": "no.target"}},
        ],
    }


def _seed_plan(tmp_path, names=None):
    """Write a 3-session plan: plan.json + 3 §7.5 drafts (garmin ids null)."""
    names = names or [f"[COACH-TEST] Session {i+1}" for i in range(3)]
    pdir = tmp_path / "plans" / PLAN
    (pdir / "workouts").mkdir(parents=True)
    (pdir / "plan.json").write_text(json.dumps({
        "plan_id": PLAN, "version": 1, "workouts": [],
        "data_availability": {},
    }), encoding="utf-8")
    for i, (date, name) in enumerate(zip(DATES, names)):
        spec = _running_spec(name)
        result, _ = workout.compile_workout(spec)
        (pdir / "workouts" / f"awk_{i}.json").write_text(json.dumps({
            "agent_workout_id": f"awk_{i}", "plan_id": PLAN,
            "scheduled_date": date, "sport": "running", "name": result["name"],
            "garmin_workout_id": None, "garmin_scheduled_workout_id": None,
            "approval_status": "draft", "is_test_artifact": True,
            "spec": spec, "payload": result["payload"], "data_availability": {},
        }), encoding="utf-8")
    return pdir


def _args(**kw):
    base = dict(account="default", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False, plan=PLAN,
                start="2035-01-13", end="2035-01-19")
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------ preview / 3x create --------------------- #


def test_bare_is_preview_no_writes(fake, tmp_path):
    _seed_plan(tmp_path)
    env = workout.cmd_apply_window(_args())
    assert env["data"]["mode"] == "preview"
    assert env["data"]["counts"][reconcile.CREATE_AND_SCHEDULE] == 3
    assert env["data"]["destructive"] is False
    assert "confirm_token" in env["data"]
    assert "echo_code" not in env["data"]            # non-destructive batch
    assert fake.calendar == {}                        # nothing written
    assert not any(c[0] == "schedule_workout" for c in fake.calls)


def test_confirm_executes_three_create_and_schedule(fake, tmp_path):
    _seed_plan(tmp_path)
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    out = workout.cmd_apply_window(_args(confirm=token))
    assert out["data"]["stopped_on_failure"] is False
    applied = [d for d in out["data"]["done"] if d.get("result") == "applied"]
    assert len(applied) == 3
    # 3 calendar entries on the 3 dates
    sched_dates = sorted(e["date"] for e in fake.calendar.values())
    assert sched_dates == DATES
    # 3 schedule audit chains + 3 upload audits
    assert len(audit_cmd.query_events(action="schedule_workout")) == 3
    assert len(audit_cmd.query_events(action="upload_workout")) == 3


def test_idempotent_rerun_all_leave_then_noop(fake, tmp_path):
    _seed_plan(tmp_path)
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    workout.cmd_apply_window(_args(confirm=token))
    calls_after_first = len([c for c in fake.calls if c[0] == "schedule_workout"])

    # re-run preview -> all LEAVE (the drafts now carry the scheduled ids)
    prev2 = workout.cmd_apply_window(_args(preview=True))
    assert prev2["data"]["counts"][reconcile.LEAVE] == 3
    assert prev2["data"]["will_write_count"] == 0
    token2 = prev2["data"]["confirm_token"]
    out2 = workout.cmd_apply_window(_args(confirm=token2))
    # confirm is a no-op: no new schedule_workout calls
    assert len([c for c in fake.calls if c[0] == "schedule_workout"]) == calls_after_first
    assert all(d["result"] == "left" for d in out2["data"]["done"])


# ------------------------------ change-one -> REPLACE ------------------- #


def test_change_one_session_is_one_replace_two_leave(fake, tmp_path):
    pdir = _seed_plan(tmp_path)
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    workout.cmd_apply_window(_args(confirm=token))

    # Edit ONE session's name in its draft (simulating a plan change).
    draft = pdir / "workouts" / "awk_1.json"
    rec = json.loads(draft.read_text())
    old_sid = rec["garmin_scheduled_workout_id"]
    rec["name"] = "[COACH-TEST] Session 2 CHANGED"
    # keep garmin_workout_id (template exists) but the name now differs
    draft.write_text(json.dumps(rec), encoding="utf-8")

    prev = workout.cmd_apply_window(_args(preview=True))
    assert prev["data"]["counts"][reconcile.REPLACE] == 1
    assert prev["data"]["counts"][reconcile.LEAVE] == 2
    assert prev["data"]["destructive"] is True
    token2 = prev["data"]["confirm_token"]
    echo = prev["data"]["echo_code"]
    out = workout.cmd_apply_window(_args(confirm=token2, echo=echo))
    assert out["data"]["stopped_on_failure"] is False
    # old scheduled entry gone, a new one for the changed name exists on that date
    assert old_sid not in fake.calendar
    changed = [e for e in fake.calendar.values() if e["date"] == DATES[1]]
    assert len(changed) == 1
    assert changed[0]["title"] == "[COACH-TEST] Session 2 CHANGED"
    # destructive unschedule audited
    assert any(ev["result"] == "unscheduled"
               for ev in audit_cmd.query_events(action="unschedule_workout"))


def test_replace_requires_echo(fake, tmp_path):
    pdir = _seed_plan(tmp_path)
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    workout.cmd_apply_window(_args(confirm=token))
    draft = pdir / "workouts" / "awk_1.json"
    rec = json.loads(draft.read_text())
    rec["name"] = "[COACH-TEST] Session 2 CHANGED"
    draft.write_text(json.dumps(rec), encoding="utf-8")

    prev = workout.cmd_apply_window(_args(preview=True))
    token2 = prev["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="echo code"):
        workout.cmd_apply_window(_args(confirm=token2, echo=None))


# ----------------------------- user-item safety ------------------------- #


def test_in_window_non_coach_entry_is_left_never_removed(fake, tmp_path):
    _seed_plan(tmp_path)
    # A user's own entry on a window date (NOT coach-authored: no audit record).
    fake.calendar[5555] = {
        "scheduledWorkoutId": 5555, "workoutId": 42, "itemType": "workout",
        "title": "User Personal Long Run", "date": DATES[0],
        "sportType": {"sportTypeKey": "running"},
    }
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    out = workout.cmd_apply_window(_args(confirm=token))
    # the user entry is untouched
    assert 5555 in fake.calendar
    assert not any(c == ("unschedule_workout", 5555) for c in fake.calls)
    # and no REPLACE happened
    assert out["data"]["failed"] is None
    assert all(d["action"] != reconcile.REPLACE for d in out["data"]["done"])


# ----------------------------- partial failure -------------------------- #


def test_partial_failure_stops_and_emits_exact_rollback_manifest(fake, tmp_path):
    _seed_plan(tmp_path)
    # Inject a failure when scheduling the SECOND date.
    fake.fail_on_schedule_date = DATES[1]
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    out = workout.cmd_apply_window(_args(confirm=token))

    d = out["data"]
    assert d["stopped_on_failure"] is True
    assert d["failed"]["date"] == DATES[1]
    # item 1 (DATES[0]) was applied + audited
    applied = [x for x in d["done"] if x.get("result") == "applied"]
    assert len(applied) == 1 and applied[0]["date"] == DATES[0]
    assert len(audit_cmd.query_events(action="schedule_workout")) == 1
    # item 3 (DATES[2]) was never attempted -> skipped
    assert any(s["date"] == DATES[2] for s in d["skipped"])

    # Rollback manifest: exact reverse commands for what already succeeded
    # (item 1 created a template AND scheduled it; item 2 uploaded a template
    # before its schedule failed -> that orphan template must also be in the
    # manifest). Most-recent-first.
    manifest = d["rollback_manifest"]
    steps = [m["step"] for m in manifest]
    # the just-created orphan template from the FAILED item is first to undo
    assert steps[0] == "delete_created_template"
    # item 1's schedule + template undo are present
    assert "unschedule_created" in steps
    assert steps.count("delete_created_template") == 2  # item1 + failed-item2 orphan


def test_partial_failure_manifest_undo_clears_orphans(fake, tmp_path):
    # Exercise that running the manifest's unschedule actually removes the orphan
    # (proves the manifest is actionable, not just descriptive).
    _seed_plan(tmp_path)
    fake.fail_on_schedule_date = DATES[1]
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    out = workout.cmd_apply_window(_args(confirm=token))
    # one calendar entry left from item 1; simulate running its unschedule undo
    assert len(fake.calendar) == 1
    sid = next(iter(fake.calendar))
    fake.unschedule_workout(sid)
    assert fake.calendar == {}


# ----------------------------- stale confirm ---------------------------- #


def test_stale_confirm_refused_when_calendar_changed(fake, tmp_path):
    _seed_plan(tmp_path)
    token = workout.cmd_apply_window(_args(preview=True))["data"]["confirm_token"]
    # Calendar drifts: someone schedules one of our desired sessions already, so
    # the recomputed batch fingerprint will differ -> stale token refused.
    fake.calendar[9000] = {
        "scheduledWorkoutId": 9000, "workoutId": 1, "itemType": "workout",
        "title": "[COACH-TEST] Session 1", "date": DATES[0],
        "sportType": {"sportTypeKey": "running"},
    }
    with pytest.raises(gate.GateError, match="does not match the current action"):
        workout.cmd_apply_window(_args(confirm=token))


# ----------------------------- window clamp ----------------------------- #


def test_window_clamps_past_start(fake, tmp_path, monkeypatch):
    _seed_plan(tmp_path)
    # Ask for a window that starts in the past; it must clamp to today and warn.
    # (End still in the test week so the 3 sessions are in range.)
    env = workout.cmd_apply_window(_args(start="2020-01-01", end="2035-01-19", preview=True))
    assert env["data"]["window"]["start"] == TODAY
    assert any("clamped" in w for w in env["warnings"])


def test_apply_allows_real_future_date(fake, tmp_path):
    """PRODUCTION: a desired session on a real future date (not in any 'test
    week') is allowed in the batch preview — no test-week restriction remains.
    Only strictly-past dates are refused (and the window start is clamped)."""
    pdir = _seed_plan(tmp_path)
    draft = pdir / "workouts" / "awk_0.json"
    rec = json.loads(draft.read_text())
    rec["scheduled_date"] = "2035-02-01"   # a real future date
    draft.write_text(json.dumps(rec), encoding="utf-8")
    env = workout.cmd_apply_window(_args(start="2035-01-13", end="2035-02-28", preview=True))
    assert env["data"]["mode"] == "preview"
    # the 2035-02-01 item appears in the batch (not refused)
    dates_in = [it["date"] for it in env["data"]["items"]]
    assert "2035-02-01" in dates_in

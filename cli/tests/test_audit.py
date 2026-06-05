"""S33 audit tests — append/query/undo-hints round-trips + token redaction.

Append-only JSONL under a tmp memory root; no Garmin.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import audit as A  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", action=None, since=None, until=None, plan=None, garmin_id=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _event(**kw):
    e = dict(
        action="schedule_workout", account="default", plan_id="plan1",
        agent_workout_id="awk1", garmin_workout_id="100",
        garmin_scheduled_workout_id="900", date="2035-01-13", sport="running",
        name="[COACH-TEST] x", consent_state="ask", inputs_digest="abc",
        result="ok", is_test_artifact=True,
        undo={"command": "gcoach workout schedule remove --scheduled-id 900", "reversible": True},
    )
    e.update(kw)
    return e


# ------------------------------ append ----------------------------------- #


def test_append_fills_ts_actor_and_orders_fields():
    stored = A.append_event(_event())
    assert stored["ts"].endswith("Z")
    assert stored["actor"] == "garmin-coach"
    assert list(stored.keys())[:3] == ["ts", "actor", "action"]


def test_append_requires_action():
    with pytest.raises(errors.BadInputError):
        A.append_event({"account": "default"})


def test_append_writes_one_line_per_event(tmp_path):
    A.append_event(_event(ts="2035-01-13T10:00:00Z"))
    A.append_event(_event(ts="2035-01-13T11:00:00Z", name="[COACH-TEST] y"))
    f = tmp_path / "audit" / "2035-01.jsonl"
    lines = [ln for ln in f.read_text().splitlines() if ln.strip()]
    assert len(lines) == 2
    for ln in lines:
        json.loads(ln)  # each line is valid JSON


def test_month_partitioning(tmp_path):
    A.append_event(_event(ts="2035-01-13T10:00:00Z"))
    A.append_event(_event(ts="2035-02-01T10:00:00Z"))
    assert (tmp_path / "audit" / "2035-01.jsonl").exists()
    assert (tmp_path / "audit" / "2035-02.jsonl").exists()


# --------------------------- token redaction ----------------------------- #


def test_full_confirm_token_is_redacted_to_ref():
    stored = A.append_event(_event(confirm_token="abc123def456.deadbeef.1893456000"))
    assert "confirm_token" not in stored
    assert stored["confirm_token_ref"] == "abc123def456"  # only the fingerprint segment


def test_confirm_token_ref_also_truncated():
    stored = A.append_event(_event(confirm_token_ref="fp1234.nonce.999"))
    assert stored["confirm_token_ref"] == "fp1234"


# ------------------------------- query ----------------------------------- #


def test_query_by_action():
    A.append_event(_event(ts="2035-01-13T10:00:00Z", action="schedule_workout"))
    A.append_event(_event(ts="2035-01-13T11:00:00Z", action="delete_workout"))
    env = A.cmd_query(_args(action="delete_workout"))
    assert env["data"]["count"] == 1
    assert env["data"]["events"][0]["action"] == "delete_workout"


def test_query_by_time_window():
    A.append_event(_event(ts="2035-01-13T10:00:00Z"))
    A.append_event(_event(ts="2035-01-15T10:00:00Z"))
    env = A.cmd_query(_args(since="2035-01-14T00:00:00Z"))
    assert env["data"]["count"] == 1


def test_query_by_plan_and_garmin_id():
    A.append_event(_event(ts="2035-01-13T10:00:00Z", plan_id="planA", garmin_workout_id="111"))
    A.append_event(_event(ts="2035-01-13T11:00:00Z", plan_id="planB", garmin_scheduled_workout_id="222"))
    assert A.cmd_query(_args(plan="planA"))["data"]["count"] == 1
    # garmin_id matches workout id
    assert A.cmd_query(_args(garmin_id="111"))["data"]["count"] == 1
    # garmin_id matches scheduled id
    assert A.cmd_query(_args(garmin_id="222"))["data"]["count"] == 1


def test_query_empty_is_partial():
    env = A.cmd_query(_args(action="nope"))
    assert env["data"]["count"] == 0
    assert env["partial"] is True


# ----------------------------- undo hints -------------------------------- #


def test_undo_hints_round_trip_most_recent_first():
    A.append_event(_event(ts="2035-01-13T10:00:00Z", action="schedule_workout",
                          undo={"command": "gcoach ... remove ...", "reversible": True}))
    A.append_event(_event(ts="2035-01-13T11:00:00Z", action="delete_workout",
                          undo={"command": "(none)", "reversible": False}))
    env = A.cmd_undo_hints(_args())
    hints = env["data"]["undo_hints"]
    assert env["data"]["count"] == 2
    # most recent first
    assert hints[0]["action"] == "delete_workout"
    assert hints[0]["reversible"] is False
    assert hints[1]["action"] == "schedule_workout"
    assert hints[1]["reversible"] is True


def test_undo_hints_ignores_non_write_events():
    A.append_event(_event(action="schedule_workout"))
    A.append_event(_event(action="some_read_thing"))
    env = A.cmd_undo_hints(_args())
    assert env["data"]["count"] == 1


def test_cmd_log_round_trip():
    # `audit log` accepts only non-write/informational events (write-action
    # events must come from the gate's in-process append, never the public CLI).
    ev = json.dumps(_event(ts="2035-01-13T10:00:00Z", action="note"))
    env = A.cmd_log(SimpleNamespace(account="default", event=ev))
    assert env["data"]["event"]["action"] == "note"
    # queryable afterward
    assert A.cmd_query(_args(action="note"))["data"]["count"] == 1


def test_cmd_log_rejects_write_action_event():
    # SP-7: the forgery vector — manual append of a write-action event — is
    # refused (exit kind bad_input / exit 2), so provenance can't be forged.
    ev = json.dumps(_event(action="create_activity", garmin_object_id="real-1",
                           object_type="activity"))
    with pytest.raises(errors.BadInputError, match="write-action"):
        A.cmd_log(SimpleNamespace(account="default", event=ev))
    assert A.query_events(action="create_activity") == []


def test_cmd_log_rejects_bad_json():
    with pytest.raises(errors.BadInputError):
        A.cmd_log(SimpleNamespace(account="default", event="{not json"))


# -------------------- Phase 3 canonical fields (SP-0) -------------------- #


def test_phase3_canonical_fields_present_and_ordered():
    assert "garmin_object_id" in A.EVENT_FIELDS
    assert "object_type" in A.EVENT_FIELDS
    assert "value_digest" in A.EVENT_FIELDS
    # they come AFTER the existing canonical fields
    assert A.EVENT_FIELDS.index("garmin_object_id") > A.EVENT_FIELDS.index("is_test_artifact")


def test_phase3_object_fields_round_trip():
    stored = A.append_event(_event(
        action="delete_weigh_in", garmin_object_id="pk-123",
        object_type="weigh_in", value_digest="sha-abc"))
    assert stored["garmin_object_id"] == "pk-123"
    assert stored["object_type"] == "weigh_in"
    assert stored["value_digest"] == "sha-abc"


def test_phase3_write_actions_in_undo_hints():
    A.append_event(_event(action="delete_activity", garmin_object_id="act-1",
                          object_type="activity",
                          undo={"command": "(none)", "reversible": False}))
    env = A.cmd_undo_hints(_args())
    assert env["data"]["count"] == 1
    hint = env["data"]["undo_hints"][0]
    assert hint["action"] == "delete_activity"
    assert hint["garmin_object_id"] == "act-1"
    assert hint["object_type"] == "activity"

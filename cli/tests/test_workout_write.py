"""SP-C write-path unit tests — upload / delete / list / get with a FAKE client.

NO GARMIN. A FakeGarmin records calls and serves a tiny in-memory workout
library so the gated upload/delete loop can be driven end-to-end without any
network. We assert:
  - a bare write (no flags) defaults to PREVIEW and creates nothing
  - preview mints a token (delete also an echo) and shows the object
  - confirm with a MUTATED spec is refused (fingerprint mismatch)
  - confirm uploads, captures the workoutId, writes an audit event, marks the
    §7.5 draft approved
  - delete preview RESOLVES + shows the workout; wrong/missing echo refused;
    correct token+echo deletes and audits (reversible:false)
  - delete PROVENANCE guard (REAL safety, preserved): only a template the coach
    UPLOADED (a prior upload_workout audit event) may be deleted; a pre-existing
    NON-coach template is REFUSED at BOTH preview and confirm, even with a valid
    token + correct echo
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402
from garmin_coach_cli.commands import workout  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


class FakeGarmin:
    """A minimal in-memory Garmin workout library."""

    def __init__(self):
        self.store: dict[int, dict] = {}
        self._next = 1000
        self.calls: list[tuple] = []

    # -- reads --
    def get_workouts(self, start=0, limit=100):
        self.calls.append(("get_workouts", start, limit))
        items = list(self.store.values())
        return items[start:start + limit]

    def get_workout_by_id(self, workout_id):
        self.calls.append(("get_workout_by_id", workout_id))
        return self.store.get(int(workout_id))

    # -- writes --
    def _store(self, payload):
        wid = self._next
        self._next += 1
        rec = {
            "workoutId": wid,
            "workoutName": payload.get("workoutName"),
            "sportType": payload.get("sportType"),
            "estimatedDurationInSecs": payload.get("estimatedDurationInSecs"),
        }
        self.store[wid] = rec
        return {"workoutId": wid}

    def upload_workout(self, payload):
        self.calls.append(("upload_workout", payload))
        if hasattr(payload, "to_dict"):
            payload = payload.to_dict()
        return self._store(payload)

    def upload_running_workout(self, model):
        self.calls.append(("upload_running_workout", model))
        return self._store(model.to_dict())

    def delete_workout(self, workout_id):
        self.calls.append(("delete_workout", workout_id))
        self.store.pop(int(workout_id), None)
        return {"ok": True}


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin()
    monkeypatch.setattr(workout, "_client", lambda args: fg)
    return fg


def _spec(name="[COACH-TEST] deadbeef easy run"):
    return {
        "name": name,
        "sport": "running",
        "is_test_artifact": True,
        "steps": [
            {"type": "warmup", "end": {"type": "time", "value": 600},
             "target": {"type": "heart.rate.zone", "zone": 2}},
            {"type": "interval", "end": {"type": "time", "value": 1200},
             "target": {"type": "heart.rate.zone", "zone": 2}},
            {"type": "cooldown", "end": {"type": "time", "value": 600},
             "target": {"type": "no.target"}},
        ],
    }


def _write_spec(tmp_path, spec):
    p = tmp_path / "spec.json"
    import json
    p.write_text(json.dumps(spec), encoding="utf-8")
    return str(p)


def _args(**kw):
    base = dict(account="default", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------- upload --------------------------------- #


def test_upload_bare_defaults_to_preview_no_write(fake, tmp_path):
    spec_path = _write_spec(tmp_path, _spec())
    env = workout.cmd_upload(_args(spec=spec_path))  # no flags
    assert env["data"]["mode"] == "preview"
    assert "confirm_token" in env["data"]
    assert fake.store == {}  # nothing created
    assert not any(c[0].startswith("upload") for c in fake.calls)


def test_upload_preview_then_confirm_creates_and_audits(fake, tmp_path):
    spec = _spec()
    spec_path = _write_spec(tmp_path, spec)
    prev = workout.cmd_upload(_args(spec=spec_path, preview=True))
    token = prev["data"]["confirm_token"]
    assert "echo_code" not in prev["data"]  # upload is non-destructive

    out = workout.cmd_upload(_args(spec=spec_path, confirm=token))
    wid = out["data"]["workoutId"]
    assert wid in fake.store
    assert out["data"]["is_test_artifact"] is True

    events = audit_cmd.query_events(action="upload_workout")
    assert len(events) == 1
    assert events[0]["garmin_workout_id"] == wid
    assert events[0]["is_test_artifact"] is True
    assert events[0]["undo"]["reversible"] is False
    # token redacted to a short ref
    assert "." not in (events[0]["confirm_token_ref"] or "")


def test_upload_confirm_with_mutated_spec_refused(fake, tmp_path):
    spec = _spec()
    spec_path = _write_spec(tmp_path, spec)
    prev = workout.cmd_upload(_args(spec=spec_path, preview=True))
    token = prev["data"]["confirm_token"]

    # mutate the spec (change the name) then try to confirm the old token
    mutated = _spec(name="[COACH-TEST] deadbeef HARDER run")
    mut_path = _write_spec(tmp_path, mutated)
    with pytest.raises(gate.GateError, match="does not match"):
        workout.cmd_upload(_args(spec=mut_path, confirm=token))
    assert fake.store == {}  # nothing created


def test_upload_token_single_use(fake, tmp_path):
    spec_path = _write_spec(tmp_path, _spec())
    token = workout.cmd_upload(_args(spec=spec_path, preview=True))["data"]["confirm_token"]
    workout.cmd_upload(_args(spec=spec_path, confirm=token))
    with pytest.raises(gate.GateError, match="no pending action"):
        workout.cmd_upload(_args(spec=spec_path, confirm=token))
    assert len(fake.store) == 1  # replay did not create a second


def test_upload_real_name_allowed_through_gate(fake, tmp_path):
    """PRODUCTION: a REAL (non-[COACH-TEST]) workout name uploads through the
    gate. Preview mints a token (no write); confirm with the valid token writes
    the real template and audits it (is_test_artifact False)."""
    spec = _spec(name="Easy Run 40min")
    spec["is_test_artifact"] = False
    spec_path = _write_spec(tmp_path, spec)
    prev = workout.cmd_upload(_args(spec=spec_path, preview=True))
    assert prev["data"]["mode"] == "preview"
    assert fake.store == {}  # preview wrote nothing
    token = prev["data"]["confirm_token"]
    out = workout.cmd_upload(_args(spec=spec_path, confirm=token))
    wid = out["data"]["workoutId"]
    assert wid in fake.store
    assert out["data"]["is_test_artifact"] is False
    events = audit_cmd.query_events(action="upload_workout")
    assert events and events[0]["garmin_workout_id"] == wid


def test_upload_real_name_tokenless_confirm_refused(fake, tmp_path):
    """A real-named upload still cannot write without a valid token."""
    spec = _spec(name="Easy Run 40min")
    spec["is_test_artifact"] = False
    spec_path = _write_spec(tmp_path, spec)
    with pytest.raises(gate.GateError):
        workout.cmd_upload(_args(spec=spec_path, confirm="not-a-real-token"))
    assert fake.store == {}


def test_upload_marks_draft_approved(fake, tmp_path):
    import json
    spec = _spec()
    spec["plan_id"] = "plan42"
    spec["agent_workout_id"] = "awk_test1"
    spec_path = _write_spec(tmp_path, spec)
    # build --save the draft first (draft on disk with garmin_workout_id=null)
    workout.cmd_build(_args(spec=spec_path, save=True, plan=None))
    draft = tmp_path / "plans" / "plan42" / "workouts" / "awk_test1.json"
    assert draft.exists()
    assert json.loads(draft.read_text())["garmin_workout_id"] is None

    token = workout.cmd_upload(_args(spec=spec_path, preview=True))["data"]["confirm_token"]
    out = workout.cmd_upload(_args(spec=spec_path, confirm=token))
    wid = out["data"]["workoutId"]
    updated = json.loads(draft.read_text())
    assert updated["garmin_workout_id"] == wid
    assert updated["approval_status"] == "approved"


# -------------------------------- delete -------------------------------- #


def _seed_provenance(account, wid):
    """Seed an upload_workout audit event so the PROVENANCE guard sees this
    workoutId as coach-created (the only path that makes a template deletable)."""
    audit_cmd.append_event({
        "action": "upload_workout", "account": account,
        "garmin_workout_id": wid, "result": "ok",
    })


def _seed(fake, name="[COACH-TEST] deadbeef easy run", provenance=True,
          account="default"):
    rec = {"workoutId": 1, "workoutName": name,
           "sportType": {"sportTypeKey": "running", "sportTypeId": 1},
           "estimatedDurationInSecs": 1800}
    fake.store[1] = rec
    if provenance:
        _seed_provenance(account, 1)
    return 1


def test_delete_bare_defaults_to_preview_shows_object(fake):
    wid = _seed(fake)
    env = workout.cmd_delete(_args(workout_id=str(wid)))  # no flags
    assert env["data"]["mode"] == "preview"
    assert env["data"]["will_delete"]["name"].startswith("[COACH-TEST]")
    assert "echo_code" in env["data"]
    assert wid in fake.store  # nothing deleted
    assert not any(c[0] == "delete_workout" for c in fake.calls)


def test_delete_wrong_echo_refused(fake):
    wid = _seed(fake)
    prev = workout.cmd_delete(_args(workout_id=str(wid), preview=True))
    token = prev["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="echo code"):
        workout.cmd_delete(_args(workout_id=str(wid), confirm=token, echo="ZZZZ"))
    assert wid in fake.store  # not deleted


def test_delete_missing_echo_refused(fake):
    wid = _seed(fake)
    token = workout.cmd_delete(_args(workout_id=str(wid), preview=True))["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="echo code"):
        workout.cmd_delete(_args(workout_id=str(wid), confirm=token, echo=None))
    assert wid in fake.store


def test_delete_confirm_deletes_and_audits(fake):
    wid = _seed(fake)
    prev = workout.cmd_delete(_args(workout_id=str(wid), preview=True))
    token = prev["data"]["confirm_token"]
    echo = prev["data"]["echo_code"]
    out = workout.cmd_delete(_args(workout_id=str(wid), confirm=token, echo=echo))
    assert out["data"]["deleted_workout_id"] == str(wid)
    assert out["data"]["reversible"] is False
    assert wid not in fake.store

    events = audit_cmd.query_events(action="delete_workout")
    assert len(events) == 1
    assert events[0]["undo"]["reversible"] is False
    assert events[0]["result"] == "deleted"


def test_delete_real_name_allowed_through_gate(fake):
    """PRODUCTION: a real-NAMED template the COACH uploaded (provenance present)
    can be deleted through the full destructive gate (preview shows the real
    object + mints token+echo; confirm needs BOTH). No [COACH-TEST] name
    requirement remains — the gate keys on provenance, not the name."""
    _seed(fake, name="Someone Real Template")  # provenance seeded by default
    prev = workout.cmd_delete(_args(workout_id="1", preview=True))
    assert prev["data"]["will_delete"]["name"] == "Someone Real Template"
    assert 1 in fake.store  # preview deleted nothing
    token = prev["data"]["confirm_token"]
    echo = prev["data"]["echo_code"]
    # still needs the echo code (destructive)
    with pytest.raises(gate.GateError, match="echo code"):
        workout.cmd_delete(_args(workout_id="1", confirm=token, echo=None))
    assert 1 in fake.store
    out = workout.cmd_delete(_args(workout_id="1", confirm=token, echo=echo))
    assert out["data"]["deleted_workout_id"] == "1"
    assert 1 not in fake.store


def test_delete_pre_existing_non_coach_template_refused(fake):
    """PROVENANCE GUARD (REAL safety, preserved): a pre-existing template the
    coach did NOT upload (no upload_workout audit record) is NEVER deletable.

    It is REFUSED at preview (so a token can't even be minted for it) AND
    refused even with a freshly-minted token + correct echo (a forged/old token
    can't slip through). Mirrors the activity steward provenance tests."""
    # Seed a real template with NO upload_workout audit record (provenance=False).
    _seed(fake, name="Someone Real Template", provenance=False)
    assert "1" not in workout._created_workout_ids("default")

    # Refused at preview (no token is minted).
    with pytest.raises(errors.BadInputError, match="NOT created by the coach"):
        workout.cmd_delete(_args(workout_id="1", preview=True))
    assert 1 in fake.store  # untouched
    assert not any(c[0] == "delete_workout" for c in fake.calls)

    # Even a freshly-minted, VALID token + correct echo (forged directly via the
    # gate, bypassing the preview guard) cannot slip past the confirm-path guard:
    # the provenance check fires AGAIN on confirm before any delete.
    gate_payload = {"workout_id": "1", "resolved_name": "Someone Real Template"}
    minted = gate.mint_token("delete_workout", "default", gate_payload,
                             destructive=True,
                             preview={"workoutId": 1, "name": "Someone Real Template"})
    with pytest.raises(errors.BadInputError, match="NOT created by the coach"):
        workout.cmd_delete(_args(workout_id="1", confirm=minted["token"],
                                 echo=minted["echo_code"]))
    assert 1 in fake.store  # still NOT deleted
    assert not any(c[0] == "delete_workout" for c in fake.calls)


def test_delete_unknown_id_refused(fake):
    with pytest.raises(errors.NotFoundError, match="not found"):
        workout.cmd_delete(_args(workout_id="999", preview=True))


# ------------------------------- list/get ------------------------------- #


def test_list_normalizes_and_filters(fake):
    fake.store = {
        1: {"workoutId": 1, "workoutName": "[COACH-TEST] a",
            "sportType": {"sportTypeKey": "running", "sportTypeId": 1}},
        2: {"workoutId": 2, "workoutName": "Real ride",
            "sportType": {"sportTypeKey": "cycling", "sportTypeId": 2}},
    }
    env = workout.cmd_list(_args(prefix="[COACH-TEST]", mine=True, limit=0, page_size=100))
    assert env["data"]["count"] == 1
    assert env["data"]["workouts"][0]["sportType"] == "running"
    # unfiltered shows both, with a stable sorted id fingerprint
    env2 = workout.cmd_list(_args(prefix=None, mine=False, limit=0, page_size=100))
    assert env2["data"]["count"] == 2
    assert env2["data"]["ids"] == ["1", "2"]


def test_get_returns_normalized(fake):
    _seed(fake)
    env = workout.cmd_get(_args(workout_id="1"))
    assert env["data"]["name"].startswith("[COACH-TEST]")
    assert env["data"]["sportType"] == "running"

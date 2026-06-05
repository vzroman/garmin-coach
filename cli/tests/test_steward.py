"""SP-7 activity-steward unit tests — reads + gated writes with a FAKE client.

NO GARMIN. A FakeGarmin serves an in-memory activity store so the gated
create/rename/retype/delete + archive import/upload loops run end-to-end without
any network. We assert:
  - reads project the list + total count + a stable id fingerprint
  - a bare write defaults to PREVIEW and creates nothing
  - create-manual: [COACH-TEST] NAME guard refuses a real-looking name;
    preview->confirm mints a token, creates, captures the activityId, audits it
  - create-manual: confirm with a MUTATED field is refused (fp mismatch)
  - rename / retype: only ever mutate a [COACH-TEST] activity; preview->confirm
  - delete: DESTRUCTIVE (echo required); PROVENANCE guard refuses any activityId
    we did not create (incl. a REAL activityId, even with --allow-real); deletes
    only our created synthetic activity
  - archive import/upload: gated preview->confirm; captures id; audits
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import activity  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402

REAL_ID = "555000111"  # a REAL activity we must NEVER delete/mutate
TEST_NAME = "[COACH-TEST] easy run"


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _consent_ask(monkeypatch):
    """Lift the default-deny on the steward write actions so the gated flow can
    be exercised (the gate STILL requires preview->confirm + echo on delete)."""
    from garmin_coach_cli.commands import consent as consent_cmd
    base = consent_cmd.default_consent()
    for a in ("create_activity", "edit_activity", "delete_activity", "import_file"):
        base["permissions"][a] = "ask"
    monkeypatch.setattr(activity.consent_cmd, "load_consent", lambda: base)


class FakeGarmin:
    """In-memory activity store keyed by activityId."""

    def __init__(self):
        # Pre-seed a REAL activity (no create audit) so provenance refusal works.
        self.acts: dict[str, dict] = {
            REAL_ID: {"activityId": int(REAL_ID), "activityName": "Morning Run",
                      "activityType": {"typeKey": "running", "typeId": 1, "parentTypeId": 17},
                      "startTimeLocal": "2026-06-01 07:00:00", "distance": 5000.0,
                      "duration": 1800.0},
        }
        self._next = 900000001
        self.calls: list[tuple] = []

    # -- reads --
    def get_activities(self, start=0, limit=20, activitytype=None):
        self.calls.append(("get_activities", start, limit))
        items = list(self.acts.values())
        if activitytype:
            items = [a for a in items if (a.get("activityType") or {}).get("typeKey") == activitytype]
        return items[start:start + limit]

    def get_activities_by_date(self, start, end=None, atype=None):
        return list(self.acts.values())

    def get_activities_fordate(self, date):
        return {"ActivitiesForDay": {"payload": list(self.acts.values())}}

    def get_activity(self, aid):
        self.calls.append(("get_activity", aid))
        return self.acts.get(str(aid))

    def get_activity_types(self):
        return [
            {"typeKey": "running", "typeId": 1, "parentTypeId": 17},
            {"typeKey": "walking", "typeId": 9, "parentTypeId": 17},
            {"typeKey": "strength_training", "typeId": 13, "parentTypeId": 29},
        ]

    # -- writes --
    def create_manual_activity(self, start_datetime, time_zone, type_key,
                               distance_km, duration_min, activity_name):
        self.calls.append(("create_manual_activity", activity_name, type_key))
        aid = str(self._next); self._next += 1
        self.acts[aid] = {
            "activityId": int(aid), "activityName": activity_name,
            "activityType": {"typeKey": type_key, "typeId": 1, "parentTypeId": 17},
            "startTimeLocal": start_datetime[:19].replace("T", " "),
            "distance": distance_km * 1000.0, "duration": duration_min * 60.0}
        return {"activityId": int(aid)}

    def set_activity_name(self, aid, title):
        self.calls.append(("set_activity_name", aid, title))
        self.acts[str(aid)]["activityName"] = title
        return {"ok": True}

    def set_activity_type(self, aid, type_id, type_key, parent_type_id):
        self.calls.append(("set_activity_type", aid, type_key))
        self.acts[str(aid)]["activityType"] = {
            "typeKey": type_key, "typeId": type_id, "parentTypeId": parent_type_id}
        return {"ok": True}

    def delete_activity(self, aid):
        self.calls.append(("delete_activity", aid))
        self.acts.pop(str(aid), None)
        return {"ok": True}

    def import_activity(self, path):
        self.calls.append(("import_activity", path))
        aid = str(self._next); self._next += 1
        self.acts[aid] = {"activityId": int(aid), "activityName": Path(path).name,
                          "activityType": {"typeKey": "running"}}
        return {"detailedImportResult": {"successes": [{"internalId": int(aid)}]}}

    def upload_activity(self, path):
        self.calls.append(("upload_activity", path))
        aid = str(self._next); self._next += 1
        self.acts[aid] = {"activityId": int(aid), "activityName": Path(path).name,
                          "activityType": {"typeKey": "running"}}
        return {"detailedImportResult": {"successes": [{"internalId": int(aid)}]}}


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin()
    monkeypatch.setattr(activity, "_client", lambda args: fg)
    return fg


def _args(**kw):
    base = dict(account="default", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------- reads ----------------------------------- #


def test_list_and_count_fingerprint(fake):
    env = activity.cmd_list(_args(limit=10, type=None))
    d = env["data"]
    assert d["count"] == 1
    assert d["ids"] == [REAL_ID]
    cnt = activity.cmd_count(_args(page_size=100))
    assert cnt["data"]["total"] == 1


def test_types_read(fake):
    env = activity.cmd_types(_args())
    keys = [t["typeKey"] for t in env["data"]["types"]]
    assert "running" in keys and "strength_training" in keys


# ----------------------------- create-manual ----------------------------- #


def test_create_bare_defaults_to_preview(fake):
    env = activity.cmd_create_manual(_args(name=TEST_NAME, sport="running",
                                           start="2026-06-03T07:00:00.000",
                                           duration_min=30, distance_km=5.0, tz="UTC"))
    assert env["data"]["mode"] == "preview"
    assert "confirm_token" in env["data"]
    assert not any(c[0] == "create_manual_activity" for c in fake.calls)


def test_create_real_name_allowed_through_gate(fake):
    """PRODUCTION: a real-named manual activity is allowed through the gate
    (preview mints a token; no [COACH-TEST] name requirement remains)."""
    prev = activity.cmd_create_manual(_args(name="Morning Run", sport="running",
                                            start="2026-06-03T07:00:00.000",
                                            duration_min=30, distance_km=5.0, tz="UTC", preview=True))
    assert prev["data"]["mode"] == "preview"
    assert prev["data"]["summary"]["name"] == "Morning Run"
    assert prev["data"]["summary"]["is_test_artifact"] is False
    assert not any(c[0] == "create_manual_activity" for c in fake.calls)
    out = activity.cmd_create_manual(_args(name="Morning Run", sport="running",
                                           start="2026-06-03T07:00:00.000",
                                           duration_min=30, distance_km=5.0, tz="UTC",
                                           confirm=prev["data"]["confirm_token"]))
    assert str(out["data"]["activityId"]) in fake.acts
    assert out["data"]["is_test_artifact"] is False


def test_create_preview_then_confirm_captures_id_and_audits(fake):
    prev = activity.cmd_create_manual(_args(name=TEST_NAME, sport="running",
                                            start="2026-06-03T07:00:00.000",
                                            duration_min=30, distance_km=5.0, tz="UTC", preview=True))
    assert "echo_code" not in prev["data"]  # create is non-destructive
    out = activity.cmd_create_manual(_args(name=TEST_NAME, sport="running",
                                           start="2026-06-03T07:00:00.000",
                                           duration_min=30, distance_km=5.0, tz="UTC",
                                           confirm=prev["data"]["confirm_token"]))
    aid = str(out["data"]["activityId"])
    assert aid in fake.acts
    ev = audit_cmd.query_events(action="create_activity")
    assert len(ev) == 1 and str(ev[0]["garmin_object_id"]) == aid
    assert ev[0]["is_test_artifact"] is True
    assert ev[0]["undo"]["reversible"] is True


def test_create_confirm_mutated_field_refused(fake):
    prev = activity.cmd_create_manual(_args(name=TEST_NAME, sport="running",
                                            start="2026-06-03T07:00:00.000",
                                            duration_min=30, distance_km=5.0, tz="UTC", preview=True))
    with pytest.raises(gate.GateError, match="does not match"):
        activity.cmd_create_manual(_args(name=TEST_NAME, sport="walking",  # mutated sport
                                         start="2026-06-03T07:00:00.000",
                                         duration_min=30, distance_km=5.0, tz="UTC",
                                         confirm=prev["data"]["confirm_token"]))
    assert not any(c[0] == "create_manual_activity" for c in fake.calls)


# --------------------------- helper: create synth ------------------------ #


def _create_synth(fake):
    prev = activity.cmd_create_manual(_args(name=TEST_NAME, sport="running",
                                            start="2026-06-03T07:00:00.000",
                                            duration_min=30, distance_km=5.0, tz="UTC", preview=True))
    out = activity.cmd_create_manual(_args(name=TEST_NAME, sport="running",
                                           start="2026-06-03T07:00:00.000",
                                           duration_min=30, distance_km=5.0, tz="UTC",
                                           confirm=prev["data"]["confirm_token"]))
    return str(out["data"]["activityId"])


# ------------------------------- rename ---------------------------------- #


def test_rename_real_activity_allowed_through_gate(fake):
    """PRODUCTION: renaming a real activity is allowed (non-destructive edit;
    gate + consent(ask) + audit apply; no [COACH-TEST] requirement)."""
    prev = activity.cmd_rename(_args(id=REAL_ID, name="Easy recovery jog", preview=True))
    assert prev["data"]["summary"]["current_name"] == "Morning Run"
    assert prev["data"]["summary"]["new_name"] == "Easy recovery jog"
    activity.cmd_rename(_args(id=REAL_ID, name="Easy recovery jog",
                             confirm=prev["data"]["confirm_token"]))
    assert fake.acts[REAL_ID]["activityName"] == "Easy recovery jog"


def test_rename_preview_then_confirm(fake):
    aid = _create_synth(fake)
    prev = activity.cmd_rename(_args(id=aid, name="[COACH-TEST] renamed", preview=True))
    assert prev["data"]["summary"]["current_name"] == TEST_NAME
    activity.cmd_rename(_args(id=aid, name="[COACH-TEST] renamed",
                             confirm=prev["data"]["confirm_token"]))
    assert fake.acts[aid]["activityName"] == "[COACH-TEST] renamed"
    assert audit_cmd.query_events(action="edit_activity")


def test_rename_to_real_name_allowed(fake):
    """PRODUCTION: renaming to a real (non-[COACH-TEST]) name is allowed."""
    aid = _create_synth(fake)
    prev = activity.cmd_rename(_args(id=aid, name="Real Run", preview=True))
    assert prev["data"]["summary"]["new_name"] == "Real Run"
    activity.cmd_rename(_args(id=aid, name="Real Run", confirm=prev["data"]["confirm_token"]))
    assert fake.acts[aid]["activityName"] == "Real Run"


# ------------------------------- retype ---------------------------------- #


def test_retype_preview_then_confirm(fake):
    aid = _create_synth(fake)
    prev = activity.cmd_retype(_args(id=aid, type="walking", preview=True))
    assert prev["data"]["summary"]["new_type"] == "walking"
    activity.cmd_retype(_args(id=aid, type="walking",
                             confirm=prev["data"]["confirm_token"]))
    assert fake.acts[aid]["activityType"]["typeKey"] == "walking"


def test_retype_unknown_type_refused(fake):
    aid = _create_synth(fake)
    with pytest.raises(errors.BadInputError, match="unknown activity type"):
        activity.cmd_retype(_args(id=aid, type="quidditch", preview=True))


# ------------------------------- delete ---------------------------------- #


def test_delete_provenance_guard_refuses_real_id(fake):
    # PROVENANCE GUARD (REAL safety, preserved): a real activity ("Morning Run")
    # the coach did NOT create is never deletable, even at preview.
    with pytest.raises(errors.BadInputError, match="NOT created by the coach"):
        activity.cmd_delete(_args(id=REAL_ID, preview=True))
    assert REAL_ID in fake.acts  # untouched


def test_delete_provenance_guard_refuses_real_even_with_allow_real(fake):
    # --allow-real is a vestigial no-op; the provenance guard still refuses.
    with pytest.raises(errors.BadInputError, match="NOT created by the coach"):
        activity.cmd_delete(_args(id=REAL_ID, preview=True, allow_real=True))
    assert REAL_ID in fake.acts


def test_delete_bare_preview_shows_object_and_echo(fake):
    aid = _create_synth(fake)
    env = activity.cmd_delete(_args(id=aid))  # bare = preview
    assert env["data"]["mode"] == "preview"
    assert env["data"]["will_delete"]["name"] == TEST_NAME
    assert "echo_code" in env["data"]
    assert aid in fake.acts  # nothing deleted


def test_delete_wrong_echo_refused(fake):
    aid = _create_synth(fake)
    prev = activity.cmd_delete(_args(id=aid, preview=True))
    with pytest.raises(gate.GateError, match="echo code"):
        activity.cmd_delete(_args(id=aid, confirm=prev["data"]["confirm_token"], echo="ZZZZ"))
    assert aid in fake.acts


def test_delete_confirm_deletes_synthetic_and_audits(fake):
    aid = _create_synth(fake)
    prev = activity.cmd_delete(_args(id=aid, preview=True))
    out = activity.cmd_delete(_args(id=aid, confirm=prev["data"]["confirm_token"],
                                    echo=prev["data"]["echo_code"]))
    assert out["data"]["reversible"] is False
    assert aid not in fake.acts
    assert REAL_ID in fake.acts  # real activity intact
    ev = audit_cmd.query_events(action="delete_activity")
    assert len(ev) == 1 and ev[0]["result"] == "deleted"


def test_delete_unknown_id_refused(fake):
    with pytest.raises(errors.NotFoundError, match="not found"):
        activity.cmd_delete(_args(id="404404", preview=True))


# ----------- SP-7 forged-audit bypass closure (CRITICAL fix) ------------- #


def test_forged_provenance_via_public_audit_cli_is_refused(fake):
    """The forgery vector is CLOSED at its source: the public `gcoach audit log`
    CLI REFUSES to append any write-action event (the only supported way to add
    provenance is the real in-process append during a gated create/confirm). So
    a real activity the coach did not create can never gain forged provenance,
    and the delete provenance guard therefore stays effective."""
    # Attempt to forge create_activity provenance for the REAL id via the CLI.
    ev = json.dumps({"action": "create_activity", "account": "default",
                     "garmin_object_id": REAL_ID, "object_type": "activity",
                     "name": "Morning Run"})
    with pytest.raises(errors.BadInputError, match="write-action"):
        audit_cmd.cmd_log(SimpleNamespace(account="default", event=ev))
    # No provenance was created -> delete is still refused by the provenance guard.
    assert REAL_ID not in activity._created_activity_ids("default")
    with pytest.raises(errors.BadInputError, match="NOT created by the coach"):
        activity.cmd_delete(_args(id=REAL_ID, preview=True))
    assert REAL_ID in fake.acts  # untouched


def test_audit_log_refuses_write_action_event():
    """The public `gcoach audit log` CLI must reject manual append of any
    write-action event (the forgery vector). Exit kind = bad_input (exit 2)."""
    for action in ("create_activity", "import_file", "delete_activity", "add_weigh_in"):
        ev = json.dumps({"action": action, "account": "default",
                         "garmin_object_id": REAL_ID, "object_type": "activity"})
        with pytest.raises(errors.BadInputError, match="write-action"):
            audit_cmd.cmd_log(SimpleNamespace(account="default", event=ev))
        assert audit_cmd.query_events(action=action) == []  # nothing written


def test_audit_log_still_allows_informational_event():
    """Non-write/informational events remain appendable via `audit log`."""
    ev = json.dumps({"action": "note", "account": "default", "name": "hello"})
    env = audit_cmd.cmd_log(SimpleNamespace(account="default", event=ev))
    assert env["data"]["event"]["action"] == "note"


def test_legit_synthetic_create_delete_round_trip_still_works(fake):
    """End-to-end: a [COACH-TEST] synthetic create (real internal append during
    the gated confirm) is still deletable — name guard AND provenance both pass."""
    aid = _create_synth(fake)
    assert aid in fake.acts
    # provenance came from the real in-process append during create confirm
    assert aid in activity._created_activity_ids("default")
    prev = activity.cmd_delete(_args(id=aid, preview=True))
    out = activity.cmd_delete(_args(id=aid, confirm=prev["data"]["confirm_token"],
                                    echo=prev["data"]["echo_code"]))
    assert out["data"]["reversible"] is False
    assert aid not in fake.acts
    assert REAL_ID in fake.acts  # real activity intact


# ------------------------- archive import / upload ----------------------- #


def test_archive_import_bare_preview(fake, tmp_path):
    f = tmp_path / "[COACH-TEST]-run.gpx"
    f.write_text("<gpx></gpx>")
    env = activity.cmd_import(_args(file=str(f)))
    assert env["data"]["mode"] == "preview"
    assert "sha256" in env["data"]["summary"]
    assert not any(c[0] == "import_activity" for c in fake.calls)


def test_archive_import_preview_then_confirm_captures_id(fake, tmp_path):
    f = tmp_path / "[COACH-TEST]-run.gpx"
    f.write_text("<gpx></gpx>")
    prev = activity.cmd_import(_args(file=str(f), preview=True))
    out = activity.cmd_import(_args(file=str(f), confirm=prev["data"]["confirm_token"]))
    aid = str(out["data"]["activityId"])
    assert aid in fake.acts
    ev = audit_cmd.query_events(action="import_file")
    assert len(ev) == 1 and str(ev[0]["garmin_object_id"]) == aid


def test_archive_upload_confirm(fake, tmp_path):
    f = tmp_path / "[COACH-TEST]-ride.tcx"
    f.write_text("<tcx></tcx>")
    prev = activity.cmd_upload(_args(file=str(f), preview=True))
    out = activity.cmd_upload(_args(file=str(f), confirm=prev["data"]["confirm_token"]))
    assert str(out["data"]["activityId"]) in fake.acts


def test_archive_bad_extension_refused(fake, tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("hi")
    with pytest.raises(errors.BadInputError, match="unsupported file extension"):
        activity.cmd_import(_args(file=str(f), preview=True))


def test_archive_missing_file_refused(fake):
    with pytest.raises(errors.InvalidFileError, match="file not found"):
        activity.cmd_import(_args(file="/nope/missing.fit", preview=True))

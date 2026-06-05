"""SP-6 blood-pressure write unit tests — gated add/delete with a FAKE client.

NO GARMIN. A FakeGarmin serves an in-memory BP store keyed by `version` so the
gated add/delete loop runs end-to-end without any network. BP is the MOST
SENSITIVE health write and is USER-INITIATED LOGGING ONLY. We assert:
  - range validation refuses out-of-range vitals (local guard, no network)
  - SYNTHETIC-NOTE guard refuses a real-looking reading (no [COACH-TEST] marker
    or non-canonical vitals) without --allow-real (which is INERT/OFF)
  - a bare write defaults to PREVIEW and creates nothing
  - add_blood_pressure: preview->confirm mints a token, adds, CAPTURES the
    returned version, audits it (garmin_object_id = version)
  - add confirm with a MUTATED vital is refused (fingerprint mismatch)
  - delete_blood_pressure: DESTRUCTIVE (echo required); preview RESOLVES & SHOWS
    the reading; PROVENANCE guard refuses any version we did not add (incl. a
    real/forged reading); deletes only our synthetic version; account empty again
  - account starts and ends EMPTY (no residue)
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402
from garmin_coach_cli.commands import health  # noqa: E402

NOW_AT = "2026-06-03T08:00:00"
TEST_NOTE = "[COACH-TEST] synthetic reading"
# A REAL-looking reading nobody should be able to write during testing.
REAL_VERSION = "1700000000111"


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _consent_ask(monkeypatch):
    """Enable the BP write actions (default consent is DENY). The gate still
    requires preview->confirm (+echo for delete); this just lifts the matrix
    deny so the gated flow itself can be exercised."""
    from garmin_coach_cli.commands import consent as consent_cmd
    base = consent_cmd.default_consent()
    for a in ("add_blood_pressure", "delete_blood_pressure"):
        base["permissions"][a] = "ask"
    monkeypatch.setattr(health.consent_cmd, "load_consent", lambda: base)


class FakeGarmin:
    """In-memory blood-pressure store keyed by `version`. Starts EMPTY."""

    def __init__(self, seed_real: bool = False):
        self.readings: dict[str, dict] = {}
        self._next = 9000000000000
        self.calls: list[tuple] = []
        if seed_real:
            # A pre-existing REAL reading the coach never added (provenance test).
            self.readings[REAL_VERSION] = {
                "version": int(REAL_VERSION), "systolic": 135, "diastolic": 88,
                "pulse": 72, "notes": "morning cuff", "sourceType": "MANUAL",
                "measurementTimestampLocal": "2026-06-01T07:00:00.0",
                "calendarDate": "2026-06-01"}

    def get_blood_pressure(self, startdate, enddate=None):
        enddate = enddate or startdate
        self.calls.append(("get_blood_pressure", startdate, enddate))
        ms = [r for r in self.readings.values()
              if startdate <= r["calendarDate"] <= enddate]
        return {"measurementSummaries": [{"measurements": ms}] if ms else []}

    def set_blood_pressure(self, systolic, diastolic, pulse, timestamp="", notes=""):
        self.calls.append(("set_blood_pressure", systolic, diastolic, pulse, notes))
        # Mirror the library's range guard.
        for name, val, lo, hi in (("systolic", systolic, 70, 260),
                                   ("diastolic", diastolic, 40, 150),
                                   ("pulse", pulse, 20, 250)):
            if not isinstance(val, int) or not (lo <= val <= hi):
                raise ValueError(f"{name} out of range")
        ver = str(self._next); self._next += 1
        cdate = (timestamp or NOW_AT)[:10]
        self.readings[ver] = {"version": int(ver), "systolic": systolic,
                              "diastolic": diastolic, "pulse": pulse, "notes": notes,
                              "sourceType": "MANUAL",
                              "measurementTimestampLocal": timestamp,
                              "calendarDate": cdate}
        return {"version": int(ver)}

    def delete_blood_pressure(self, version, cdate):
        self.calls.append(("delete_blood_pressure", version, cdate))
        self.readings.pop(str(version), None)
        return {"ok": True}


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin()
    monkeypatch.setattr(health, "_client", lambda args: fg)
    return fg


@pytest.fixture
def fake_with_real(monkeypatch):
    fg = FakeGarmin(seed_real=True)
    monkeypatch.setattr(health, "_client", lambda args: fg)
    return fg


def _args(**kw):
    base = dict(account="default", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _add_synth(fake):
    """Add the canonical synthetic reading via the gated path; return (version, cdate)."""
    prev = health.cmd_bp_add(_args(systolic=120, diastolic=80, pulse=60,
                                   at=NOW_AT, note=TEST_NOTE, preview=True))
    out = health.cmd_bp_add(_args(systolic=120, diastolic=80, pulse=60, at=NOW_AT,
                                  note=TEST_NOTE, confirm=prev["data"]["confirm_token"]))
    return str(out["data"]["version"]), out["data"]["date"]


# ------------------------------ range validation ------------------------- #


def test_add_range_validation_refuses_out_of_range(fake):
    for kw in (dict(systolic=300, diastolic=80, pulse=60),
               dict(systolic=120, diastolic=10, pulse=60),
               dict(systolic=120, diastolic=80, pulse=5)):
        with pytest.raises(errors.BadInputError, match="must be an integer in"):
            health.cmd_bp_add(_args(at=NOW_AT, note=TEST_NOTE, preview=True, **kw))
    assert not any(c[0] == "set_blood_pressure" for c in fake.calls)


# ------------------------------ synthetic guard -------------------------- #


def test_preview_real_reading_allowed_and_flagged_real(fake):
    # PREVIEW of a real reading is ALLOWED (writes nothing) so the coach can show
    # the user + ask approval. In production it is flagged not-synthetic (no
    # refusal warning — the confirm WILL write a real reading on approval).
    env = health.cmd_bp_add(_args(systolic=118, diastolic=76, pulse=58,
                                  at=NOW_AT, note="evening cuff", preview=True))
    assert env["data"]["mode"] == "preview"
    assert env["data"]["is_synthetic_test"] is False
    assert not any("synthetic-write guard" in w for w in env["warnings"])
    assert not any(c[0] == "set_blood_pressure" for c in fake.calls)
    assert fake.readings == {}  # preview writes nothing


def test_real_reading_written_on_confirm(fake):
    """PRODUCTION: a REAL blood-pressure reading is logged on confirm with a
    valid token (no synthetic-only restriction). The agent still must be GIVEN
    the numbers — cmd_bp_add requires explicit --systolic/--diastolic/--pulse."""
    prev = health.cmd_bp_add(_args(systolic=118, diastolic=76, pulse=58,
                                   at=NOW_AT, note="evening cuff", preview=True))
    token = prev["data"]["confirm_token"]
    out = health.cmd_bp_add(_args(systolic=118, diastolic=76, pulse=58, at=NOW_AT,
                                  note="evening cuff", confirm=token))
    assert out["data"]["mode"] == "confirm"
    assert out["data"]["systolic"] == 118
    assert out["data"]["is_test_artifact"] is False
    assert any(c[0] == "set_blood_pressure" for c in fake.calls)
    assert len(fake.readings) == 1


def test_real_reading_tokenless_confirm_refused(fake):
    """A real reading still cannot be written without a valid token."""
    with pytest.raises(gate.GateError):
        health.cmd_bp_add(_args(systolic=118, diastolic=76, pulse=58, at=NOW_AT,
                                note="evening cuff", confirm="bogus-token"))
    assert fake.readings == {}


# ------------------------------ bp add ----------------------------------- #


def test_add_bare_defaults_to_preview_no_write(fake):
    env = health.cmd_bp_add(_args(systolic=120, diastolic=80, pulse=60,
                                  at=NOW_AT, note=TEST_NOTE))
    assert env["data"]["mode"] == "preview"
    assert "confirm_token" in env["data"]
    assert "echo_code" not in env["data"]  # add is non-destructive
    assert not any(c[0] == "set_blood_pressure" for c in fake.calls)
    assert fake.readings == {}  # nothing written


def test_add_preview_then_confirm_captures_version_and_audits(fake):
    assert fake.readings == {}  # account starts EMPTY
    version, cdate = _add_synth(fake)
    assert version in fake.readings  # the one synthetic reading is present
    assert len(fake.readings) == 1
    events = audit_cmd.query_events(action="add_blood_pressure")
    assert len(events) == 1
    assert str(events[0]["garmin_object_id"]) == version
    assert events[0]["object_type"] == "blood_pressure"
    assert events[0]["is_test_artifact"] is True
    assert events[0]["undo"]["reversible"] is True
    # only a non-replayable token REF is stored, never the full token
    assert "." not in (events[0]["confirm_token_ref"] or "")


def test_add_confirm_with_mutated_action_refused(fake):
    # Mutate a fingerprinted field (the timestamp) that survives the synthetic
    # guard, proving the GATE refuses an action changed since it was previewed.
    prev = health.cmd_bp_add(_args(systolic=120, diastolic=80, pulse=60,
                                   at=NOW_AT, note=TEST_NOTE, preview=True))
    token = prev["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="does not match"):
        health.cmd_bp_add(_args(systolic=120, diastolic=80, pulse=60,
                                at="2026-06-03T09:30:00", note=TEST_NOTE, confirm=token))
    assert not any(c[0] == "set_blood_pressure" for c in fake.calls)
    assert fake.readings == {}


# ------------------------------ bp delete -------------------------------- #


def test_delete_bare_preview_shows_reading_and_echo(fake):
    version, cdate = _add_synth(fake)
    env = health.cmd_bp_delete(_args(version=version, date=cdate))  # bare
    assert env["data"]["mode"] == "preview"
    wd = env["data"]["will_delete"]
    assert wd["systolic"] == 120 and wd["diastolic"] == 80 and wd["pulse"] == 60
    assert "echo_code" in env["data"]
    assert version in fake.readings  # nothing deleted


def test_delete_wrong_echo_refused(fake):
    version, cdate = _add_synth(fake)
    prev = health.cmd_bp_delete(_args(version=version, date=cdate, preview=True))
    with pytest.raises(gate.GateError, match="echo code"):
        health.cmd_bp_delete(_args(version=version, date=cdate,
                                   confirm=prev["data"]["confirm_token"], echo="ZZZZ"))
    assert version in fake.readings


def test_delete_confirm_deletes_synthetic_and_audits_empty(fake):
    version, cdate = _add_synth(fake)
    prev = health.cmd_bp_delete(_args(version=version, date=cdate, preview=True))
    out = health.cmd_bp_delete(_args(version=version, date=cdate,
                                     confirm=prev["data"]["confirm_token"],
                                     echo=prev["data"]["echo_code"]))
    assert out["data"]["reversible"] is False
    assert version not in fake.readings
    assert fake.readings == {}  # account EMPTY again == pre-snapshot
    events = audit_cmd.query_events(action="delete_blood_pressure")
    assert len(events) == 1 and events[0]["result"] == "deleted"


def test_delete_provenance_guard_refuses_real_reading(fake_with_real):
    # the REAL reading was never added by us -> refused even at preview
    with pytest.raises(errors.BadInputError, match="NOT added by the coach"):
        health.cmd_bp_delete(_args(version=REAL_VERSION, date="2026-06-01", preview=True))
    assert REAL_VERSION in fake_with_real.readings  # never touched
    # --allow-real is INERT: still refused
    with pytest.raises(errors.BadInputError, match="NOT added by the coach"):
        health.cmd_bp_delete(_args(version=REAL_VERSION, date="2026-06-01",
                                   preview=True, allow_real=True))
    assert REAL_VERSION in fake_with_real.readings


def test_delete_unknown_version_refused(fake):
    with pytest.raises(errors.NotFoundError, match="not found"):
        health.cmd_bp_delete(_args(version="123", date="2026-06-03", preview=True))


def test_delete_forged_version_with_real_provenance_refused(fake):
    # add a synthetic reading (so SOME provenance exists), then try to delete a
    # DIFFERENT version that exists but was never added by us -> refused.
    _add_synth(fake)
    # inject a non-provenance reading directly into the store (simulates a real one)
    fake.readings[REAL_VERSION] = {"version": int(REAL_VERSION), "systolic": 140,
                                   "diastolic": 90, "pulse": 80, "notes": "real",
                                   "sourceType": "MANUAL",
                                   "measurementTimestampLocal": "2026-06-03T07:00:00.0",
                                   "calendarDate": "2026-06-03"}
    with pytest.raises(errors.BadInputError, match="NOT added by the coach"):
        health.cmd_bp_delete(_args(version=REAL_VERSION, date="2026-06-03", preview=True))
    assert REAL_VERSION in fake.readings


def test_full_round_trip_account_empty_before_and_after(fake):
    assert fake.readings == {}  # EMPTY before
    version, cdate = _add_synth(fake)
    assert len(fake.readings) == 1
    prev = health.cmd_bp_delete(_args(version=version, date=cdate, preview=True))
    health.cmd_bp_delete(_args(version=version, date=cdate,
                               confirm=prev["data"]["confirm_token"],
                               echo=prev["data"]["echo_code"]))
    assert fake.readings == {}  # EMPTY after == pre-snapshot, zero residue
    assert len(audit_cmd.query_events(action="add_blood_pressure")) == 1
    assert len(audit_cmd.query_events(action="delete_blood_pressure")) == 1

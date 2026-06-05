"""S22 gear unit tests — reads + gated writes with a FAKE client.

NO GARMIN. The real account has ZERO gear and the library has no gear-CREATE
method, so there is NO live gear probe (see commands/gear.py docstring). These
MOCK tests prove the gear write PATHS (gate flow, fingerprint identity, audit,
undo, destructive echo on remove) end-to-end against a FakeGarmin. We assert:
  - list/defaults reads honestly say "no gear registered" when empty
  - set-default / attach: bare = preview; preview->confirm; audited
  - confirm with a MUTATED field is refused (fp mismatch)
  - remove: DESTRUCTIVE (echo required); wrong echo refused; reversible undo
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402
from garmin_coach_cli.commands import gear  # noqa: E402

GEAR_UUID = "test-gear-uuid-0001"
ACT_ID = "900000123"


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _consent_ask(monkeypatch):
    from garmin_coach_cli.commands import consent as consent_cmd
    base = consent_cmd.default_consent()
    for a in ("set_gear_default", "attach_gear", "remove_gear"):
        base["permissions"][a] = "ask"
    monkeypatch.setattr(gear.consent_cmd, "load_consent", lambda: base)


class FakeGarmin:
    """In-memory gear store. Starts EMPTY (mirrors the real account)."""

    def __init__(self, with_gear=False):
        self.gear: list[dict] = []
        self.defaults: dict[str, str] = {}
        self.links: set[tuple] = set()
        self.calls: list[tuple] = []
        if with_gear:
            self.gear.append({"uuid": GEAR_UUID, "displayName": "[COACH-TEST] shoes",
                              "gearTypeName": "Shoes", "gearStatusName": "active",
                              "maximumMeters": 800000, "totalDistance": 0})

    def get_gear(self, upn):
        self.calls.append(("get_gear", upn))
        return list(self.gear)

    def get_gear_stats(self, uuid):
        return {"uuid": uuid, "totalDistance": 0} if any(g["uuid"] == uuid for g in self.gear) else {}

    def get_gear_defaults(self, upn):
        return [{"activityTypePk": k, "gearUuid": v} for k, v in self.defaults.items()]

    def get_gear_activities(self, uuid, limit=1000):
        return []

    def set_gear_default(self, activityType, gearUUID, defaultGear=True):
        self.calls.append(("set_gear_default", activityType, gearUUID, defaultGear))
        if defaultGear:
            self.defaults[activityType] = gearUUID
        else:
            self.defaults.pop(activityType, None)
        return {"ok": True}

    def add_gear_to_activity(self, gearUUID, activity_id):
        self.calls.append(("add_gear_to_activity", gearUUID, activity_id))
        self.links.add((gearUUID, str(activity_id)))
        return {"ok": True}

    def remove_gear_from_activity(self, gearUUID, activity_id):
        self.calls.append(("remove_gear_from_activity", gearUUID, activity_id))
        self.links.discard((gearUUID, str(activity_id)))
        return {"ok": True}


@pytest.fixture
def fake_empty(monkeypatch):
    fg = FakeGarmin(with_gear=False)
    monkeypatch.setattr(gear, "_client", lambda args: fg)
    return fg


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin(with_gear=True)
    monkeypatch.setattr(gear, "_client", lambda args: fg)
    return fg


def _args(**kw):
    base = dict(account="127072248", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------- reads ----------------------------------- #


def test_list_empty_says_no_gear(fake_empty):
    env = gear.cmd_list(_args())
    assert env["data"]["count"] == 0
    assert env["data"]["availability"] == "unavailable"
    assert any("no gear registered" in w for w in env["warnings"])


def test_defaults_empty(fake_empty):
    env = gear.cmd_defaults(_args())
    assert any("no gear" in w.lower() for w in env["warnings"])


def test_list_with_gear(fake):
    env = gear.cmd_list(_args())
    assert env["data"]["count"] == 1
    assert env["data"]["uuids"] == [GEAR_UUID]


# ----------------------------- set-default ------------------------------- #


def test_set_default_bare_is_preview(fake):
    env = gear.cmd_set_default(_args(uuid=GEAR_UUID, activity_type="running", default=True))
    assert env["data"]["mode"] == "preview"
    assert not any(c[0] == "set_gear_default" for c in fake.calls)


def test_set_default_preview_then_confirm_and_audit(fake):
    prev = gear.cmd_set_default(_args(uuid=GEAR_UUID, activity_type="running", default=True, preview=True))
    assert "echo_code" not in prev["data"]
    gear.cmd_set_default(_args(uuid=GEAR_UUID, activity_type="running", default=True,
                              confirm=prev["data"]["confirm_token"]))
    assert fake.defaults["running"] == GEAR_UUID
    ev = audit_cmd.query_events(action="set_gear_default")
    assert len(ev) == 1 and str(ev[0]["garmin_object_id"]) == GEAR_UUID
    assert ev[0]["undo"]["reversible"] is True


def test_set_default_mutated_refused(fake):
    prev = gear.cmd_set_default(_args(uuid=GEAR_UUID, activity_type="running", default=True, preview=True))
    with pytest.raises(gate.GateError, match="does not match"):
        gear.cmd_set_default(_args(uuid=GEAR_UUID, activity_type="cycling", default=True,
                                   confirm=prev["data"]["confirm_token"]))
    assert "running" not in fake.defaults


# ------------------------------- attach ---------------------------------- #


def test_attach_preview_then_confirm(fake):
    prev = gear.cmd_attach(_args(uuid=GEAR_UUID, activity_id=ACT_ID, preview=True))
    gear.cmd_attach(_args(uuid=GEAR_UUID, activity_id=ACT_ID, confirm=prev["data"]["confirm_token"]))
    assert (GEAR_UUID, ACT_ID) in fake.links
    assert audit_cmd.query_events(action="attach_gear")


def test_attach_bare_is_preview(fake):
    env = gear.cmd_attach(_args(uuid=GEAR_UUID, activity_id=ACT_ID))
    assert env["data"]["mode"] == "preview"
    assert not any(c[0] == "add_gear_to_activity" for c in fake.calls)


# ------------------------------- remove ---------------------------------- #


def test_remove_bare_preview_has_echo(fake):
    fake.links.add((GEAR_UUID, ACT_ID))
    env = gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID))
    assert env["data"]["mode"] == "preview"
    assert env["data"]["destructive"] is True
    assert "echo_code" in env["data"]
    assert (GEAR_UUID, ACT_ID) in fake.links  # nothing removed


def test_remove_wrong_echo_refused(fake):
    fake.links.add((GEAR_UUID, ACT_ID))
    prev = gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID, preview=True))
    with pytest.raises(gate.GateError, match="echo code"):
        gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID,
                              confirm=prev["data"]["confirm_token"], echo="ZZZZ"))
    assert (GEAR_UUID, ACT_ID) in fake.links


def test_remove_confirm_removes_and_audits(fake):
    fake.links.add((GEAR_UUID, ACT_ID))
    prev = gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID, preview=True))
    out = gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID,
                                confirm=prev["data"]["confirm_token"], echo=prev["data"]["echo_code"]))
    assert (GEAR_UUID, ACT_ID) not in fake.links
    assert out["data"]["reversible"] is True  # re-attach restores
    ev = audit_cmd.query_events(action="remove_gear")
    assert len(ev) == 1 and ev[0]["result"] == "removed"


def test_attach_remove_roundtrip_back_to_empty(fake):
    # the mock analogue of the live probe: attach -> remove -> link set empty
    p1 = gear.cmd_attach(_args(uuid=GEAR_UUID, activity_id=ACT_ID, preview=True))
    gear.cmd_attach(_args(uuid=GEAR_UUID, activity_id=ACT_ID, confirm=p1["data"]["confirm_token"]))
    assert (GEAR_UUID, ACT_ID) in fake.links
    p2 = gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID, preview=True))
    gear.cmd_remove(_args(uuid=GEAR_UUID, activity_id=ACT_ID,
                          confirm=p2["data"]["confirm_token"], echo=p2["data"]["echo_code"]))
    assert fake.links == set()  # back to empty

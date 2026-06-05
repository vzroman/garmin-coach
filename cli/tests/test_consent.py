"""S03 consent tests — show/set/check, quiet-hours, destructive, reset.

No Garmin; the only I/O is the local consent.json under a tmp memory root.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import consent as C  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default")
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------- defaults -------------------------------- #


def test_show_returns_default_matrix():
    env = C.cmd_show(_args())
    data = env["data"]
    assert data["permissions"]["schedule_workout"] == "ask"
    assert data["permissions"]["write_data"] == "deny"
    assert data["permissions"]["write_gear"] == "deny"
    assert data["permissions"]["write_blood_pressure"] == "deny"
    assert data["permissions"]["write_weigh_in"] == "deny"
    assert data["automatic_writes_enabled"] is False
    assert "delete_workout" in data["destructive_actions"]
    assert "unschedule_workout" in data["destructive_actions"]


# --------------------------------- set ----------------------------------- #


def test_set_persists():
    C.cmd_set(_args(action="schedule_workout", decision="ask"))
    C.cmd_set(_args(action="upload_workout", decision="allow"))
    env = C.cmd_show(_args())
    assert env["data"]["permissions"]["upload_workout"] == "allow"
    # reload from disk fresh
    loaded = C.load_consent()
    assert loaded["permissions"]["upload_workout"] == "allow"


def test_set_invalid_decision_rejected():
    with pytest.raises(errors.BadInputError):
        C.cmd_set(_args(action="schedule_workout", decision="maybe"))


def test_set_destructive_allow_warns():
    env = C.cmd_set(_args(action="delete_workout", decision="allow"))
    assert any("does NOT skip approval" in w for w in env["warnings"])


# -------------------------------- check ---------------------------------- #


def test_check_ask_requires_confirm():
    d = C.cmd_check(_args(action="schedule_workout", at=None))["data"]
    assert d["decision"] == "ask"
    assert d["requires_confirm"] is True
    assert d["requires_echo"] is False


def test_check_deny_blocks():
    d = C.cmd_check(_args(action="write_data", at=None))["data"]
    assert d["decision"] == "deny"
    assert d["requires_confirm"] is False


def test_check_destructive_ignores_allow():
    C.cmd_set(_args(action="delete_workout", decision="allow"))
    d = C.cmd_check(_args(action="delete_workout", at=None))["data"]
    assert d["destructive"] is True
    # allow downgraded to ask because destructive
    assert d["decision"] == "ask"
    assert d["requires_confirm"] is True
    assert d["requires_echo"] is True


def test_check_unknown_action_defaults_ask():
    d = C.cmd_check(_args(action="frobnicate", at=None))["data"]
    assert d["decision"] == "ask"


# ----------------------------- quiet hours ------------------------------- #


def test_quiet_hours_set_and_show():
    C.cmd_quiet_hours_set(_args(tz="Asia/Aqtobe", start="22:00", end="07:00"))
    qh = C.cmd_quiet_hours_show(_args())["data"]["quiet_hours"]
    assert qh["enabled"] is True
    assert qh["tz"] == "Asia/Aqtobe"
    assert qh["start"] == "22:00"


def test_quiet_hours_bad_tz_rejected():
    with pytest.raises(errors.BadInputError):
        C.cmd_quiet_hours_set(_args(tz="Mars/Olympus", start="22:00", end="07:00"))


def test_check_inside_quiet_hours_downgrades_allow():
    C.cmd_set(_args(action="schedule_workout", decision="allow"))
    C.cmd_quiet_hours_set(_args(tz="UTC", start="22:00", end="07:00"))
    # 23:30 UTC is inside the wrap-past-midnight window
    d = C.cmd_check(_args(action="schedule_workout", at="2035-01-13T23:30:00Z"))["data"]
    assert d["in_quiet_hours"] is True
    assert d["decision"] == "ask"  # allow downgraded


def test_check_outside_quiet_hours_keeps_allow():
    C.cmd_set(_args(action="schedule_workout", decision="allow"))
    C.cmd_quiet_hours_set(_args(tz="UTC", start="22:00", end="07:00"))
    d = C.cmd_check(_args(action="schedule_workout", at="2035-01-13T12:00:00Z"))["data"]
    assert d["in_quiet_hours"] is False
    assert d["decision"] == "allow"


def test_quiet_hours_non_wrapping_window():
    C.cmd_quiet_hours_set(_args(tz="UTC", start="09:00", end="17:00"))
    consent = C.load_consent()
    inside, _ = C._in_quiet_hours(consent, "2035-01-13T10:00:00Z")
    outside, _ = C._in_quiet_hours(consent, "2035-01-13T18:00:00Z")
    assert inside is True
    assert outside is False


# -------------------------------- reset ---------------------------------- #


def test_reset_restores_defaults():
    C.cmd_set(_args(action="schedule_workout", decision="allow"))
    C.cmd_quiet_hours_set(_args(tz="UTC", start="22:00", end="07:00"))
    C.cmd_reset(_args())
    d = C.cmd_show(_args())["data"]
    assert d["permissions"]["schedule_workout"] == "ask"
    assert d["quiet_hours"]["enabled"] is False


# -------------------- Phase 3 fine-grained actions (SP-0) ---------------- #

PHASE3_WRITE_ACTIONS = [
    "edit_activity", "create_activity", "delete_activity",
    "attach_gear", "remove_gear", "set_gear_default",
    "add_hydration", "add_weigh_in", "delete_weigh_in", "add_body_composition",
    "add_blood_pressure", "delete_blood_pressure", "import_file",
]
PHASE3_DESTRUCTIVE = [
    "delete_activity", "delete_weigh_in", "delete_blood_pressure", "remove_gear",
]


def test_phase3_actions_ask_by_default():
    """PRODUCTION: every fine-grained coach write action defaults to `ask`
    (preview->confirm; never silent)."""
    perms = C.cmd_show(_args())["data"]["permissions"]
    for action in PHASE3_WRITE_ACTIONS:
        assert perms.get(action) == "ask", action


def test_raw_write_still_deny_by_default():
    """raw_write stays DENY (Phase-4 design; never auto-permitted)."""
    perms = C.cmd_show(_args())["data"]["permissions"]
    assert perms.get("raw_write") == "deny"


def test_phase3_destructive_actions_listed():
    dest = C.cmd_show(_args())["data"]["destructive_actions"]
    for action in PHASE3_DESTRUCTIVE:
        assert action in dest, action


def test_phase3_coarse_keys_still_present():
    perms = C.cmd_show(_args())["data"]["permissions"]
    for action in ("write_data", "write_gear", "write_blood_pressure", "write_weigh_in"):
        assert perms.get(action) == "deny", action


def test_phase3_set_ask_then_check_returns_ask():
    """Non-destructive new actions: set ask -> check returns ask, no echo."""
    for action in PHASE3_WRITE_ACTIONS:
        if action in PHASE3_DESTRUCTIVE:
            continue
        C.cmd_set(_args(action=action, decision="ask"))
        d = C.cmd_check(_args(action=action, at=None))["data"]
        assert d["decision"] == "ask", action
        assert d["requires_confirm"] is True, action
        assert d["requires_echo"] is False, action


def test_phase3_destructive_set_ask_then_check_requires_echo():
    for action in PHASE3_DESTRUCTIVE:
        C.cmd_set(_args(action=action, decision="ask"))
        d = C.cmd_check(_args(action=action, at=None))["data"]
        assert d["decision"] == "ask", action
        assert d["destructive"] is True, action
        assert d["requires_echo"] is True, action


def test_phase3_ask_by_default_at_check():
    """PRODUCTION: without an explicit set, every coach write action resolves to
    `ask` at check time (requires a confirm token; never silent). raw_write
    stays deny."""
    for action in PHASE3_WRITE_ACTIONS:
        d = C.cmd_check(_args(action=action, at=None))["data"]
        assert d["decision"] == "ask", action
        assert d["requires_confirm"] is True, action
    draw = C.cmd_check(_args(action="raw_write", at=None))["data"]
    assert draw["decision"] == "deny"
    assert draw["requires_confirm"] is False


def test_phase3_legacy_destructive_list_gains_new_builtins():
    """A pre-Phase-3 consent.json (only the 2 workout destructives) still gains
    the new destructive built-ins on load (no-clobber union)."""
    import json
    path = C._consent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = C.default_consent()
    legacy["destructive_actions"] = ["unschedule_workout", "delete_workout"]
    path.write_text(json.dumps(legacy))
    dest = C.cmd_show(_args())["data"]["destructive_actions"]
    for action in PHASE3_DESTRUCTIVE:
        assert action in dest, action
    # original entries preserved and not duplicated
    assert dest.count("delete_workout") == 1


def test_phase3_destructive_allow_still_downgraded():
    """A destructive new action set to allow is downgraded to ask + echo (Q-D)."""
    C.cmd_set(_args(action="delete_activity", decision="allow"))
    d = C.cmd_check(_args(action="delete_activity", at=None))["data"]
    assert d["decision"] == "ask"
    assert d["requires_echo"] is True

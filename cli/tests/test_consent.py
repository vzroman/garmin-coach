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

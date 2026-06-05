"""S28 checkin tests — add/show/history memory round-trips, merge, guardrails.

No Garmin; the only I/O is local JSON under a tmp memory root.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli import memstore  # noqa: E402
from garmin_coach_cli.commands import checkin as CK  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", date="2026-06-03")
    # every field defaults to None / not-provided
    for f in CK.ALL_FIELDS:
        base.setdefault(f, None)
    base.update(kw)
    return SimpleNamespace(**base)


# --------------------------------- add ----------------------------------- #


def test_add_stores_only_provided_fields():
    env = CK.cmd_add(_args(soreness=6, sleep_subjective=3, illness=True))
    chk = env["data"]["checkin"]
    assert chk == {"soreness": 6, "sleep_subjective": 3, "illness": True}
    # not-provided fields absent
    assert "mood" not in chk and "notes" not in chk
    # persisted to the dated file
    path = memstore.memory_path("checkins", "2026-06-03.json")
    assert path.exists()
    saved = memstore.read_existing(path)
    assert saved["checkin"]["soreness"] == 6
    assert saved["date"] == "2026-06-03"


def test_add_requires_at_least_one_field():
    with pytest.raises(errors.BadInputError):
        CK.cmd_add(_args())


def test_add_merges_over_existing_same_date():
    CK.cmd_add(_args(soreness=6))
    env = CK.cmd_add(_args(mood=7))
    chk = env["data"]["checkin"]
    # prior soreness preserved, mood added
    assert chk["soreness"] == 6
    assert chk["mood"] == 7
    assert env["data"]["fields_updated"] == ["mood"]


def test_add_overlay_updates_existing_field():
    CK.cmd_add(_args(soreness=6))
    env = CK.cmd_add(_args(soreness=2))
    assert env["data"]["checkin"]["soreness"] == 2


def test_bool_flag_only_stored_when_passed():
    env = CK.cmd_add(_args(travel=True, soreness=4))
    assert env["data"]["checkin"]["travel"] is True
    # alcohol not passed -> not stored as False
    assert "alcohol" not in env["data"]["checkin"]


# ------------------------------ guardrails ------------------------------- #


def test_pain_severity_without_location_warns():
    env = CK.cmd_add(_args(pain_severity=5))
    assert any("without pain_location" in w for w in env["warnings"])
    assert env["data"]["checkin"]["pain_severity"] == 5


def test_sensitive_fields_warn_when_stored():
    env = CK.cmd_add(_args(menstrual_symptoms="cramps"))
    assert any("sensitive field" in w for w in env["warnings"])
    assert env["data"]["checkin"]["menstrual_symptoms"] == "cramps"


def test_sensitive_not_stored_when_absent():
    env = CK.cmd_add(_args(soreness=3))
    for f in CK.SENSITIVE_FIELDS:
        assert f not in env["data"]["checkin"]


# --------------------------------- show ---------------------------------- #


def test_show_recalls_checkin():
    CK.cmd_add(_args(soreness=6, mood=7))
    env = CK.cmd_show(_args())
    assert env["data"]["recorded"] is True
    assert env["data"]["checkin"]["soreness"] == 6


def test_show_missing_is_partial_with_warning():
    env = CK.cmd_show(_args(date="2026-01-01"))
    assert env["data"]["recorded"] is False
    assert env["partial"] is True
    assert any("no subjective check-in" in w for w in env["warnings"])


# -------------------------------- history -------------------------------- #


def test_history_lists_recent(monkeypatch):
    # pin "today" by patching the date resolver path via the profile tz fallback:
    # write check-ins on a few explicit dates then list a wide window.
    import datetime as _dt
    today = _dt.date.fromisoformat("2026-06-03")
    for d in (today, today - _dt.timedelta(days=1), today - _dt.timedelta(days=2)):
        CK.cmd_add(_args(date=d.isoformat(), soreness=3))
    # force resolve_date_with_warning("today") -> our pinned today
    monkeypatch.setattr(CK.dates, "resolve_date_with_warning",
                        lambda v: ("2026-06-03", None) if v == "today" else (v, None))
    env = CK.cmd_history(_args(days=7))
    assert env["data"]["count"] == 3
    dates_listed = [it["date"] for it in env["data"]["checkins"]]
    assert dates_listed == sorted(dates_listed, reverse=True)


def test_history_empty_is_partial(monkeypatch):
    monkeypatch.setattr(CK.dates, "resolve_date_with_warning",
                        lambda v: ("2026-06-03", None))
    env = CK.cmd_history(_args(days=5))
    assert env["data"]["count"] == 0
    assert env["partial"] is True

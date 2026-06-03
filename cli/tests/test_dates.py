"""Unit tests for athlete-timezone-aware date resolution (review #4).

today/yesterday must resolve in the athlete's timezone (read from
athlete_profile.json), not the host's UTC clock, so the SP3 readiness loop
doesn't drift a day around midnight. Explicit YYYY-MM-DD passes through. A
missing/unknown tz falls back to UTC with a warning.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import dates, errors  # noqa: E402


def _write_profile(root: Path, timezone: str | None) -> None:
    ap = {"athlete_profile": {}}
    if timezone is not None:
        ap["athlete_profile"]["timezone"] = timezone
    (root / "athlete_profile.json").write_text(json.dumps(ap), encoding="utf-8")


def test_explicit_date_passthrough(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    assert dates.resolve_date("2025-03-14") == "2025-03-14"
    assert dates.resolve_date_with_warning("2025-03-14") == ("2025-03-14", None)


def test_today_uses_athlete_timezone(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    _write_profile(tmp_path, "Asia/Aqtobe")  # UTC+5

    expected = _dt.datetime.now(ZoneInfo("Asia/Aqtobe")).date().isoformat()
    resolved, warning = dates.resolve_date_with_warning("today")
    assert resolved == expected
    assert warning is None


def test_yesterday_uses_athlete_timezone(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    _write_profile(tmp_path, "Asia/Aqtobe")

    expected = (
        _dt.datetime.now(ZoneInfo("Asia/Aqtobe")).date() - _dt.timedelta(days=1)
    ).isoformat()
    assert dates.resolve_date("yesterday") == expected


def test_tz_can_differ_from_utc_near_midnight(tmp_path, monkeypatch):
    """Sanity: an east-of-UTC tz can resolve a different calendar day than UTC."""
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    _write_profile(tmp_path, "Pacific/Kiritimati")  # UTC+14, most extreme east
    aqtobe_today = dates.resolve_date("today")
    # Compare against UTC manually.
    utc_today = _dt.datetime.now(_dt.timezone.utc).date()
    kiri_today = _dt.datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    assert aqtobe_today == kiri_today.isoformat()
    # (kiri >= utc always; this just documents the divergence path exists)
    assert kiri_today >= utc_today


def test_missing_profile_falls_back_to_utc_with_warning(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    # no profile file written
    resolved, warning = dates.resolve_date_with_warning("today")
    assert resolved == _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    assert warning is not None and "UTC" in warning


def test_unknown_timezone_falls_back_to_utc_with_warning(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    _write_profile(tmp_path, "Not/AZone")
    resolved, warning = dates.resolve_date_with_warning("today")
    assert resolved == _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    assert warning is not None and "unknown" in warning.lower()


def test_invalid_date_raises_bad_input(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    with pytest.raises(errors.BadInputError):
        dates.resolve_date("2025-13-99")

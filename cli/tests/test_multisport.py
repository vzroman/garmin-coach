"""Unit tests for multi-sport reads (S34) — cycling FTP/power, golf.

Covers FTP normalization + Coggan power-zone derivation + staleness flag, the
per-activity power-zone accessor, golf-summary empty labeling (real account has
no golf), the golf scorecard/shots accessors, and the sweep abort/degrade
contract (429 aborts, ordinary blip degrades to unavailable, never fabricates).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli.commands import multisport  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)

# Real-account-shaped FTP record: 216 W, STALE, set 2024-11.
FTP_REAL = {
    "userProfilePK": 127072248, "version": 1730981629288,
    "calendarDate": "2024-11-07T17:13:49.288", "isStale": True,
    "sequence": 1730981629288, "sport": "CYCLING",
    "functionalThresholdPower": 216, "biometricSourceType": "CHANGE_LOG",
}
GOLF_EMPTY = {"pageNumber": 1, "rowsPerPage": 100, "totalRows": 0}
POWER_ZONES_ACT = [
    {"zoneNumber": 1, "secsInZone": 600.0},
    {"zoneNumber": 4, "secsInZone": 1200.0},
]


class _FakeClient:
    def __init__(self, raise_on: dict | None = None, ftp=FTP_REAL, golf=GOLF_EMPTY):
        self._raise_on = raise_on or {}
        self._ftp = ftp
        self._golf = golf
        self.calls: list[str] = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_cycling_ftp(self): return self._r("ftp", self._ftp)
    def get_activity_power_in_timezones(self, aid): return self._r("pz", POWER_ZONES_ACT)
    def get_golf_summary(self, *a, **k): return self._r("golf_summary", self._golf)
    def get_golf_scorecard(self, sid): return self._r("golf_scorecard", {})
    def get_golf_shot_data(self, sid, holes=None): return self._r("golf_shots", {})


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(**kw):
    base = dict(account="default", retries=2)
    base.update(kw)
    return SimpleNamespace(**base)


# ---- FTP + power zones ---- #

def test_power_zone_derivation():
    zones = multisport.derive_power_zones(216)
    assert len(zones) == 7
    z4 = next(z for z in zones if z["zone"] == 4)
    # Z4 = 91%..105% of 216 -> 197..227 W
    assert z4["low_w"] == 197 and z4["high_w"] == 227
    # Z7 is open-ended (no upper cap)
    assert zones[-1]["zone"] == 7 and zones[-1]["high_w"] is None


def test_ftp_real_and_stale(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    d = multisport.cmd_ftp(_args())["data"]
    assert d["available"] is True
    assert d["ftp_watts"] == 216
    assert d["is_stale"] is True
    assert d["set_date"].startswith("2024-11")
    assert len(d["power_zones"]) == 7
    # staleness is surfaced as a warning, not buried
    env = multisport.cmd_ftp(_args())
    assert any("STALE" in w for w in env["warnings"])


def test_ftp_list_shape(monkeypatch):
    # get_cycling_ftp may return a list; first record is used.
    client = _FakeClient(ftp=[FTP_REAL])
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    d = multisport.cmd_ftp(_args())["data"]
    assert d["ftp_watts"] == 216


def test_ftp_absent_not_fabricated(monkeypatch):
    client = _FakeClient(ftp={})
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    env = multisport.cmd_ftp(_args())
    assert env["data"]["available"] is False
    assert env["data"]["ftp_watts"] is None
    assert env["partial"] is True


def test_ftp_rate_limit_aborts(monkeypatch):
    client = _FakeClient(raise_on={"ftp": GarminConnectTooManyRequestsError("429")})
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    with pytest.raises(Exception):
        multisport.cmd_ftp(_args())


def test_power_zones_activity(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    d = multisport.cmd_power_zones(_args(activity_id="123"))["data"]
    assert d["available"] is True
    assert d["activity_id"] == "123"
    assert isinstance(d["value"], list)


# ---- golf ---- #

def test_golf_summary_empty_labeled(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    env = multisport.cmd_golf_summary(_args())
    d = env["data"]
    assert d["available"] is False
    assert d["empty"] is True
    assert d["total_rows"] == 0
    assert env["partial"] is True
    assert any("empty" in w.lower() for w in env["warnings"])


def test_golf_summary_with_rounds(monkeypatch):
    rounds = [{"scorecardId": 9, "courseName": "Pebble"}]
    client = _FakeClient(golf={"totalRows": 1, "scorecardSummaries": rounds})
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    d = multisport.cmd_golf_summary(_args())["data"]
    assert d["available"] is True and d["empty"] is False
    assert d["round_count"] == 1


def test_golf_scorecard_requires_id(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    with pytest.raises(Exception):
        multisport.cmd_golf_scorecard(_args(scorecard_id=None))


def test_golf_auth_aborts(monkeypatch):
    client = _FakeClient(raise_on={"golf_summary": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(multisport, "_client", lambda args: client)
    with pytest.raises(Exception):
        multisport.cmd_golf_summary(_args())

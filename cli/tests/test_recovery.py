"""Unit tests for the recovery inputs (S09).

Mirrors the sweep contract: a 429 ABORTS (exit 4), 401 ABORTS (exit 3), an
ordinary null/blip degrades gracefully. Sleep + HRV are NULL on this account ->
labeled unavailable, never fabricated. Also covers the multi-night recovery-debt
computation and the advisory focus hint.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import recovery  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)


# ---- realistic payloads mirroring the live account ---- #

SLEEP_NULL = {"dailySleepDTO": {"calendarDate": "2026-06-01", "sleepTimeSeconds": None,
                                "sleepNeed": {"baseline": 470, "actual": 420, "feedback": "DECREASED"}}}
SLEEP_MEASURED = {"dailySleepDTO": {"sleepTimeSeconds": 25200, "deepSleepSeconds": 5400,
                                    "lightSleepSeconds": 14400, "remSleepSeconds": 5400,
                                    "sleepScores": {"overall": {"value": 78}},
                                    "sleepNeed": {"baseline": 470, "actual": 420}}}
STRESS = {"avgStressLevel": 31, "maxStressLevel": 100}
STRESS_UNWORN = {"avgStressLevel": -1, "maxStressLevel": -1}
BB = [{"charged": 12, "drained": 58,
       "bodyBatteryValuesArray": [[1, 84], [2, 71], [3, 38]]}]
HR = {"restingHeartRate": 60, "lastSevenDaysAvgRestingHeartRate": 61}
HRV_EMPTY: dict = {}
RESP = {"avgWakingRespirationValue": 17.0, "avgSleepRespirationValue": None,
        "lowestRespirationValue": 8.0, "highestRespirationValue": 42.0}
SPO2 = {"averageSpO2": None, "lowestSpO2": None, "lastSevenDaysAvgSpO2": 93.0}


class _FakeClient:
    def __init__(self, raise_on: dict | None = None, sleep=SLEEP_NULL):
        self._raise_on = raise_on or {}
        self._sleep = sleep
        self.calls: list[str] = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_sleep_data(self, d): return self._r("sleep", self._sleep)
    def get_hrv_data(self, d): return self._r("hrv", HRV_EMPTY)
    def get_all_day_stress(self, d): return self._r("stress", STRESS)
    def get_body_battery(self, d): return self._r("bb", BB)
    def get_heart_rates(self, d): return self._r("rhr", HR)
    def get_respiration_data(self, d): return self._r("respiration", RESP)
    def get_spo2_data(self, d): return self._r("spo2", SPO2)
    def get_lifestyle_logging_data(self, d): return self._r("lifestyle", {})


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(**kw):
    base = dict(account="default", retries=2, date="2026-06-01", nights=3, save=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_summary_sleep_hrv_unavailable(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    env = recovery.cmd_summary(_args())
    assert env["ok"] is True
    assert env["partial"] is True
    av = env["data"]["availability"]
    assert av["sleep"] == "unavailable"
    assert av["hrv"] == "unavailable"
    assert av["stress"] == "available"
    assert av["bb"] == "available"
    assert av["rhr"] == "available"
    # explicit honest labels, not silent
    assert any("sleep unavailable" in w for w in env["warnings"])
    assert any("HRV unavailable" in w for w in env["warnings"])


def test_summary_real_signals(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    sig = recovery.cmd_summary(_args())["data"]["signals"]
    assert sig["stress"]["avg_stress"] == 31
    assert sig["bb"]["current_level"] == 38
    assert sig["bb"]["charged"] == 12
    assert sig["rhr"]["resting_hr_bpm"] == 60
    assert sig["rhr"]["delta_vs_7day"] == -1.0
    assert sig["spo2"]["last_seven_days_avg_spo2"] == 93.0


def test_stress_unworn_sentinel_is_unavailable(monkeypatch):
    client = _FakeClient()
    client.get_all_day_stress = lambda d: client._r("stress", STRESS_UNWORN)
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    env = recovery.cmd_summary(_args())
    assert env["data"]["availability"]["stress"] == "unavailable"


def test_multi_night_no_measured_sleep():
    per_night = [
        {"date": "2026-06-01", "sleep": None, "stress": {"avg_stress": 31}, "bb": {"drained": 58, "low": 38}},
        {"date": "2026-05-31", "sleep": None, "stress": {"avg_stress": 28}, "bb": {"drained": 50, "low": 40}},
    ]
    m = recovery.compute_multi_night(per_night)
    assert m["sleep_debt"]["computed"] is False
    assert m["sleep_debt"]["nights_with_measured_sleep"] == 0
    assert m["stress_trend"]["computed"] is True
    assert m["stress_trend"]["avg_stress"] == 29.5
    assert m["body_battery_drain_trend"]["computed"] is True
    assert m["body_battery_drain_trend"]["avg_overnight_drained"] == 54.0


def test_multi_night_with_measured_sleep_debt():
    sl = recovery._norm_sleep(SLEEP_MEASURED)
    per_night = [
        {"date": "2026-06-01", "sleep": sl, "stress": {"avg_stress": 40}, "bb": {"drained": 60, "low": 30}},
        {"date": "2026-05-31", "sleep": sl, "stress": {"avg_stress": 42}, "bb": {"drained": 55, "low": 28}},
    ]
    m = recovery.compute_multi_night(per_night)
    assert m["sleep_debt"]["computed"] is True
    assert m["sleep_debt"]["nights_with_measured_sleep"] == 2
    # baseline 470 min = 7.833h; actual 7.0h => ~0.833h debt/night, 2 nights ~1.7h
    assert m["sleep_debt"]["cumulative_debt_hours_vs_need"] == pytest.approx(1.7, abs=0.1)


def test_suggested_focus_recovery_needed():
    sig = {"rhr": {"delta_vs_7day": 6}, "bb": {"current_level": 20}, "stress": {"avg_stress": 55}}
    f = recovery._suggested_focus(sig, {})
    assert f["focus"] == "prioritize_recovery"
    assert f["advisory"] is True


def test_suggested_focus_adequate():
    sig = {"rhr": {"delta_vs_7day": -1}, "bb": {"current_level": 70}, "stress": {"avg_stress": 25}}
    f = recovery._suggested_focus(sig, {})
    assert f["focus"] == "recovery_looks_adequate"


def test_signal_accessor_sleep_unavailable(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    env = recovery.cmd_signal(_args(action="sleep"))
    assert env["data"]["availability"] == "unavailable"
    assert env["data"]["signal"] is None


def test_429_aborts_sweep(monkeypatch):
    client = _FakeClient(raise_on={"stress": GarminConnectTooManyRequestsError("429")})
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError) as ei:
        recovery.cmd_summary(_args())
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4


def test_401_aborts_sweep(monkeypatch):
    client = _FakeClient(raise_on={"stress": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    with pytest.raises(errors.AuthError) as ei:
        recovery.cmd_summary(_args())
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_connection_blip_degrades(monkeypatch):
    client = _FakeClient(raise_on={"spo2": GarminConnectConnectionError("blip")})
    monkeypatch.setattr(recovery, "_client", lambda args: client)
    env = recovery.cmd_summary(_args())
    assert env["ok"] is True
    assert env["data"]["availability"]["spo2"] == "unavailable"
    assert "rhr" in client.calls  # sweep continued


def test_dispatch_requires_subcommand():
    with pytest.raises(errors.BadInputError):
        recovery._dispatch(SimpleNamespace(_handler=None))

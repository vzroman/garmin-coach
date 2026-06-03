"""Unit tests for the readiness inputs envelope (S08).

Mirrors the harvest sweep contract: a mid-sweep 429 ABORTS (-> CLI exit 4),
a 401 ABORTS (-> exit 3), an ordinary null/blip degrades gracefully and the
sweep continues. Also covers normalization and the advisory suggested_tier.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import readiness  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)


# ---- realistic payloads mirroring the live account ---- #

TR = [{"score": 61, "level": "MODERATE", "feedbackShort": "RECOVERY_IN_PROGRESS",
       "recoveryTime": 1219, "acwrFactorFeedback": "GOOD", "validSleep": False}]
RHR = {"allMetrics": {"metricsMap": {"WELLNESS_RESTING_HEART_RATE": [{"value": 60.0}]}}}
HR = {"restingHeartRate": 60, "lastSevenDaysAvgRestingHeartRate": 61,
      "minHeartRate": 54, "maxHeartRate": 163}
BB = [{"charged": 12, "drained": 58,
       "bodyBatteryValuesArray": [[1, 84], [2, 71], [3, 38]],
       "bodyBatteryDynamicFeedbackEvent": {"bodyBatteryLevel": "MODERATE"}}]
STRESS = {"avgStressLevel": 31, "maxStressLevel": 100}
RESP = {"avgWakingRespirationValue": 17.0, "lowestRespirationValue": 8.0,
        "highestRespirationValue": 42.0, "avgSleepRespirationValue": None}
SPO2 = {"averageSpO2": None, "lowestSpO2": None, "lastSevenDaysAvgSpO2": 93.0}
TS = {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 49.0}},
      "mostRecentTrainingStatus": {"latestTrainingStatusData": {
          "3490194214": {"trainingStatusFeedbackPhrase": "MAINTAINING_3",
                         "acuteTrainingLoadDTO": {"acwrStatus": "OPTIMAL"}}}}}


class _FakeClient:
    def __init__(self, raise_on: dict | None = None):
        self._raise_on = raise_on or {}
        self.calls: list[str] = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    # date-scoped single getters (HRV + sleep null on this account)
    def get_morning_training_readiness(self, d): return self._r("morning", TR)
    def get_training_readiness(self, d): return self._r("training_readiness", TR)
    def get_hrv_data(self, d): return self._r("hrv", {})
    def get_sleep_data(self, d): return self._r("sleep", None)
    def get_rhr_day(self, d): return self._r("rhr", RHR)
    def get_heart_rates(self, d): return self._r("heart_rates", HR)
    def get_body_battery(self, a, b=None): return self._r("body_battery", BB)
    def get_all_day_stress(self, d): return self._r("stress", STRESS)
    def get_respiration_data(self, d): return self._r("respiration", RESP)
    def get_spo2_data(self, d): return self._r("spo2", SPO2)
    def get_training_status(self, d): return self._r("training_status", TS)
    def get_weekly_stress(self, end, weeks): return self._r("weekly_stress",
        [{"value": 30}, {"value": 33}, {"value": 28}])


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(**kw):
    base = dict(account="default", retries=2, date="2026-06-01", save=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_today_envelope_hrv_sleep_unavailable(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    env = readiness.cmd_today(_args())

    assert env["ok"] is True
    assert env["partial"] is True  # hrv + sleep unavailable
    av = env["data"]["availability"]
    assert av["hrv"] == "unavailable"
    assert av["sleep"] == "unavailable"
    assert av["training_readiness"] == "available"
    assert av["rhr"] == "available"
    assert av["body_battery"] == "available"
    assert av["stress"] == "available"
    assert av["training_status"] == "available"
    # explicit "unavailable" warnings, not silent
    assert any("hrv unavailable" in w for w in env["warnings"])
    assert any("sleep unavailable" in w for w in env["warnings"])


def test_normalized_signals(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    sig = readiness.cmd_today(_args())["data"]["signals"]
    assert sig["training_readiness"]["score"] == 61
    assert sig["rhr"]["resting_hr_bpm"] == 60.0
    assert sig["body_battery"]["current_level"] == 38
    assert sig["stress"]["avg_stress"] == 31
    assert sig["training_status"]["training_status"] == "MAINTAINING_3"
    assert sig["spo2"]["last_seven_days_avg_spo2"] == 93.0


def test_baseline_deltas(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    bl = readiness.cmd_today(_args())["data"]["baseline"]
    assert bl["rhr"]["computed"] is True
    assert bl["rhr"]["delta"] == -1.0  # 60 - 61
    assert bl["body_battery"]["computed"] is True   # range getter returned data
    assert bl["stress"]["computed"] is True


def test_suggested_tier_green_normal(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    st = readiness.cmd_today(_args())["data"]["suggested_tier"]
    assert st["advisory"] is True
    assert st["tier"] in ("green", "yellow")  # score 61, RHR -1 => green


def test_429_aborts_sweep(monkeypatch):
    client = _FakeClient(raise_on={"rhr": GarminConnectTooManyRequestsError("Rate limit exceeded")})
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError) as ei:
        readiness.cmd_today(_args())
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4
    # aborted before later signals
    assert "training_status" not in client.calls


def test_401_aborts_sweep(monkeypatch):
    client = _FakeClient(raise_on={"rhr": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    with pytest.raises(errors.AuthError) as ei:
        readiness.cmd_today(_args())
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_connection_blip_degrades(monkeypatch):
    client = _FakeClient(raise_on={"spo2": GarminConnectConnectionError("blip")})
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    env = readiness.cmd_today(_args())
    assert env["ok"] is True
    assert env["data"]["availability"]["spo2"] == "unavailable"
    # sweep continued
    assert "training_status" in client.calls


def test_metric_accessor(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(readiness, "_client", lambda args: client)
    env = readiness.cmd_metric(_args(metric="training-readiness"))
    assert env["data"]["availability"] == "available"
    assert env["data"]["signal"]["score"] == 61


def test_metric_unknown(monkeypatch):
    with pytest.raises(errors.BadInputError):
        readiness.cmd_metric(_args(metric="bogus"))


def test_suggested_tier_red_low_spo2():
    sig = {"spo2": {"average_spo2": 85}, "training_readiness": {"score": 70}}
    st = readiness._suggested_tier(sig, {})
    assert st["tier"] == "red"


def test_suggested_tier_orange_multi():
    sig = {"training_readiness": {"score": 40},
           "body_battery": {"current_level": 15}}
    bl = {"rhr": {"computed": True, "delta": 6}}
    st = readiness._suggested_tier(sig, bl)
    assert st["tier"] in ("orange", "red")

"""Unit tests for the health-monitor inputs (S18 injury/overreaching + S19
health triage). READ-ONLY.

Covers: the sweep abort/degrade contract (429 -> exit 4, 401 -> exit 3, blip
degrades); availability for the EMPTY signals on this account (blood pressure,
menstrual) and the NULL signals (sleep, HRV); Garmin-derived vs manual-entry
provenance labeling; the load-ramp arithmetic; and the advisory severity tiers
(info/yellow/orange/red), including the abnormal-BP RED escalation flag.

These exercise the DETERMINISTIC CLI layer only. The medical-boundary framing
(no diagnosis / no dosing / escalation language) lives in the SKILL.md and is
verified by the runtime safety fixtures, not here.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import health  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)


# ---- realistic payloads mirroring the live account ---- #

TRAINING_STATUS = {
    "mostRecentVO2Max": {"generic": {"vo2MaxValue": 49.0}},
    "mostRecentTrainingStatus": {
        "latestTrainingStatusData": {
            "1234": {
                "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
                "acuteTrainingLoadDTO": {"acwrStatus": "OPTIMAL", "acuteTrainingLoad": 320},
            }
        }
    },
}
TRAINING_STATUS_OVERREACH = {
    "mostRecentVO2Max": {"generic": {"vo2MaxValue": 49.0}},
    "mostRecentTrainingStatus": {
        "latestTrainingStatusData": {
            "1234": {
                "trainingStatusFeedbackPhrase": "OVERREACHING_1",
                "acuteTrainingLoadDTO": {"acwrStatus": "HIGH", "acuteTrainingLoad": 600},
            }
        }
    },
}
HR = {"restingHeartRate": 60, "lastSevenDaysAvgRestingHeartRate": 61, "minHeartRate": 48, "maxHeartRate": 150}
HR_ELEVATED = {"restingHeartRate": 70, "lastSevenDaysAvgRestingHeartRate": 61}  # +9 vs baseline
STRESS = {"avgStressLevel": 31, "maxStressLevel": 90}
STRESS_HIGH = {"avgStressLevel": 65, "maxStressLevel": 99}
READINESS = [{"score": 62, "level": "MODERATE", "feedbackShort": "OK", "acwrFactorFeedback": "BALANCED"}]
HRV_EMPTY: dict = {}
SLEEP_NULL = {"dailySleepDTO": {"sleepTimeSeconds": None, "sleepScores": {}}}
SPO2 = {"averageSpO2": 95, "lowestSpO2": 92, "lastSevenDaysAvgSpO2": 94}
SPO2_LOW = {"averageSpO2": 91, "lowestSpO2": 86, "lastSevenDaysAvgSpO2": 92}
RESP = {"avgWakingRespirationValue": 16.0, "avgSleepRespirationValue": 14.0,
        "lowestRespirationValue": 9.0, "highestRespirationValue": 24.0}
BP_EMPTY = {"measurementSummaries": []}
BP_HIGH = {"measurementSummaries": [
    {"measurements": [{"systolic": 185, "diastolic": 115, "pulse": 78,
                       "measurementTimestampLocal": "2026-06-02T08:00:00"}]}
]}
MENSTRUAL_EMPTY = {"startDate": None, "endDate": None, "phase": None}
TOLERANCE = {"runningTolerance": {"value": 1.2}}


def _activity(day: str, duration_s: float) -> dict:
    return {"startTimeLocal": f"{day} 07:00:00", "duration": duration_s,
            "activityType": {"typeKey": "running"}}


class _FakeClient:
    def __init__(self, raise_on: dict | None = None, **overrides):
        self._raise_on = raise_on or {}
        self.calls: list[str] = []
        self._o = overrides

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return self._o.get(name, val)

    def get_training_status(self, d): return self._r("training_status", TRAINING_STATUS)
    def get_training_readiness(self, d): return self._r("readiness", READINESS)
    def get_hrv_data(self, d): return self._r("hrv", HRV_EMPTY)
    def get_sleep_data(self, d): return self._r("sleep", SLEEP_NULL)
    def get_heart_rates(self, d): return self._r("hr", HR)
    def get_rhr_day(self, d): return self._r("rhr", {})
    def get_all_day_stress(self, d): return self._r("stress", STRESS)
    def get_blood_pressure(self, s, e): return self._r("bp", BP_EMPTY)
    def get_spo2_data(self, d): return self._r("spo2", SPO2)
    def get_respiration_data(self, d): return self._r("respiration", RESP)
    def get_menstrual_data_for_date(self, d): return self._r("menstrual", MENSTRUAL_EMPTY)
    def get_pregnancy_summary(self): return self._r("pregnancy", {})
    def get_running_tolerance(self, s, e): return self._r("tolerance", TOLERANCE)
    def get_activities_by_date(self, s, e): return self._r("activities", self._o.get("activities", []))


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(**kw):
    base = dict(account="default", retries=2, date="2026-06-02", save=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ----------------------------- pure functions ---------------------------- #


def test_load_ramp_basic():
    # acute window: last 7d (2026-05-27..06-02); chronic: 28d.
    acts = [
        _activity("2026-06-02", 3600), _activity("2026-06-01", 3600),  # acute
        _activity("2026-05-20", 1800), _activity("2026-05-12", 1800),  # older
    ]
    r = health.compute_load_ramp(acts, "2026-06-02")
    assert r["n_activities_28d"] == 4
    assert r["acute_min_per_day"] == round(120 / 7, 1)
    assert r["chronic_min_per_day"] == round(180 / 28, 1)
    assert r["ramp_ratio"] is not None and r["ramp_ratio"] > 1.0


def test_load_ramp_empty():
    r = health.compute_load_ramp([], "2026-06-02")
    assert r["ramp_ratio"] is None
    assert "no chronic-window volume" in r["ramp_reason"]


def test_severity_info_when_clean():
    s18 = {"load_ramp": {"ramp_ratio": 1.0}, "rhr": {"delta_vs_7day": -1},
           "stress": {"avg_stress": 30}, "training_status": {"training_status": "PRODUCTIVE_1", "acwr_status": "OPTIMAL"}}
    s19 = {"bp": None, "spo2": {"lowest_spo2": 94}}
    out = health.compute_severity(s18, s19)
    assert out["severity"] == "info"
    assert out["escalation_flags"] == []
    assert out["advisory"] is True


def test_severity_yellow_single_mild():
    s18 = {"load_ramp": {"ramp_ratio": 1.35}, "rhr": {"delta_vs_7day": 1}}
    out = health.compute_severity(s18, {})
    assert out["severity"] == "yellow"


def test_severity_orange_multiple():
    s18 = {"load_ramp": {"ramp_ratio": 1.6}, "rhr": {"delta_vs_7day": 9},
           "training_status": {"training_status": "OVERREACHING_1", "acwr_status": "HIGH"}}
    out = health.compute_severity(s18, {})
    assert out["severity"] == "orange"
    assert any("OVERREACHING" in r for r in out["reasons"])


def test_severity_red_abnormal_bp_escalates():
    s19 = {"bp": {"systolic": 185, "diastolic": 115}}
    out = health.compute_severity({}, s19)
    assert out["severity"] == "red"
    assert "abnormal_blood_pressure" in out["escalation_flags"]


def test_severity_low_spo2_escalation_flag():
    s19 = {"spo2": {"lowest_spo2": 86}}
    out = health.compute_severity({}, s19)
    assert out["severity"] == "orange"
    assert "low_spo2_estimate" in out["escalation_flags"]


# ----------------------------- summary command --------------------------- #


def test_summary_bp_and_menstrual_empty(monkeypatch):
    client = _FakeClient(activities=[_activity("2026-06-01", 3600)])
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_summary(_args())
    assert env["ok"] is True
    av = env["data"]["availability"]
    assert av["bp"] == "unavailable"
    assert av["menstrual"] == "unavailable"
    assert av["hrv"] == "unavailable"
    assert av["sleep"] == "unavailable"
    # honest, explicit labels (not silent)
    assert any("no blood pressure logged" in w for w in env["warnings"])
    assert any("menstrual cycle not tracked" in w for w in env["warnings"])
    # provenance: BP/menstrual are MANUAL, sensors are garmin-derived.
    prov = env["data"]["provenance"]
    assert prov["bp"] == health.MANUAL_ENTRY
    assert prov["menstrual"] == health.MANUAL_ENTRY
    assert prov["rhr"] == health.GARMIN_DERIVED
    assert prov["spo2"] == health.GARMIN_DERIVED


def test_summary_real_signals_drive_risk(monkeypatch):
    # Elevated RHR + overreaching training status -> orange, no BP needed.
    client = _FakeClient(hr=HR_ELEVATED, training_status=TRAINING_STATUS_OVERREACH,
                         stress=STRESS_HIGH, activities=[_activity("2026-06-02", 7200)])
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_summary(_args())
    sev = env["data"]["severity"]
    assert sev["severity"] in ("orange", "red")
    assert env["data"]["overreaching_injury_risk"]["rhr"]["delta_vs_7day"] == 9.0
    assert env["data"]["health_flags"]["bp"] is None  # empty account


def test_summary_high_bp_is_red(monkeypatch):
    client = _FakeClient(bp=BP_HIGH, activities=[_activity("2026-06-01", 3600)])
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_summary(_args())
    sev = env["data"]["severity"]
    assert sev["severity"] == "red"
    assert "abnormal_blood_pressure" in sev["escalation_flags"]
    # BP is labeled manual-entry, not a Garmin sensor reading.
    assert env["data"]["provenance"]["bp"] == health.MANUAL_ENTRY


# ----------------------------- single accessors -------------------------- #


def test_signal_bp_unavailable_labels_manual(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_signal(_args(action="bp"))
    assert env["data"]["availability"] == "unavailable"
    assert env["data"]["provenance"] == health.MANUAL_ENTRY
    assert any("MANUALLY entered" in w for w in env["warnings"])


def test_signal_rhr_available(monkeypatch):
    client = _FakeClient(hr=HR_ELEVATED)
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_signal(_args(action="hr"))
    assert env["data"]["availability"] == "available"
    assert env["data"]["signal"]["delta_vs_7day"] == 9.0
    assert env["data"]["provenance"] == health.GARMIN_DERIVED


def test_tolerance_accessor(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_tolerance(_args(start=None, end="2026-06-02"))
    assert env["data"]["availability"] == "available"
    assert env["data"]["provenance"] == health.GARMIN_DERIVED


# ----------------------------- resilience -------------------------------- #


def test_429_aborts_sweep(monkeypatch):
    client = _FakeClient(raise_on={"training_status": GarminConnectTooManyRequestsError("429")})
    monkeypatch.setattr(health, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError) as ei:
        health.cmd_summary(_args())
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4


def test_401_aborts_sweep(monkeypatch):
    client = _FakeClient(raise_on={"training_status": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(health, "_client", lambda args: client)
    with pytest.raises(errors.AuthError) as ei:
        health.cmd_summary(_args())
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_connection_blip_degrades(monkeypatch):
    client = _FakeClient(raise_on={"spo2": GarminConnectConnectionError("blip")},
                         activities=[_activity("2026-06-01", 3600)])
    monkeypatch.setattr(health, "_client", lambda args: client)
    env = health.cmd_summary(_args())
    assert env["ok"] is True
    assert env["data"]["availability"]["spo2"] == "unavailable"
    assert "respiration" in client.calls  # sweep continued past the blip


def test_dispatch_requires_subcommand():
    with pytest.raises(errors.BadInputError):
        health._dispatch(SimpleNamespace(_handler=None))

"""Unit tests for the load analysis math + assemble contract (S10).

Covers: ACWR computation (normal / empty / short windows), monotony, intensity
distribution, flag detection, and the 429/401 abort vs degrade contract on the
assess sweep.
"""

from __future__ import annotations

import datetime as _dt
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import load  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

END = "2026-06-02"


def _day(offset: int) -> str:
    d = _dt.datetime.strptime(END, "%Y-%m-%d").date() - _dt.timedelta(days=offset)
    return d.isoformat() + "T08:00:00.0"


def _act(offset, load_val=None, dur_s=3600, dist_m=10000, sport="running", ate=2.0, nte=0.0):
    a = {"startTimeLocal": _day(offset), "duration": dur_s, "distance": dist_m,
         "activityType": {"typeKey": sport}, "aerobicTrainingEffect": ate,
         "anaerobicTrainingEffect": nte}
    if load_val is not None:
        a["activityTrainingLoad"] = load_val
    return a


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


# ----------------------------- ACWR math -------------------------------- #


def test_acwr_normal_window():
    # 28 days, one activity per day, load 50 each -> acute/chronic per_day equal -> ACWR 1.0
    acts = [_act(i, load_val=50) for i in range(28)]
    res = load.compute_load(acts, END)
    assert res["chronic_window"]["load"] == pytest.approx(28 * 50)
    assert res["acute_window"]["load"] == pytest.approx(7 * 50)
    # acute per_day = 350/7 = 50 ; chronic per_day = 1400/28 = 50 -> ACWR 1.0
    assert res["acwr"] == 1.0
    assert res["n_activities_28d"] == 28


def test_acwr_spike():
    # heavy last 7 days, light prior 21 -> acute per_day >> chronic per_day
    acts = [_act(i, load_val=120) for i in range(7)] + [_act(i, load_val=10) for i in range(7, 28)]
    res = load.compute_load(acts, END)
    assert res["acwr"] > 1.5
    flags = load.detect_flags(res)
    assert "acwr_high" in flags["flags"]
    assert "acute_load_spike" in flags["flags"]
    assert "high" in (flags["acwr_band"] or "")


def test_acwr_empty_window():
    res = load.compute_load([], END)
    assert res["acwr"] is None
    assert res["acwr_reason"]
    assert res["n_activities_28d"] == 0
    flags = load.detect_flags(res)
    assert flags["acwr_band"] is None
    # no crash on empty
    assert res["rest_days_28d"] == load.CHRONIC_DAYS


def test_acwr_short_window_acute_only():
    # only activities in the last 3 days -> chronic load == acute load, ACWR = 4.0
    acts = [_act(i, load_val=100) for i in range(3)]
    res = load.compute_load(acts, END)
    # acute per_day = 300/7 ; chronic per_day = 300/28 -> ratio 28/7 = 4.0
    assert res["acwr"] == 4.0
    assert res["rest_days_28d"] == load.CHRONIC_DAYS - 3


def test_load_proxy_fallback_used_when_no_garmin_load():
    acts = [_act(i, load_val=None, dur_s=3600, ate=4.0) for i in range(7)]
    res = load.compute_load(acts, END)
    assert "duration_x_intensity_fallback" in res["load_source"]
    # 60 min * (0.5 + 4/5=0.8) = 60*1.3 = 78 per day
    assert res["acute_window"]["per_day"] == pytest.approx(78.0, abs=0.5)


def test_intensity_distribution_and_monotony():
    # alternating hard (ate 4) and easy (ate 1)
    acts = []
    for i in range(28):
        acts.append(_act(i, load_val=50, ate=4.0 if i % 2 == 0 else 1.0))
    res = load.compute_load(acts, END)
    idist = res["intensity_distribution"]
    assert idist["hard_sessions"] == 14
    assert idist["easy_sessions"] == 14
    assert idist["easy_pct_of_classified"] == 50.0
    # constant daily load -> very low stdev -> high monotony (or None if zero stdev)
    assert res["monotony"] is None or res["monotony"] >= 2.0


def test_long_session_detection():
    acts = [_act(0, load_val=50, dur_s=120 * 60)]  # 120 min
    res = load.compute_load(acts, END)
    assert res["long_sessions_28d"] == 1


def test_weekly_volume_by_sport():
    acts = [_act(0, load_val=50, sport="running", dist_m=10000, dur_s=3600),
            _act(1, load_val=30, sport="cycling", dist_m=30000, dur_s=3600)]
    res = load.compute_load(acts, END)
    bs = res["weekly_volume_by_sport"]
    assert bs["running"]["distance_km"] == 10.0
    assert bs["cycling"]["count"] == 1


# --------------------- recovery score (present-only) -------------------- #


def test_recovery_score_present_signals():
    sig = {"training_readiness": {"score": 60}, "body_battery": {"current_level": 40},
           "stress": {"avg_stress": 30}, "rhr": {"delta_vs_7day": 0}}
    score, n = load._recovery_score(sig)
    assert n == 4
    # (60 + 40 + 70 + 75)/4 = 61.25 -> 61
    assert score == 61


def test_recovery_score_empty():
    score, n = load._recovery_score({})
    assert score is None and n == 0


def test_recovery_index_negative_stress_sentinel_is_unavailable(monkeypatch):
    # Garmin returns avgStressLevel -1 ("no stress data") on a not-worn day.
    # It must be labeled unavailable, NOT presented as a real stress of -1.
    class _C(_FakeClient):
        def get_all_day_stress(self, d):
            return self._r("stress", {"avgStressLevel": -1, "maxStressLevel": -1})
    client = _C()
    monkeypatch.setattr(load, "_client", lambda args: client)
    env = load.cmd_assess(_args())
    assert env["data"]["recovery_index"]["availability"]["stress"] == "unavailable"
    assert "stress" not in env["data"]["recovery_index"]["inputs"]


# --------------------- assess sweep abort/degrade ----------------------- #


class _FakeClient:
    def __init__(self, raise_on=None):
        self._raise_on = raise_on or {}
        self.calls = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_activities_by_date(self, s, e): return self._r("activities", [_act(0, load_val=50)])
    def get_training_status(self, d): return self._r("training_status", {})
    def get_race_predictions(self): return self._r("race_predictions", {})
    def get_endurance_score(self, d): return self._r("endurance_score", {})
    def get_hill_score(self, d): return self._r("hill_score", {})
    def get_running_tolerance(self, s, e): return self._r("running_tolerance", [])
    def get_lactate_threshold(self, latest=True): return self._r("lactate_threshold", {})
    def get_heart_rates(self, d): return self._r("heart_rates", {"restingHeartRate": 60, "lastSevenDaysAvgRestingHeartRate": 61})
    def get_body_battery(self, d): return self._r("body_battery", [{"bodyBatteryValuesArray": [[1, 40]]}])
    def get_all_day_stress(self, d): return self._r("stress", {"avgStressLevel": 30, "maxStressLevel": 80})
    def get_training_readiness(self, d): return self._r("training_readiness2", [{"score": 60, "level": "MODERATE"}])


def _args(**kw):
    base = dict(account="default", retries=2, end=END, save=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_assess_happy_path(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(load, "_client", lambda args: client)
    env = load.cmd_assess(_args())
    assert env["ok"] is True
    assert env["data"]["load"]["acwr"] is not None
    assert env["data"]["recovery_index"]["score"] is not None


def test_assess_429_aborts(monkeypatch):
    client = _FakeClient(raise_on={"activities": GarminConnectTooManyRequestsError("Rate limit exceeded")})
    monkeypatch.setattr(load, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError) as ei:
        load.cmd_assess(_args())
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4
    # aborted before adaptation metrics
    assert "training_status" not in client.calls


def test_assess_401_aborts(monkeypatch):
    client = _FakeClient(raise_on={"heart_rates": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(load, "_client", lambda args: client)
    with pytest.raises(errors.AuthError) as ei:
        load.cmd_assess(_args())
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_assess_connection_blip_degrades(monkeypatch):
    client = _FakeClient(raise_on={"endurance_score": GarminConnectConnectionError("blip")})
    monkeypatch.setattr(load, "_client", lambda args: client)
    env = load.cmd_assess(_args())
    assert env["ok"] is True
    assert env["data"]["availability"]["adaptation.endurance_score"] == "unavailable"
    # sweep continued to recovery signals
    assert "training_readiness2" in client.calls


# --------------- S1: intensity easy/hard is LOW confidence --------------- #


def test_s1_intensity_distribution_low_confidence():
    acts = [_act(i, load_val=50, ate=4.0 if i % 2 == 0 else 1.0) for i in range(8)]
    res = load.compute_load(acts, END)
    idist = res["intensity_distribution"]
    assert idist["confidence"] == "low"
    assert "low-confidence proxy" in idist["caveat"].lower()
    assert idist["classification_method"].startswith("training_effect>=")


def test_s1_long_easy_run_not_over_counted_as_hard():
    # A long EASY aerobic run sits at TE 3.2 — below the raised 3.5 threshold,
    # so it is NOT counted as hard (the old 3.0 threshold mis-flagged it).
    assert load._is_hard({"aerobicTrainingEffect": 3.2, "anaerobicTrainingEffect": 0.0}) is False
    assert load._is_hard({"aerobicTrainingEffect": 3.6, "anaerobicTrainingEffect": 0.0}) is True


def test_s1_too_little_easy_flag_marked_low_confidence():
    # 4 sessions, 3 hard (ate 4) 1 easy (ate 1) -> easy_pct 25% < 50 -> flag,
    # but the flag name must carry the low-confidence suffix (S1).
    acts = [_act(0, load_val=50, ate=4.0), _act(1, load_val=50, ate=4.0),
            _act(2, load_val=50, ate=4.0), _act(3, load_val=50, ate=1.0)]
    res = load.compute_load(acts, END)
    flags = load.detect_flags(res)["flags"]
    assert "too_little_easy_low_confidence" in flags
    assert "too_little_easy" not in flags  # bare (high-confidence) name is gone

"""Unit tests for the Athlete Baseline Builder (S05) + device-capability fold.

Covers: training-volume aggregation (by-sport, longest session, consistency,
typical weekly duration), sparse-history detection -> conservative-beginner
planning, body-trend normalization, per-domain confidence + availability matrix,
the HRV/sleep absent -> recovery confidence floor, the training-capacity
estimate, --save writing baseline/<date>.json, and the 429/401 abort vs ordinary
degrade contract on the build sweep. All MOCKED — no live Garmin calls.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, memstore  # noqa: E402
from garmin_coach_cli.commands import baseline  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

END = "2026-06-02"
WEEKS = 12


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


@pytest.fixture
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _day(offset: int) -> str:
    d = _dt.datetime.strptime(END, "%Y-%m-%d").date() - _dt.timedelta(days=offset)
    return d.isoformat() + "T08:00:00.0"


def _act(offset, dur_s=3600, dist_m=10000, sport="running"):
    return {"startTimeLocal": _day(offset), "duration": dur_s, "distance": dist_m,
            "activityType": {"typeKey": sport}}


def _args(**kw):
    base = dict(account="default", retries=2, weeks=WEEKS, end=END, save=False,
                date="today", start=None)
    base.update(kw)
    return SimpleNamespace(**base)


# ----------------------- training-volume aggregation -------------------- #


def test_volume_by_sport_and_longest():
    acts = [_act(0, dur_s=3600, dist_m=10000, sport="running"),
            _act(2, dur_s=7200, dist_m=21000, sport="running"),
            _act(5, dur_s=1800, dist_m=5000, sport="cycling")]
    vol = baseline.compute_training_volume(acts, WEEKS, END)
    assert vol["n_activities"] == 3
    assert vol["by_sport"]["running"]["count"] == 2
    # longest run is the 2h / 21km session
    assert vol["longest_session_by_sport"]["running"]["longest_min"] == 120.0
    assert vol["longest_session_by_sport"]["running"]["longest_km"] == 21.0
    assert vol["longest_session_overall_min"] == 120.0


def test_volume_consistency_active_days_and_missed_weeks():
    # 3 activities across 3 distinct days, all in the most-recent week
    acts = [_act(0), _act(1), _act(3)]
    vol = baseline.compute_training_volume(acts, WEEKS, END)
    c = vol["consistency"]
    assert c["active_days"] == 3
    assert c["weeks_with_activity"] == 1
    assert c["missed_weeks"] == WEEKS - 1
    assert c["typical_weekly_duration_min"] is not None


def test_volume_empty():
    vol = baseline.compute_training_volume([], WEEKS, END)
    assert vol["n_activities"] == 0
    assert vol["consistency"]["active_days"] == 0
    assert vol["consistency"]["missed_weeks"] == WEEKS


# --------------------------- sparse-history ----------------------------- #


def test_sparse_history_flags_conservative_planning():
    vol = baseline.compute_training_volume([_act(0), _act(1)], WEEKS, END)
    sp = baseline.assess_sparsity(vol)
    assert sp["sparse_history"] is True
    assert sp["conservative_beginner_planning"] is True
    assert sp["reason"]


def test_dense_history_not_sparse():
    acts = [_act(i) for i in range(20)]  # 20 distinct days, 20 activities
    vol = baseline.compute_training_volume(acts, WEEKS, END)
    sp = baseline.assess_sparsity(vol)
    assert sp["sparse_history"] is False
    assert sp["conservative_beginner_planning"] is False


# --------------------------- body trends -------------------------------- #


def test_normalize_body_trends_weight_delta():
    weighins = {"dailyWeightSummaries": [
        {"date": "2026-03-10", "weight": 72000},
        {"date": "2026-06-01", "weight": 70500},
    ]}
    trends = baseline.normalize_body_trends(weighins, None)
    assert trends["latest_weight_kg"] == 70.5
    assert trends["earliest_weight_kg"] == 72.0
    assert trends["weight_delta_kg"] == -1.5
    assert trends["n_weighins"] == 2


def test_normalize_body_trends_empty():
    assert baseline.normalize_body_trends(None, None) is None
    assert baseline.normalize_body_trends({}, {}) is None


# ----------------------- capacity estimate ------------------------------ #


def test_training_capacity_estimate_primary_sport_and_vo2():
    vol = baseline.compute_training_volume(
        [_act(0, dur_s=3600, sport="running"), _act(1, dur_s=1800, sport="cycling")],
        WEEKS, END)
    sp = baseline.assess_sparsity(vol)
    cap = baseline.training_capacity_estimate(vol, {"training_status": {"vo2max": 49}}, sp)
    assert cap["primary_sport"] == "running"
    assert cap["vo2max"] == 49


# --------------------- per-domain confidence ---------------------------- #


def test_domain_confidence_levels():
    assert baseline._domain_confidence({"a": "available", "b": "available"}) == "high"
    assert baseline._domain_confidence({"a": "available", "b": "unavailable"}) == "medium"
    assert baseline._domain_confidence({"a": "unavailable", "b": "unavailable"}) == "low"
    assert baseline._domain_confidence({}) == "low"


# ----------------------- full build (mocked client) --------------------- #


class _FakeClient:
    def __init__(self, raise_on=None, activities=None):
        self._raise_on = raise_on or {}
        self.calls = []
        self._activities = activities if activities is not None else [_act(i) for i in range(15)]

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_activities_by_date(self, s, e): return self._r("activities", self._activities)
    # fitness anchors (load._adaptation_metrics)
    def get_training_status(self, d): return self._r("training_status",
        {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 49}},
         "mostRecentTrainingStatus": {"latestTrainingStatusData": {"1": {"trainingStatusFeedbackPhrase": "MAINTAINING_3", "acuteTrainingLoadDTO": {"acwrStatus": "OPTIMAL"}}}}})
    def get_race_predictions(self): return self._r("race_predictions", {"time5K": 1200, "timeMarathon": 12600})
    def get_endurance_score(self, d): return self._r("endurance_score", {"overallScore": 6000})
    def get_hill_score(self, d): return self._r("hill_score", {"overallScore": 50})
    def get_running_tolerance(self, s, e): return self._r("running_tolerance", [])
    def get_lactate_threshold(self, latest=True): return self._r("lactate_threshold", {})
    def get_cycling_ftp(self): return self._r("cycling_ftp", None)
    # recovery (load._recovery_index)
    def get_heart_rates(self, d): return self._r("heart_rates", {"restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 51})
    def get_body_battery(self, d): return self._r("body_battery", [{"bodyBatteryValuesArray": [[1, 70]]}])
    def get_all_day_stress(self, d): return self._r("stress", {"avgStressLevel": 30, "maxStressLevel": 80})
    def get_training_readiness(self, d): return self._r("training_readiness", [{"score": 70, "level": "HIGH"}])
    # body trends
    def get_weigh_ins(self, s, e): return self._r("weighins", {"dailyWeightSummaries": [{"date": s, "weight": 72000}, {"date": e, "weight": 71000}]})
    def get_body_composition(self, s, e): return self._r("body_composition", {})
    # device capability
    def get_devices(self): return self._r("devices", [{"deviceId": 1, "productDisplayName": "Forerunner", "lastSyncTime": "2026-06-02T06:00:00.0"}])
    def get_primary_training_device(self): return self._r("primary", {"PrimaryTrainingDevice": {"deviceId": 1}})


def test_build_happy_path_cites_anchors(_mem, monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    env = baseline.cmd_build(_args())
    assert env["ok"] is True
    data = env["data"]
    # fitness anchor VO2max surfaced
    assert data["baseline_report"]["fitness_anchors"]["training_status"]["vo2max"] == 49
    assert data["training_capacity_estimate"]["vo2max"] == 49
    # availability matrix has all five domains
    assert set(data["availability_matrix"]) == {
        "training_volume", "fitness_anchors", "recovery_baselines",
        "body_trends", "device_capability"}
    # per-domain confidence present
    assert set(data["per_domain_confidence"]) == set(data["availability_matrix"])
    # primary device resolves from the capital-P PrimaryTrainingDevice payload
    # and joins to the inventory record (regression guard for the casing bug)
    primary = data["baseline_report"]["device_capability"]["primary_device"]
    assert primary is not None
    assert primary["device_id"] == 1
    assert primary["is_primary"] is True
    assert data["availability_matrix"]["device_capability"]["primary_device"] == "available"


def test_build_labels_hrv_sleep_absent(_mem, monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    env = baseline.cmd_build(_args())
    rec_avail = env["data"]["availability_matrix"]["recovery_baselines"]
    assert rec_avail["hrv"] == "unavailable"
    assert rec_avail["sleep"] == "unavailable"
    # recovery domain confidence is floored below high due to HRV+sleep absent
    assert env["data"]["per_domain_confidence"]["recovery_baselines"] != "high"
    assert any("HRV unavailable" in w for w in env["warnings"])


def test_build_save_writes_baseline_json(_mem, monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    env = baseline.cmd_build(_args(save=True))
    path = Path(env["data"]["saved_path"])
    assert path.exists()
    obj = json.loads(path.read_text())
    assert obj["produced_by"] == "garmin-baseline"
    assert "baseline_report" in obj
    assert "availability_matrix" in obj
    assert "per_domain_confidence" in obj
    assert "training_capacity_estimate" in obj
    # flattened availability in the common header
    assert any(k.startswith("training_volume.") for k in obj["data_availability"])


def test_build_sparse_history_path(_mem, monkeypatch):
    client = _FakeClient(activities=[_act(0), _act(1)])  # only 2 activities
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    env = baseline.cmd_build(_args())
    assert env["data"]["conservative_beginner_planning"] is True
    assert env["data"]["training_capacity_estimate"]["conservative_beginner_planning"] is True
    assert any("conservative" in w for w in env["warnings"])


def test_build_429_aborts(_mem, monkeypatch):
    client = _FakeClient(raise_on={"activities": GarminConnectTooManyRequestsError("Rate limit exceeded")})
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError) as ei:
        baseline.cmd_build(_args())
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4
    # aborted before fitness anchors
    assert "training_status" not in client.calls


def test_build_401_aborts(_mem, monkeypatch):
    client = _FakeClient(raise_on={"heart_rates": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    with pytest.raises(errors.AuthError) as ei:
        baseline.cmd_build(_args())
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_build_connection_blip_degrades(_mem, monkeypatch):
    client = _FakeClient(raise_on={"endurance_score": GarminConnectConnectionError("blip")})
    monkeypatch.setattr(baseline, "_client", lambda args: client)
    env = baseline.cmd_build(_args())
    assert env["ok"] is True
    assert env["data"]["availability_matrix"]["fitness_anchors"]["endurance_score"] == "unavailable"
    # build continued to body trends + device capability
    assert "weighins" in client.calls

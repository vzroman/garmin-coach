"""Unit tests for the debrief execution-signal math + sweep contract (S16).

Covers: pacing split, HR drift, time-in-zone, consistency; the debrief
assembly's 429/401 abort vs degrade contract; and the "no scheduled workout"
path.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import activity  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


# ----------------------------- pacing ----------------------------------- #


def test_pacing_positive_split():
    # 4 laps 1km each; second half slower (longer duration) -> positive split
    splits = {"lapDTOs": [
        {"distance": 1000, "duration": 300},  # 5:00/km
        {"distance": 1000, "duration": 300},
        {"distance": 1000, "duration": 330},  # 5:30/km
        {"distance": 1000, "duration": 340},
    ]}
    p = activity.compute_pacing(splits)
    assert p["computed"] is True
    assert p["split_type"] == "positive_split"
    assert p["second_vs_first_pct"] > 3


def test_pacing_negative_split():
    splits = {"lapDTOs": [
        {"distance": 1000, "duration": 340},
        {"distance": 1000, "duration": 330},
        {"distance": 1000, "duration": 300},
        {"distance": 1000, "duration": 295},
    ]}
    p = activity.compute_pacing(splits)
    assert p["split_type"] == "negative_split"


def test_pacing_even_split():
    splits = {"lapDTOs": [{"distance": 1000, "duration": 300},
                          {"distance": 1000, "duration": 301},
                          {"distance": 1000, "duration": 302}]}
    p = activity.compute_pacing(splits)
    assert p["computed"] is True
    assert p["split_type"] == "even_split"


def test_pacing_too_few_splits():
    p = activity.compute_pacing({"lapDTOs": [{"distance": 1000, "duration": 300}]})
    assert p["computed"] is False


def test_pacing_two_laps_guarded():
    # Only 2 laps -> below MIN_SPLITS_FOR_SPLIT_SIGNAL -> guarded, no number.
    p = activity.compute_pacing({"lapDTOs": [{"distance": 1000, "duration": 300},
                                             {"distance": 1000, "duration": 320}]})
    assert p["computed"] is False
    assert "too few" in p["reason"]


# ----------------------------- HR drift --------------------------------- #


def test_hr_drift_positive():
    # 4 equal-duration laps; 2nd half hotter -> real positive drift.
    splits = {"lapDTOs": [
        {"averageHR": 140, "duration": 300}, {"averageHR": 142, "duration": 300},
        {"averageHR": 150, "duration": 300}, {"averageHR": 155, "duration": 300},
    ]}
    d = activity.compute_hr_drift(splits)
    assert d["computed"] is True
    assert d["source"] == "laps"
    assert d["drift_bpm"] == pytest.approx(11.5, abs=0.1)  # (152.5 - 141)
    assert d["drift_pct"] > 0


def test_hr_drift_too_few():
    d = activity.compute_hr_drift({"lapDTOs": [{"averageHR": 140, "duration": 300}]})
    assert d["computed"] is False


# ----- C1 regression: 2-lap warmup-walk + run must NOT report bogus drift ----


# The real cached 2-lap payload (memory/garmin/cache/2479e4c1c398a2574989cc3c):
# lap0 warmup walk 958m/602.7s/HR100, lap1 run 5104m/1754.6s/HR153. The OLD code
# split by lap-count (1 vs 1) and reported a bogus +53 bpm drift / -45% split.
TWO_LAP_WALK_RUN = {"lapDTOs": [
    {"distance": 958.35, "duration": 602.72, "averageHR": 100.0, "averageRunCadence": 110.78},
    {"distance": 5104.52, "duration": 1754.626, "averageHR": 153.0, "averageRunCadence": 180.81},
]}


def test_c1_two_lap_walk_run_no_bogus_hr_drift():
    d = activity.compute_hr_drift(TWO_LAP_WALK_RUN)
    assert d["computed"] is False  # guarded: too few/uneven laps
    assert "drift_bpm" not in d     # no number for the agent to cite
    assert d.get("source") == "laps"


def test_c1_two_lap_walk_run_no_bogus_pacing():
    p = activity.compute_pacing(TWO_LAP_WALK_RUN)
    assert p["computed"] is False  # guarded
    assert "split_type" not in p


def test_c1_two_lap_walk_run_no_bogus_cadence_consistency():
    c = activity.compute_consistency(TWO_LAP_WALK_RUN, "averageRunCadence")
    assert c["computed"] is False


def test_c1_six_equal_laps_compute_sensible_drift():
    # A clean 6-equal-lap run with a gentle upward HR drift -> real signal.
    splits = {"lapDTOs": [
        {"distance": 1000, "duration": 300, "averageHR": 148, "averageRunCadence": 180},
        {"distance": 1000, "duration": 300, "averageHR": 150, "averageRunCadence": 181},
        {"distance": 1000, "duration": 300, "averageHR": 151, "averageRunCadence": 180},
        {"distance": 1000, "duration": 300, "averageHR": 154, "averageRunCadence": 182},
        {"distance": 1000, "duration": 300, "averageHR": 156, "averageRunCadence": 181},
        {"distance": 1000, "duration": 300, "averageHR": 158, "averageRunCadence": 180},
    ]}
    d = activity.compute_hr_drift(splits)
    assert d["computed"] is True
    assert d["source"] == "laps"
    # first half mean 149.67, second 156 -> ~+6.3 bpm, modest and real.
    assert 4 < d["drift_bpm"] < 9
    p = activity.compute_pacing(splits)
    assert p["computed"] is True and p["split_type"] == "even_split"
    c = activity.compute_consistency(splits, "averageRunCadence")
    assert c["computed"] is True and c["cv_pct"] < 5


def test_c1_hr_drift_prefers_timeseries():
    # When details time-series is present it is used (source="time_series"),
    # even for a 2-lap activity that laps-mode would have guarded out.
    details = {
        "metricDescriptors": [
            {"key": "sumElapsedDuration", "metricsIndex": 0},
            {"key": "directHeartRate", "metricsIndex": 1},
        ],
        "activityDetailMetrics": [
            {"metrics": [0.0, 130.0]}, {"metrics": [60.0, 132.0]},
            {"metrics": [120.0, 135.0]}, {"metrics": [180.0, 140.0]},
            {"metrics": [240.0, 145.0]}, {"metrics": [300.0, 150.0]},
        ],
    }
    d = activity.compute_hr_drift(TWO_LAP_WALK_RUN, details)
    assert d["computed"] is True
    assert d["source"] == "time_series"
    assert d["drift_bpm"] > 0  # later samples hotter


# --------------------------- time in zone ------------------------------- #


def test_time_in_zone_pct():
    zones = [
        {"zoneNumber": 1, "secsInZone": 300},
        {"zoneNumber": 2, "secsInZone": 600},
        {"zoneNumber": 3, "secsInZone": 100},
    ]
    z = activity.compute_time_in_zone(zones)
    assert z["computed"] is True
    assert z["total_secs"] == 1000
    pcts = {x["zone"]: x["pct"] for x in z["zones"]}
    assert pcts[2] == 60.0


def test_time_in_zone_empty():
    assert activity.compute_time_in_zone([])["computed"] is False


# --------------------------- consistency -------------------------------- #


def test_consistency_cv():
    splits = {"lapDTOs": [
        {"averageRunCadence": 180, "duration": 300},
        {"averageRunCadence": 182, "duration": 300},
        {"averageRunCadence": 178, "duration": 300},
    ]}
    c = activity.compute_consistency(splits, "averageRunCadence")
    assert c["computed"] is True
    assert c["cv_pct"] < 5  # tight cadence


# --------------------------- summarize ---------------------------------- #


def test_summarize_detailed_shape_flattened():
    # get_activity(id) nests fields under summaryDTO / activityTypeDTO
    detailed = {"activityId": 5, "activityName": "Run",
                "activityTypeDTO": {"typeKey": "running"},
                "summaryDTO": {"startTimeLocal": "2026-06-01T07:00:00.0",
                               "duration": 1800, "distance": 5000, "averageSpeed": 2.78,
                               "averageHR": 150, "maxHR": 170, "averageRunCadence": 180}}
    s = activity._summarize(detailed)
    assert s["sport"] == "running"
    assert s["distance_km"] == 5.0
    assert s["avg_hr"] == 150
    assert s["avg_cadence"] == 180


def test_summarize_pace_from_speed():
    s = activity._summarize({"activityId": 1, "activityType": {"typeKey": "running"},
                             "duration": 1800, "distance": 5000, "averageSpeed": 2.78,
                             "averageHR": 150, "maxHR": 170})
    assert s["distance_km"] == 5.0
    assert s["duration_min"] == 30.0
    assert s["avg_pace_s_per_km"] == pytest.approx(359.7, abs=1)


# --------------------- debrief assembly contract ------------------------ #


LAST = {"activityId": 999, "activityName": "Morning Run", "activityType": {"typeKey": "running"},
        "startTimeLocal": "2026-06-01T07:00:00.0", "duration": 1800, "distance": 5000,
        "averageSpeed": 2.78, "averageHR": 150, "maxHR": 170, "aerobicTrainingEffect": 3.0}
SPLITS = {"lapDTOs": [{"distance": 1000, "duration": 300, "averageHR": 145},
                      {"distance": 1000, "duration": 305, "averageHR": 148},
                      {"distance": 1000, "duration": 310, "averageHR": 152}]}
HRZ = [{"zoneNumber": 1, "secsInZone": 200}, {"zoneNumber": 2, "secsInZone": 800}]


class _FakeClient:
    def __init__(self, raise_on=None):
        self._raise_on = raise_on or {}
        self.calls = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_last_activity(self): return self._r("last", LAST)
    def get_activity(self, i): return self._r("get", LAST)
    def get_activity_splits(self, i): return self._r("splits", SPLITS)
    def get_activity_details(self, i): return self._r("details", {})
    def get_activity_split_summaries(self, i): return self._r("split_summaries", {"summaries": []})
    def get_activity_hr_in_timezones(self, i): return self._r("hr_zones", HRZ)
    def get_activity_weather(self, i): return self._r("weather", {"temp": 15})
    def get_activity_gear(self, i): return self._r("gear", [])
    def get_scheduled_workouts(self, y, m): return self._r("scheduled", {"calendarItems": []})


def _args(**kw):
    base = dict(account="default", retries=2, id="last", save=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_debrief_happy_path(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(activity, "_client", lambda args: client)
    env = activity.cmd_debrief(_args())
    assert env["ok"] is True
    d = env["data"]
    assert d["activity_id"] == "999"
    assert d["summary"]["distance_km"] == 5.0
    assert d["execution_signals"]["pacing"]["computed"] is True
    assert d["execution_signals"]["hr_drift"]["computed"] is True
    # no scheduled workout to compare
    assert "no scheduled workout" in d["planned_vs_actual"]["note"] or "execution only" in d["planned_vs_actual"]["note"]


def test_debrief_429_aborts(monkeypatch):
    client = _FakeClient(raise_on={"splits": GarminConnectTooManyRequestsError("Rate limit exceeded")})
    monkeypatch.setattr(activity, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError) as ei:
        activity.cmd_debrief(_args())
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4


def test_debrief_401_aborts(monkeypatch):
    client = _FakeClient(raise_on={"last": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(activity, "_client", lambda args: client)
    with pytest.raises(errors.AuthError) as ei:
        activity.cmd_debrief(_args())
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_accessor_last(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(activity, "_client", lambda args: client)
    env = activity.cmd_accessor(_args(action="last"))
    assert env["ok"] is True
    assert env["data"]["activity"]["sport"] == "running"

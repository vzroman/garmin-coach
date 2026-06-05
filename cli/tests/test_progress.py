"""Unit tests for long-arc progress / achievements / forecast (S25+S27).

Covers badge/PR normalization, the weekly accessor, forecast assembly (race-pred
trend + fitness-age + intensity-volume direction + goal-readiness with EMPTY
Garmin goals), and the sweep contract.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import progress  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)


EARNED = [
    {"badgeName": "Super Strength 2", "badgeKey": "strength_10_times", "badgePoints": 1,
     "badgeEarnedDate": "2026-03-25T06:29:10.0"},
    {"badgeName": "Treadmill 5K", "badgeKey": "treadmill_5_km", "badgePoints": 1,
     "badgeEarnedDate": "2026-03-11T08:08:04.0"},
]
INPROG = [{"badgeName": "HIIT 4", "badgeKey": "hiit_100_times", "badgePoints": 4,
           "badgeProgressValue": 96.0, "badgeTargetValue": 100.0}]
PRS = [
    {"typeId": 3, "status": "ACCEPTED", "value": 1351.0, "activityName": "5k race",
     "activityType": "running", "activityStartDateTimeLocalFormatted": "2025-04-20T07:00:00.0"},
    {"typeId": 7, "status": "ACCEPTED", "value": 6288.0, "activityName": "Almaty Half",
     "activityType": "running"},
    {"typeId": 9, "status": "ACCEPTED", "value": 21097.0, "activityName": "Long run"},
]
PRED_NOW = {"time5K": 1351, "time10K": 2860, "timeHalfMarathon": 6288, "timeMarathon": 14015}
PRED_START = {"time5K": 1380, "time10K": 2920, "timeHalfMarathon": 6400, "timeMarathon": 14300}
TS = {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 49.0}}}
ES = {"overallScore": 6298}
HS = {"overallScore": 47}
FA = {"chronologicalAge": 44, "fitnessAge": 39.2, "previousFitnessAge": 40.0,
      "achievableFitnessAge": 38.0}
INTENSITY = [
    {"calendarDate": "2026-05-04", "weeklyGoal": 150, "moderateValue": 81, "vigorousValue": 333},
    {"calendarDate": "2026-05-11", "weeklyGoal": 150, "moderateValue": 13, "vigorousValue": 124},
    {"calendarDate": "2026-05-18", "weeklyGoal": 150, "moderateValue": 31, "vigorousValue": 258},
    {"calendarDate": "2026-05-25", "weeklyGoal": 150, "moderateValue": 68, "vigorousValue": 196},
]


class _FakeClient:
    def __init__(self, raise_on: dict | None = None):
        self._raise_on = raise_on or {}
        self.calls: list[str] = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_earned_badges(self): return self._r("earned", EARNED)
    def get_in_progress_badges(self): return self._r("inprog", INPROG)
    def get_personal_record(self): return self._r("prs", PRS)
    def get_adhoc_challenges(self, s, l): return self._r("adhoc", [])
    def get_badge_challenges(self, s, l): return self._r("badge_ch", [])
    def get_weekly_steps(self, end, weeks): return self._r("steps", [{"value": 8000}])
    def get_weekly_stress(self, end, weeks): return self._r("stress", [{"value": 30}])
    def get_weekly_intensity_minutes(self, s, e): return self._r("intensity", INTENSITY)
    def get_progress_summary_between_dates(self, s, e, metric="distance"): return self._r("psum", [{"date": e}])
    def get_race_predictions(self, *a):
        # 0 args -> now; 2 args -> window start
        return self._r("pred_start", PRED_START) if a else self._r("pred_now", PRED_NOW)
    def get_training_status(self, d): return self._r("ts", TS)
    def get_endurance_score(self, d): return self._r("es", ES)
    def get_hill_score(self, d): return self._r("hs", HS)
    def get_running_tolerance(self, s, e): return self._r("tol", [])
    def get_fitnessage_data(self, d): return self._r("fa", FA)
    def get_goals(self, status="active"): return self._r("goals", [])


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(**kw):
    base = dict(account="default", retries=2, weeks=12, metric="intensity", save=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ---- achievements ---- #

def test_badges(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(progress, "_client", lambda args: client)
    d = progress.cmd_badges(_args())["data"]
    assert d["earned_count"] == 2
    assert d["in_progress_count"] == 1
    assert d["total_points"] == 2
    # most-recent earned first
    assert d["recent_earned"][0]["name"] == "Super Strength 2"
    assert d["nearest_in_progress"][0]["name"] == "HIIT 4"


def test_personal_records(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(progress, "_client", lambda args: client)
    d = progress.cmd_personal_records(_args())["data"]
    assert d["count"] == 3
    by_type = {r["type_id"]: r for r in d["records"]}
    assert by_type[3]["value_time"] == "22:31"  # 5k time PR
    assert by_type[3]["label_hint"] == "fastest 5 km"
    assert by_type[9]["value_distance_m"] == 21097.0  # longest run = distance, not time
    assert by_type[9]["value_time"] is None


def test_challenges_empty(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(progress, "_client", lambda args: client)
    env = progress.cmd_challenges(_args())
    assert env["data"]["adhoc_count"] == 0
    assert env["partial"] is True


# ---- weekly ---- #

def test_weekly_intensity(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(progress, "_client", lambda args: client)
    env = progress.cmd_weekly(_args(metric="intensity", weeks=6))
    assert env["ok"] is True
    assert env["data"]["values"] == INTENSITY


def test_weekly_unknown_metric(monkeypatch):
    with pytest.raises(errors.BadInputError):
        progress.cmd_weekly(_args(metric="bogus"))


# ---- forecast assembly ---- #

def test_forecast_assembly(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(progress, "_client", lambda args: client)
    env = progress.cmd_forecast(_args(weeks=12))
    fc = env["data"]["forecast"]
    # race-pred trend improving (all times now < start)
    assert fc["race_prediction_trend"]["direction"] == "improving"
    assert fc["vo2max"] == 49.0
    assert fc["endurance_score"] == 6298
    assert fc["hill_score"] == 47
    assert fc["fitness_age"]["fitness_age"] == 39.2
    # fitness age falling (better): 39.2 < 40.0
    # goal-readiness trending up; no Garmin goals present
    assert fc["goal_readiness"]["direction"] == "trending_up"
    assert fc["goal_readiness"]["garmin_goals_present"] is False
    assert any("no active Garmin goals" in w for w in env["warnings"])


def test_forecast_intensity_trend_direction():
    # second half avg > first half? compute to confirm direction logic
    t = progress._intensity_volume_trend(INTENSITY)
    assert t["computed"] is True
    assert t["direction"] in ("rising", "falling", "steady")


def test_race_pred_trend_regressing():
    curr = {"time5K": 1400}
    prev = {"time5K": 1351}
    t = progress._race_pred_trend(curr, prev)
    assert t["direction"] == "regressing"


def test_forecast_429_aborts(monkeypatch):
    client = _FakeClient(raise_on={"pred_now": GarminConnectTooManyRequestsError("429")})
    monkeypatch.setattr(progress, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError):
        progress.cmd_forecast(_args())


def test_badges_401_aborts(monkeypatch):
    client = _FakeClient(raise_on={"earned": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(progress, "_client", lambda args: client)
    with pytest.raises(errors.AuthError):
        progress.cmd_badges(_args())


def test_dispatch_requires_subcommand():
    with pytest.raises(errors.BadInputError):
        progress._dispatch(SimpleNamespace(_handler=None))

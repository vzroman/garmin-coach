"""Unit tests for race predictions + race strategy (S17).

Covers prediction formatting, goal-range/pacing math (pure compute), goal
classification, taper/fueling scaling, and the sweep contract (abort/degrade).
Uses the real account's predictions (5K 1351s, 10K 2860s, HM 6288s, M 14015s).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import race  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)


PRED = {"calendarDate": "2026-06-03", "time5K": 1351, "time10K": 2860,
        "timeHalfMarathon": 6288, "timeMarathon": 14015}
TS = {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 49.0}}}
ES = {"overallScore": 6298}


class _FakeClient:
    def __init__(self, raise_on: dict | None = None, pred=PRED):
        self._raise_on = raise_on or {}
        self._pred = pred
        self.calls: list[str] = []

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_race_predictions(self, *a): return self._r("pred", self._pred)
    def get_training_status(self, d): return self._r("ts", TS)
    def get_endurance_score(self, d): return self._r("es", ES)


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(**kw):
    base = dict(account="default", retries=2, date="2026-06-03", distance="m", goal=None, save=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ---- formatting / parsing ---- #

def test_fmt_hms():
    assert race._fmt_hms(14015) == "3:53:35"
    assert race._fmt_hms(1351) == "22:31"
    assert race._fmt_hms(None) is None


def test_parse_goal():
    assert race.parse_goal("3:45:00") == 13500
    assert race.parse_goal("22:30") == 1350
    with pytest.raises(errors.BadInputError):
        race.parse_goal("3:99:00")
    with pytest.raises(errors.BadInputError):
        race.parse_goal("abc")


# ---- pure compute ---- #

def test_build_strategy_marathon_range():
    s = race.build_strategy("m", 14015.0, None)
    assert s["distance"] == "Marathon"
    assert s["prediction_time"] == "3:53:35"
    # band 4% for marathon
    assert s["goal_range"]["optimistic_s"] == round(14015 * 0.96)
    assert s["goal_range"]["conservative_s"] == round(14015 * 1.04)
    # 4 marathon segments
    assert len(s["pacing"]["segments"]) == 4
    # even pace ~5:32/km
    assert s["even_pace_per_km"] == "5:32"


def test_goal_assessment_realistic():
    s = race.build_strategy("m", 14015.0, 14000)  # ~prediction
    ga = s["goal_assessment"]
    assert ga["verdict"] == "realistic"
    assert ga["goal_time"] == "3:53:20"


def test_goal_assessment_ambitious_and_very():
    s_amb = race.build_strategy("5k", 1351.0, 1320)  # a touch faster
    assert s_amb["goal_assessment"]["verdict"] in ("ambitious", "very_ambitious")
    s_very = race.build_strategy("5k", 1351.0, 1200)  # way faster
    assert s_very["goal_assessment"]["verdict"] == "very_ambitious"
    s_cons = race.build_strategy("5k", 1351.0, 1500)  # slower than conservative
    assert s_cons["goal_assessment"]["verdict"] == "conservative"


def test_segments_negative_split():
    s = race.build_strategy("hm", 6288.0, None)
    segs = s["pacing"]["segments"]
    assert len(segs) == 3
    # last segment faster than first (negative adjust)
    assert segs[-1]["pace_adjust_pct_vs_goal"] < segs[0]["pace_adjust_pct_vs_goal"]


def test_fueling_scales_by_distance():
    assert race.build_strategy("5k", 1351.0, None)["fueling"]["carb_g_per_hour"] == 0
    assert race.build_strategy("m", 14015.0, None)["fueling"]["carb_g_per_hour"].startswith("60")


def test_taper_scales_by_distance():
    assert "2-3 week" in race.build_strategy("m", 14015.0, None)["taper"]["note"]


# ---- handlers ---- #

def test_predict_real_times(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(race, "_client", lambda args: client)
    env = race.cmd_predict(_args())
    p = env["data"]["predictions"]
    assert p["5k"]["time"] == "22:31"
    assert p["m"]["time"] == "3:53:35"
    assert env["partial"] is False


def test_strategy_envelope_marathon(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(race, "_client", lambda args: client)
    env = race.cmd_strategy(_args(distance="m", goal="3:45:00"))
    assert env["ok"] is True
    assert env["data"]["strategy"]["prediction_time"] == "3:53:35"
    assert env["data"]["fitness_context"]["vo2max"] == 49.0
    assert env["data"]["fitness_context"]["endurance_score"] == 6298
    assert env["data"]["strategy"]["goal_assessment"]["verdict"] in ("realistic", "ambitious", "very_ambitious")


def test_strategy_unknown_distance(monkeypatch):
    with pytest.raises(errors.BadInputError):
        race.cmd_strategy(_args(distance="ultra"))


def test_strategy_prediction_unavailable(monkeypatch):
    client = _FakeClient(pred={"calendarDate": "2026-06-03"})  # no times
    monkeypatch.setattr(race, "_client", lambda args: client)
    env = race.cmd_strategy(_args(distance="m"))
    assert env["partial"] is True
    assert env["data"]["strategy"] is None
    assert env["data"]["availability"]["race_predictions"] == "unavailable"


def test_429_aborts(monkeypatch):
    client = _FakeClient(raise_on={"pred": GarminConnectTooManyRequestsError("429")})
    monkeypatch.setattr(race, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError):
        race.cmd_predict(_args())


def test_401_aborts(monkeypatch):
    client = _FakeClient(raise_on={"pred": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(race, "_client", lambda args: client)
    with pytest.raises(errors.AuthError):
        race.cmd_strategy(_args(distance="m"))

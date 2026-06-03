"""Unit tests for the goals grounding inputs (S04).

Covers: goals list, training-plans list, the recent-activity summary math, the
`goals context` bundle, race-prediction normalization, baseline-memory pointers,
and the abort/degrade contract. All MOCKED — no live Garmin calls.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import goals  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)

END = "2026-06-02"


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


@pytest.fixture
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", retries=2, end=END, status="active")
    base.update(kw)
    return SimpleNamespace(**base)


def _day(offset: int) -> str:
    d = _dt.datetime.strptime(END, "%Y-%m-%d").date() - _dt.timedelta(days=offset)
    return d.isoformat() + "T08:00:00.0"


def _act(offset, dur_s=3600, dist_m=10000, sport="running"):
    return {"startTimeLocal": _day(offset), "duration": dur_s, "distance": dist_m,
            "activityType": {"typeKey": sport}}


# ------------------------- activity summary math ------------------------ #


def test_summarize_activities():
    acts = [_act(0, dur_s=3600, dist_m=10000, sport="running"),
            _act(1, dur_s=120 * 60, dist_m=25000, sport="running"),  # long run
            _act(2, dur_s=3600, dist_m=30000, sport="cycling")]
    s = goals.summarize_activities(acts)
    assert s["n_activities"] == 3
    assert s["by_sport"]["running"]["count"] == 2
    assert s["by_sport"]["running"]["distance_km"] == 35.0
    assert s["by_sport"]["cycling"]["count"] == 1
    assert s["longest_session_min"] == 120.0
    assert s["long_sessions"] == 1


def test_summarize_empty():
    s = goals.summarize_activities([])
    assert s["n_activities"] == 0
    assert s["longest_session_min"] is None
    assert s["long_sessions"] == 0


def test_norm_race_predictions():
    out = goals._norm_race_predictions(
        {"time5K": 1500, "time10K": 3100, "timeHalfMarathon": 7000, "timeMarathon": 15000})
    assert out["time_5k_s"] == 1500
    assert out["time_marathon_s"] == 15000
    assert goals._norm_race_predictions({}) is None
    assert goals._norm_race_predictions(None) is None


# ------------------------------- getters -------------------------------- #


class _FakeClient:
    def __init__(self, raise_on=None, goals_payload=None, plans_payload=None,
                 rp_payload=None, acts_payload=None):
        self._raise_on = raise_on or {}
        self.calls = []
        self._goals = goals_payload if goals_payload is not None else [{"goalId": 1, "goalType": "running"}]
        self._plans = plans_payload if plans_payload is not None else {"trainingPlanList": []}
        self._rp = rp_payload if rp_payload is not None else {"time5K": 1500, "timeMarathon": 15000}
        self._acts = acts_payload if acts_payload is not None else [_act(0), _act(3)]

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_goals(self, status="active", **kw): return self._r(f"goals.{status}", self._goals)
    def get_training_plans(self): return self._r("plans", self._plans)
    def get_race_predictions(self): return self._r("rp", self._rp)
    def get_activities_by_date(self, s, e): return self._r("acts", self._acts)


def test_goals_list(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(goals, "_client", lambda args: client)
    env = goals.cmd_goals_list(_args())
    assert env["ok"] is True
    assert env["data"]["goals"][0]["goalId"] == 1
    assert env["data"]["status"] == "active"


def test_goals_list_bad_status(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(goals, "_client", lambda args: client)
    with pytest.raises(errors.BadInputError):
        goals.cmd_goals_list(_args(status="bogus"))


def test_training_plans_list(monkeypatch):
    client = _FakeClient(plans_payload={"trainingPlanList": [{"planId": 9}]})
    monkeypatch.setattr(goals, "_client", lambda args: client)
    env = goals.cmd_training_plans_list(_args())
    assert env["ok"] is True
    assert env["data"]["training_plans"]["trainingPlanList"][0]["planId"] == 9


# ------------------------------- context -------------------------------- #


def test_context_happy_path(_mem, monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(goals, "_client", lambda args: client)
    env = goals.cmd_context(_args())
    assert env["ok"] is True
    d = env["data"]
    assert d["goals"][0]["goalId"] == 1
    assert d["race_predictions"]["time_5k_s"] == 1500
    assert d["recent_activity"]["n_activities"] == 2
    assert d["availability"]["goals"] == "available"
    assert d["date_range"]["end"] == END
    # baseline pointers: none written -> unavailable
    assert d["availability"]["baseline_memory"] == "unavailable"


def test_context_baseline_pointer(_mem, monkeypatch):
    # write a profile file so the pointer resolves
    (_mem / "athlete_profile.json").write_text(json.dumps(
        {"produced_by": "garmin-profile", "produced_at": "2026-06-01T00:00:00Z",
         "confidence": "high", "athlete_profile": {}}))
    client = _FakeClient()
    monkeypatch.setattr(goals, "_client", lambda args: client)
    env = goals.cmd_context(_args())
    bl = env["data"]["baseline"]["athlete_profile"]
    assert bl is not None and bl["produced_by"] == "garmin-profile"
    assert env["data"]["availability"]["baseline_memory"] == "available"


def test_context_429_aborts(_mem, monkeypatch):
    client = _FakeClient(raise_on={"goals.active": GarminConnectTooManyRequestsError("rate")})
    monkeypatch.setattr(goals, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError):
        goals.cmd_context(_args())


def test_context_401_aborts(_mem, monkeypatch):
    client = _FakeClient(raise_on={"plans": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(goals, "_client", lambda args: client)
    with pytest.raises(errors.AuthError):
        goals.cmd_context(_args())


def test_context_no_goals_degrades(_mem, monkeypatch):
    client = _FakeClient(goals_payload=[], acts_payload=[])
    monkeypatch.setattr(goals, "_client", lambda args: client)
    env = goals.cmd_context(_args())
    assert env["ok"] is True
    assert env["data"]["availability"]["goals"] == "unavailable"
    assert env["data"]["availability"]["recent_activity"] == "unavailable"
    assert any("no active goals" in w for w in env["warnings"])

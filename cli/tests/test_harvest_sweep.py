"""Unit tests for the daily-sync sweep resilience (S07/R7).

Covers the reviewer's CRITICAL finding: a mid-sweep 429 must ABORT the sweep
(re-raise -> CLI exit 4 / rate_limit), while an ordinary null/empty metric must
still degrade gracefully (unavailable + partial:true + continue).

The cache layer re-raises the RAW garminconnect exception, so the per-metric
loop must map it via errors.map_library_exception() before deciding to abort.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import harvest  # noqa: E402

from garminconnect import GarminConnectTooManyRequestsError  # noqa: E402


class _FakeClient:
    """Each getter returns whatever is configured; default = an empty dict."""

    def __init__(self, overrides: dict | None = None, raise_on: dict | None = None):
        self._overrides = overrides or {}
        self._raise_on = raise_on or {}
        self.calls: list[str] = []

    def _result(self, name: str):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return self._overrides.get(name, {})

    # the metric getters used by _metric_fetchers
    def get_user_summary(self, d): return self._result("get_user_summary")
    def get_heart_rates(self, d): return self._result("get_heart_rates")
    def get_rhr_day(self, d): return self._result("get_rhr_day")
    def get_hrv_data(self, d): return self._result("get_hrv_data")
    def get_sleep_data(self, d): return self._result("get_sleep_data")
    def get_all_day_stress(self, d): return self._result("get_all_day_stress")
    def get_body_battery(self, d): return self._result("get_body_battery")
    def get_respiration_data(self, d): return self._result("get_respiration_data")
    def get_spo2_data(self, d): return self._result("get_spo2_data")
    def get_intensity_minutes_data(self, d): return self._result("get_intensity_minutes_data")
    def get_training_readiness(self, d): return self._result("get_training_readiness")
    def get_training_status(self, d): return self._result("get_training_status")
    def get_activities_by_date(self, a, b): return self._result("get_activities_by_date")


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    # bypass the file cache so fn() runs and raises directly
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


def _args(client):
    a = SimpleNamespace(account="default", retries=2, date="2025-01-01", save=False)
    return a, client


def test_429_aborts_sweep(monkeypatch):
    """A 429 injected into one fetcher re-raises RateLimitError (CLI exit 4)."""
    client = _FakeClient(
        raise_on={"get_hrv_data": GarminConnectTooManyRequestsError("Rate limit exceeded")}
    )
    monkeypatch.setattr(harvest, "_client", lambda args: client)
    args, _ = _args(client)

    with pytest.raises(errors.RateLimitError) as ei:
        harvest.cmd_daily_sync(args)

    assert ei.value.error_kind == "rate_limit"
    assert ei.value.exit_code == errors.EXIT_RATE_LIMIT == 4
    # Sweep must NOT have continued past the 429 to the later metrics.
    assert "get_training_status" not in client.calls
    assert "get_activities_by_date" not in client.calls


def test_401_aborts_sweep(monkeypatch):
    """A 401 mid-sweep aborts with AuthError (CLI exit 3)."""
    from garminconnect import GarminConnectAuthenticationError

    client = _FakeClient(
        raise_on={"get_rhr_day": GarminConnectAuthenticationError("401 Unauthorized")}
    )
    monkeypatch.setattr(harvest, "_client", lambda args: client)
    args, _ = _args(client)

    with pytest.raises(errors.AuthError) as ei:
        harvest.cmd_daily_sync(args)
    assert ei.value.exit_code == errors.EXIT_AUTH == 3


def test_null_metric_degrades_gracefully(monkeypatch):
    """An empty/null metric -> unavailable + partial:true, sweep continues."""
    client = _FakeClient(overrides={"get_hrv_data": {}, "get_sleep_data": None})
    monkeypatch.setattr(harvest, "_client", lambda args: client)
    args, _ = _args(client)

    env = harvest.cmd_daily_sync(args)

    assert env["ok"] is True
    assert env["partial"] is True
    assert env["data"]["availability"]["hrv"] == "unavailable"
    assert env["data"]["availability"]["sleep"] == "unavailable"
    # all 13 metrics were attempted (no abort)
    assert env["data"]["metrics_total"] == 13
    assert len(client.calls) == 13
    assert any("hrv unavailable" in w for w in env["warnings"])


def test_ordinary_connection_blip_continues(monkeypatch):
    """A non-429/401 fetch error degrades that metric but does not abort."""
    from garminconnect import GarminConnectConnectionError

    client = _FakeClient(
        raise_on={"get_spo2_data": GarminConnectConnectionError("temporary blip")}
    )
    monkeypatch.setattr(harvest, "_client", lambda args: client)
    args, _ = _args(client)

    env = harvest.cmd_daily_sync(args)
    assert env["ok"] is True
    assert env["partial"] is True
    assert env["data"]["availability"]["spo2"] == "unavailable"
    # sweep continued to the end
    assert "get_activities_by_date" in client.calls

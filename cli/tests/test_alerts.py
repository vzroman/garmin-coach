"""S29 alerts tests — policy round-trip, classification, suppression, quiet-hours.

No Garmin, no network: evaluate reads only locally-saved snapshots/state and the
JSONL log under a tmp memory root.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli import memstore  # noqa: E402
from garmin_coach_cli.commands import alerts as AL  # noqa: E402
from garmin_coach_cli.commands import consent as C  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", date="2026-06-03", at=None, no_log=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _write_snapshot(date, *, tier=None, reasons=None, signals=None, baseline=None,
                    availability=None, confidence="medium"):
    snap = {
        "date": date,
        "readiness": {
            "date": date,
            "data_confidence": confidence,
            "readiness_inputs": {
                "signals": signals or {},
                "baseline": baseline or {},
                "availability": availability or {},
            },
            "suggested_tier": {"tier": tier, "reasons": reasons or []} if tier else {},
        },
    }
    path = memstore.memory_path("snapshots", f"{date}.json")
    memstore.merge_and_write(path, snap)


# -------------------------------- policy --------------------------------- #


def test_policy_show_defaults():
    env = AL.cmd_policy_show(_args())
    data = env["data"]
    assert set(data["classes"]) == set(AL.ALERT_CLASSES)
    assert all(data["classes"].values()) is True
    assert data["suppression_hours"] == AL.DEFAULT_SUPPRESSION_HOURS
    assert data["delivery"] == "on-demand-only"


def test_policy_set_class_off_persists():
    AL.cmd_policy_set(_args(cls="data-quality", state="off", suppression_hours=None))
    pol = AL.load_policy()
    assert pol["classes"]["data-quality"] is False


def test_policy_set_suppression_hours():
    AL.cmd_policy_set(_args(cls=None, state=None, suppression_hours=6))
    assert AL.load_policy()["suppression_hours"] == 6


def test_policy_set_unknown_class_rejected():
    with pytest.raises(errors.BadInputError):
        AL.cmd_policy_set(_args(cls="bogus", state="off", suppression_hours=None))


def test_policy_set_nothing_rejected():
    with pytest.raises(errors.BadInputError):
        AL.cmd_policy_set(_args(cls=None, state=None, suppression_hours=None))


# ----------------------------- classification ---------------------------- #


def test_morning_plan_from_tier():
    _write_snapshot("2026-06-03", tier="green", reasons=["all normal"],
                    availability={"training_readiness": "available"})
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    classes = {a["class"] for a in env["data"]["alerts"]}
    assert "morning-plan" in classes
    mp = next(a for a in env["data"]["alerts"] if a["class"] == "morning-plan")
    assert mp["evidence"]["suggested_tier"] == "green"
    assert "proceed" in mp["recommended_action"]


def test_data_quality_for_missing_hrv_sleep():
    _write_snapshot("2026-06-03", tier="yellow",
                    availability={"hrv": "unavailable", "sleep": "unavailable",
                                  "rhr": "available"})
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    dq = [a for a in env["data"]["alerts"] if a["class"] == "data-quality"]
    assert dq
    assert set(dq[0]["evidence"]["unavailable"]) == {"hrv", "sleep"}


def test_no_snapshot_yields_data_quality():
    env = AL.cmd_evaluate(_args(date="2026-01-01", at="2026-01-01T08:00:00Z"))
    dq = [a for a in env["data"]["alerts"] if a["class"] == "data-quality"]
    assert any("no-snapshot" in a["key"] for a in dq)


def test_urgent_health_spo2_low():
    _write_snapshot("2026-06-03", tier="red",
                    signals={"spo2": {"average_spo2": 86}},
                    availability={"spo2": "available"})
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    uh = [a for a in env["data"]["alerts"] if a["class"] == "urgent-health"]
    assert uh
    assert uh[0]["urgency"] == "urgent"
    # never diagnoses
    assert "not a diagnosis" in uh[0]["recommended_action"].lower()


def test_warning_body_battery_low():
    _write_snapshot("2026-06-03", tier="yellow",
                    signals={"body_battery": {"current_level": 18}},
                    availability={"body_battery": "available"})
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    w = [a for a in env["data"]["alerts"] if a["class"] == "warning"]
    assert any(a["evidence"].get("signal") == "body_battery" for a in w)


def test_schedule_change_on_orange():
    _write_snapshot("2026-06-03", tier="orange", reasons=["multiple off"],
                    availability={"training_readiness": "available"})
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    assert any(a["class"] == "schedule-change" for a in env["data"]["alerts"])


def test_celebration_from_forecast():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"training_readiness": "available"})
    fc = {"forecast": {"race_prediction_trend": {"computed": True, "direction": "improving",
                                                 "delta_s": {"time5K": -10}}}}
    memstore.merge_and_write(memstore.memory_path("progress", "forecast.json"), fc)
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    assert any(a["class"] == "celebration" for a in env["data"]["alerts"])


# ------------------------------ suppression ------------------------------ #


def test_class_disabled_is_suppressed():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"hrv": "unavailable"})
    AL.cmd_policy_set(_args(cls="data-quality", state="off", suppression_hours=None))
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    dq = [a for a in env["data"]["alerts"] if a["class"] == "data-quality"]
    assert dq and dq[0]["suppressed"] is True
    assert "disabled" in dq[0]["suppressed_reason"]


def test_suppression_window_dedups_repeat():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"training_readiness": "available"})
    # first eval fires morning-plan
    e1 = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    mp1 = next(a for a in e1["data"]["alerts"] if a["class"] == "morning-plan")
    assert mp1["suppressed"] is False
    # second eval 1h later: same key within window -> suppressed
    e2 = AL.cmd_evaluate(_args(at="2026-06-03T09:00:00Z"))
    mp2 = next(a for a in e2["data"]["alerts"] if a["class"] == "morning-plan")
    assert mp2["suppressed"] is True
    assert "redundant" in mp2["suppressed_reason"]


def test_suppression_window_reopens_after_hours():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"training_readiness": "available"})
    AL.cmd_policy_set(_args(cls=None, state=None, suppression_hours=12))
    AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    # 13h later -> outside the 12h window -> fires again
    e = AL.cmd_evaluate(_args(at="2026-06-03T21:00:00Z"))
    mp = next(a for a in e["data"]["alerts"] if a["class"] == "morning-plan")
    assert mp["suppressed"] is False


# ------------------------------ quiet hours ------------------------------ #


def test_quiet_hours_suppress_nonurgent():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"training_readiness": "available"})
    C.cmd_quiet_hours_set(_args(tz="UTC", start="22:00", end="07:00"))
    # 23:30 UTC inside quiet hours
    env = AL.cmd_evaluate(_args(at="2026-06-03T23:30:00Z"))
    assert env["data"]["in_quiet_hours"] is True
    mp = next(a for a in env["data"]["alerts"] if a["class"] == "morning-plan")
    assert mp["suppressed"] is True
    assert "quiet hours" in mp["suppressed_reason"]


def test_quiet_hours_never_suppress_urgent_health():
    _write_snapshot("2026-06-03", tier="red",
                    signals={"spo2": {"lowest_spo2": 85}},
                    availability={"spo2": "available"})
    C.cmd_quiet_hours_set(_args(tz="UTC", start="22:00", end="07:00"))
    env = AL.cmd_evaluate(_args(at="2026-06-03T23:30:00Z"))
    assert env["data"]["in_quiet_hours"] is True
    uh = next(a for a in env["data"]["alerts"] if a["class"] == "urgent-health")
    assert uh["suppressed"] is False


def test_urgent_health_not_window_suppressed():
    _write_snapshot("2026-06-03", tier="red",
                    signals={"spo2": {"average_spo2": 84}},
                    availability={"spo2": "available"})
    AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    e2 = AL.cmd_evaluate(_args(at="2026-06-03T08:30:00Z"))
    uh = next(a for a in e2["data"]["alerts"] if a["class"] == "urgent-health")
    assert uh["suppressed"] is False


# --------------------------------- log ----------------------------------- #


def test_evaluate_appends_log():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"training_readiness": "available"})
    AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    path = memstore.memory_path("alerts", "log.jsonl")
    assert path.exists()
    lines = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    assert any(e["class"] == "morning-plan" for e in lines)


def test_no_log_flag_skips_log():
    _write_snapshot("2026-06-03", tier="green",
                    availability={"training_readiness": "available"})
    AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z", no_log=True))
    path = memstore.memory_path("alerts", "log.jsonl")
    assert not path.exists()


def test_evaluate_no_network(monkeypatch):
    """Guard: evaluate must not construct a Garmin client."""
    import garmin_coach_cli.client_factory as cf
    def _boom(*a, **k):
        raise AssertionError("evaluate must not hit Garmin")
    monkeypatch.setattr(cf, "login_with_tokens", _boom)
    _write_snapshot("2026-06-03", tier="green", availability={"rhr": "available"})
    env = AL.cmd_evaluate(_args(at="2026-06-03T08:00:00Z"))
    assert env["ok"] is True
    assert env["source"] == "local"

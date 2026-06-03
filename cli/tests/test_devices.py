"""Unit tests for devices getters + the S06 capability profiler.

Covers: the observed metric-availability matrix (from fake snapshots),
freshness/staleness computation, primary-device join, the abort/degrade contract
on the capability sweep, and --save writing device_capability.json. All MOCKED —
no live Garmin calls.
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
from garmin_coach_cli.commands import devices  # noqa: E402

from garminconnect import (  # noqa: E402
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_NO_CACHE", "1")


@pytest.fixture
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", retries=2, save=False, date="today", start=None)
    base.update(kw)
    return SimpleNamespace(**base)


# ----------------------- observed capability matrix --------------------- #


def _snap(avail: dict[str, str]) -> dict:
    return {"schema_version": 1, "data_availability": dict(avail)}


def test_matrix_supported_vs_not_observed():
    # HRV+sleep never available (this account); rhr/body_battery available.
    snaps = [
        _snap({"hrv": "unavailable", "sleep": "unavailable", "rhr": "available",
               "body_battery": "available", "training_readiness": "available"}),
        _snap({"hrv": "unavailable", "sleep": "unavailable", "rhr": "available",
               "body_battery": "available", "training_readiness": "available"}),
    ]
    cap = devices.build_capability_matrix(snaps)
    assert cap["snapshots_scanned"] == 2
    m = cap["matrix"]
    assert m["rhr"]["capability"] == "supported"
    assert m["body_battery"]["capability"] == "supported"
    # HRV + sleep observed but never available -> not_observed (missing capability)
    assert m["hrv"]["capability"] == "not_observed"
    assert m["sleep"]["capability"] == "not_observed"
    missing_metrics = {x["metric"] for x in cap["missing_capabilities"]}
    assert "hrv" in missing_metrics and "sleep" in missing_metrics
    # each missing capability carries a why-it-matters note
    assert all(x["why_it_matters"] for x in cap["missing_capabilities"])


def test_matrix_unknown_when_never_sampled():
    # spo2 not mentioned anywhere -> unknown, not not_observed
    snaps = [_snap({"rhr": "available"})]
    cap = devices.build_capability_matrix(snaps)
    assert cap["matrix"]["spo2"]["capability"] == "unknown"
    assert cap["matrix"]["spo2"]["observed_total"] == 0
    # unknown is NOT a missing capability (we just never sampled it)
    assert "spo2" not in {x["metric"] for x in cap["missing_capabilities"]}


def test_matrix_reads_nested_readiness_availability():
    snap = {
        "schema_version": 1,
        "readiness": {"readiness_inputs": {"availability": {"hrv": "unavailable", "rhr": "available"}}},
    }
    cap = devices.build_capability_matrix([snap])
    assert cap["matrix"]["rhr"]["capability"] == "supported"
    assert cap["matrix"]["hrv"]["capability"] == "not_observed"


def test_matrix_empty_snapshots():
    cap = devices.build_capability_matrix([])
    assert cap["snapshots_scanned"] == 0
    assert all(v["capability"] == "unknown" for v in cap["matrix"].values())


# ----------------------------- freshness -------------------------------- #


def test_freshness_fresh():
    now = _dt.datetime(2026, 6, 2, 12, 0, tzinfo=_dt.timezone.utc)
    devs = [{"device_id": 1, "product": "Fenix", "last_sync_time": "2026-06-02T06:00:00.0"}]
    fr = devices.compute_freshness(devs, now=now)
    assert fr["stale"] is False
    assert fr["most_recent_sync_age_days"] == pytest.approx(0.25, abs=0.06)
    assert fr["warning"] is None


def test_freshness_stale():
    now = _dt.datetime(2026, 6, 2, 12, 0, tzinfo=_dt.timezone.utc)
    devs = [{"device_id": 1, "product": "Fenix", "last_sync_time": "2026-05-20T06:00:00.0"}]
    fr = devices.compute_freshness(devs, now=now)
    assert fr["stale"] is True
    assert "stale" in fr["warning"]


def test_freshness_no_sync_time():
    devs = [{"device_id": 1, "product": "Fenix", "last_sync_time": None}]
    fr = devices.compute_freshness(devs)
    assert fr["stale"] is True
    assert fr["most_recent_sync"] is None
    assert "cannot confirm" in fr["warning"]


# --------------------------- capability sweep --------------------------- #


class _FakeClient:
    def __init__(self, raise_on=None, devices_payload=None, primary_payload=None):
        self._raise_on = raise_on or {}
        self.calls = []
        self._devices = devices_payload if devices_payload is not None else [
            {"deviceId": 111, "productDisplayName": "Forerunner 965",
             "softwareVersion": "1.2", "lastSyncTime": _recent_iso()},
            {"deviceId": 222, "productDisplayName": "Index Scale",
             "lastSyncTime": _recent_iso()},
        ]
        # Mirror the PRODUCTION shape: the live payload nests the id under the
        # capital-P "PrimaryTrainingDevice" dict (deviceId may be int).
        self._primary = primary_payload if primary_payload is not None else {
            "PrimaryTrainingDevice": {"deviceId": 111},
            "WearableDevices": {"deviceWeights": [
                {"displayName": "Forerunner 965", "deviceId": 111}]},
        }

    def _r(self, name, val):
        self.calls.append(name)
        if name in self._raise_on:
            raise self._raise_on[name]
        return val

    def get_devices(self): return self._r("devices", self._devices)
    def get_primary_training_device(self): return self._r("primary", self._primary)


def _recent_iso():
    return (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=4)).isoformat()


def _write_snaps(root: Path):
    sd = root / "snapshots"
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "2026-06-01.json").write_text(json.dumps(_snap(
        {"hrv": "unavailable", "sleep": "unavailable", "rhr": "available",
         "body_battery": "available", "activities": "available"})))
    (sd / "2026-06-02.json").write_text(json.dumps(_snap(
        {"hrv": "unavailable", "sleep": "unavailable", "rhr": "available",
         "body_battery": "available", "activities": "available"})))


def test_capability_happy_path(_mem, monkeypatch):
    _write_snaps(_mem)
    client = _FakeClient()
    monkeypatch.setattr(devices, "_client", lambda args: client)
    env = devices.cmd_capability(_args())
    assert env["ok"] is True
    d = env["data"]
    assert d["primary_device"]["device_id"] == 111
    assert d["primary_device"]["product"] == "Forerunner 965"
    assert d["primary_device"]["is_primary"] is True
    assert len(d["inventory"]) == 2
    assert d["freshness"]["stale"] is False
    assert d["capability_matrix"]["rhr"]["capability"] == "supported"
    assert d["capability_matrix"]["hrv"]["capability"] == "not_observed"
    assert "hrv" in {x["metric"] for x in d["missing_capabilities"]}


def test_capability_save_writes_file(_mem, monkeypatch):
    _write_snaps(_mem)
    client = _FakeClient()
    monkeypatch.setattr(devices, "_client", lambda args: client)
    env = devices.cmd_capability(_args(save=True))
    assert env["data"]["saved"] is True
    path = memstore.memory_path(devices.DEVICE_CAPABILITY_FILE)
    assert path.is_file()
    obj = json.loads(path.read_text())
    assert obj["produced_by"] == "garmin-baseline"
    assert "capability_matrix" in obj
    assert "primary_device" in obj
    assert "freshness" in obj
    assert obj["capability_matrix"]["hrv"]["capability"] == "not_observed"


def test_capability_429_aborts(_mem, monkeypatch):
    _write_snaps(_mem)
    client = _FakeClient(raise_on={"devices": GarminConnectTooManyRequestsError("rate")})
    monkeypatch.setattr(devices, "_client", lambda args: client)
    with pytest.raises(errors.RateLimitError):
        devices.cmd_capability(_args())


def test_capability_401_aborts(_mem, monkeypatch):
    _write_snaps(_mem)
    client = _FakeClient(raise_on={"primary": GarminConnectAuthenticationError("401")})
    monkeypatch.setattr(devices, "_client", lambda args: client)
    with pytest.raises(errors.AuthError):
        devices.cmd_capability(_args())


def test_capability_connection_blip_degrades(_mem, monkeypatch):
    _write_snaps(_mem)
    client = _FakeClient(raise_on={"primary": GarminConnectConnectionError("blip")})
    monkeypatch.setattr(devices, "_client", lambda args: client)
    env = devices.cmd_capability(_args())
    assert env["ok"] is True
    assert env["data"]["availability"]["primary_device"] == "unavailable"
    # inventory still assembled + matrix still derived from snapshots
    assert env["data"]["inventory"]
    assert env["data"]["capability_matrix"]["rhr"]["capability"] == "supported"


def test_capability_no_snapshots(_mem, monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(devices, "_client", lambda args: client)
    env = devices.cmd_capability(_args())
    # matrix unavailable but inventory/primary still present
    assert env["data"]["availability"]["capability_matrix"] == "unavailable"
    assert any("no snapshots" in w for w in env["warnings"])
    assert all(v["capability"] == "unknown" for v in env["data"]["capability_matrix"].values())


# ------------------------------- getters -------------------------------- #


def test_list_getter(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(devices, "_client", lambda args: client)
    env = devices.cmd_list(_args())
    assert env["ok"] is True
    assert len(env["data"]["devices"]) == 2

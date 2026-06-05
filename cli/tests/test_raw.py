"""SP-1 raw read CLI tests — routing, path denylist, GET-lock, source/confidence
labeling, --out outside memory, graphql mutation-reject, resilience.

NO Garmin: a FakeClient drives the five primitives. Caching is disabled by
pointing the memory root at tmp_path and forcing today=None so sweep doesn't
short-circuit on a cache hit; each FakeClient call records what it received.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import raw as R  # noqa: E402

try:
    from garminconnect import (  # noqa: E402
        GarminConnectAuthenticationError,
        GarminConnectTooManyRequestsError,
    )
except Exception:  # pragma: no cover - library always present in container venv
    GarminConnectAuthenticationError = RuntimeError
    GarminConnectTooManyRequestsError = RuntimeError


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


class FakeClient:
    def __init__(self, *, connectapi=None, webproxy=None, download=None,
                 graphql=None, reload=None, raise_with=None):
        self._connectapi = connectapi
        self._webproxy = webproxy
        self._download = download
        self._graphql = graphql
        self._reload = reload
        self._raise = raise_with
        self.calls = []

    def connectapi(self, path, **kw):
        self.calls.append(("connectapi", path, kw))
        if self._raise:
            raise self._raise
        return self._connectapi

    def connectwebproxy(self, path, **kw):
        self.calls.append(("webproxy", path, kw))
        if self._raise:
            raise self._raise
        return self._webproxy

    def download(self, path, **kw):
        self.calls.append(("download", path, kw))
        if self._raise:
            raise self._raise
        return self._download

    def query_garmin_graphql(self, body):
        self.calls.append(("graphql", body))
        if self._raise:
            raise self._raise
        return self._graphql

    def request_reload(self, cdate):
        self.calls.append(("reload", cdate))
        if self._raise:
            raise self._raise
        return self._reload


def _args(**kw):
    base = dict(account="default", retries=2, save=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _patch(monkeypatch, client):
    monkeypatch.setattr(R, "_client", lambda args: client)


# ------------------------------ path denylist ---------------------------- #


def test_get_empty_path_rejected():
    with pytest.raises(errors.BadInputError):
        R.cmd_get(_args(path="", params=None))


def test_get_traversal_rejected():
    with pytest.raises(errors.BadInputError) as e:
        R.cmd_get(_args(path="/usersummary-service/../../etc/passwd", params=None))
    assert "traversal" in str(e.value).lower() or ".." in str(e.value)


def test_get_non_garmin_absolute_url_rejected():
    with pytest.raises(errors.BadInputError) as e:
        R.cmd_get(_args(path="https://evil.example.com/steal", params=None))
    assert "non-garmin" in str(e.value).lower()


def test_get_garmin_absolute_url_allowed(monkeypatch):
    _patch(monkeypatch, FakeClient(connectapi={"x": 1}))
    env = R.cmd_get(_args(path="https://connect.garmin.com/usersummary-service/usersummary/daily/x", params=None))
    assert env["ok"] is True


def test_get_unknown_root_warns_not_rejected(monkeypatch):
    _patch(monkeypatch, FakeClient(connectapi={"y": 2}))
    env = R.cmd_get(_args(path="/totally-made-up-service/thing", params=None))
    assert env["ok"] is True
    assert any("undocumented path-root" in w for w in env["warnings"])


def test_get_known_root_no_undocumented_warning(monkeypatch):
    _patch(monkeypatch, FakeClient(connectapi={"z": 3}))
    env = R.cmd_get(_args(path="/usersummary-service/usersummary/daily/u", params=None))
    assert not any("undocumented path-root" in w for w in env["warnings"])


# --------------------------- source/confidence --------------------------- #


def test_get_labels_source_raw_and_confidence_unvalidated(monkeypatch):
    _patch(monkeypatch, FakeClient(connectapi={"a": 1}))
    env = R.cmd_get(_args(path="/usersummary-service/usersummary/daily/u", params=None))
    assert env["source"] == "raw"
    assert env["data"]["confidence"] == "unvalidated"
    assert env["data"]["validated_against"] is None
    assert env["data"]["payload"] == {"a": 1}
    assert env["data"]["endpoint_kind"] == "get"


def test_get_passes_params_through(monkeypatch):
    fc = FakeClient(connectapi={"ok": True})
    _patch(monkeypatch, fc)
    R.cmd_get(_args(path="/usersummary-service/x", params=["start=2026-01-01", "end=2026-01-07"]))
    method, path, kw = fc.calls[0]
    assert method == "connectapi"
    assert kw["params"] == {"start": "2026-01-01", "end": "2026-01-07"}


def test_get_bad_params_rejected():
    with pytest.raises(errors.BadInputError):
        R.cmd_get(_args(path="/usersummary-service/x", params=["noequalshere"]))


# ------------------------------- resilience ------------------------------ #


def test_get_ordinary_failure_degrades_to_null(monkeypatch):
    _patch(monkeypatch, FakeClient(raise_with=ValueError("boom")))
    env = R.cmd_get(_args(path="/usersummary-service/x", params=None))
    assert env["ok"] is True
    assert env["data"]["payload"] is None
    assert env["partial"] is True
    assert any("unavailable" in w for w in env["warnings"])


def test_get_429_aborts_with_rate_limit(monkeypatch):
    _patch(monkeypatch, FakeClient(raise_with=GarminConnectTooManyRequestsError("429")))
    with pytest.raises(errors.RateLimitError) as e:
        R.cmd_get(_args(path="/usersummary-service/x", params=None))
    assert e.value.exit_code == errors.EXIT_RATE_LIMIT


def test_get_401_aborts_exit3(monkeypatch):
    _patch(monkeypatch, FakeClient(raise_with=GarminConnectAuthenticationError("401")))
    with pytest.raises(errors.AuthError) as e:
        R.cmd_get(_args(path="/usersummary-service/x", params=None))
    assert e.value.exit_code == errors.EXIT_AUTH


# ------------------------------- webproxy -------------------------------- #


def test_webproxy_routes_and_labels(monkeypatch):
    fc = FakeClient(webproxy={"w": 1})
    _patch(monkeypatch, fc)
    env = R.cmd_webproxy(_args(path="/device-service/x"))
    assert fc.calls[0][0] == "webproxy"
    assert env["source"] == "raw"
    assert env["data"]["payload"] == {"w": 1}


# ------------------------------- download -------------------------------- #


def test_download_requires_out():
    with pytest.raises(errors.BadInputError):
        R.cmd_download(_args(path="/download-service/files/activity/1", out=None))


def test_download_refuses_out_inside_memory(tmp_path):
    inside = str(tmp_path / "garmin" / "x.fit")
    with pytest.raises(errors.BadInputError) as e:
        R.cmd_download(_args(path="/download-service/files/activity/1", out=inside))
    assert "memory" in str(e.value).lower()


def test_download_refuses_traversal_out():
    with pytest.raises(errors.BadInputError):
        R.cmd_download(_args(path="/download-service/files/activity/1", out="../../escape.fit"))


def test_download_writes_bytes_reports_size_sha(monkeypatch, tmp_path):
    # memory root is a subdir; --out goes OUTSIDE it (under exports/).
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path / "garmin"))
    payload = b"FITBINARYDATA" * 10
    _patch(monkeypatch, FakeClient(download=payload))
    out = tmp_path / "exports" / "act.fit"
    env = R.cmd_download(_args(path="/download-service/files/activity/1", out=str(out)))
    assert env["ok"] is True
    assert env["data"]["written"] is True
    assert env["data"]["bytes"] == len(payload)
    assert env["data"]["payload"] is None  # bytes NOT surfaced
    import hashlib
    assert env["data"]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert out.read_bytes() == payload


def test_download_no_bytes_degrades(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path / "garmin"))
    _patch(monkeypatch, FakeClient(download=b""))
    out = tmp_path / "exports" / "act.fit"
    env = R.cmd_download(_args(path="/download-service/files/activity/1", out=str(out)))
    assert env["data"]["written"] is False
    assert not out.exists()


# -------------------------------- graphql -------------------------------- #


def test_graphql_mutation_rejected(monkeypatch):
    _patch(monkeypatch, FakeClient(graphql={"data": {}}))
    args = _args(query="mutation Foo { setX(v: 1) }", query_file=None, var=None, operation_name=None)
    with pytest.raises(errors.BadInputError) as e:
        R.cmd_graphql(args)
    assert "mutation" in str(e.value).lower()


def test_graphql_mutation_rejected_via_at_json(monkeypatch):
    _patch(monkeypatch, FakeClient(graphql={"data": {}}))
    body = "@" + json.dumps({"query": "mutation { deleteThing }"})
    args = _args(query=body, query_file=None, var=None, operation_name=None)
    with pytest.raises(errors.BadInputError):
        R.cmd_graphql(args)


def test_graphql_query_allowed_and_logs_keys_only(monkeypatch):
    fc = FakeClient(graphql={"data": {"hrv": None}})
    _patch(monkeypatch, fc)
    body = "@" + json.dumps({
        "query": "query Readiness($cdate: String!) { dailyReadiness(date: $cdate) { score } }",
        "variables": {"cdate": "2026-06-05"},
        "operationName": "Readiness",
    })
    args = _args(query=body, query_file=None, var=None, operation_name=None)
    env = R.cmd_graphql(args)
    assert env["ok"] is True
    assert env["data"]["operationName"] == "Readiness"
    # var KEYS surfaced, never values
    assert env["data"]["variable_keys"] == ["cdate"]
    assert "2026-06-05" not in json.dumps(env["params"])
    assert env["source"] == "raw"


def test_graphql_requires_a_query():
    with pytest.raises(errors.BadInputError):
        R.cmd_graphql(_args(query=None, query_file=None, var=None, operation_name=None))


def test_graphql_both_inputs_rejected():
    with pytest.raises(errors.BadInputError):
        R.cmd_graphql(_args(query="query{x}", query_file="/tmp/q.graphql", var=None, operation_name=None))


# -------------------------------- reload --------------------------------- #


def test_reload_idempotent_envelope(monkeypatch):
    _patch(monkeypatch, FakeClient(reload={"status": "COMPLETE"}))
    env = R.cmd_reload(_args(date="2026-06-05"))
    assert env["ok"] is True
    assert env["data"]["recompute_requested"] is True
    assert any("no user data" in w for w in env["warnings"])


def test_reload_requires_date():
    with pytest.raises(errors.BadInputError):
        R.cmd_reload(_args(date=None))


# ------------------------------- dispatch -------------------------------- #


def test_dispatch_requires_subcommand():
    with pytest.raises(errors.BadInputError):
        R._dispatch(_args(_handler=None))


# ----------------- SP-4 promoted activity export ------------------------- #


def test_activity_export_promoted_writes_and_parses(monkeypatch, tmp_path):
    from garmin_coach_cli.commands import activity as A
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path / "garmin"))
    payload = b"PK\x03\x04ZIPDATA" * 20
    fc = FakeClient(download=payload)
    monkeypatch.setattr(A, "_client", lambda args: fc)
    out = tmp_path / "exports" / "act.fit"
    args = SimpleNamespace(account="default", retries=2, id="23135318062", format="fit", out=str(out))
    env = A.cmd_export(args)
    assert env["ok"] is True
    d = env["data"]
    assert d["confidence"] == "promoted"
    assert d["written"] is True
    assert d["bytes"] == len(payload)
    assert d["parsed"]["confidence"] == "promoted"
    assert d["parsed"]["fields"]["bytes"] == len(payload)
    assert out.read_bytes() == payload
    # the download path used the original-FIT root
    assert fc.calls[0][0] == "download"
    assert "/download-service/files/activity/23135318062" in fc.calls[0][1]


def test_activity_export_cache_hit_not_corrupted(monkeypatch, tmp_path):
    """Regression (Phase-4 reviewer): export the SAME activity TWICE with the
    cache ENABLED. The first call is a cache miss, the second a cache hit. Before
    the fix the bytes were routed through the JSON cache, stringified to their
    Python repr (b'PK\\x03\\x04...'), and the literal text was written on the hit
    -> a corrupted file with a confident-but-wrong sha256. Both files must be
    byte-identical real bytes.
    """
    from garmin_coach_cli.commands import activity as A
    import hashlib

    monkeypatch.delenv("GARMIN_COACH_NO_CACHE", raising=False)  # cache ENABLED
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path / "garmin"))
    payload = b"PK\x03\x04" + b"REALZIPBYTES\x00\x01\x02" * 50
    fc = FakeClient(download=payload)
    monkeypatch.setattr(A, "_client", lambda args: fc)

    out1 = tmp_path / "exports" / "first.fit"
    out2 = tmp_path / "exports" / "second.fit"
    aid = "23135318062"

    env1 = A.cmd_export(SimpleNamespace(account="default", retries=2, id=aid,
                                        format="fit", out=str(out1)))
    env2 = A.cmd_export(SimpleNamespace(account="default", retries=2, id=aid,
                                        format="fit", out=str(out2)))

    for env, out in ((env1, out1), (env2, out2)):
        assert env["ok"] is True
        d = env["data"]
        assert d["written"] is True
        disk = out.read_bytes()
        # real magic bytes, NOT the stringified b'PK... repr
        assert disk[:4] == b"PK\x03\x04"
        assert not disk.startswith(b"b'")
        assert disk == payload
        assert d["bytes"] == len(payload)
        # reported sha256 == actual on-disk file sha256
        assert d["sha256"] == hashlib.sha256(disk).hexdigest()

    # both exports identical, and the second really was a cache-relevant repeat
    assert out1.read_bytes() == out2.read_bytes()
    assert len([c for c in fc.calls if c[0] == "download"]) == 2  # cache bypassed

    # no stringified-bytes entry leaked into the cache dir
    cache_dir = tmp_path / "garmin" / "cache"
    if cache_dir.is_dir():
        for f in cache_dir.glob("*.json"):
            assert "PK\\x03" not in f.read_text(encoding="utf-8")


def test_raw_download_cache_hit_not_corrupted(monkeypatch, tmp_path):
    """Same regression for `raw download` (the other binary caller)."""
    import hashlib
    monkeypatch.delenv("GARMIN_COACH_NO_CACHE", raising=False)  # cache ENABLED
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path / "garmin"))
    payload = b"PK\x03\x04" + b"BINARYDATA\x00\xff" * 40
    fc = FakeClient(download=payload)
    _patch(monkeypatch, fc)
    path = "/download-service/files/activity/1"

    out1 = tmp_path / "exports" / "a.zip"
    out2 = tmp_path / "exports" / "b.zip"
    env1 = R.cmd_download(_args(path=path, out=str(out1)))
    env2 = R.cmd_download(_args(path=path, out=str(out2)))

    for env, out in ((env1, out1), (env2, out2)):
        assert env["data"]["written"] is True
        disk = out.read_bytes()
        assert disk[:4] == b"PK\x03\x04"
        assert not disk.startswith(b"b'")
        assert disk == payload
        assert env["data"]["sha256"] == hashlib.sha256(disk).hexdigest()
    assert out1.read_bytes() == out2.read_bytes()


def test_activity_export_bad_format_rejected(tmp_path):
    from garmin_coach_cli.commands import activity as A
    args = SimpleNamespace(account="default", retries=2, id="1", format="xlsx", out=str(tmp_path / "x"))
    with pytest.raises(errors.BadInputError):
        A.cmd_export(args)


def test_activity_export_refuses_out_in_memory(monkeypatch, tmp_path):
    from garmin_coach_cli.commands import activity as A
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    args = SimpleNamespace(account="default", retries=2, id="1", format="fit",
                           out=str(tmp_path / "inside.fit"))
    with pytest.raises(errors.BadInputError):
        A.cmd_export(args)

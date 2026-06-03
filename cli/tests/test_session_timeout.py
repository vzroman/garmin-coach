"""S3 fail-fast tests: bounded Garmin ops never hang under throttle/timeout.

Covers:
  - session.run_bounded returns within the wall-clock cap and maps an overrun
    to a clean ConnectionFailure (exit 5) instead of hanging.
  - client_factory._wrap_session_timeout injects a default (connect, read)
    timeout tuple onto session calls that omit one.
  - cmd_status surfaces a bounded `garmin_unreachable` result (no hang) when
    login times out, and maps a 429 to rate_limit fast.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import client_factory, errors, session  # noqa: E402
from garmin_coach_cli.commands import auth  # noqa: E402


# ----------------------------- run_bounded ------------------------------- #


def test_run_bounded_returns_value_fast():
    t0 = time.monotonic()
    assert session.run_bounded(lambda: 42, deadline_s=5) == 42
    assert time.monotonic() - t0 < 1.0


def test_run_bounded_overrun_fails_fast_as_connection():
    t0 = time.monotonic()
    with pytest.raises(errors.ConnectionFailure):
        session.run_bounded(lambda: time.sleep(30), deadline_s=0.5)
    elapsed = time.monotonic() - t0
    # Returns right at the deadline, NOT after the 30s sleep.
    assert elapsed < 3.0


def test_run_bounded_propagates_library_error_mapped_by_caller():
    def boom():
        raise RuntimeError("kaboom")

    with pytest.raises(RuntimeError):
        session.run_bounded(boom, deadline_s=5)


# ------------------------ session timeout injection ---------------------- #


class _FakeSession:
    def __init__(self):
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append(("request", kwargs.get("timeout")))
        return "ok"

    def get(self, url, **kwargs):
        self.calls.append(("get", kwargs.get("timeout")))
        return "ok"


def test_wrap_session_timeout_injects_default_tuple():
    s = _FakeSession()
    client_factory._wrap_session_timeout(s, (10.0, 30.0))
    s.request("GET", "https://x")
    s.get("https://y")
    assert s.calls == [("request", (10.0, 30.0)), ("get", (10.0, 30.0))]


def test_wrap_session_timeout_respects_explicit_timeout():
    s = _FakeSession()
    client_factory._wrap_session_timeout(s, (10.0, 30.0))
    s.request("GET", "https://x", timeout=5)
    assert s.calls == [("request", 5)]


def test_wrap_session_timeout_is_idempotent():
    s = _FakeSession()
    client_factory._wrap_session_timeout(s, (10.0, 30.0))
    first = s.request
    client_factory._wrap_session_timeout(s, (1.0, 1.0))  # second call no-op
    assert s.request is first


# ----------------------- status fail-fast behaviour ---------------------- #


def _args(**kw):
    base = dict(account="default", retries=2, json=True)
    base.update(kw)
    return SimpleNamespace(**base)


def test_status_unreachable_returns_bounded_envelope(monkeypatch):
    # login times out / connection fails -> status reports garmin_unreachable,
    # ok:true, partial:true, NEVER hangs or errors out.
    monkeypatch.setattr(session, "token_store_exists", lambda a: True)

    def _timeout(account, retries=2):
        raise errors.ConnectionFailure("Garmin did not respond within 40s")

    monkeypatch.setattr(client_factory, "login_with_tokens", _timeout)
    monkeypatch.setattr(auth, "_token_exp_minutes", lambda a: 123)

    t0 = time.monotonic()
    env = auth.cmd_status(_args())
    assert time.monotonic() - t0 < 1.0  # fast, no hang
    assert env["ok"] is True
    assert env["data"]["auth_state"] == "garmin_unreachable"
    assert env["data"]["authenticated"] is False
    assert env["data"]["token_expires_in_min"] == 123
    assert env["partial"] is True
    assert any("unreachable" in w or "throttled" in w for w in env["warnings"])


def test_status_rate_limited_fast(monkeypatch):
    monkeypatch.setattr(session, "token_store_exists", lambda a: True)

    def _ratelimited(account, retries=2):
        raise errors.RateLimitError("429")

    monkeypatch.setattr(client_factory, "login_with_tokens", _ratelimited)
    monkeypatch.setattr(auth, "_token_exp_minutes", lambda a: None)
    env = auth.cmd_status(_args())
    assert env["ok"] is True
    assert env["data"]["auth_state"] == "rate_limited"


def test_login_with_tokens_is_wall_clock_bounded(monkeypatch):
    # A login that would hang forever is capped: login_with_tokens must raise a
    # mapped ConnectionFailure within the (short, overridden) deadline.
    monkeypatch.setattr(session, "token_store_exists", lambda a: True)
    monkeypatch.setattr(session, "resolve_token_store", lambda a: "/tmp/x.json")

    class _HangingClient:
        client = None

        def login(self, tokenstore=None):
            time.sleep(30)

    monkeypatch.setattr(client_factory, "build_client", lambda *a, **k: _HangingClient())
    monkeypatch.setattr(session, "DEFAULT_OP_DEADLINE_S", 0.5)

    t0 = time.monotonic()
    with pytest.raises(errors.ConnectionFailure):
        client_factory.login_with_tokens("default", retries=0)
    assert time.monotonic() - t0 < 3.0

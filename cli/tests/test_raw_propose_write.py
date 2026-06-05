"""SP-5 tests — `raw propose-write` is NON-EXECUTING.

Proves: rollback plan required; consent raw_write=deny → refuse on preview (no
usable confirm path); the --confirm branch is HARD-STUBBED to refuse and NEVER
reaches a client / network (a sentinel _client that raises on use is never
called). NO Garmin, NO network.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import consent as C  # noqa: E402
from garmin_coach_cli.commands import raw as R  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Any attempt to build a client / network is an immediate test failure."""
    def _boom(*a, **k):
        raise AssertionError("propose-write must NEVER build a client / network")
    monkeypatch.setattr(R, "_client", _boom)
    monkeypatch.setattr(R.client_factory, "login_with_tokens", _boom)


def _args(**kw):
    base = dict(account="default", retries=2, method="POST", path="/some-service/endpoint",
                body=None, rollback_plan="undo by DELETE /some-service/endpoint/<id>",
                preview=False, confirm=None)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------ rollback req ----------------------------- #


def test_rollback_plan_required():
    with pytest.raises(errors.BadInputError) as e:
        R.cmd_propose_write(_args(rollback_plan=None, preview=True))
    assert "rollback" in str(e.value).lower()


def test_bad_method_rejected():
    with pytest.raises(errors.BadInputError):
        R.cmd_propose_write(_args(method="GET", preview=True))


def test_path_required():
    with pytest.raises(errors.BadInputError):
        R.cmd_propose_write(_args(path=None, preview=True))


def test_path_traversal_rejected():
    with pytest.raises(errors.BadInputError):
        R.cmd_propose_write(_args(path="/x/../../etc", preview=True))


# ------------------------------ consent deny ----------------------------- #


def test_preview_consent_deny_refuses_confirm_path(tmp_path):
    # default consent: raw_write = deny → preview refuses a usable confirm path,
    # writes the proposal artifact, and is NOT executable. No token minted.
    env = R.cmd_propose_write(_args(preview=True))
    d = env["data"]
    assert d["consent"]["decision"] == "deny"
    assert d["executable"] is False
    assert "confirm_token" not in d
    assert d["proposal_written"]
    assert any("non-executing" in w.lower() or "deferred" in w.lower() for w in env["warnings"])


def test_no_pending_token_minted_under_deny(tmp_path):
    R.cmd_propose_write(_args(preview=True))
    pending = tmp_path / "garmin" / "pending"
    assert not pending.exists() or not list(pending.glob("*.json"))


# ------------------------- confirm hard-stub ----------------------------- #


def test_confirm_is_hard_stubbed_and_never_networks():
    # Even with a (forged) token, confirm refuses BEFORE any client is built.
    with pytest.raises(gate.GateError) as e:
        R.cmd_propose_write(_args(confirm="deadbeef.nonce.9999999999", preview=False))
    assert "deferred" in str(e.value).lower()
    # The _no_network fixture guarantees no client was constructed (else it would
    # have raised AssertionError, not GateError).


def test_confirm_hard_stub_even_with_consent_allow(monkeypatch):
    # If an operator wrongly set raw_write=allow, confirm STILL refuses (the stub
    # is unconditional) and STILL never networks.
    consent = C.default_consent()
    consent["permissions"]["raw_write"] = "allow"
    monkeypatch.setattr(C, "load_consent", lambda: consent)
    with pytest.raises(gate.GateError):
        R.cmd_propose_write(_args(confirm="x.y.9999999999"))


def test_preview_with_consent_allow_still_not_executable(monkeypatch):
    # With consent relaxed, preview MAY mint a token, but the action is still
    # labeled non-executable (confirm is hard-stubbed).
    consent = C.default_consent()
    consent["permissions"]["raw_write"] = "allow"
    monkeypatch.setattr(R.consent_cmd, "load_consent", lambda: consent)
    env = R.cmd_propose_write(_args(preview=True))
    assert env["data"]["executable"] is False

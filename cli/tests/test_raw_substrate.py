"""SP-0 substrate tests — the dormant `raw_write` class (S31, Phase 4).

Proves the consent / gate / audit substrate gained the `raw_write` action as a
DENY + DESTRUCTIVE class WITHOUT changing any existing-action behavior:
  - consent: raw_write defaults to deny; listed destructive; union onto an old
    consent.json; `consent show` lists it.
  - gate: stable raw_write fingerprint over (method,path,body_sha256,
    rollback_plan_sha256); destructive; deny blocks even a (hypothetical) token.
  - audit: a manually-forged `audit log --action raw_write` is REFUSED.

NO Garmin, NO network. Only the local memory root is touched.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import audit as A  # noqa: E402
from garmin_coach_cli.commands import consent as C  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default")
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------- consent --------------------------------- #


def test_consent_default_raw_write_is_deny_and_destructive():
    c = C.default_consent()
    assert c["permissions"]["raw_write"] == "deny"
    assert "raw_write" in c["destructive_actions"]


def test_consent_show_lists_raw_write_deny():
    env = C.cmd_show(_args())
    data = env["data"]
    assert data["permissions"]["raw_write"] == "deny"
    assert "raw_write" in data["destructive_actions"]


def test_consent_check_raw_write_deny_and_destructive():
    env = C.cmd_check(_args(action="raw_write", at=None))
    d = env["data"]
    assert d["decision"] == "deny"
    assert d["destructive"] is True
    # deny short-circuits: no confirm path is offered.
    assert d["requires_confirm"] is False


def test_old_consent_file_gains_raw_write_destructive_on_load(tmp_path):
    # A consent.json written BEFORE Phase 4 (no raw_write in destructive list)
    # must auto-gain the destructive classification (safety invariant, no clobber).
    old = {
        "schema_version": 1,
        "produced_by": "garmin-consent",
        "permissions": {"schedule_workout": "ask"},
        "destructive_actions": ["delete_workout"],
        "automatic_writes_enabled": False,
    }
    p = tmp_path / "garmin" / "consent.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(old))
    loaded = C.load_consent()
    assert "raw_write" in loaded["destructive_actions"]
    # stored entry preserved (no clobber)
    assert "delete_workout" in loaded["destructive_actions"]
    # raw_write permission defaults to deny (not in the stored perms)
    assert loaded["permissions"]["raw_write"] == "deny"


def test_setting_raw_write_allow_does_not_skip_approval_warns():
    # You may set it to allow in the matrix, but it's destructive → gate still
    # forces per-action approval+echo; the set must surface that warning.
    env = C.cmd_set(_args(action="raw_write", decision="allow"))
    assert any("destructive" in w for w in env["warnings"])
    # And the effective decision still ignores allow → ask (per-action approval).
    eff = C.effective_decision(C.load_consent(), "raw_write")
    assert eff["decision"] == "ask"
    assert eff["requires_echo"] is True


# -------------------------------- gate ----------------------------------- #


def test_gate_raw_write_is_destructive_builtin():
    # destructive even with an empty consent (built-in defense in depth).
    assert gate.is_destructive("raw_write", None) is True
    assert gate.is_destructive("raw_write", {"destructive_actions": []}) is True


def test_gate_raw_write_fingerprint_stable_and_identity_fields():
    payload = {
        "method": "POST",
        "path": "/some/endpoint",
        "body_sha256": "deadbeef",
        "rollback_plan_sha256": "cafef00d",
        # cosmetic field must NOT affect the fingerprint
        "human_summary": "this is a preview blurb",
    }
    fp1 = gate.action_fingerprint("raw_write", "default", payload)
    fp2 = gate.action_fingerprint(
        "raw_write", "default", {**payload, "human_summary": "different blurb"}
    )
    assert fp1 == fp2  # identity excludes the cosmetic field
    ident = gate._payload_identity("raw_write", payload)
    assert set(ident) == {"method", "path", "body_sha256", "rollback_plan_sha256"}


def test_gate_raw_write_fingerprint_tracks_each_identity_field():
    base = {"method": "POST", "path": "/p", "body_sha256": "a", "rollback_plan_sha256": "r"}
    fp = gate.action_fingerprint("raw_write", "default", base)
    for k, v in (("method", "GET"), ("path", "/q"), ("body_sha256", "b"),
                 ("rollback_plan_sha256", "r2")):
        assert gate.action_fingerprint("raw_write", "default", {**base, k: v}) != fp


def test_gate_deny_blocks_raw_write_even_with_a_valid_token():
    payload = {"method": "POST", "path": "/p", "body_sha256": "a",
               "rollback_plan_sha256": "r"}
    consent = C.default_consent()  # raw_write = deny
    minted = gate.mint_token("raw_write", "default", payload, destructive=True)
    with pytest.raises(gate.ConsentDeniedError):
        gate.verify_and_consume(
            minted["token"], "raw_write", "default", payload, consent,
            echo=minted.get("echo_code"))


# -------------------------------- audit ---------------------------------- #


def test_audit_log_refuses_forged_raw_write_event():
    event = json.dumps({"action": "raw_write", "account": "default",
                        "garmin_object_id": "/some/path", "result": "ok"})
    with pytest.raises(errors.BadInputError) as exc:
        A.cmd_log(_args(event=event))
    assert "raw_write" in str(exc.value)


def test_audit_log_still_allows_a_nonwrite_event():
    # Non-write/informational events are still allowed (no regression).
    event = json.dumps({"action": "note", "account": "default", "result": "ok"})
    env = A.cmd_log(_args(event=event))
    assert env["ok"] is True
    assert env["data"]["event"]["action"] == "note"

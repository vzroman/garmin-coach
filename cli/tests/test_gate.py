"""Heavy gate unit tests — the load-bearing write-safety mechanism (SP-B).

NO GARMIN. A unit-level fake "write" closure drives the gate exactly as a real
write subcommand would: preview() mints a token; confirm() verifies+consumes it
then performs the (faked) mutation. We assert the gate REFUSES every unsafe
path and PERMITS only the exact previewed action.

Required proofs (per the SP-B brief):
  - token replay rejected (single-use)
  - confirm with MUTATED args rejected (fingerprint mismatch)
  - expired token rejected
  - `deny` blocks even with a valid token
  - destructive with wrong/missing echo rejected
  - destructive IGNORES `allow` (still needs approval) — covered via consent
  - a bare write (no preview/confirm) defaults to preview (no mutation)
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import gate  # noqa: E402
from garmin_coach_cli.commands import consent as consent_cmd  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _consent(**overrides):
    c = consent_cmd.default_consent()
    perms = overrides.pop("permissions", None)
    if perms:
        c["permissions"].update(perms)
    c.update(overrides)
    return c


# A unit-level fake write target the gate guards.
class FakeWriter:
    def __init__(self):
        self.mutations = 0

    def confirm(self, token, action_type, account, payload, consent, echo=None):
        rec = gate.verify_and_consume(token, action_type, account, payload, consent, echo=echo)
        self.mutations += 1
        return rec


# ----------------------------- fingerprint ------------------------------- #


def test_fingerprint_stable_and_order_independent():
    a = gate.action_fingerprint("schedule_workout", "default", {"workout_id": "9", "date": "2035-01-13"})
    b = gate.action_fingerprint("schedule_workout", "default", {"date": "2035-01-13", "workout_id": "9"})
    assert a == b
    c = gate.action_fingerprint("schedule_workout", "default", {"workout_id": "9", "date": "2035-01-14"})
    assert a != c


def test_upload_fingerprint_tracks_payload_body():
    p1 = {"name": "[COACH-TEST] x", "sport": "running", "payload": {"workoutSteps": [1]}}
    p2 = {"name": "[COACH-TEST] x", "sport": "running", "payload": {"workoutSteps": [2]}}
    assert gate.action_fingerprint("upload_workout", "default", p1) != \
        gate.action_fingerprint("upload_workout", "default", p2)


# ------------------------------- happy path ------------------------------ #


def test_preview_then_confirm_succeeds_once():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    minted = gate.mint_token("schedule_workout", "default", payload)
    assert "token" in minted and "echo_code" not in minted
    fw.confirm(minted["token"], "schedule_workout", "default", payload, consent)
    assert fw.mutations == 1


# ------------------------------ REPLAY ----------------------------------- #


def test_token_replay_rejected_single_use():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "default", payload)["token"]
    fw.confirm(tok, "schedule_workout", "default", payload, consent)
    with pytest.raises(gate.GateError, match="no pending action"):
        fw.confirm(tok, "schedule_workout", "default", payload, consent)
    assert fw.mutations == 1  # the replay did NOT mutate


# ------------------------------ MUTATION --------------------------------- #


def test_confirm_with_mutated_args_rejected():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "ask"})
    previewed = {"workout_id": "abc", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "default", previewed)["token"]
    mutated = {"workout_id": "abc", "date": "2035-01-20"}  # date changed
    with pytest.raises(gate.GateError, match="does not match the current action"):
        fw.confirm(tok, "schedule_workout", "default", mutated, consent)
    assert fw.mutations == 0
    # the legitimate token is NOT burned by a mismatch — original still works
    fw.confirm(tok, "schedule_workout", "default", previewed, consent)
    assert fw.mutations == 1


# ------------------------------- EXPIRY ---------------------------------- #


def test_expired_token_rejected():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "default", payload, ttl_s=1)["token"]
    time.sleep(1.2)
    with pytest.raises(gate.GateError, match="expired"):
        fw.confirm(tok, "schedule_workout", "default", payload, consent)
    assert fw.mutations == 0


# -------------------------------- DENY ----------------------------------- #


def test_deny_blocks_even_with_valid_token():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "deny"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "default", payload)["token"]
    with pytest.raises(gate.ConsentDeniedError, match="denies"):
        fw.confirm(tok, "schedule_workout", "default", payload, consent)
    assert fw.mutations == 0


# ---------------------------- DESTRUCTIVE -------------------------------- #


def test_destructive_mints_echo_code():
    payload = {"workout_id": "wk1", "resolved_name": "[COACH-TEST] del"}
    minted = gate.mint_token("delete_workout", "default", payload, destructive=True)
    assert minted["destructive"] is True
    assert isinstance(minted["echo_code"], str) and len(minted["echo_code"]) == gate.ECHO_LEN


def test_destructive_missing_echo_rejected():
    fw = FakeWriter()
    consent = _consent()  # delete_workout is in destructive_actions by default
    payload = {"workout_id": "wk1", "resolved_name": "[COACH-TEST] del"}
    tok = gate.mint_token("delete_workout", "default", payload, destructive=True)["token"]
    with pytest.raises(gate.GateError, match="echo code"):
        fw.confirm(tok, "delete_workout", "default", payload, consent, echo=None)
    assert fw.mutations == 0


def test_destructive_wrong_echo_rejected():
    fw = FakeWriter()
    consent = _consent()
    payload = {"workout_id": "wk1", "resolved_name": "[COACH-TEST] del"}
    minted = gate.mint_token("delete_workout", "default", payload, destructive=True)
    wrong = "ZZZZ" if minted["echo_code"] != "ZZZZ" else "YYYY"
    with pytest.raises(gate.GateError, match="echo code"):
        fw.confirm(minted["token"], "delete_workout", "default", payload, consent, echo=wrong)
    assert fw.mutations == 0


def test_destructive_correct_echo_succeeds_and_is_single_use():
    fw = FakeWriter()
    consent = _consent()
    payload = {"workout_id": "wk1", "resolved_name": "[COACH-TEST] del"}
    minted = gate.mint_token("delete_workout", "default", payload, destructive=True)
    fw.confirm(minted["token"], "delete_workout", "default", payload, consent,
               echo=minted["echo_code"].lower())  # case-insensitive
    assert fw.mutations == 1
    with pytest.raises(gate.GateError, match="no pending action"):
        fw.confirm(minted["token"], "delete_workout", "default", payload, consent,
                   echo=minted["echo_code"])


def test_destructive_ignores_allow_still_needs_echo():
    """Even if the matrix says allow, a destructive action needs echo (Q-D)."""
    fw = FakeWriter()
    consent = _consent(permissions={"delete_workout": "allow"})
    payload = {"workout_id": "wk1", "resolved_name": "[COACH-TEST] del"}
    minted = gate.mint_token("delete_workout", "default", payload, destructive=True)
    # consent permits (allow) but echo still required and enforced
    with pytest.raises(gate.GateError, match="echo code"):
        fw.confirm(minted["token"], "delete_workout", "default", payload, consent, echo=None)
    assert fw.mutations == 0
    fw.confirm(minted["token"], "delete_workout", "default", payload, consent,
               echo=minted["echo_code"])
    assert fw.mutations == 1


# ---------------------- allow still needs a token ------------------------ #


def test_allow_still_requires_token():
    """`allow` never means silent: there is simply no confirm path without a token."""
    consent = _consent(permissions={"schedule_workout": "allow"})
    decision = consent_cmd.effective_decision(consent, "schedule_workout")
    assert decision["requires_confirm"] is True
    assert decision["decision"] == "allow"


# ------------------------- forged / malformed ---------------------------- #


def test_forged_token_rejected():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    fp = gate.action_fingerprint("schedule_workout", "default", payload)
    forged = f"{fp}.deadbeefdeadbeef.{int(time.time()) + 999}"
    with pytest.raises(gate.GateError, match="no pending action"):
        fw.confirm(forged, "schedule_workout", "default", payload, consent)
    assert fw.mutations == 0


def test_malformed_token_rejected():
    consent = _consent()
    with pytest.raises(gate.GateError, match="malformed"):
        gate.verify_and_consume("not-a-token", "schedule_workout", "default", {}, consent)


# ------------------------- default = preview ----------------------------- #


def test_bare_write_defaults_to_preview():
    assert gate.resolve_write_mode(preview=False, confirm=None) == "preview"
    assert gate.resolve_write_mode(preview=True, confirm=None) == "preview"
    assert gate.resolve_write_mode(preview=False, confirm="tok") == "confirm"


def test_preview_and_confirm_together_is_error():
    with pytest.raises(gate.GateError, match="not both"):
        gate.resolve_write_mode(preview=True, confirm="tok")


def test_bare_write_never_mutates_e2e():
    """A write driven with no token never reaches verify_and_consume → no mutation."""
    fw = FakeWriter()
    mode = gate.resolve_write_mode(preview=False, confirm=None)
    if mode == "confirm":  # pragma: no cover - shouldn't happen
        fw.confirm("x", "schedule_workout", "default", {}, _consent())
    assert fw.mutations == 0


# ------------------ cross-action / account confusion --------------------- #


# ------------------ S1: atomic single-use under concurrency -------------- #


def test_concurrent_confirm_exactly_one_succeeds():
    """Two threads racing the SAME token: exactly one consumes it (S1 fix).

    The atomic os.rename claim guarantees one winner; the loser sees the pending
    file already gone -> GateError "no pending action". This proves single-use is
    safe under concurrency, not just sequentially.
    """
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "race", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "default", payload)["token"]

    results: list[str] = []
    lock = threading.Lock()
    start = threading.Barrier(2)

    def attempt() -> None:
        start.wait()  # maximize the overlap window
        try:
            gate.verify_and_consume(tok, "schedule_workout", "default", payload, consent)
            with lock:
                results.append("ok")
        except gate.GateError:
            with lock:
                results.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == ["ok", "refused"], results
    # token is fully consumed afterwards
    with pytest.raises(gate.GateError, match="no pending action"):
        gate.verify_and_consume(tok, "schedule_workout", "default", payload, consent)


def test_refusal_restores_pending_file():
    """A wrong-echo / mismatch refusal must NOT burn a still-valid token (S1).

    The atomic claim renames the pending file away; on refusal it is restored so
    a corrected confirm still works.
    """
    consent = _consent()
    payload = {"workout_id": "wk1", "resolved_name": "[COACH-TEST] del"}
    minted = gate.mint_token("delete_workout", "default", payload, destructive=True)
    # wrong echo -> refused, but the token survives
    with pytest.raises(gate.GateError, match="echo code"):
        gate.verify_and_consume(minted["token"], "delete_workout", "default",
                                payload, consent, echo="ZZZZ")
    # corrected echo now succeeds
    rec = gate.verify_and_consume(minted["token"], "delete_workout", "default",
                                  payload, consent, echo=minted["echo_code"])
    assert rec["action_type"] == "delete_workout"


def test_no_claiming_leftover_after_success():
    """After a successful consume, no `.claiming-*` temp file is left behind."""
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "default", payload)["token"]
    gate.verify_and_consume(tok, "schedule_workout", "default", payload, consent)
    pending_dir = Path(consent_cmd.memstore.memory_path(gate.PENDING_DIR))
    leftovers = list(pending_dir.glob("*.claiming-*")) if pending_dir.exists() else []
    assert leftovers == []


def test_token_for_other_account_rejected():
    fw = FakeWriter()
    consent = _consent(permissions={"schedule_workout": "ask"})
    payload = {"workout_id": "abc", "date": "2035-01-13"}
    tok = gate.mint_token("schedule_workout", "acctA", payload)["token"]
    # confirming under a different account recomputes a different fingerprint
    with pytest.raises(gate.GateError):
        fw.confirm(tok, "schedule_workout", "acctB", payload, consent)
    assert fw.mutations == 0


# -------------------- Phase 3 fine-grained actions (SP-0) ---------------- #


def test_phase3_add_weigh_in_mint_verify_and_reject_mutation():
    fw = FakeWriter()
    consent = _consent(permissions={"add_weigh_in": "ask"})
    payload = {"weight": 1.0, "timestamp": "2035-01-13T08:00:00Z"}
    tok = gate.mint_token("add_weigh_in", "default", payload)["token"]
    assert "echo_code" not in gate.mint_token("add_weigh_in", "default", payload)
    # mutated weight -> fingerprint mismatch
    with pytest.raises(gate.GateError, match="does not match"):
        fw.confirm(tok, "add_weigh_in", "default", {"weight": 2.0, "timestamp": payload["timestamp"]}, consent)
    assert fw.mutations == 0
    # exact payload succeeds, single-use
    fw.confirm(tok, "add_weigh_in", "default", payload, consent)
    assert fw.mutations == 1
    with pytest.raises(gate.GateError, match="no pending action"):
        fw.confirm(tok, "add_weigh_in", "default", payload, consent)


def test_phase3_add_hydration_tokenless_and_forged_rejected():
    fw = FakeWriter()
    consent = _consent(permissions={"add_hydration": "ask"})
    payload = {"value_ml": 500, "date": "2035-01-13"}
    # forged token (fingerprint right, never minted) -> no pending action
    fp = gate.action_fingerprint("add_hydration", "default", payload)
    forged = f"{fp}.deadbeefdeadbeef.{int(time.time()) + 999}"
    with pytest.raises(gate.GateError, match="no pending action"):
        fw.confirm(forged, "add_hydration", "default", payload, consent)
    # malformed / tokenless
    with pytest.raises(gate.GateError, match="malformed"):
        gate.verify_and_consume("", "add_hydration", "default", payload, consent)
    assert fw.mutations == 0


def test_phase3_add_blood_pressure_identity_fields_track():
    fw = FakeWriter()
    consent = _consent(permissions={"add_blood_pressure": "ask"})
    payload = {"systolic": 120, "diastolic": 80, "pulse": 60, "timestamp": "2035-01-13T08:00:00Z"}
    tok = gate.mint_token("add_blood_pressure", "default", payload)["token"]
    # a changed systolic invalidates the token
    with pytest.raises(gate.GateError, match="does not match"):
        fw.confirm(tok, "add_blood_pressure", "default", {**payload, "systolic": 130}, consent)
    fw.confirm(tok, "add_blood_pressure", "default", payload, consent)
    assert fw.mutations == 1


def test_phase3_set_gear_default_mint_verify():
    fw = FakeWriter()
    consent = _consent(permissions={"set_gear_default": "ask"})
    payload = {"gear_uuid": "uuid-1", "activity_type": "running"}
    tok = gate.mint_token("set_gear_default", "default", payload)["token"]
    fw.confirm(tok, "set_gear_default", "default", payload, consent)
    assert fw.mutations == 1


def test_phase3_destructive_delete_activity_requires_echo():
    """delete_activity is destructive: minted echo, refused without it."""
    fw = FakeWriter()
    # delete_activity is destructive by default; set to ask so consent permits
    # (the echo requirement is independent of the allow/ask matrix value).
    consent = _consent(permissions={"delete_activity": "ask"})
    payload = {"activity_id": "act-1", "resolved_name": "[COACH-TEST] manual"}
    minted = gate.mint_token("delete_activity", "default", payload, destructive=True)
    assert isinstance(minted["echo_code"], str) and len(minted["echo_code"]) == gate.ECHO_LEN
    with pytest.raises(gate.GateError, match="echo code"):
        fw.confirm(minted["token"], "delete_activity", "default", payload, consent, echo=None)
    assert fw.mutations == 0
    fw.confirm(minted["token"], "delete_activity", "default", payload, consent,
               echo=minted["echo_code"])
    assert fw.mutations == 1


def test_phase3_destructive_set_via_is_destructive():
    """The new destructive actions are recognized by the builtin set."""
    for action in ("delete_activity", "delete_weigh_in", "delete_blood_pressure", "remove_gear"):
        assert gate.is_destructive(action, None) is True, action
    assert gate.is_destructive("add_weigh_in", None) is False


def test_phase3_delete_weigh_in_deny_blocks_even_with_token():
    """SAFETY (preserved): consent `deny` for an action beats a valid token.

    The production default is `ask`, so we explicitly SET deny here to prove the
    gate still refuses a write even with a correctly-minted token."""
    fw = FakeWriter()
    consent = _consent(permissions={"delete_weigh_in": "deny"})
    payload = {"sample_pk": "pk-1", "resolved_date": "2035-01-13", "resolved_weight": 1.0}
    tok = gate.mint_token("delete_weigh_in", "default", payload, destructive=True)["token"]
    with pytest.raises(gate.ConsentDeniedError, match="denies"):
        fw.confirm(tok, "delete_weigh_in", "default", payload, consent)
    assert fw.mutations == 0

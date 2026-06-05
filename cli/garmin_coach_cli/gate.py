"""Confirm-token GATE — the deterministic write-safety substrate (Phase 2 §1.3).

EVERY Garmin-mutating subcommand is dry-run by default and refuses to mutate
unless given a valid SINGLE-USE confirm token that was minted by a `--preview`
of the IDENTICAL action AND permitted by the consent matrix. Safety lives here
in unit-tested deterministic code, NOT in the LLM. The LLM can only:
preview -> show the user -> on explicit yes, re-run with `--confirm <token>`
(+ echo code for destructive actions).

The flow:
    1. `--preview` computes the action fingerprint over the CURRENT args,
       mints a token `<fp>.<nonce>.<exp_ts>`, and writes the full pending
       action to `memory/garmin/pending/<token>.json` (TTL ~15 min). For a
       DESTRUCTIVE action it also stores a short human-echo code that the
       preview shows the user.
    2. `--confirm <token>` recomputes the fingerprint from the CURRENT args and
       requires it to MATCH the token's embedded fingerprint, the pending file
       to exist and not be expired, the consent matrix to PERMIT the action
       class, and (for destructive) the echoed code to match. On success the
       pending file is DELETED (single-use). Any mismatch / expiry / replay /
       denial raises a clear GateError mapped to an exit code.

Why fingerprint-over-current-args: if the LLM (or anything) mutates the action
between preview and confirm — a different date, workout id, payload — the
recomputed fingerprint will not match the token and the gate refuses. The user
only ever approves the EXACT action they were shown.

Consent semantics (§1.5):
    allow  -> still needs a valid token (no silent mutation).
    ask    -> needs preview + confirm token (same as allow here).
    deny   -> REFUSE even with a valid token.
    destructive -> IGNORES `allow`; always needs per-action approval + echo.

This module is PURE / OFFLINE: it never imports client_factory and never makes
a network call. It is exercised in SP-B with unit-level fakes only.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from . import errors, memstore
from .jsonio import utc_now_iso

# Token TTL (seconds). ~15 min default; override for tests/ops.
DEFAULT_TTL_S = int(os.getenv("GCOACH_CONFIRM_TTL", "900"))

# Human-echo code length (chars) for destructive confirmations (Q-D).
ECHO_LEN = 4
# Unambiguous alphabet (no 0/O/1/I/L) so the user can read+type it reliably.
_ECHO_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

PENDING_DIR = "pending"


# --------------------------- error taxonomy ----------------------------- #


class GateError(errors.GcoachError):
    """A write-gate refusal (no valid token / mismatch / expiry / replay).

    Exits `bad_input` (2): the action did not pass the safety gate. The message
    is the contract the skill quotes to the user. NEVER include token contents.
    """

    error_kind = "gate"


class ConsentDeniedError(errors.GcoachError):
    """The consent matrix DENIES this action class (deny beats a valid token)."""

    error_kind = "consent"


# Wire the new kinds into the exit-code table (both are bad_input-class: the
# action was refused on input/policy grounds, not an auth/network failure).
errors.KIND_EXIT.setdefault("gate", errors.EXIT_BAD_INPUT)
errors.KIND_EXIT.setdefault("consent", errors.EXIT_BAD_INPUT)


# --------------------------- fingerprinting ------------------------------ #


def _canonical(obj: Any) -> str:
    """Canonical JSON: sorted keys, no whitespace, stable across runs."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _payload_identity(action_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Reduce a per-action payload to its stable IDENTITY fields (§1.3).

    Only the fields that DEFINE the action are fingerprinted, so cosmetic /
    advisory fields (a preview's human summary, warnings) never destabilize the
    token. For an UPLOAD we hash the full payload json (sha256) so any change to
    the workout body invalidates the token.
    """
    p = payload or {}
    if action_type == "upload_workout":
        body = p.get("payload")
        body_hash = hashlib.sha256(
            _canonical(body if body is not None else p).encode("utf-8")
        ).hexdigest()
        return {
            "name": p.get("name"),
            "sport": p.get("sport"),
            "payload_sha256": body_hash,
        }
    if action_type == "schedule_workout":
        return {"workout_id": p.get("workout_id"), "date": p.get("date")}
    if action_type == "unschedule_workout":
        # destructive: identity is the calendar-entry id + what it resolved to
        return {
            "scheduled_id": p.get("scheduled_id"),
            "resolved_date": p.get("resolved_date"),
            "resolved_name": p.get("resolved_name"),
        }
    if action_type == "delete_workout":
        # destructive: template id + the resolved name we showed the user
        return {"workout_id": p.get("workout_id"), "resolved_name": p.get("resolved_name")}
    if action_type == "apply_window":
        # batch: ONE token over the WHOLE ordered item-action list. The reconcile
        # fingerprint already hashes the ordered (action, match_key, ids) tuples,
        # so any plan/calendar drift between preview and confirm changes it and a
        # stale confirm is refused.
        return {
            "plan_id": p.get("plan_id"),
            "start": p.get("start"),
            "end": p.get("end"),
            "batch_fingerprint": p.get("batch_fingerprint"),
        }
    # --- Phase 3 fine-grained write actions (SP-0) --------------------- #
    # Each identity = the resolved object id + the human-shown summary fields,
    # mirroring delete_workout's `resolved_*` approach so the fingerprint stays
    # STABLE across preview/confirm yet rejects any drift in the shown action.
    if action_type == "add_weigh_in":
        return {"weight": p.get("weight"), "timestamp": p.get("timestamp")}
    if action_type == "delete_weigh_in":
        # destructive: the exact sample primary key + what it resolved to
        return {
            "sample_pk": p.get("sample_pk"),
            "resolved_date": p.get("resolved_date"),
            "resolved_weight": p.get("resolved_weight"),
        }
    if action_type == "add_hydration":
        return {"value_ml": p.get("value_ml"), "date": p.get("date")}
    if action_type == "add_body_composition":
        return {
            "timestamp": p.get("timestamp"),
            "weight": p.get("weight"),
            "digest": p.get("digest"),
        }
    if action_type == "add_blood_pressure":
        return {
            "systolic": p.get("systolic"),
            "diastolic": p.get("diastolic"),
            "pulse": p.get("pulse"),
            "timestamp": p.get("timestamp"),
        }
    if action_type == "delete_blood_pressure":
        # destructive
        return {"version": p.get("version"), "resolved_date": p.get("resolved_date")}
    if action_type == "set_gear_default":
        return {"gear_uuid": p.get("gear_uuid"), "activity_type": p.get("activity_type")}
    if action_type == "attach_gear":
        return {"gear_uuid": p.get("gear_uuid"), "activity_id": p.get("activity_id")}
    if action_type == "remove_gear":
        # destructive
        return {"gear_uuid": p.get("gear_uuid"), "activity_id": p.get("activity_id")}
    if action_type == "edit_activity":
        return {
            "activity_id": p.get("activity_id"),
            "field": p.get("field"),
            "new_value": p.get("new_value"),
        }
    if action_type == "create_activity":
        return {
            "name": p.get("name"),
            "sport": p.get("sport"),
            "start": p.get("start"),
            "digest": p.get("digest"),
        }
    if action_type == "delete_activity":
        # destructive: activity id + the resolved name we showed the user
        return {"activity_id": p.get("activity_id"), "resolved_name": p.get("resolved_name")}
    if action_type == "import_file":
        return {"filename": p.get("filename"), "sha256": p.get("sha256")}
    # --- Phase 4 raw write (S31, SP-0) --------------------------------- #
    # An arbitrary undocumented raw write. Identity = the exact HTTP method+path,
    # a sha256 of the request body, AND a sha256 of the user-supplied rollback
    # plan, so the user can only ever confirm the EXACT method/path/body/rollback
    # they were shown. (In Phase 4 this never executes — the confirm branch is
    # hard-stubbed — but the identity is well-formed for the dormant surface.)
    if action_type == "raw_write":
        return {
            "method": p.get("method"),
            "path": p.get("path"),
            "body_sha256": p.get("body_sha256"),
            "rollback_plan_sha256": p.get("rollback_plan_sha256"),
        }
    # Generic fallback: canonicalize the whole payload.
    return dict(p)


def action_fingerprint(action_type: str, account: str, payload: dict[str, Any]) -> str:
    """Stable hash over the canonicalized action IDENTITY (type+account+payload).

    Same identity -> same fingerprint, on any machine, in any field order. Used
    both to mint the token and to verify the confirm matches the preview.
    """
    identity = {
        "action_type": action_type,
        "account": account,
        "payload": _payload_identity(action_type, payload),
    }
    digest = hashlib.sha256(_canonical(identity).encode("utf-8")).hexdigest()
    return digest[:24]


# ----------------------------- minting ----------------------------------- #


def _pending_path(token: str) -> Path:
    # token is filesystem-safe (hex + dots); guard anyway against traversal.
    safe = token.replace("/", "_").replace("\\", "_")
    return memstore.memory_path(PENDING_DIR, f"{safe}.json")


def _gen_echo() -> str:
    return "".join(secrets.choice(_ECHO_ALPHABET) for _ in range(ECHO_LEN))


def mint_token(
    action_type: str,
    account: str,
    payload: dict[str, Any],
    *,
    destructive: bool = False,
    ttl_s: int | None = None,
    preview: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mint a single-use confirm token for a previewed action.

    Returns {token, expires_at, expires_in_s, destructive, echo_code?}. Writes
    the full pending action to memory/garmin/pending/<token>.json. For a
    destructive action a short human-echo code is generated, stored in the
    pending file, AND returned so the preview can show it to the user (Q-D).

    The TOKEN itself must be treated as opaque and is NEVER logged by callers.
    """
    if ttl_s is None:
        ttl_s = DEFAULT_TTL_S
    fp = action_fingerprint(action_type, account, payload)
    nonce = secrets.token_hex(8)
    exp_ts = int(time.time()) + int(ttl_s)
    token = f"{fp}.{nonce}.{exp_ts}"

    echo_code = _gen_echo() if destructive else None

    record = {
        "schema_version": memstore.SCHEMA_VERSION,
        "produced_by": "gate",
        "produced_at": utc_now_iso(),
        "action_type": action_type,
        "account": account,
        "fingerprint": fp,
        "destructive": bool(destructive),
        "expires_at_ts": exp_ts,
        "payload": payload,
        "preview": preview or {},
    }
    if echo_code is not None:
        record["echo_code"] = echo_code

    path = _pending_path(token)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)

    out: dict[str, Any] = {
        "token": token,
        "expires_at": _iso_from_ts(exp_ts),
        "expires_in_s": int(ttl_s),
        "destructive": bool(destructive),
    }
    if echo_code is not None:
        out["echo_code"] = echo_code
    return out


def _iso_from_ts(ts: int) -> str:
    import datetime as _dt

    return (
        _dt.datetime.fromtimestamp(ts, _dt.timezone.utc)
        .replace(microsecond=0)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


# --------------------------- verify + consume ---------------------------- #


def _parse_token(token: str) -> tuple[str, int]:
    """Return (fingerprint, exp_ts) from a token; raise GateError if malformed."""
    if not isinstance(token, str) or token.count(".") != 2:
        raise GateError("malformed confirm token")
    fp, _nonce, exp = token.split(".")
    try:
        exp_ts = int(exp)
    except (TypeError, ValueError):
        raise GateError("malformed confirm token")
    if not fp:
        raise GateError("malformed confirm token")
    return fp, exp_ts


def is_destructive(action_type: str, consent: dict[str, Any] | None) -> bool:
    """Whether an action is destructive per the consent matrix (or built-in set)."""
    builtin = {
        "unschedule_workout", "delete_workout",
        # Phase 3 destructive writes (SP-0).
        "delete_activity", "delete_weigh_in", "delete_blood_pressure", "remove_gear",
        # Phase 4 raw write (S31) — arbitrary undocumented write is destructive.
        "raw_write",
    }
    listed = set((consent or {}).get("destructive_actions") or [])
    return action_type in (builtin | listed)


def consent_permits(action_type: str, consent: dict[str, Any] | None) -> tuple[bool, str, str]:
    """Effective consent decision for an action CLASS (ignoring quiet hours).

    Returns (token_permitted, decision, reason). `decision` is allow|ask|deny.
    - deny  -> not permitted even with a token.
    - destructive -> never auto-permitted; always needs per-action approval, so
      a token is REQUIRED regardless of the matrix `allow`.
    - allow/ask -> permitted WITH a valid token (never silently).
    """
    permissions = (consent or {}).get("permissions") or {}
    decision = str(permissions.get(action_type, "ask")).lower()
    if decision not in ("allow", "ask", "deny"):
        decision = "ask"
    if decision == "deny":
        return False, "deny", f"consent denies '{action_type}'"
    # allow / ask both still require a valid token here.
    return True, decision, "permitted with a valid confirm token"


def verify_and_consume(
    token: str,
    action_type: str,
    account: str,
    current_payload: dict[str, Any],
    consent: dict[str, Any] | None,
    echo: str | None = None,
) -> dict[str, Any]:
    """Verify a confirm token against the CURRENT action; consume it (single-use).

    Order of checks (each failure raises a clear error):
      1. consent: deny -> ConsentDeniedError (a token cannot override a deny).
      2. token well-formed + pending file exists (replay/forgery guard).
      3. ATOMIC CLAIM: rename the pending file to a per-pid temp name BEFORE
         verifying (S1). os.rename is atomic on POSIX, so if two confirms race on
         the same token EXACTLY ONE wins the rename; the loser gets
         FileNotFoundError -> "no pending action". This makes single-use safe
         under concurrency (two processes/threads can never both mutate).
      4. not expired (token exp AND pending record exp).
      5. fingerprint(current args) == token fingerprint == pending fingerprint
         (a mutated action between preview and confirm is refused).
      6. destructive: the echoed human code must match (Q-D).
      7. SINGLE-USE: the claimed temp file is unlinked so the token can never be
         replayed. On a REFUSAL (expiry/mismatch/echo) we RESTORE the pending
         file so an accidental typo does not burn a still-valid token.

    Returns the consumed pending record on success. NEVER logs the token.
    """
    # 1. Consent (deny beats any token).
    permitted, decision, reason = consent_permits(action_type, consent)
    if not permitted:
        raise ConsentDeniedError(reason)

    # 2. Token shape.
    tok_fp, tok_exp = _parse_token(token)
    path = _pending_path(token)

    # 3. ATOMIC CLAIM: win the race for this token via os.rename (atomic on
    # POSIX). The claim name is per-pid so concurrent claimers never collide on
    # the destination. The loser of the race (and a replay/forgery) sees the
    # source already gone -> FileNotFoundError -> "no pending action".
    claim = path.with_name(path.name + f".claiming-{os.getpid()}")
    try:
        os.rename(path, claim)
    except (FileNotFoundError, NotADirectoryError):
        # Never minted, already consumed/claimed (replay), or forged.
        raise GateError(
            "no pending action for this confirm token (expired, already used, "
            "or never previewed); re-run --preview to mint a fresh token")

    record = memstore.read_existing(claim)
    if not record:
        # Claimed an unreadable/empty file: it cannot be trusted; drop it.
        _delete_pending(claim)
        raise GateError(
            "no pending action for this confirm token (expired, already used, "
            "or never previewed); re-run --preview to mint a fresh token")

    # From here a REFUSAL must restore the pending file (the token is still
    # legitimate — only THIS attempt was wrong). A SUCCESS unlinks the claim.
    def _restore() -> None:
        try:
            os.rename(claim, path)
        except OSError:
            _delete_pending(claim)

    # 4. Expiry (check both the token's embedded exp and the record's). An
    # expired token is terminal -> drop the claim, do not restore.
    now = int(time.time())
    rec_exp = int(record.get("expires_at_ts") or 0)
    if now >= tok_exp or (rec_exp and now >= rec_exp):
        _delete_pending(claim)
        raise GateError("confirm token expired; re-run --preview to mint a fresh token")

    # 5. Fingerprint of CURRENT args must match the token + the stored record.
    current_fp = action_fingerprint(action_type, account, current_payload)
    rec_fp = str(record.get("fingerprint") or "")
    if current_fp != tok_fp or current_fp != rec_fp:
        # Action changed between preview and confirm — refuse, RESTORE the
        # pending file so an accidental arg typo doesn't burn the legitimate
        # token. The mismatched call still can't mutate.
        _restore()
        raise GateError(
            "confirm token does not match the current action (the action "
            "changed since it was previewed); re-run --preview and confirm the "
            "exact action shown")

    # account / action_type sanity (defense in depth; fp already covers them).
    if record.get("account") != account or record.get("action_type") != action_type:
        _restore()
        raise GateError("confirm token is for a different action/account")

    # 6. Destructive echo code.
    destructive = bool(record.get("destructive")) or is_destructive(action_type, consent)
    if destructive:
        expected = record.get("echo_code")
        if not expected:
            _restore()
            raise GateError(
                "destructive action is missing its echo code (re-preview to mint one)")
        if not echo or str(echo).strip().upper() != str(expected).strip().upper():
            _restore()
            raise GateError(
                "destructive confirmation requires the echo code shown in the "
                "preview; the supplied code did not match")

    # 7. Single-use: drop the claimed file BEFORE returning (already removed from
    # the canonical path by the atomic rename, so no other caller can see it).
    _delete_pending(claim)
    return record


def _delete_pending(path: Path) -> None:
    try:
        path.unlink()
    except (FileNotFoundError, OSError):
        pass


# --------------------------- default behavior ---------------------------- #


def resolve_write_mode(preview: bool, confirm: str | None) -> str:
    """Resolve a write subcommand's mode from its flags (§1.1 default-preview).

    A write subcommand with NEITHER --preview NOR --confirm defaults to PREVIEW
    so it NEVER silently mutates. Supplying both is a usage error.
    Returns "preview" or "confirm".
    """
    has_confirm = bool(confirm)
    if preview and has_confirm:
        raise GateError("pass either --preview or --confirm <token>, not both")
    if has_confirm:
        return "confirm"
    # neither, or --preview explicitly -> preview (no mutation).
    return "preview"

"""Auth / session subcommands (S01): login, status, whoami, logout.

GUARDRAIL: never print token strings or full PII. Names are masked; only a
boolean/enum auth state is reported. Token contents are never serialized.
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any

from .. import client_factory, errors, session
from ..jsonio import success_envelope


# ----------------------------- helpers ----------------------------------- #


def mask_name(name: str | None) -> str | None:
    """Mask a personal name to first char + length, never the full string.

    "Roman Vz" -> "R******* (len=8)". None/empty -> None.
    """
    if not name:
        return None
    name = name.strip()
    if not name:
        return None
    return f"{name[0]}{'*' * (len(name) - 1)} (len={len(name)})"


def _token_exp_minutes(account: str) -> int | None:
    """Best-effort minutes-until-expiry of the stored DI/JWT token.

    Reads ONLY the JWT `exp` claim (never the secret) from the token store so
    `status` can report "token present, exp in N min" even when Garmin is
    unreachable. Returns None if it can't be determined. Never raises.
    """
    try:
        store = session.resolve_token_store(account)
        raw = json.loads(Path(store).read_text())
        token = raw.get("di_token") or raw.get("jwt_web")
        if not isinstance(token, str):
            return None
        parts = token.split(".")
        if len(parts) < 2:
            return None
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode())
        exp = payload.get("exp")
        if not exp:
            return None
        return int((int(exp) - time.time()) / 60)
    except Exception:  # noqa: BLE001 - purely best-effort, never fatal
        return None


def _probe_state(account: str, retries: int) -> tuple[str, str | None]:
    """Return (auth_state, masked_name).

    auth_state ∈ {authenticated, expired, rate_limited, not_logged_in,
                  garmin_unreachable}.

    `garmin_unreachable` (S3): a connection/timeout failure under throttling —
    we have a token but couldn't confirm it live within the wall-clock bound.
    Surfaced as a bounded, non-fatal state rather than a hang.
    """
    if not session.token_store_exists(account):
        return "not_logged_in", None
    try:
        client = client_factory.login_with_tokens(account, retries=retries)
    except errors.RateLimitError:
        return "rate_limited", None
    except errors.AuthError:
        return "expired", None
    except errors.NotFoundError:
        return "not_logged_in", None
    except errors.ConnectionFailure:
        return "garmin_unreachable", None
    full_name = None
    try:
        full_name = client.get_full_name()
    except Exception:  # noqa: BLE001 - name is best-effort, never fatal
        full_name = None
    return "authenticated", mask_name(full_name)


# ----------------------------- handlers ----------------------------------- #


def cmd_status(args: Any) -> dict[str, Any]:
    state, masked = _probe_state(args.account, args.retries)
    present = session.token_store_exists(args.account)
    exp_min = _token_exp_minutes(args.account) if present else None
    data = {
        "authenticated": state == "authenticated",
        "auth_state": state,
        "account": args.account,
        "token_store_present": present,
    }
    if exp_min is not None:
        data["token_expires_in_min"] = exp_min
    if masked:
        data["account_name_masked"] = masked
    warnings: list[str] = []
    partial = False
    if state == "expired":
        warnings.append("token store present but authentication failed (expired/invalid)")
    elif state == "rate_limited":
        warnings.append("rate limited by Garmin (429); try again later")
    elif state == "not_logged_in":
        warnings.append("no token store; run `gcoach login` to establish a session")
    elif state == "garmin_unreachable":
        # S3: bounded, non-fatal — token is present but we couldn't confirm it
        # live (connection timeout / throttling). Report what we DO know.
        exp_note = f", token exp in ~{exp_min} min" if exp_min is not None else ""
        warnings.append(
            "token present" + exp_note + ", but Garmin is unreachable/throttled "
            "right now (connection timed out within the wall-clock bound)"
        )
        partial = True
    return success_envelope("status", args.account, data, warnings=warnings, partial=partial)


def cmd_whoami(args: Any) -> dict[str, Any]:
    state, masked = _probe_state(args.account, args.retries)
    if state != "authenticated":
        # Surface as a typed error so callers/exit-codes reflect the cause.
        if state == "rate_limited":
            raise errors.RateLimitError("cannot identify account: rate limited")
        if state == "garmin_unreachable":
            raise errors.ConnectionFailure("cannot identify account: Garmin unreachable/throttled")
        if state == "expired":
            raise errors.AuthError("cannot identify account: session expired/invalid")
        raise errors.AuthError("cannot identify account: not logged in")
    data = {
        "account": args.account,
        "account_name_masked": masked,
        "auth_state": state,
    }
    return success_envelope("whoami", args.account, data)


def cmd_login(args: Any) -> dict[str, Any]:
    if not args.email or not args.password:
        raise errors.BadInputError("login requires --email and --password")

    store = session.resolve_token_store(args.account)
    Path(store).parent.mkdir(parents=True, exist_ok=True)

    try:
        from garminconnect import Garmin
    except Exception as exc:  # pragma: no cover
        raise errors.ConnectionFailure(f"garminconnect not importable: {exc}") from exc

    # MFA handling:
    #  - if --mfa CODE supplied: feed it via prompt_mfa (single-process flow).
    #  - else (or --resume): use return_on_mfa so we can report that MFA is
    #    required and instruct re-run with --mfa CODE. True cross-process
    #    resume is not supported by the library (MFA state lives in-process),
    #    so --resume degrades to "tell me to re-run with --mfa".
    use_return_on_mfa = args.resume or not args.mfa
    prompt = (lambda: args.mfa) if args.mfa else None

    client = Garmin(
        email=args.email,
        password=args.password,
        prompt_mfa=prompt,
        return_on_mfa=use_return_on_mfa and not args.mfa,
        retry_attempts=0,
    )

    def _do() -> tuple[str | None, Any]:
        return client.login(tokenstore=store)

    try:
        mfa_status, _ = session.with_connection_retry(_do, retries=args.retries)
    except errors.GcoachError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise errors.map_library_exception(exc) from exc

    if mfa_status:  # needs_mfa
        data = {
            "authenticated": False,
            "auth_state": "mfa_required",
            "account": args.account,
        }
        return success_envelope(
            "login",
            args.account,
            data,
            warnings=[
                "MFA required: re-run `gcoach login --email ... --password ... "
                "--mfa <CODE>` with the code from your authenticator/SMS"
            ],
            partial=True,
        )

    # Success: tokens are now persisted by the library at `store`.
    masked = None
    try:
        masked = mask_name(client.get_full_name())
    except Exception:  # noqa: BLE001
        masked = None
    data = {
        "authenticated": True,
        "auth_state": "authenticated",
        "account": args.account,
    }
    if masked:
        data["account_name_masked"] = masked
    return success_envelope("login", args.account, data)


def cmd_logout(args: Any) -> dict[str, Any]:
    store = session.resolve_token_store(args.account)
    existed = Path(store).is_file()
    if existed:
        try:
            os.remove(store)
        except OSError as exc:
            raise errors.InvalidFileError(f"could not remove token store: {exc}") from exc
    data = {
        "account": args.account,
        "logged_out": True,
        "token_store_removed": existed,
    }
    warnings = [] if existed else ["no token store was present"]
    return success_envelope("logout", args.account, data, warnings=warnings)


# ----------------------------- registration ------------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p_login = subparsers.add_parser(
        "login", help="Establish a Garmin Connect session", parents=parents
    )
    p_login.add_argument("--email")
    p_login.add_argument("--password")
    p_login.add_argument("--mfa", help="MFA code (single-process flow)")
    p_login.add_argument(
        "--resume",
        action="store_true",
        help="Resume an MFA login (degrades to: re-run with --mfa CODE)",
    )
    handlers["login"] = cmd_login

    p_status = subparsers.add_parser(
        "status",
        help="Report auth state (authenticated|expired|rate_limited|not_logged_in)",
        parents=parents,
    )
    handlers["status"] = cmd_status

    p_whoami = subparsers.add_parser(
        "whoami", help="Show the masked account name if authenticated", parents=parents
    )
    handlers["whoami"] = cmd_whoami

    p_logout = subparsers.add_parser(
        "logout", help="Remove the stored session token", parents=parents
    )
    handlers["logout"] = cmd_logout

    return handlers

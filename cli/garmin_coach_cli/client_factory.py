"""Build and authenticate the Garmin client from the token store (S01).

Auth state vocabulary returned to callers:
    authenticated   — token store loaded + a live API probe succeeded
    expired          — token store present but auth/refresh failed (401)
    rate_limited     — 429 while probing
    not_logged_in    — no token store file present

S3 fail-fast (timeout): the garminconnect Client issues HTTP via requests /
curl_cffi sessions. By default `_run_request` uses `timeout=15` as a single
float (connect AND read share it) and the login flow can retry 3x per profile
fetch, so a throttled/unresponsive Garmin can hang `gcoach status` for many
minutes. We:
  1. Inject a hard (connect, read) timeout TUPLE onto every request the
     library's sessions make, by wrapping each session's `request`/verb
     methods. This bounds login(), refresh, and all getters at the transport
     level. Configurable via GARMIN_CONNECT_TIMEOUT / GARMIN_READ_TIMEOUT.
  2. session.run_bounded() adds a wall-clock watchdog as a belt-and-braces cap.
"""

from __future__ import annotations

import functools
import os
from typing import Any

from . import errors, session

# Hard per-request timeouts (seconds). connect: time to establish TCP/TLS;
# read: time to first byte / between bytes. Tuple form is honoured by both
# `requests` and `curl_cffi`. Overridable via env for ops tuning.
DEFAULT_CONNECT_TIMEOUT = float(os.getenv("GARMIN_CONNECT_TIMEOUT", "10"))
DEFAULT_READ_TIMEOUT = float(os.getenv("GARMIN_READ_TIMEOUT", "30"))


def _timeout_tuple() -> tuple[float, float]:
    return (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT)


def _wrap_session_timeout(sess: Any, timeout: tuple[float, float]) -> None:
    """Force a default (connect, read) timeout on a requests/curl_cffi session.

    Wraps `request` and the verb helpers so any call that does NOT pass an
    explicit timeout gets our bounded tuple. Idempotent: a session is wrapped
    at most once.
    """
    if sess is None or getattr(sess, "_gcoach_timeout_wrapped", False):
        return
    for name in ("request", "get", "post", "put", "delete", "head", "options"):
        orig = getattr(sess, name, None)
        if orig is None or not callable(orig):
            continue

        def make(orig_fn):  # noqa: ANN001 - closure over the bound method
            @functools.wraps(orig_fn)
            def wrapped(*args: Any, **kwargs: Any) -> Any:
                if kwargs.get("timeout") is None:
                    kwargs["timeout"] = timeout
                return orig_fn(*args, **kwargs)

            return wrapped

        try:
            setattr(sess, name, make(orig))
        except Exception:  # noqa: BLE001 - never let hardening break the client
            continue
    try:
        sess._gcoach_timeout_wrapped = True
    except Exception:  # noqa: BLE001
        pass


def _harden_client_timeouts(client: Any, timeout: tuple[float, float] | None = None) -> Any:
    """Apply transport timeouts to all sessions the library client may use.

    The library lazily recreates per-strategy sessions during credential login,
    but for the TOKENSTORE path (what `gcoach status` uses) all traffic flows
    through Client.cs and Client._api_session, both created in __init__. We wrap
    those here. Best-effort: failures never break client construction.
    """
    timeout = timeout or _timeout_tuple()
    inner = getattr(client, "client", None)
    if inner is not None:
        for attr in ("cs", "_api_session"):
            _wrap_session_timeout(getattr(inner, attr, None), timeout)
    return client


def build_client(retry_attempts: int = 0) -> Any:
    """Construct a Garmin() client with hardened transport timeouts.

    We default the library's own internal retry to 0 and own the retry policy
    ourselves in session.with_connection_retry, so connection retries are
    bounded and auth/rate-limit fail fast.
    """
    try:
        from garminconnect import Garmin
    except Exception as exc:  # pragma: no cover
        raise errors.ConnectionFailure(
            f"garminconnect library not importable: {exc}"
        ) from exc
    client = Garmin(retry_attempts=retry_attempts)
    return _harden_client_timeouts(client)


def login_with_tokens(account: str, retries: int = 2) -> Any:
    """Load tokens and authenticate. Returns an authenticated client.

    Raises a mapped GcoachError on failure. NotFound if store missing.
    """
    store = session.resolve_token_store(account)
    if not session.token_store_exists(account):
        raise errors.NotFoundError(f"no token store for account '{account}'")

    client = build_client()

    def _do() -> Any:
        mfa, _ = client.login(tokenstore=store)
        if mfa:  # token path should never need MFA
            raise errors.AuthError("token store unexpectedly requires MFA")
        return client

    # Wall-clock cap (S3) wraps the retrying login so the WHOLE operation —
    # including bounded connection retries — fails fast under throttling.
    return session.run_bounded(lambda: session.with_connection_retry(_do, retries=retries))

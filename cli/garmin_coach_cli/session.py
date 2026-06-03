"""Session / token-store resolution and retry policy (S01 / S32).

Token store path resolution (highest precedence first):
    1. env GARMINTOKENS (explicit override)
    2. --account:
         - "default"  -> memory/garmin/tokens.json          (the main file)
         - "<name>"   -> memory/garmin/accounts/<name>/tokens.json
The agent can therefore run `gcoach status` with NO env setup: the default
account resolves to the bind-mounted main token file.

Retry policy:
    Only `connection`-class failures are auto-retried (bounded, exponential
    backoff). `auth` (401) and `rate_limit` (429) are NEVER auto-retried.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from . import errors

# The bind-mounted workspace memory root inside the container.
DEFAULT_MEMORY_ROOT = "/home/node/.openclaw/workspace/memory/garmin"
DEFAULT_ACCOUNT = "default"

# S3 fail-fast: hard wall-clock cap on a single bounded Garmin operation
# (login+probe). Belt-and-braces over the per-request transport timeouts in
# client_factory — guarantees `gcoach status` returns even if a transport
# timeout is somehow not honoured. Overridable for ops tuning.
DEFAULT_OP_DEADLINE_S = float(os.getenv("GARMIN_OP_DEADLINE", "40"))

T = TypeVar("T")


def run_bounded(fn: Callable[[], T], deadline_s: float | None = None) -> T:
    """Run `fn` under a hard wall-clock cap; raise ConnectionFailure on overrun.

    Runs `fn` on a daemon worker thread and waits at most `deadline_s` (the
    module DEFAULT_OP_DEADLINE_S when None — read dynamically so ops/tests can
    override it). If it overruns we DON'T (can't safely) kill the thread — it's
    a daemon and dies with the process — but we return control immediately with
    a clean, mapped error so the caller never hangs. A library exception is
    re-raised so the caller's mapper can classify it.
    """
    if deadline_s is None:
        deadline_s = DEFAULT_OP_DEADLINE_S
    result: dict[str, Any] = {}
    error: dict[str, BaseException] = {}

    def _target() -> None:
        try:
            result["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - propagate to caller thread
            error["exc"] = exc

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    worker.join(deadline_s)
    if worker.is_alive():
        raise errors.ConnectionFailure(
            f"Garmin did not respond within {deadline_s:.0f}s "
            "(connection timeout / throttling) — aborted to fail fast"
        )
    if "exc" in error:
        raise error["exc"]
    return result["value"]


def resolve_token_store(account: str = DEFAULT_ACCOUNT) -> str:
    """Resolve the token-store file path for an account.

    GARMINTOKENS env wins unconditionally when set (mirrors the library).
    """
    env = os.getenv("GARMINTOKENS")
    if env:
        return env
    root = os.getenv("GARMIN_COACH_MEMORY_ROOT", DEFAULT_MEMORY_ROOT)
    if account == DEFAULT_ACCOUNT:
        return str(Path(root) / "tokens.json")
    return str(Path(root) / "accounts" / account / "tokens.json")


def token_store_exists(account: str = DEFAULT_ACCOUNT) -> bool:
    return Path(resolve_token_store(account)).is_file()


def with_connection_retry(
    fn: Callable[[], T],
    retries: int = 2,
    base_delay: float = 1.0,
    max_delay: float = 8.0,
) -> T:
    """Call `fn`, retrying ONLY connection-class library failures.

    `retries` is the number of *additional* attempts after the first.
    auth (401) and rate_limit (429) propagate immediately, never retried.
    """
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - mapped below
            mapped = errors.map_library_exception(exc)
            if isinstance(mapped, errors.ConnectionFailure) and attempt < retries:
                delay = min(base_delay * (2**attempt), max_delay)
                time.sleep(delay)
                attempt += 1
                continue
            raise mapped from exc

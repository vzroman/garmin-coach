"""Shared multi-signal fetch contract (S32 / S07 / R7).

This is the ONE place that encodes the verified abort-vs-degrade rule used by
every multi-getter sweep (harvest daily-sync, readiness today, load assess,
activity debrief):

    - An ORDINARY per-signal failure (null/empty data, a transient connection
      blip) is recorded "unavailable" and the sweep CONTINUES.
    - A 429 (RateLimitError -> CLI exit 4 / retry_after) or a 401 (AuthError ->
      CLI exit 3) ABORTS the whole sweep immediately by re-raising, so we never
      storm an endpoint that will keep failing for the whole account.

The cache layer re-raises the RAW garminconnect exception (not a GcoachError),
so we map it via errors.map_library_exception() here before deciding.

`fetch_under_contract` is the DRY extraction of the per-signal try/except that
readiness._fetch implemented verbatim; readiness now delegates to it so the
verified behavior (and its tests) are preserved exactly.
"""

from __future__ import annotations

from typing import Any, Callable

from . import cache, errors


def fetch_under_contract(
    account: str,
    key: str,
    args_tuple: tuple,
    fn: Callable[[], Any],
    cdate: str | None,
    use_cache: bool = True,
) -> tuple[Any, str | None]:
    """Run one getter under cache + the abort/degrade contract.

    Returns (value, error) where `error` is a short reason string (the
    exception class name) if the fetch failed for an ORDINARY reason. A 429/401
    is re-raised (as the mapped RateLimitError/AuthError) so the whole sweep
    aborts with the right exit code.

    `use_cache=False` skips the JSON cache entirely and calls `fn()` directly
    (still inside the same abort/degrade contract). Binary downloads MUST set
    this: raw `bytes` are not JSON-serializable and the cache would corrupt them.
    """
    try:
        if use_cache:
            value = cache.cached(account, key, args_tuple, fn, cdate=cdate)
        else:
            value = fn()
        return value, None
    except Exception as exc:  # noqa: BLE001 - per-signal isolation (S32)
        mapped = errors.map_library_exception(exc)
        if isinstance(mapped, (errors.RateLimitError, errors.AuthError)):
            raise mapped from exc
        return None, type(exc).__name__

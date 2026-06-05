"""Simple file cache for Garmin reads (S07, R7).

Keyed by method name + args + account; stored under memory/garmin/cache/.
TTL is long for past dates (immutable history) and short for today (data is
still syncing). This keeps repeated verification runs from re-hitting Garmin
and tripping 429s. Deliberately simple: a JSON file per key, with an embedded
expiry timestamp. Set GARMIN_COACH_NO_CACHE=1 to bypass entirely.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

from . import memstore

# TTLs (seconds)
TTL_TODAY = 15 * 60  # 15 min for today (still syncing)
TTL_PAST = 7 * 24 * 60 * 60  # 7 days for immutable past dates


def _enabled() -> bool:
    return os.getenv("GARMIN_COACH_NO_CACHE", "") not in ("1", "true", "yes")


def _cache_dir() -> Path:
    return memstore.memory_path("cache")


def _key(account: str, method: str, args: tuple[Any, ...]) -> str:
    raw = json.dumps([account, method, args], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _ttl_for_date(cdate: str | None) -> int:
    if not cdate:
        return TTL_TODAY
    try:
        d = _dt.datetime.strptime(cdate, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return TTL_TODAY
    return TTL_PAST if d < _dt.date.today() else TTL_TODAY


def cached(
    account: str,
    method: str,
    args: tuple[Any, ...],
    fn: Callable[[], Any],
    cdate: str | None = None,
) -> Any:
    """Return a cached value if fresh, else call `fn`, store, and return it.

    `cdate` (if given) selects the TTL: past dates get a long TTL, today/None a
    short one. Cache errors are non-fatal — on any cache failure we just call fn.
    """
    if not _enabled():
        return fn()

    cdir = _cache_dir()
    path = cdir / f"{_key(account, method, args)}.json"
    now = _dt.datetime.now(_dt.timezone.utc).timestamp()

    try:
        if path.is_file():
            with path.open("r", encoding="utf-8") as fh:
                entry = json.load(fh)
            if entry.get("expires_at", 0) > now:
                return entry.get("value")
    except (OSError, json.JSONDecodeError):
        pass  # fall through to live fetch

    value = fn()

    # Defense-in-depth: never store raw bytes in the JSON cache. json.dump with
    # default=str would silently stringify them to their Python repr
    # (b'PK\x03\x04...'), and a later cache HIT would hand that string back —
    # corrupting binary downloads. Skip caching such values entirely.
    if isinstance(value, (bytes, bytearray)):
        return value

    try:
        cdir.mkdir(parents=True, exist_ok=True)
        entry = {
            "method": method,
            "account": account,
            "stored_at": now,
            "expires_at": now + _ttl_for_date(cdate),
            "value": value,
        }
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(entry, fh, ensure_ascii=False, default=str)
        os.replace(tmp, path)
    except (OSError, TypeError):
        pass  # caching is best-effort; never fail the read

    return value

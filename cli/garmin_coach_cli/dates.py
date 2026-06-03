"""Date helpers: resolve today/yesterday tokens and validate YYYY-MM-DD.

`today`/`yesterday` are resolved in the ATHLETE'S timezone, not the host's.
The container clock is UTC while the athlete may live well east/west of it
(e.g. Asia/Aqtobe = UTC+5), so a naive host-local `date.today()` can be off by
a day for several hours around midnight — which would silently misalign the
SP3 daily-readiness loop. We read the saved `timezone` from
memory/garmin/athlete_profile.json and resolve the tokens in that zone. If the
profile/timezone is missing or the zone is unknown we fall back to host/UTC and
attach a `warning` (returned via resolve_date_with_warning) noting the fallback.

Explicit `YYYY-MM-DD` is always passed through verbatim (no tz involved).
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import errors, memstore

ATHLETE_PROFILE_FILE = "athlete_profile.json"


def _athlete_timezone() -> str | None:
    """Read the saved athlete timezone from the profile file, or None."""
    try:
        path = memstore.memory_path(ATHLETE_PROFILE_FILE)
        with path.open("r", encoding="utf-8") as fh:
            obj = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(obj, dict):
        return None
    ap = obj.get("athlete_profile")
    if isinstance(ap, dict) and ap.get("timezone"):
        return ap.get("timezone")
    # Tolerate a top-level timezone too.
    return obj.get("timezone") or None


def _today_in_tz() -> tuple[_dt.date, str | None]:
    """Return (today, warning). today is in the athlete tz when resolvable."""
    tzname = _athlete_timezone()
    if not tzname:
        return _dt.datetime.now(_dt.timezone.utc).date(), (
            "athlete timezone unavailable (no athlete_profile.json); "
            "resolved today/yesterday in UTC"
        )
    try:
        tz = ZoneInfo(tzname)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return _dt.datetime.now(_dt.timezone.utc).date(), (
            f"athlete timezone '{tzname}' unknown to zoneinfo; "
            "resolved today/yesterday in UTC"
        )
    return _dt.datetime.now(tz).date(), None


def resolve_date(value: str) -> str:
    """Resolve `today`/`yesterday`/`YYYY-MM-DD` to a YYYY-MM-DD string.

    today/yesterday use the athlete timezone (falls back to UTC silently here;
    callers that surface warnings should use resolve_date_with_warning).
    """
    return resolve_date_with_warning(value)[0]


def resolve_date_with_warning(value: str) -> tuple[str, str | None]:
    """Like resolve_date but also return a fallback warning (or None).

    The warning is non-None only when today/yesterday had to fall back to UTC
    because the athlete timezone was unavailable/unknown.
    """
    v = (value or "").strip().lower()
    if v in ("today", "yesterday"):
        today, warning = _today_in_tz()
        if v == "today":
            return today.isoformat(), warning
        return (today - _dt.timedelta(days=1)).isoformat(), warning
    return validate_date(value), None


def validate_date(value: str) -> str:
    try:
        return _dt.datetime.strptime(value.strip(), "%Y-%m-%d").date().isoformat()
    except (ValueError, AttributeError) as exc:
        raise errors.BadInputError(
            f"invalid date '{value}': expected YYYY-MM-DD, 'today', or 'yesterday'"
        ) from exc

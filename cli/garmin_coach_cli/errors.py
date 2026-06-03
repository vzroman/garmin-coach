"""Error taxonomy and exit-code mapping (S32).

Exit codes (per PLAN-PHASE1 §1.1):
    0  ok
    2  bad_input    — invalid args / usage
    3  auth         — 401 / authentication failure (never auto-retried)
    4  rate_limit   — 429 (never auto-retried; carries retry_after)
    5  connection   — transient network/5xx (bounded retry with backoff)
    6  invalid_file — malformed token store / file format

`error_kind` strings are the stable machine contract surfaced in the error
envelope. They map 1:1 onto the exit codes above (plus `not_found`, which the
data sub-phases use and which also exits 2-class `bad_input`-adjacent but is
kept distinct for the envelope).
"""

from __future__ import annotations

# Exit codes
EXIT_OK = 0
EXIT_BAD_INPUT = 2
EXIT_AUTH = 3
EXIT_RATE_LIMIT = 4
EXIT_CONNECTION = 5
EXIT_INVALID_FILE = 6

# error_kind -> exit code
KIND_EXIT = {
    "bad_input": EXIT_BAD_INPUT,
    "not_found": EXIT_BAD_INPUT,
    "auth": EXIT_AUTH,
    "rate_limit": EXIT_RATE_LIMIT,
    "connection": EXIT_CONNECTION,
    "invalid_file": EXIT_INVALID_FILE,
}


class GcoachError(Exception):
    """Base CLI error carrying a stable error_kind + optional retry_after."""

    error_kind = "bad_input"

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after

    @property
    def exit_code(self) -> int:
        return KIND_EXIT.get(self.error_kind, EXIT_BAD_INPUT)


class BadInputError(GcoachError):
    error_kind = "bad_input"


class NotFoundError(GcoachError):
    error_kind = "not_found"


class AuthError(GcoachError):
    error_kind = "auth"


class RateLimitError(GcoachError):
    error_kind = "rate_limit"


class ConnectionFailure(GcoachError):
    error_kind = "connection"


class InvalidFileError(GcoachError):
    error_kind = "invalid_file"


def map_library_exception(exc: Exception) -> GcoachError:
    """Translate a garminconnect library exception into a GcoachError.

    Imports are local so the module loads even if the library is absent
    (e.g. during `--help` on a machine without the venv).
    """
    try:
        from garminconnect import (
            GarminConnectAuthenticationError,
            GarminConnectConnectionError,
            GarminConnectInvalidFileFormatError,
            GarminConnectTooManyRequestsError,
        )
    except Exception:  # pragma: no cover - library missing
        return ConnectionFailure(str(exc))

    if isinstance(exc, GarminConnectTooManyRequestsError):
        return RateLimitError(str(exc), retry_after=_extract_retry_after(exc))
    if isinstance(exc, GarminConnectAuthenticationError):
        return AuthError(str(exc))
    if isinstance(exc, GarminConnectInvalidFileFormatError):
        return InvalidFileError(str(exc))
    if isinstance(exc, GarminConnectConnectionError):
        return ConnectionFailure(str(exc))
    if isinstance(exc, FileNotFoundError):
        return InvalidFileError(f"token store not found: {exc}")
    return ConnectionFailure(str(exc))


def _extract_retry_after(exc: BaseException) -> int | None:
    """Extract a ``Retry-After`` header value (seconds) from a 429 exception.

    Shape in garminconnect v0.3.4 (verified against the library source): the
    decorator raises ``GarminConnectTooManyRequestsError("Rate limit exceeded:
    ...")`` and — unlike the connection-error path — does NOT copy ``.response``
    onto the new exception. The underlying ``requests.HTTPError`` (which carries
    ``.response.headers``) becomes the ``__cause__``/``__context__``. So we must
    walk the exception chain, checking each link for a ``.response`` with a
    ``Retry-After`` header.
    """
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        resp = getattr(cur, "response", None)
        if resp is not None:
            headers = getattr(resp, "headers", None) or {}
            val = None
            if hasattr(headers, "get"):
                val = headers.get("Retry-After") or headers.get("retry-after")
            if val is not None:
                try:
                    return int(val)
                except (TypeError, ValueError):
                    return None
        cur = cur.__cause__ or cur.__context__
    return None

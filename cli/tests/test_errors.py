"""Unit tests for the error taxonomy, focused on N2: Retry-After extraction.

In garminconnect v0.3.4 the 429 path raises
``GarminConnectTooManyRequestsError("Rate limit exceeded: ...")`` WITHOUT
copying ``.response`` onto the new exception; the underlying
``requests.HTTPError`` (which carries ``.response.headers``) becomes the
``__cause__``. So _extract_retry_after must walk the exception chain.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402


class _FakeResponse:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


class _FakeHTTPError(Exception):
    def __init__(self, headers: dict[str, str]) -> None:
        super().__init__("HTTP 429")
        self.response = _FakeResponse(headers)


def test_retry_after_on_direct_response() -> None:
    exc = _FakeHTTPError({"Retry-After": "30"})
    assert errors._extract_retry_after(exc) == 30


def test_retry_after_lowercase_header() -> None:
    exc = _FakeHTTPError({"retry-after": "45"})
    assert errors._extract_retry_after(exc) == 45


def test_retry_after_via_cause_chain() -> None:
    """The real v0.3.4 shape: 429 wraps an HTTPError that holds the header."""
    cause = _FakeHTTPError({"Retry-After": "60"})
    outer = Exception("Rate limit exceeded: HTTP 429")
    outer.__cause__ = cause
    assert errors._extract_retry_after(outer) == 60


def test_retry_after_via_context_chain() -> None:
    cause = _FakeHTTPError({"Retry-After": "12"})
    outer = Exception("Rate limit exceeded")
    outer.__context__ = cause
    assert errors._extract_retry_after(outer) == 12


def test_retry_after_absent() -> None:
    exc = Exception("rate limited but no header anywhere")
    assert errors._extract_retry_after(exc) is None


def test_retry_after_non_integer() -> None:
    exc = _FakeHTTPError({"Retry-After": "soon"})
    assert errors._extract_retry_after(exc) is None

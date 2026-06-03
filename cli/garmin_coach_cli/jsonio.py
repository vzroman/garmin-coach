"""Uniform JSON I/O — the success and error envelopes (S32).

Success envelope:
    {
      "ok": true,
      "command": "status",
      "account": "default",
      "fetched_at": "2026-06-02T13:35:52Z",   # UTC ISO-8601
      "params": {...},
      "data": {...} | null,
      "warnings": [...],
      "source": "garmin_connect",
      "partial": false
    }

Error envelope:
    {
      "ok": false,
      "command": "status",
      "account": "default",
      "error_kind": "auth",
      "message": "...",
      "retry_after": 30          # present only for rate_limit
    }

Missing-data convention ("unavailable, not normal"): commands return
ok:true, data:null, a warning naming the unavailable metric, and partial:true.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from typing import Any


def utc_now_iso() -> str:
    """Current time as UTC ISO-8601 with trailing Z, second precision."""
    return (
        _dt.datetime.now(_dt.timezone.utc)
        .replace(microsecond=0)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def success_envelope(
    command: str,
    account: str,
    data: Any,
    params: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    source: str = "garmin_connect",
    partial: bool = False,
) -> dict[str, Any]:
    return {
        "ok": True,
        "command": command,
        "account": account,
        "fetched_at": utc_now_iso(),
        "params": params or {},
        "data": data,
        "warnings": warnings or [],
        "source": source,
        "partial": partial,
    }


def error_envelope(
    command: str,
    account: str,
    error_kind: str,
    message: str,
    retry_after: int | None = None,
) -> dict[str, Any]:
    env: dict[str, Any] = {
        "ok": False,
        "command": command,
        "account": account,
        "error_kind": error_kind,
        "message": message,
    }
    if retry_after is not None:
        env["retry_after"] = retry_after
    return env


def emit(envelope: dict[str, Any], as_json: bool = True) -> None:
    """Write an envelope to stdout. JSON is the machine default."""
    if as_json:
        json.dump(envelope, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        _emit_human(envelope)


def _emit_human(env: dict[str, Any]) -> None:
    if env.get("ok"):
        print(f"[ok] {env['command']} (account={env['account']})")
        data = env.get("data")
        if isinstance(data, dict):
            for k, v in data.items():
                print(f"  {k}: {v}")
        elif data is not None:
            print(f"  data: {data}")
        for w in env.get("warnings", []):
            print(f"  warning: {w}")
        if env.get("partial"):
            print("  partial: true")
    else:
        line = f"[error:{env['error_kind']}] {env['command']}: {env['message']}"
        if env.get("retry_after") is not None:
            line += f" (retry_after={env['retry_after']}s)"
        print(line, file=sys.stderr)

"""S28 Subjective Check-In — structured persistence (memory only).

The objective readiness signals (HRV, sleep, RHR, Body Battery, stress, ...) are
fetched by `garmin-daily-readiness`. But on THIS account HRV and sleep are
usually NULL, and even when present the objective picture can conflict with how
the athlete actually feels. S28 captures the SUBJECTIVE side — soreness, pain,
perceived exertion, mood/motivation, lifestyle factors (travel/alcohol/illness/
heat), time available and workout preference — as a small structured record the
readiness skill folds into its classification.

This is MEMORY ONLY: it never touches Garmin (no reads, no writes). It writes
`memory/garmin/checkins/<date>.json` via the common memstore helpers.

GUARDRAIL (S28): only what is PROVIDED is stored — every field is optional.
Sensitive fields (pain location/severity, menstrual symptoms) are stored ONLY
when explicitly provided; the CLI never invents them and the skill is told to ask
about them only when relevant + opted in. The CLI is the deterministic store; the
asking-when-to-ask judgment lives in garmin-daily-readiness/SKILL.md.

Subcommands:
    checkin add [--date today|YYYY-MM-DD] [field flags...]
        Persist a structured check-in for a date. Re-running for the same date
        MERGES the provided fields over the existing record (no blind clobber).
    checkin show [--date today|YYYY-MM-DD]
        Read back the check-in for a date (or report none recorded).
    checkin history [--days N]
        List the check-ins recorded over the trailing N days.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from .. import dates, errors, memstore
from ..jsonio import success_envelope

CHECKIN_DIR = "checkins"

# Structured fields the check-in can carry. (flag-name, type, help). All optional
# — only those PROVIDED on the command line are stored. `menstrual_symptoms` is
# sensitive: stored only when explicitly provided (opt-in is the skill's job).
_INT_FIELDS = {
    "soreness": "overall muscle soreness 0-10",
    "pain_severity": "pain severity 0-10 (provide only with pain_location)",
    "rpe": "perceived exertion / yesterday's session RPE 1-10",
    "mood": "mood 1-10",
    "motivation": "motivation to train 1-10",
    "sleep_subjective": "subjective sleep quality 1-10",
    "time_available_min": "minutes available to train today",
}
_STR_FIELDS = {
    "pain_location": "where it hurts (free text; pairs with pain_severity)",
    "workout_preference": "what the athlete feels like doing (e.g. easy run, rest)",
    "notes": "free-text notes",
    "menstrual_symptoms": "menstrual symptoms (SENSITIVE — opt-in only)",
}
_BOOL_FIELDS = {
    "travel": "recent travel / jet lag",
    "alcohol": "alcohol the night before",
    "illness": "illness symptoms (cold, sore throat, fever, ...)",
    "heat": "training in notable heat",
}

ALL_FIELDS = list(_INT_FIELDS) + list(_STR_FIELDS) + list(_BOOL_FIELDS)
SENSITIVE_FIELDS = ("pain_location", "pain_severity", "menstrual_symptoms")


def _path(date: str) -> Path:
    return memstore.memory_path(CHECKIN_DIR, f"{date}.json")


def _collect_fields(args: Any) -> dict[str, Any]:
    """Pull only the PROVIDED structured fields off args (None = not provided)."""
    provided: dict[str, Any] = {}
    for f in _INT_FIELDS:
        v = getattr(args, f, None)
        if v is not None:
            provided[f] = int(v)
    for f in _STR_FIELDS:
        v = getattr(args, f, None)
        if v is not None and str(v).strip() != "":
            provided[f] = str(v).strip()
    for f in _BOOL_FIELDS:
        v = getattr(args, f, None)
        if v is not None:  # only when the flag was passed (store_true default None)
            provided[f] = bool(v)
    return provided


def cmd_add(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", "today"))
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    provided = _collect_fields(args)
    if not provided:
        raise errors.BadInputError(
            "checkin add needs at least one field; e.g. --soreness 6 --sleep-subjective 3 "
            f"(fields: {', '.join(ALL_FIELDS)})"
        )

    # Guardrail surfacing: pain_severity without a location, or sensitive fields.
    if "pain_severity" in provided and "pain_location" not in provided:
        warnings.append("pain_severity provided without pain_location; storing severity only")
    sensitive_used = [f for f in SENSITIVE_FIELDS if f in provided]
    if sensitive_used:
        warnings.append(
            f"sensitive field(s) stored ({', '.join(sensitive_used)}); only store these "
            "when the athlete explicitly provided them / opted in"
        )

    path = _path(date)
    existing = memstore.read_existing(path)
    prior_checkin = existing.get("checkin") if isinstance(existing.get("checkin"), dict) else {}
    merged_checkin = dict(prior_checkin)
    merged_checkin.update(provided)  # provided fields overlay prior; others preserved

    availability = {"subjective_checkin": "available"}
    header = memstore.common_header(
        produced_by="garmin-checkin", confidence="high", data_availability=availability
    )
    doc = {
        **header,
        "date": date,
        "checkin": merged_checkin,
        "fields_set": sorted(merged_checkin),
    }
    memstore.merge_and_write(path, doc)

    data = {
        "date": date,
        "checkin": merged_checkin,
        "fields_updated": sorted(provided),
        "saved_path": str(path),
    }
    return success_envelope(
        "checkin add", args.account, data,
        params={"date": date, "fields": sorted(provided)},
        warnings=warnings, source="local",
    )


def cmd_show(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", "today"))
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)
    existing = memstore.read_existing(_path(date))
    checkin = existing.get("checkin") if isinstance(existing.get("checkin"), dict) else None
    present = bool(checkin)
    if not present:
        warnings.append(f"no subjective check-in recorded for {date}")
    data = {
        "date": date,
        "checkin": checkin,
        "recorded": present,
        "produced_at": existing.get("produced_at"),
    }
    return success_envelope(
        "checkin show", args.account, data,
        params={"date": date}, warnings=warnings, partial=not present, source="local",
    )


def cmd_history(args: Any) -> dict[str, Any]:
    days = max(1, int(getattr(args, "days", 14) or 14))
    today, tz_warning = dates.resolve_date_with_warning("today")
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)
    end = _dt.date.fromisoformat(today)
    items: list[dict[str, Any]] = []
    for i in range(days):
        d = (end - _dt.timedelta(days=i)).isoformat()
        existing = memstore.read_existing(_path(d))
        checkin = existing.get("checkin") if isinstance(existing.get("checkin"), dict) else None
        if checkin:
            items.append({"date": d, "checkin": checkin, "produced_at": existing.get("produced_at")})
    items.sort(key=lambda it: it["date"], reverse=True)
    present = bool(items)
    if not present:
        warnings.append(f"no subjective check-ins recorded in the trailing {days} days")
    data = {"days": days, "count": len(items), "checkins": items}
    return success_envelope(
        "checkin history", args.account, data,
        params={"days": days}, warnings=warnings, partial=not present, source="local",
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "checkin",
        help="Subjective check-in store (memory only): add|show|history (S28)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_add = sub.add_parser("add", help="Store a subjective check-in for a date", parents=parents)
    p_add.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday (default today)")
    for f, h in _INT_FIELDS.items():
        p_add.add_argument(f"--{f.replace('_', '-')}", dest=f, type=int, default=None, help=h)
    for f, h in _STR_FIELDS.items():
        p_add.add_argument(f"--{f.replace('_', '-')}", dest=f, default=None, help=h)
    for f, h in _BOOL_FIELDS.items():
        p_add.add_argument(f"--{f.replace('_', '-')}", dest=f, action="store_true", default=None, help=h)
    p_add.set_defaults(_handler=cmd_add)

    p_show = sub.add_parser("show", help="Show the check-in for a date", parents=parents)
    p_show.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday (default today)")
    p_show.set_defaults(_handler=cmd_show)

    p_hist = sub.add_parser("history", help="List check-ins over the trailing N days", parents=parents)
    p_hist.add_argument("--days", type=int, default=14, help="trailing days to list (default 14)")
    p_hist.set_defaults(_handler=cmd_history)

    return {"checkin": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("checkin requires a subcommand: add | show | history")
    return handler(args)

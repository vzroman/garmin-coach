"""S03 Consent — the write-permission matrix the gate + write skills consult.

`memory/garmin/consent.json` (§1.5) records, PER write-action class, whether the
coach may do it: `allow` | `ask` | `deny`. It also lists the destructive actions
(which ALWAYS need per-action approval regardless of `allow`), athlete-tz quiet
hours, and the master `automatic_writes_enabled` flag (Phase 2: always false).

This module is the deterministic primitive. `consent check <action>` returns the
EFFECTIVE decision for an action — folding in quiet hours and the destructive
rule — and is exactly what the gate and every write skill call to decide. It is
OFFLINE (no Garmin); the only "live" surface is reading/writing the local file.

Subcommands:
    consent show
    consent set <action> allow|deny|ask
    consent check <action> [--at <iso>]
    consent quiet-hours set --tz <Z> --start HH:MM --end HH:MM
    consent quiet-hours show
    consent reset

Defaults (production): all fine-grained coach write actions `ask` (preview->
confirm; never silent); coarse legacy keys (write_data/write_gear/
write_blood_pressure/write_weigh_in) `deny` for back-compat; raw_write `deny`;
destructive actions listed (always need echo); automatic_writes_enabled=false.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .. import errors, memstore
from ..jsonio import success_envelope, utc_now_iso

CONSENT_FILE = "consent.json"
VALID_DECISIONS = ("allow", "ask", "deny")

# The write-action classes the coach may perform (the permission matrix keys).
WRITE_ACTIONS = {
    "schedule_workout": "ask",
    "unschedule_workout": "ask",
    "upload_workout": "ask",
    "delete_workout": "ask",
    "apply_window": "ask",
    # Production: all coach write classes default ASK (preview->confirm; the
    # agent can NEVER write silently; destructive ALSO needs the human-echo code).
    # Coarse legacy keys (kept for back-compat: knowledge docs + tests + any
    # caller that still reasons over the broad class) stay DENY and are NOT
    # removed — the fine-grained actions below are the ones the gate consults.
    "write_data": "deny",
    "write_gear": "deny",
    "write_blood_pressure": "deny",
    "write_weigh_in": "deny",
    # --- Fine-grained write actions (SP-0) — production default ASK -------- #
    # Activity stewardship (S23/S35).
    "edit_activity": "ask",
    "create_activity": "ask",
    "delete_activity": "ask",
    # Gear management (S22).
    "attach_gear": "ask",
    "remove_gear": "ask",
    "set_gear_default": "ask",
    # Body metrics (S20/S21).
    "add_hydration": "ask",
    "add_weigh_in": "ask",
    "delete_weigh_in": "ask",
    "add_body_composition": "ask",
    # Blood pressure (S19) — most sensitive health write (agent still must be
    # GIVEN the numbers; it never fabricates a reading).
    "add_blood_pressure": "ask",
    "delete_blood_pressure": "ask",
    # File import (archive).
    "import_file": "ask",
    # --- Phase 4 raw-endpoint write (S31, SP-0) ------------------------- #
    # An arbitrary undocumented raw write (raw propose-write). Default DENY and
    # DESTRUCTIVE: an arbitrary endpoint has no safe synthetic-marker convention
    # and no known rollback surface, so it is never auto-permitted. In Phase 4 the
    # confirm branch is additionally HARD-STUBBED to never execute (designed, not
    # executed); this consent class is the dormant policy hook for that surface.
    "raw_write": "deny",
}

# Actions that are inherently destructive (irreversible or removes an existing
# record/entry): IGNORE `allow`, always need per-action approval + echo (Q-D).
DESTRUCTIVE_ACTIONS = [
    "unschedule_workout", "delete_workout",
    # Phase 3 destructive writes (SP-0).
    "delete_activity", "delete_weigh_in", "delete_blood_pressure", "remove_gear",
    # Phase 4 raw write (S31) — an arbitrary undocumented write is treated as
    # destructive (irreversible-by-default; always needs per-action approval+echo).
    "raw_write",
]


# ------------------------------ defaults --------------------------------- #


def default_consent() -> dict[str, Any]:
    """The default consent matrix (all coach writes ask; coarse legacy + raw_write deny)."""
    return {
        **memstore.common_header(
            produced_by="garmin-consent",
            confidence="high",
            data_availability={"consent": "available"},
        ),
        "permissions": dict(WRITE_ACTIONS),
        "destructive_actions": list(DESTRUCTIVE_ACTIONS),
        "automatic_writes_enabled": False,
        "quiet_hours": {
            "enabled": False,
            "tz": None,
            "start": None,
            "end": None,
        },
    }


def _consent_path() -> Path:
    return memstore.memory_path(CONSENT_FILE)


def load_consent() -> dict[str, Any]:
    """Load consent.json, falling back to the defaults for any missing piece.

    Returns a complete matrix even on a fresh install (file absent) so the gate
    and `check` always have a well-formed object to reason over. Unknown actions
    default to `ask` at decision time.
    """
    base = default_consent()
    existing = memstore.read_existing(_consent_path())
    if not existing:
        return base
    merged = dict(base)
    # permissions: defaults overlaid by stored values (stored wins).
    perms = dict(base["permissions"])
    perms.update(existing.get("permissions") or {})
    merged["permissions"] = perms
    if "destructive_actions" in existing:
        # Union the stored list with the built-in defaults: destructive
        # classification is a SAFETY invariant, not a user preference, so a
        # consent.json written before Phase 3 still gains the new destructive
        # actions. No-clobber: we never drop a stored entry, only add missing
        # built-ins (preserving stored order, then appending new built-ins).
        stored = list(existing["destructive_actions"])
        for a in DESTRUCTIVE_ACTIONS:
            if a not in stored:
                stored.append(a)
        merged["destructive_actions"] = stored
    if "automatic_writes_enabled" in existing:
        merged["automatic_writes_enabled"] = bool(existing["automatic_writes_enabled"])
    if "quiet_hours" in existing:
        qh = dict(base["quiet_hours"])
        qh.update(existing.get("quiet_hours") or {})
        merged["quiet_hours"] = qh
    # carry header fields if present
    for k in ("produced_at", "produced_by", "confidence"):
        if existing.get(k):
            merged[k] = existing[k]
    return merged


def _save_consent(consent: dict[str, Any]) -> dict[str, Any]:
    consent["produced_at"] = utc_now_iso()
    consent["produced_by"] = "garmin-consent"
    memstore.merge_and_write(_consent_path(), consent)
    return consent


# ------------------------------- effective ------------------------------- #


def _parse_hhmm(value: str | None) -> _dt.time | None:
    if not value:
        return None
    try:
        h, m = value.strip().split(":")
        return _dt.time(int(h), int(m))
    except (ValueError, AttributeError):
        raise errors.BadInputError(f"invalid time '{value}'; expected HH:MM")


def _in_quiet_hours(consent: dict[str, Any], at_iso: str | None) -> tuple[bool, str | None]:
    """Whether `at` falls inside quiet hours, in the configured tz. (Pure.)

    Returns (in_quiet, warning). Handles windows that wrap past midnight
    (e.g. 22:00 -> 07:00). When `at` is None we use now in the quiet-hours tz.
    """
    qh = consent.get("quiet_hours") or {}
    if not qh.get("enabled"):
        return False, None
    start = _parse_hhmm(qh.get("start"))
    end = _parse_hhmm(qh.get("end"))
    if start is None or end is None:
        return False, "quiet_hours enabled but start/end not set; ignoring"
    tzname = qh.get("tz")
    tz = None
    warning = None
    if tzname:
        try:
            tz = ZoneInfo(tzname)
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            warning = f"quiet_hours tz '{tzname}' unknown to zoneinfo; using UTC"
    if at_iso:
        try:
            now = _dt.datetime.fromisoformat(at_iso.replace("Z", "+00:00"))
        except ValueError:
            raise errors.BadInputError(f"invalid --at '{at_iso}'; expected ISO-8601")
        if now.tzinfo is not None and tz is not None:
            now = now.astimezone(tz)
        elif tz is not None and now.tzinfo is None:
            now = now.replace(tzinfo=tz)
    else:
        now = _dt.datetime.now(tz or _dt.timezone.utc)
    t = now.time()
    if start <= end:
        inside = start <= t < end
    else:  # wraps midnight
        inside = t >= start or t < end
    return inside, warning


def effective_decision(
    consent: dict[str, Any], action: str, at_iso: str | None = None
) -> dict[str, Any]:
    """The EFFECTIVE decision for an action — the primitive the gate + skills use.

    Folds together: the matrix permission, the destructive rule (destructive
    ignores `allow` → always `confirm_required`), and quiet hours. Returns:
        {action, base_decision, destructive, in_quiet_hours, decision,
         requires_confirm, requires_echo, reason}
    where `decision` is one of allow | ask | deny and `requires_confirm`/
    `requires_echo` tell the caller what the gate will demand.
    """
    permissions = consent.get("permissions") or {}
    base = str(permissions.get(action, "ask")).lower()
    if base not in VALID_DECISIONS:
        base = "ask"
    destructive_list = consent.get("destructive_actions") or []
    destructive = action in destructive_list

    in_quiet, qh_warn = _in_quiet_hours(consent, at_iso)

    decision = base
    reason_parts: list[str] = []

    if base == "deny":
        decision = "deny"
        reason_parts.append(f"matrix denies '{action}'")
        requires_confirm = False
    else:
        # destructive ignores allow -> always needs explicit per-action approval
        if destructive and base == "allow":
            decision = "ask"
            reason_parts.append("destructive action ignores 'allow'; per-action approval required")
        elif base == "allow":
            reason_parts.append("allowed (still needs a confirm token; never silent)")
        else:
            reason_parts.append("requires preview + confirm")
        requires_confirm = True
        # Quiet hours downgrade allow->ask (still permitted, but must confirm).
        if in_quiet and decision == "allow":
            decision = "ask"
            reason_parts.append("inside quiet hours; downgraded to ask")
        elif in_quiet:
            reason_parts.append("inside quiet hours")

    out = {
        "action": action,
        "base_decision": base,
        "destructive": destructive,
        "in_quiet_hours": in_quiet,
        "decision": decision,
        "requires_confirm": requires_confirm,
        "requires_echo": destructive and decision != "deny",
        "automatic_writes_enabled": bool(consent.get("automatic_writes_enabled")),
        "reason": "; ".join(reason_parts),
    }
    if qh_warn:
        out["quiet_hours_warning"] = qh_warn
    return out


# ------------------------------- handlers -------------------------------- #


def cmd_show(args: Any) -> dict[str, Any]:
    consent = load_consent()
    data = {
        "permissions": consent["permissions"],
        "destructive_actions": consent["destructive_actions"],
        "automatic_writes_enabled": consent["automatic_writes_enabled"],
        "quiet_hours": consent["quiet_hours"],
        "produced_at": consent.get("produced_at"),
        "note": (
            "Write-permission matrix. allow = still needs a confirm token (never "
            "silent); ask = preview+confirm; deny = refused even with a token. "
            "Destructive actions always need per-action approval + an echo code. "
            "automatic_writes_enabled is false in Phase 2 and cannot be enabled "
            "for destructive actions."
        ),
    }
    return success_envelope("consent show", args.account, data, source="local")


def cmd_set(args: Any) -> dict[str, Any]:
    action = (getattr(args, "action", None) or "").strip()
    decision = (getattr(args, "decision", None) or "").strip().lower()
    if decision not in VALID_DECISIONS:
        raise errors.BadInputError(
            f"decision must be one of {VALID_DECISIONS}; got '{decision}'")
    consent = load_consent()
    warnings: list[str] = []
    if action not in consent["permissions"]:
        warnings.append(
            f"'{action}' is not a known write action {sorted(consent['permissions'])}; "
            "setting it anyway")
    # Guardrail: you may set a destructive action to allow in the matrix, but
    # the gate STILL forces per-action approval+echo — surface that.
    if action in (consent.get("destructive_actions") or []) and decision == "allow":
        warnings.append(
            f"'{action}' is destructive; 'allow' does NOT skip approval — the gate "
            "still requires a per-action confirm token and echo code")
    consent["permissions"][action] = decision
    _save_consent(consent)
    return success_envelope(
        "consent set", args.account,
        {"action": action, "decision": decision, "permissions": consent["permissions"]},
        params={"action": action, "decision": decision},
        warnings=warnings, source="local")


def cmd_check(args: Any) -> dict[str, Any]:
    action = (getattr(args, "action", None) or "").strip()
    if not action:
        raise errors.BadInputError("consent check requires an <action>")
    at_iso = getattr(args, "at", None)
    consent = load_consent()
    decision = effective_decision(consent, action, at_iso)
    warnings: list[str] = []
    if "quiet_hours_warning" in decision:
        warnings.append(decision["quiet_hours_warning"])
    return success_envelope(
        "consent check", args.account, decision,
        params={"action": action, "at": at_iso}, warnings=warnings, source="local")


def cmd_quiet_hours_set(args: Any) -> dict[str, Any]:
    tz = getattr(args, "tz", None)
    start = getattr(args, "start", None)
    end = getattr(args, "end", None)
    if not (tz and start and end):
        raise errors.BadInputError(
            "quiet-hours set requires --tz, --start HH:MM and --end HH:MM")
    # validate
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise errors.BadInputError(f"unknown timezone '{tz}'")
    _parse_hhmm(start)
    _parse_hhmm(end)
    consent = load_consent()
    consent["quiet_hours"] = {"enabled": True, "tz": tz, "start": start, "end": end}
    _save_consent(consent)
    return success_envelope(
        "consent quiet-hours set", args.account, {"quiet_hours": consent["quiet_hours"]},
        params={"tz": tz, "start": start, "end": end}, source="local")


def cmd_quiet_hours_show(args: Any) -> dict[str, Any]:
    consent = load_consent()
    return success_envelope(
        "consent quiet-hours show", args.account,
        {"quiet_hours": consent["quiet_hours"]}, source="local")


def cmd_reset(args: Any) -> dict[str, Any]:
    consent = default_consent()
    _save_consent(consent)
    return success_envelope(
        "consent reset", args.account,
        {"permissions": consent["permissions"],
         "destructive_actions": consent["destructive_actions"],
         "automatic_writes_enabled": consent["automatic_writes_enabled"],
         "quiet_hours": consent["quiet_hours"]},
        warnings=["consent reset to defaults (all coach writes=ask; coarse legacy "
                  "keys + raw_write=deny)"],
        source="local")


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "consent",
        help="Write-permission matrix: show/set/check, quiet-hours, reset (S03)",
        parents=parents)
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    sub.add_parser("show", help="Show the full consent matrix", parents=parents
                   ).set_defaults(_handler=cmd_show)

    p_set = sub.add_parser("set", help="Set a write action to allow|deny|ask", parents=parents)
    p_set.add_argument("action", help="write action, e.g. schedule_workout")
    p_set.add_argument("decision", help="allow | deny | ask")
    p_set.set_defaults(_handler=cmd_set)

    p_chk = sub.add_parser("check", help="Effective decision for an action (gate primitive)", parents=parents)
    p_chk.add_argument("action", help="write action to evaluate")
    p_chk.add_argument("--at", default=None, help="ISO-8601 instant to evaluate quiet-hours at (default now)")
    p_chk.set_defaults(_handler=cmd_check)

    p_qh = sub.add_parser("quiet-hours", help="Manage athlete-tz quiet hours", parents=parents)
    qsub = p_qh.add_subparsers(dest="qh_subcommand", metavar="<subcommand>")
    p_qhset = qsub.add_parser("set", help="Set quiet hours", parents=parents)
    p_qhset.add_argument("--tz", required=True, help="IANA timezone, e.g. Asia/Aqtobe")
    p_qhset.add_argument("--start", required=True, help="start HH:MM")
    p_qhset.add_argument("--end", required=True, help="end HH:MM")
    p_qhset.set_defaults(_handler=cmd_quiet_hours_set)
    qsub.add_parser("show", help="Show quiet hours", parents=parents
                    ).set_defaults(_handler=cmd_quiet_hours_show)

    sub.add_parser("reset", help="Reset consent to defaults", parents=parents
                   ).set_defaults(_handler=cmd_reset)

    return {"consent": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "consent requires a subcommand: show | set | check | quiet-hours | reset")
    return handler(args)

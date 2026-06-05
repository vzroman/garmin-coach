"""S33 Audit — append-only write-path log + query + undo hints (§1.6/§1.7).

Every Garmin write (upload / schedule / unschedule / delete / apply-window)
appends ONE event to `memory/garmin/audit/<YYYY-MM>.jsonl` (append-only, one
JSON object per line, partitioned by month). This is the reproducibility +
rollback substrate: it records exactly what was done, with which inputs, the
Garmin IDs produced, and an `undo` hint (the reverse command + whether it is
reversible).

`append_event(event)` is the Python helper the gate / write callers use; it
fills the timestamp + actor defaults, validates the shape, and appends
atomically. The CLI exposes:
    audit log <event-json>          (manual / scripted append)
    audit query [--action|--since|--until|--plan|--garmin-id]
    audit undo-hints [--since]

Event schema (§1.7):
    ts, actor, action, account, plan_id, agent_workout_id, garmin_workout_id,
    garmin_scheduled_workout_id, date, sport, name, confirm_token,
    consent_state, inputs_digest, result, undo{command, reversible},
    is_test_artifact

NOTE on confirm_token: we record only a SHORT, non-replayable reference
(`confirm_token_ref` = the leading fingerprint segment), never the full token,
so the log can never be used to replay a confirm.
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any, Iterable

from .. import errors, memstore
from ..jsonio import success_envelope, utc_now_iso

AUDIT_DIR = "audit"

# The §1.7 fields, in canonical order. append_event fills missing ones with None.
EVENT_FIELDS = [
    "ts", "actor", "action", "account", "plan_id", "agent_workout_id",
    "garmin_workout_id", "garmin_scheduled_workout_id", "date", "sport", "name",
    "confirm_token_ref", "consent_state", "inputs_digest", "result", "undo",
    "is_test_artifact",
    # Phase 3 canonical fields (SP-0): the generic Garmin object the write
    # touched (activity/weigh-in/bp/gear/body-comp/hydration/file), its type, and
    # a digest of the written value. Extras are already preserved after these.
    "garmin_object_id", "object_type", "value_digest",
]

WRITE_ACTIONS = {
    "upload_workout", "schedule_workout", "unschedule_workout",
    "delete_workout", "apply_window",
    # Phase 3 fine-grained write actions (SP-0).
    "edit_activity", "create_activity", "delete_activity",
    "attach_gear", "remove_gear", "set_gear_default",
    "add_hydration", "add_weigh_in", "delete_weigh_in", "add_body_composition",
    "add_blood_pressure", "delete_blood_pressure", "import_file",
    # Phase 4 raw write (S31, SP-0). A forged `gcoach audit log --action raw_write`
    # is REFUSED — raw-write provenance is recorded only by the gated write path
    # itself (which in Phase 4 is hard-stubbed and never lands).
    "raw_write",
}


# ------------------------------ paths ------------------------------------ #


def _audit_dir() -> Path:
    return memstore.memory_path(AUDIT_DIR)


def _month_file(ts_iso: str) -> Path:
    """The YYYY-MM partition file for an ISO timestamp."""
    try:
        dt = _dt.datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        dt = _dt.datetime.now(_dt.timezone.utc)
    return _audit_dir() / f"{dt.strftime('%Y-%m')}.jsonl"


# --------------------------- the write helper ---------------------------- #


def _redact_token(event: dict[str, Any]) -> None:
    """Replace any full confirm token with a short non-replayable reference.

    Accepts either `confirm_token` (full) or `confirm_token_ref` and stores ONLY
    the leading fingerprint segment. The full token is never written to disk.
    """
    raw = event.pop("confirm_token", None)
    ref = event.get("confirm_token_ref")
    src = ref or raw
    if isinstance(src, str) and src:
        # keep only the fingerprint segment (before the first dot)
        event["confirm_token_ref"] = src.split(".")[0]
    else:
        event["confirm_token_ref"] = None


def append_event(event: dict[str, Any]) -> dict[str, Any]:
    """Append ONE normalized event to this month's audit jsonl. Returns it.

    Fills `ts` (UTC now) and `actor` ("garmin-coach") if absent, redacts any
    full confirm token to a short ref, orders the §1.7 fields, and appends a
    single line atomically (open in append mode → one write). The directory is
    created on demand. Used by the gate + every write path.
    """
    if not isinstance(event, dict):
        raise errors.BadInputError("audit event must be a JSON object")
    ev = dict(event)
    ev.setdefault("ts", utc_now_iso())
    ev.setdefault("actor", "garmin-coach")
    action = ev.get("action")
    if not action:
        raise errors.BadInputError("audit event requires an 'action'")
    _redact_token(ev)

    # normalize undo shape
    undo = ev.get("undo")
    if undo is not None and not isinstance(undo, dict):
        raise errors.BadInputError("audit event 'undo' must be an object {command, reversible}")

    ordered = {k: ev.get(k) for k in EVENT_FIELDS}
    # preserve any extra fields after the canonical ones
    for k, v in ev.items():
        if k not in ordered:
            ordered[k] = v

    path = _month_file(ordered["ts"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ordered, ensure_ascii=False, separators=(",", ":")))
        fh.write("\n")
    return ordered


# ------------------------------- reading --------------------------------- #


def _iter_events() -> Iterable[dict[str, Any]]:
    """Yield every audit event across all month files, oldest file first."""
    d = _audit_dir()
    if not d.is_dir():
        return
    for f in sorted(d.glob("*.jsonl")):
        try:
            with f.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        yield obj
        except OSError:
            continue


def _ts_ok(ev: dict[str, Any], since: str | None, until: str | None) -> bool:
    ts = ev.get("ts") or ""
    if since and ts < since:
        return False
    if until and ts > until:
        return False
    return True


def query_events(
    action: str | None = None,
    since: str | None = None,
    until: str | None = None,
    plan: str | None = None,
    garmin_id: str | None = None,
) -> list[dict[str, Any]]:
    """Filter audit events by action / time window / plan / garmin id. Pure-ish.

    `garmin_id` matches either the workout id or the scheduled-workout id.
    Time filters are lexicographic over ISO-8601 (Z, second precision) — correct
    for the format we emit.
    """
    out: list[dict[str, Any]] = []
    for ev in _iter_events():
        if action and ev.get("action") != action:
            continue
        if plan and ev.get("plan_id") != plan:
            continue
        if garmin_id and str(garmin_id) not in (
            str(ev.get("garmin_workout_id")),
            str(ev.get("garmin_scheduled_workout_id")),
        ):
            continue
        if not _ts_ok(ev, since, until):
            continue
        out.append(ev)
    return out


# ------------------------------- handlers -------------------------------- #


def cmd_log(args: Any) -> dict[str, Any]:
    raw = getattr(args, "event", None)
    if not raw:
        raise errors.BadInputError("audit log requires an <event-json> argument")
    try:
        event = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise errors.BadInputError(f"event is not valid JSON: {exc}")
    if not isinstance(event, dict):
        raise errors.BadInputError("audit event must be a JSON object")
    # SP-7 SECURITY: the public `audit log` CLI must NEVER be able to forge a
    # write-path provenance record. A forged create_activity/import_file event
    # for a real activityId would otherwise satisfy the delete provenance guard.
    # Write-action events are appended ONLY by the gate's in-process
    # append_event(...) call from within a confirmed write path — not here.
    action = event.get("action")
    if action in WRITE_ACTIONS:
        raise errors.BadInputError(
            f"refusing to manually append a write-action audit event "
            f"({action!r}): write-path events are recorded only by the gated "
            f"write commands themselves (their internal append_event call), "
            f"never via `gcoach audit log`. Manually appending one would forge "
            f"provenance (e.g. make a real activity appear coach-created and "
            f"thus deletable). Allowed here: only non-write/informational events.")
    stored = append_event(event)
    return success_envelope(
        "audit log", args.account,
        {"event": stored, "file": str(_month_file(stored["ts"]))},
        source="local")


def cmd_query(args: Any) -> dict[str, Any]:
    events = query_events(
        action=getattr(args, "action", None),
        since=getattr(args, "since", None),
        until=getattr(args, "until", None),
        plan=getattr(args, "plan", None),
        garmin_id=getattr(args, "garmin_id", None),
    )
    return success_envelope(
        "audit query", args.account,
        {"count": len(events), "events": events},
        params={k: getattr(args, k, None) for k in ("action", "since", "until", "plan", "garmin_id")},
        source="local", partial=not events)


def cmd_undo_hints(args: Any) -> dict[str, Any]:
    """List the undo hints for write events (most-recent first).

    Surfaces, per write event, the reverse `command` and whether it is
    `reversible` — the rollback substrate for cleanup. A delete_workout is
    terminal (not reversible); a schedule is reversible via unschedule.
    """
    since = getattr(args, "since", None)
    events = query_events(since=since)
    hints: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("action") not in WRITE_ACTIONS:
            continue
        undo = ev.get("undo") or {}
        hints.append({
            "ts": ev.get("ts"),
            "action": ev.get("action"),
            "name": ev.get("name"),
            "garmin_workout_id": ev.get("garmin_workout_id"),
            "garmin_scheduled_workout_id": ev.get("garmin_scheduled_workout_id"),
            "garmin_object_id": ev.get("garmin_object_id"),
            "object_type": ev.get("object_type"),
            "is_test_artifact": ev.get("is_test_artifact"),
            "undo_command": undo.get("command"),
            "reversible": undo.get("reversible"),
        })
    hints.reverse()  # most recent first
    return success_envelope(
        "audit undo-hints", args.account,
        {"count": len(hints), "undo_hints": hints},
        params={"since": since}, source="local", partial=not hints)


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "audit",
        help="Append-only write-path audit log: log / query / undo-hints (S33)",
        parents=parents)
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_log = sub.add_parser("log", help="Append one audit event (JSON)", parents=parents)
    p_log.add_argument("event", help="the event as a JSON object string")
    p_log.set_defaults(_handler=cmd_log)

    p_q = sub.add_parser("query", help="Query audit events", parents=parents)
    p_q.add_argument("--action", default=None, help="filter by action")
    p_q.add_argument("--since", default=None, help="ISO-8601 lower bound (inclusive)")
    p_q.add_argument("--until", default=None, help="ISO-8601 upper bound (inclusive)")
    p_q.add_argument("--plan", default=None, help="filter by plan_id")
    p_q.add_argument("--garmin-id", dest="garmin_id", default=None,
                     help="match a garmin workout or scheduled-workout id")
    p_q.set_defaults(_handler=cmd_query)

    p_u = sub.add_parser("undo-hints", help="List reverse commands + reversibility", parents=parents)
    p_u.add_argument("--since", default=None, help="ISO-8601 lower bound (inclusive)")
    p_u.set_defaults(_handler=cmd_undo_hints)

    return {"audit": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("audit requires a subcommand: log | query | undo-hints")
    return handler(args)

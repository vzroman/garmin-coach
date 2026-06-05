"""S22 Gear management — shoe/bike mileage, defaults, attach/detach.

READS (sweep contract + honest availability):
    gear list                            all registered gear (this account: EMPTY)
    gear stats   --uuid                  per-gear stats (mileage, retirement)
    gear defaults                        default gear per activity type
    gear activities --uuid               activities a gear was used on

GATED WRITES (preview -> confirm token (+echo for remove), audited + undo):
    gear set-default --uuid --activity-type            (set_gear_default)
    gear attach      --uuid --activity-id              (attach_gear)
    gear remove      --uuid --activity-id   DESTRUCTIVE ✦  (remove_gear)

GEAR WRITES ARE PRODUCTION-ENABLED (real writes allowed; gate + consent apply):
    Real gear writes (set-default / attach / remove) go through the same
    preview -> confirm token gate + consent(ask) + audit as every other write;
    `--allow-real` is a vestigial accepted no-op. NOTE (library constraint, not
    a test guard): the garminconnect library exposes NO gear-CREATE method (it
    has get_gear/get_gear_stats/get_gear_defaults/set_gear_default/
    get_gear_activities/add_gear_to_activity/remove_gear_from_activity — but
    nothing to CREATE a gear item), and this account currently has ZERO gear, so
    a gear write needs an EXISTING gearUUID. The write PATHS (gate flow,
    fingerprint identity, audit, undo, destructive echo on remove) are also
    covered by unit tests against a FakeGarmin (cli/tests/test_gear.py).

SAFETY: every write is dry-run by default (gate.resolve_write_mode), goes
preview -> confirm (remove also requires the human-echo code), and is audited
with garmin_object_id (gearUUID) + an undo hint. remove is reversible (re-attach).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .. import client_factory, errors, gate, sweep
from ..commands import audit as audit_cmd
from ..commands import consent as consent_cmd
from ..jsonio import success_envelope

_fetch = sweep.fetch_under_contract


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=getattr(args, "retries", 2))


def _digest(obj: Any) -> str:
    canon = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _norm_gear(g: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(g, dict):
        return {}
    return {
        "uuid": g.get("uuid") or g.get("gearPk") or g.get("gearUuid"),
        "displayName": g.get("displayName") or g.get("customMakeModel"),
        "gearTypeName": g.get("gearTypeName"),
        "gearStatusName": g.get("gearStatusName"),
        "maximumMeters": g.get("maximumMeters"),
        "totalDistance": g.get("totalDistance"),
        "dateBegin": g.get("dateBegin"),
        "dateEnd": g.get("dateEnd"),
    }


def _gear_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("gearList") or payload.get("gear") or []
    else:
        items = []
    return [g for g in items if isinstance(g, dict)]


# ------------------------------- READS ----------------------------------- #


def cmd_list(args: Any) -> dict[str, Any]:
    """gcoach gear list. READ-only. This account has NO gear -> "no gear registered"."""
    client = _client(args)
    upn = getattr(args, "account", None)
    # The library keys gear by user-profile number; default account == profile number here.
    payload, err = _fetch(args.account, "gear.list", (upn,),
                          lambda: client.get_gear(upn), cdate=None)
    warnings: list[str] = []
    items = [] if err is not None else _gear_items(payload)
    if err is not None:
        warnings.append(f"gear list unavailable (fetch failed: {err})")
    norm = [_norm_gear(g) for g in items]
    if not norm:
        warnings.append("no gear registered on this account")
    data = {
        "count": len(norm),
        "availability": "available" if norm else "unavailable",
        "gear": norm,
        "uuids": sorted(str(g.get("uuid")) for g in norm),
    }
    return success_envelope("gear list", args.account, data,
                            params={}, warnings=warnings, partial=not norm)


def cmd_stats(args: Any) -> dict[str, Any]:
    """gcoach gear stats --uuid. READ-only per-gear stats."""
    uuid = getattr(args, "uuid", None)
    if not uuid:
        raise errors.BadInputError("gear stats requires --uuid")
    client = _client(args)
    payload, err = _fetch(args.account, "gear.stats", (uuid,),
                          lambda: client.get_gear_stats(uuid), cdate=None)
    warnings: list[str] = []
    present = (err is None) and payload not in (None, {}, [])
    if err is not None:
        warnings.append(f"gear stats unavailable for {uuid} (fetch failed: {err})")
    elif not present:
        warnings.append(f"no stats for gear {uuid} (likely retired/removed)")
    return success_envelope("gear stats", args.account,
                            {"uuid": uuid, "value": payload if present else None},
                            params={"uuid": uuid}, warnings=warnings, partial=not present)


def cmd_defaults(args: Any) -> dict[str, Any]:
    """gcoach gear defaults. READ-only default gear per activity type."""
    client = _client(args)
    upn = getattr(args, "account", None)
    payload, err = _fetch(args.account, "gear.defaults", (upn,),
                          lambda: client.get_gear_defaults(upn), cdate=None)
    warnings: list[str] = []
    present = (err is None) and payload not in (None, {}, [])
    if err is not None:
        warnings.append(f"gear defaults unavailable (fetch failed: {err})")
    elif not present:
        warnings.append("no gear defaults set (no gear registered)")
    return success_envelope("gear defaults", args.account,
                            {"value": payload if present else None},
                            params={}, warnings=warnings, partial=not present)


def cmd_activities(args: Any) -> dict[str, Any]:
    """gcoach gear activities --uuid. READ-only activities a gear was used on."""
    uuid = getattr(args, "uuid", None)
    if not uuid:
        raise errors.BadInputError("gear activities requires --uuid")
    client = _client(args)
    payload, err = _fetch(args.account, "gear.activities", (uuid,),
                          lambda: client.get_gear_activities(uuid), cdate=None)
    warnings: list[str] = []
    items = [] if err is not None else (payload if isinstance(payload, list) else [])
    if err is not None:
        warnings.append(f"gear activities unavailable for {uuid} (fetch failed: {err})")
    elif not items:
        warnings.append(f"no activities use gear {uuid}")
    return success_envelope("gear activities", args.account,
                            {"uuid": uuid, "count": len(items), "activities": items},
                            params={"uuid": uuid}, warnings=warnings, partial=not items)


# ============================ GATED WRITES =============================== #
#
# NOTE: these write PATHS are exercised by MOCK unit tests (test_gear.py); there
# is NO live gear probe because the account has no gear and the library has no
# gear-create method (see module docstring). They are fully gated/audited and
# will operate correctly against a real gearUUID if one ever exists.


def cmd_set_default(args: Any) -> dict[str, Any]:
    """gcoach gear set-default --uuid --activity-type [--default true|false]
    [--preview | --confirm <token>]. NON-destructive (set_gear_default)."""
    uuid = getattr(args, "uuid", None)
    atype = getattr(args, "activity_type", None)
    if not uuid or not atype:
        raise errors.BadInputError("set-default requires --uuid and --activity-type")
    default_on = getattr(args, "default", True)

    account = args.account
    action = "set_gear_default"
    gate_payload = {"gear_uuid": uuid, "activity_type": atype}
    preview = {"gear_uuid": uuid, "activity_type": atype, "default": bool(default_on)}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": "re-run with --confirm <token> to set this default (nothing written yet)"}
        return success_envelope("gear set-default", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    client.set_gear_default(atype, uuid, bool(default_on))

    audit_cmd.append_event({
        "action": action, "account": account,
        "garmin_object_id": uuid, "object_type": "gear",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok", "activity_type": atype,
        "undo": {"command": (f"gcoach gear set-default --uuid {uuid} "
                             f"--activity-type {atype} --default false --preview"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "gear_uuid": uuid, "activity_type": atype,
            "default": bool(default_on), "audited": True}
    return success_envelope("gear set-default", account, data, params={"mode": "confirm"})


def cmd_attach(args: Any) -> dict[str, Any]:
    """gcoach gear attach --uuid --activity-id [--preview | --confirm <token>].
    NON-destructive (attach_gear). Undo = gear remove."""
    uuid = getattr(args, "uuid", None)
    aid = getattr(args, "activity_id", None)
    if not uuid or aid is None:
        raise errors.BadInputError("attach requires --uuid and --activity-id")
    aid = str(aid)

    account = args.account
    action = "attach_gear"
    gate_payload = {"gear_uuid": uuid, "activity_id": aid}
    preview = {"gear_uuid": uuid, "activity_id": aid}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": "re-run with --confirm <token> to attach this gear (nothing written yet)"}
        return success_envelope("gear attach", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    client.add_gear_to_activity(uuid, aid)

    audit_cmd.append_event({
        "action": action, "account": account,
        "garmin_object_id": uuid, "object_type": "gear",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok", "garmin_workout_id": None,
        "undo": {"command": (f"gcoach gear remove --uuid {uuid} "
                             f"--activity-id {aid} --preview   # then --confirm <tok> --echo <code>"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "gear_uuid": uuid, "activity_id": aid, "audited": True}
    return success_envelope("gear attach", account, data, params={"mode": "confirm"})


def cmd_remove(args: Any) -> dict[str, Any]:
    """gcoach gear remove --uuid --activity-id [--preview | --confirm <tok> --echo <code>].
    DESTRUCTIVE (remove_gear). Reversible via re-attach (undo)."""
    uuid = getattr(args, "uuid", None)
    aid = getattr(args, "activity_id", None)
    if not uuid or aid is None:
        raise errors.BadInputError("remove requires --uuid and --activity-id")
    aid = str(aid)

    account = args.account
    action = "remove_gear"
    gate_payload = {"gear_uuid": uuid, "activity_id": aid}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        will_remove = {"gear_uuid": uuid, "activity_id": aid, "destructive": True}
        minted = gate.mint_token(action, account, gate_payload, destructive=True, preview=will_remove)
        data = {"mode": "preview", "action": action, "destructive": True,
                "will_remove": will_remove, "confirm_token": minted["token"],
                "echo_code": minted["echo_code"], "expires_at": minted["expires_at"],
                "next": ("re-run with --confirm <token> --echo <code> to REMOVE this gear "
                         "from the activity (reversible via re-attach; nothing removed yet)")}
        return success_envelope("gear remove", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    client = _client(args)
    client.remove_gear_from_activity(uuid, aid)

    audit_cmd.append_event({
        "action": action, "account": account,
        "garmin_object_id": uuid, "object_type": "gear",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "removed",
        "undo": {"command": (f"gcoach gear attach --uuid {uuid} "
                             f"--activity-id {aid} --preview"),
                 "reversible": True},  # re-attach restores the link
    })

    data = {"mode": "confirm", "gear_uuid": uuid, "activity_id": aid,
            "audited": True, "reversible": True}
    return success_envelope("gear remove", account, data, params={"mode": "confirm"})


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "gear",
        help=("Gear (S22): list|stats|defaults|activities (READ); "
              "set-default|attach|remove (GATED WRITES). Account has NO gear."),
        parents=parents)
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    # reads
    sub.add_parser("list", help="All registered gear (READ)", parents=parents
                   ).set_defaults(_handler=cmd_list)
    p_st = sub.add_parser("stats", help="Per-gear stats (READ)", parents=parents)
    p_st.add_argument("--uuid", required=True, help="gear UUID")
    p_st.set_defaults(_handler=cmd_stats)
    sub.add_parser("defaults", help="Default gear per activity type (READ)", parents=parents
                   ).set_defaults(_handler=cmd_defaults)
    p_ga = sub.add_parser("activities", help="Activities a gear was used on (READ)", parents=parents)
    p_ga.add_argument("--uuid", required=True, help="gear UUID")
    p_ga.set_defaults(_handler=cmd_activities)

    # writes
    p_sd = sub.add_parser("set-default", help="Set a gear as default for an activity type [GATED]", parents=parents)
    p_sd.add_argument("--uuid", required=True, help="gear UUID")
    p_sd.add_argument("--activity-type", dest="activity_type", required=True, help="activity typeKey")
    p_sd.add_argument("--default", type=_bool_arg, default=True, help="true (set) | false (unset)")
    _add_gate_flags(p_sd)
    p_sd.set_defaults(_handler=cmd_set_default)

    p_at = sub.add_parser("attach", help="Attach a gear to an activity [GATED]", parents=parents)
    p_at.add_argument("--uuid", required=True, help="gear UUID")
    p_at.add_argument("--activity-id", dest="activity_id", required=True, help="activity id")
    _add_gate_flags(p_at)
    p_at.set_defaults(_handler=cmd_attach)

    p_rm = sub.add_parser("remove", help="Remove a gear from an activity [GATED, DESTRUCTIVE]", parents=parents)
    p_rm.add_argument("--uuid", required=True, help="gear UUID")
    p_rm.add_argument("--activity-id", dest="activity_id", required=True, help="activity id")
    _add_gate_flags(p_rm, destructive=True)
    p_rm.set_defaults(_handler=cmd_remove)

    return {"gear": _dispatch}


def _bool_arg(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on", "y")


def _add_gate_flags(p: Any, destructive: bool = False) -> None:
    p.add_argument("--preview", action="store_true", help="preview + mint a confirm token (no write)")
    p.add_argument("--confirm", default=None, help="confirm token from a prior --preview")
    if destructive:
        p.add_argument("--echo", default=None, help="human-echo code shown in the destructive preview")
    p.add_argument("--allow-real", dest="allow_real", action="store_true",
                   help="(vestigial no-op; accepted for back-compat — no longer required)")


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "gear requires a subcommand: list | stats | defaults | activities | "
            "set-default | attach | remove")
    return handler(args)

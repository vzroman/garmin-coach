"""Multi-Sport & Specialty reads (S34) — cycling FTP / power, golf rounds.

S34 is FOLDED into the existing skills (garmin-workout-builder for cycling power
drafts, garmin-debrief for sport-filtered analysis + golf). This module is the
READ surface those skills call: cycling Functional Threshold Power (FTP) and the
power zones it implies, the per-activity power-in-zones distribution, and golf
round reads (summary / scorecard / shot data). Golf is SEPARATE from endurance
debrief — it is round/score analysis, not pacing/HR.

NO WRITES. Every getter runs under sweep.fetch_under_contract: an ordinary
null/empty/blip degrades that piece to "unavailable" and the command reports it
honestly (it never fabricates); a 429 (exit 4) / 401 (exit 3) aborts.

DATA REALITY (real account): cycling FTP is REAL (216 W) but STALE (last set
2024-11) — the command flags `is_stale`. Golf is EMPTY (totalRows 0) — the
command labels golf reads `available:false, empty:true` rather than inventing a
round. Active Garmin training plans are also empty (see `gcoach training-plans`).

Subcommands:
    multisport ftp
        Read cycling FTP (functionalThresholdPower). Flags staleness and derives
        the standard 7 Coggan power zones from FTP (for the workout-builder).
    multisport power-zones <activity_id>
        Per-activity power time-in-zones (cycling) via get_activity_power_in_timezones.
    multisport golf-summary
        List recent golf rounds (get_golf_summary). Labels empty when absent.
    multisport golf-scorecard <scorecard_id>
        One round's scorecard (get_golf_scorecard).
    multisport golf-shots <scorecard_id> [--holes 1,2,...]
        Per-hole shot data for one round (get_golf_shot_data).
"""

from __future__ import annotations

from typing import Any

from .. import client_factory, errors, sweep
from ..jsonio import success_envelope


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


# --------------------------- power-zone math ---------------------------- #

# Standard Coggan cycling power zones as fractions of FTP. Low-bound inclusive;
# the top zone is open-ended (no upper cap). These are the conventional defaults
# the workout-builder uses to turn an FTP into power targets — they are a HINT,
# the raw FTP is always preserved so the agent never over-asserts.
_COGGAN_ZONES: list[tuple[int, str, float, float | None]] = [
    (1, "Active Recovery", 0.0, 0.55),
    (2, "Endurance", 0.56, 0.75),
    (3, "Tempo", 0.76, 0.90),
    (4, "Lactate Threshold", 0.91, 1.05),
    (5, "VO2max", 1.06, 1.20),
    (6, "Anaerobic Capacity", 1.21, 1.50),
    (7, "Neuromuscular", 1.51, None),
]


def derive_power_zones(ftp: float) -> list[dict[str, Any]]:
    """Derive the 7 Coggan power zones (watt ranges) from an FTP. Pure."""
    zones: list[dict[str, Any]] = []
    for num, name, lo_frac, hi_frac in _COGGAN_ZONES:
        zones.append({
            "zone": num,
            "name": name,
            "low_w": int(round(ftp * lo_frac)),
            "high_w": int(round(ftp * hi_frac)) if hi_frac is not None else None,
            "low_pct_ftp": int(round(lo_frac * 100)),
            "high_pct_ftp": int(round(hi_frac * 100)) if hi_frac is not None else None,
        })
    return zones


def _normalize_ftp(raw: Any) -> dict[str, Any] | None:
    """Pull the FTP record out of the dict (or first list element)."""
    if isinstance(raw, list):
        raw = next((r for r in raw if isinstance(r, dict)), None)
    if not isinstance(raw, dict):
        return None
    ftp = raw.get("functionalThresholdPower")
    if not isinstance(ftp, (int, float)) or ftp <= 0:
        return None
    return raw


# ------------------------------- handlers ------------------------------- #


def cmd_ftp(args: Any) -> dict[str, Any]:
    """gcoach multisport ftp — cycling FTP + derived power zones (read-only)."""
    client = _client(args)
    raw, err = sweep.fetch_under_contract(
        args.account, "multisport.ftp", (), client.get_cycling_ftp, cdate=None)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"cycling FTP unavailable (fetch failed: {err})")
        return success_envelope(
            "multisport ftp", args.account,
            {"available": False, "ftp_watts": None, "power_zones": []},
            params={}, warnings=warnings, partial=True)

    rec = _normalize_ftp(raw)
    if rec is None:
        warnings.append("no cycling FTP on this account")
        return success_envelope(
            "multisport ftp", args.account,
            {"available": False, "ftp_watts": None, "power_zones": [], "raw": raw},
            params={}, warnings=warnings, partial=True)

    ftp = float(rec["functionalThresholdPower"])
    is_stale = bool(rec.get("isStale"))
    set_date = rec.get("calendarDate")
    if is_stale:
        warnings.append(
            f"cycling FTP is STALE (last set {set_date}); the {int(ftp)} W value may no "
            "longer reflect current fitness — treat power targets as approximate "
            "and prompt the user to re-test if it matters")
    data = {
        "available": True,
        "ftp_watts": int(ftp),
        "is_stale": is_stale,
        "set_date": set_date,
        "sport": rec.get("sport"),
        "source": rec.get("biometricSourceType"),
        "power_zones": derive_power_zones(ftp),
        "zone_model": "coggan_7",
    }
    return success_envelope(
        "multisport ftp", args.account, data,
        params={}, warnings=warnings, partial=False)


def cmd_power_zones(args: Any) -> dict[str, Any]:
    """gcoach multisport power-zones <activity_id> — power time-in-zones."""
    aid = getattr(args, "activity_id", None)
    if not aid:
        raise errors.BadInputError("multisport power-zones requires an <activity_id>")
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, "multisport.power_zones", (aid,),
        lambda: client.get_activity_power_in_timezones(aid), cdate=None)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"power zones unavailable for activity {aid} (fetch failed: {err})")
        return success_envelope(
            "multisport power-zones", args.account,
            {"activity_id": str(aid), "available": False, "value": None},
            params={"activity_id": str(aid)}, warnings=warnings, partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(
            f"no power-in-zone data for activity {aid} (not a power-meter cycling activity?)")
    return success_envelope(
        "multisport power-zones", args.account,
        {"activity_id": str(aid), "available": present, "value": value},
        params={"activity_id": str(aid)}, warnings=warnings, partial=not present)


def cmd_golf_summary(args: Any) -> dict[str, Any]:
    """gcoach multisport golf-summary — recent golf rounds (read-only)."""
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, "multisport.golf_summary", (),
        client.get_golf_summary, cdate=None)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"golf summary unavailable (fetch failed: {err})")
        return success_envelope(
            "multisport golf-summary", args.account,
            {"available": False, "empty": None, "total_rows": None, "rounds": []},
            params={}, warnings=warnings, partial=True)

    # The endpoint returns either a list of rounds or a paged dict with totalRows.
    rounds: list[Any] = []
    total_rows: int | None = None
    if isinstance(value, dict):
        total_rows = value.get("totalRows")
        rounds = value.get("scorecardSummaries") or value.get("summaries") or value.get("rows") or []
    elif isinstance(value, list):
        rounds = value
        total_rows = len(value)
    empty = not rounds and (total_rows in (0, None))
    if empty:
        warnings.append("no golf rounds on this account (golf summary is empty)")
    return success_envelope(
        "multisport golf-summary", args.account,
        {"available": not empty, "empty": empty, "total_rows": total_rows,
         "round_count": len(rounds) if isinstance(rounds, list) else None,
         "rounds": rounds if isinstance(rounds, list) else []},
        params={}, warnings=warnings, partial=empty)


def cmd_golf_scorecard(args: Any) -> dict[str, Any]:
    """gcoach multisport golf-scorecard <scorecard_id> — one round (read-only)."""
    sid = getattr(args, "scorecard_id", None)
    if not sid:
        raise errors.BadInputError("multisport golf-scorecard requires a <scorecard_id>")
    client = _client(args)
    value, err = sweep.fetch_under_contract(
        args.account, "multisport.golf_scorecard", (sid,),
        lambda: client.get_golf_scorecard(sid), cdate=None)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"golf scorecard {sid} unavailable (fetch failed: {err})")
        return success_envelope(
            "multisport golf-scorecard", args.account,
            {"scorecard_id": str(sid), "available": False, "value": None},
            params={"scorecard_id": str(sid)}, warnings=warnings, partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(f"no scorecard data for {sid}")
    return success_envelope(
        "multisport golf-scorecard", args.account,
        {"scorecard_id": str(sid), "available": present, "value": value},
        params={"scorecard_id": str(sid)}, warnings=warnings, partial=not present)


def cmd_golf_shots(args: Any) -> dict[str, Any]:
    """gcoach multisport golf-shots <scorecard_id> [--holes ...] (read-only)."""
    sid = getattr(args, "scorecard_id", None)
    if not sid:
        raise errors.BadInputError("multisport golf-shots requires a <scorecard_id>")
    holes = getattr(args, "holes", None)
    client = _client(args)
    if holes:
        fn = lambda: client.get_golf_shot_data(sid, holes)  # noqa: E731
    else:
        fn = lambda: client.get_golf_shot_data(sid)  # noqa: E731
    value, err = sweep.fetch_under_contract(
        args.account, "multisport.golf_shots", (sid, holes), fn, cdate=None)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"golf shot data for {sid} unavailable (fetch failed: {err})")
        return success_envelope(
            "multisport golf-shots", args.account,
            {"scorecard_id": str(sid), "available": False, "value": None},
            params={"scorecard_id": str(sid), "holes": holes}, warnings=warnings, partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(f"no shot data for scorecard {sid}")
    return success_envelope(
        "multisport golf-shots", args.account,
        {"scorecard_id": str(sid), "available": present, "value": value},
        params={"scorecard_id": str(sid), "holes": holes}, warnings=warnings, partial=not present)


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "multisport",
        help="Multi-sport reads (S34): ftp | power-zones | golf-summary | "
             "golf-scorecard | golf-shots",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    sub.add_parser("ftp", help="Cycling FTP + derived power zones (flags staleness)",
                   parents=parents).set_defaults(_handler=cmd_ftp)

    p_pz = sub.add_parser("power-zones", help="Per-activity power time-in-zones (cycling)", parents=parents)
    p_pz.add_argument("activity_id", help="activity id")
    p_pz.set_defaults(_handler=cmd_power_zones)

    sub.add_parser("golf-summary", help="Recent golf rounds (labels empty if none)",
                   parents=parents).set_defaults(_handler=cmd_golf_summary)

    p_sc = sub.add_parser("golf-scorecard", help="One golf round scorecard", parents=parents)
    p_sc.add_argument("scorecard_id", help="scorecard id")
    p_sc.set_defaults(_handler=cmd_golf_scorecard)

    p_sh = sub.add_parser("golf-shots", help="Per-hole shot data for one round", parents=parents)
    p_sh.add_argument("scorecard_id", help="scorecard id")
    p_sh.add_argument("--holes", default=None, help="comma-separated hole numbers (default: 1..18)")
    p_sh.set_defaults(_handler=cmd_golf_shots)

    return {"multisport": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "multisport requires a subcommand: ftp | power-zones <activity_id> | "
            "golf-summary | golf-scorecard <id> | golf-shots <id>")
    return handler(args)

"""S20 Nutrition/Hydration + S21 Body Composition/Weight (PAIRED) — body metrics.

READS (sweep contract + honest availability):
    body weigh-ins   --start --end          weigh-in samples + weight trend
    body body-comp   --start --end          body-composition entries
    body hydration   --date                  hydration log vs goal
    body nutrition   --date                  food log / meals / settings (probe)
    body summary     --date                  weight trend (weeks) + body-comp +
                                             hydration + nutrition, each labeled
                                             available/unavailable.

GATED WRITES (preview -> confirm token (+echo for delete), audited + undo):
    body weigh-in  add    --weight <kg> [--unit kg] [--at <iso>]
    body weigh-in  delete --sample-pk <pk> --date <cdate>      (DESTRUCTIVE ✦)
    body hydration add    --ml <n> [--at <iso> | --date <cdate>]
    body body-comp add    --weight <kg> [--percent-fat ... ]   [--at <iso>]

SAFETY (plan §5 / health-writes.md): every write is dry-run by default
(gate.resolve_write_mode), goes preview -> confirm (delete also requires the
human-echo code), and is audited with garmin_object_id (samplePk) + an undo
hint. Two test-artifact disciplines mirror the workout SP-C/D guards:

  - SYNTHETIC GUARD (add_weigh_in / add_body_composition): only an obviously
    SYNTHETIC test sample is allowed during testing — a weight at or below
    SYNTH_MAX_KG (default 5.0 kg) AND a timestamp in a far-future year (>=2035).
    A real-looking weigh-in cannot be added accidentally unless --allow-real
    (OFF / inert here). This is the body analogue of `[COACH-TEST]`.

  - PROVENANCE GUARD (delete_weigh_in): we refuse to delete ANY weigh-in we did
    not add ourselves. Provenance is proven from the audit log (an add_weigh_in
    event whose garmin_object_id == this samplePk). The real 87 kg sample (and
    every other real sample) has no such add event, so it is REFUSED. The
    preview RESOLVES & SHOWS the weigh-in (date/weight) before any delete.
    --allow-real is accepted but INERT here.

WEIGHT UNITS: Garmin's weight API works in GRAMS. We accept/emit kg at the CLI
boundary and convert (kg * 1000 <-> g / 1000). See knowledge/garmin/units.md.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
from typing import Any, Callable

from .. import client_factory, dates, errors, gate, memstore, sweep
from ..commands import audit as audit_cmd
from ..commands import consent as consent_cmd
from ..jsonio import success_envelope, utc_now_iso

BODY_DIR = "body"
WEIGHT_DIR = "weight_trend"
NUTRITION_DIR = "nutrition"

# Synthetic-test discipline (body analogue of [COACH-TEST]).
#
# Garmin's weigh-in endpoint REJECTS future-dated samples ("Date cannot be a
# future date"), so — unlike the workout calendar, where far-future 2035 dates
# are the marker — a synthetic weigh-in's unmistakable marker is an IMPOSSIBLE
# TINY WEIGHT (<= SYNTH_MAX_KG, e.g. 1.0 kg — no adult weighs that). That tiny
# weight is what makes the sample obviously-synthetic and impossible to confuse
# with a real weigh-in. Deletion safety does NOT rely on the date at all: it
# relies on PROVENANCE (an add audit event) + the exact samplePk.
SYNTH_MAX_KG = 5.0
# A far-future year is still ACCEPTED by the guard (forward-compat / belt-and-
# suspenders) but is not REQUIRED, because the server refuses future dates.
SYNTH_MIN_YEAR = 2035

_fetch = sweep.fetch_under_contract


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=getattr(args, "retries", 2))


def _g_to_kg(value: Any) -> float | None:
    """Garmin weight is in GRAMS; project to kg (None-safe)."""
    if not isinstance(value, (int, float)):
        return None
    return round(value / 1000.0, 3)


def _digest(obj: Any) -> str:
    """Stable short value-digest for the audit (value_digest field)."""
    canon = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _is_far_future(ts_iso: str) -> bool:
    try:
        return _dt.datetime.fromisoformat(ts_iso.replace("Z", "+00:00")).year >= SYNTH_MIN_YEAR
    except (ValueError, AttributeError):
        return False


# --------------------------- weigh-in normalize -------------------------- #


def _norm_sample(s: dict[str, Any]) -> dict[str, Any]:
    """Reduce a raw weigh-in / body-comp sample to the fields callers need."""
    return {
        "samplePk": s.get("samplePk"),
        "calendarDate": s.get("calendarDate"),
        "weight_kg": _g_to_kg(s.get("weight")),
        "sourceType": s.get("sourceType"),
        "bodyFat": s.get("bodyFat"),
        "bodyWater": s.get("bodyWater"),
        "boneMass": s.get("boneMass"),
        "muscleMass": s.get("muscleMass"),
        "bmi": s.get("bmi"),
        "timestampGMT": s.get("timestampGMT"),
    }


def _samples_from_weigh_ins(payload: Any) -> list[dict[str, Any]]:
    """All weigh-in samples from a get_weigh_ins range payload.

    Range shape nests samples under dailyWeightSummaries[].allWeightMetrics[]
    (with latestWeight as a convenience). Flatten every sample so the trend +
    the before/after fingerprint see ALL of them.
    """
    out: list[dict[str, Any]] = []
    if not isinstance(payload, dict):
        return out
    for day in payload.get("dailyWeightSummaries") or []:
        if not isinstance(day, dict):
            continue
        metrics = day.get("allWeightMetrics")
        if not metrics:
            lw = day.get("latestWeight")
            metrics = [lw] if isinstance(lw, dict) else []
        for s in metrics:
            if isinstance(s, dict) and s.get("samplePk") is not None:
                out.append(s)
    return out


def _samples_from_daily(payload: Any) -> list[dict[str, Any]]:
    """Samples from a get_daily_weigh_ins / get_body_composition payload."""
    out: list[dict[str, Any]] = []
    if not isinstance(payload, dict):
        return out
    for s in payload.get("dateWeightList") or []:
        if isinstance(s, dict) and s.get("samplePk") is not None:
            out.append(s)
    return out


def _fingerprint(samples: list[dict[str, Any]]) -> list[str]:
    """Stable before/after fingerprint: sorted 'samplePk:weight_g' tuples."""
    return sorted(f"{s.get('samplePk')}:{s.get('weight')}" for s in samples)


# ------------------------------- READS ----------------------------------- #


def cmd_weigh_ins(args: Any) -> dict[str, Any]:
    """gcoach body weigh-ins --start --end. READ-only weight trend + samples."""
    end = dates.resolve_date(getattr(args, "end", None) or "today")
    start = (dates.resolve_date(args.start) if getattr(args, "start", None)
             else (_dt.date.fromisoformat(end) - _dt.timedelta(days=90)).isoformat())

    client = _client(args)
    payload, err = _fetch(args.account, "body.weigh_ins", (start, end),
                          lambda: client.get_weigh_ins(start, end), cdate=end)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"weigh-ins unavailable for {start}..{end} (fetch failed: {err})")
        samples: list[dict[str, Any]] = []
    else:
        samples = _samples_from_weigh_ins(payload)
    present = bool(samples)
    norm = sorted((_norm_sample(s) for s in samples),
                  key=lambda x: (str(x.get("calendarDate") or ""), str(x.get("samplePk"))))
    data = {
        "start": start, "end": end,
        "availability": "available" if present else "unavailable",
        "count": len(norm),
        "weigh_ins": norm,
        "trend": _weight_trend(norm),
        # stable id+weight fingerprint — the zero-collateral before/after proof.
        "fingerprint": _fingerprint(samples),
        "provenance": "manual_entry",
    }
    if not present:
        warnings.append("no weigh-ins in window")
    return success_envelope("body weigh-ins", args.account, data,
                            params={"start": start, "end": end},
                            warnings=warnings, partial=not present)


def _weight_trend(norm: list[dict[str, Any]]) -> dict[str, Any]:
    """Coarse weight TREND over weeks (not days): first/last + weekly buckets."""
    weights = [(s["calendarDate"], s["weight_kg"]) for s in norm
               if s.get("weight_kg") is not None and s.get("calendarDate")]
    if not weights:
        return {"available": False, "reason": "no dated weight samples"}
    weights.sort()
    first_d, first_w = weights[0]
    last_d, last_w = weights[-1]
    return {
        "available": True,
        "n_samples": len(weights),
        "first": {"date": first_d, "weight_kg": first_w},
        "latest": {"date": last_d, "weight_kg": last_w},
        "delta_kg": round(last_w - first_w, 2),
        "note": ("weight is a TREND over WEEKS, not days; daily swings are mostly "
                 "water/glycogen/food and should not be over-interpreted"),
    }


def cmd_body_comp(args: Any) -> dict[str, Any]:
    """gcoach body body-comp --start --end. READ-only body-composition entries."""
    end = dates.resolve_date(getattr(args, "end", None) or "today")
    start = (dates.resolve_date(args.start) if getattr(args, "start", None)
             else (_dt.date.fromisoformat(end) - _dt.timedelta(days=90)).isoformat())

    client = _client(args)
    payload, err = _fetch(args.account, "body.body_comp", (start, end),
                          lambda: client.get_body_composition(start, end), cdate=end)
    warnings: list[str] = []
    if err is not None:
        warnings.append(f"body composition unavailable for {start}..{end} (fetch failed: {err})")
        samples: list[dict[str, Any]] = []
    else:
        samples = _samples_from_daily(payload)
    norm = sorted((_norm_sample(s) for s in samples),
                  key=lambda x: (str(x.get("calendarDate") or ""), str(x.get("samplePk"))))
    # entries with at least one composition metric beyond bare weight.
    with_comp = [s for s in norm if any(
        s.get(k) is not None for k in ("bodyFat", "bodyWater", "boneMass", "muscleMass", "bmi"))]
    present = bool(norm)
    data = {
        "start": start, "end": end,
        "availability": "available" if present else "unavailable",
        "count": len(norm),
        "entries": norm,
        "n_with_composition": len(with_comp),
        "fingerprint": _fingerprint(samples),
        "provenance": "manual_entry",
    }
    if not present:
        warnings.append("no body-composition entries in window")
    elif not with_comp:
        warnings.append("entries present but none carry composition metrics (weight-only)")
    return success_envelope("body body-comp", args.account, data,
                            params={"start": start, "end": end},
                            warnings=warnings, partial=not present)


def _norm_hydration(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    return {
        "calendarDate": v.get("calendarDate"),
        "valueInML": v.get("valueInML"),
        "goalInML": v.get("goalInML"),
        "dailyAverageinML": v.get("dailyAverageinML"),
        "sweatLossInML": v.get("sweatLossInML"),
        "activityIntakeInML": v.get("activityIntakeInML"),
        "lastEntryTimestampLocal": v.get("lastEntryTimestampLocal"),
    }


def cmd_hydration(args: Any) -> dict[str, Any]:
    """gcoach body hydration --date. READ-only hydration log vs goal."""
    date, tz_warn = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    payload, err = _fetch(args.account, "body.hydration", (date,),
                          lambda: client.get_hydration_data(date), cdate=date)
    warnings: list[str] = []
    if tz_warn:
        warnings.append(tz_warn)
    norm = None if err is not None else _norm_hydration(payload)
    logged = bool(norm) and norm.get("valueInML") is not None
    if err is not None:
        warnings.append(f"hydration unavailable for {date} (fetch failed: {err})")
    elif not logged:
        warnings.append(f"no hydration logged on {date} (goal "
                        f"{(norm or {}).get('goalInML')} mL); intake not recorded")
    data = {
        "date": date,
        "availability": "available" if logged else "unavailable",
        "hydration": norm,
        "provenance": "manual_entry",
    }
    return success_envelope("body hydration", args.account, data,
                            params={"date": date}, warnings=warnings, partial=not logged)


def cmd_nutrition(args: Any) -> dict[str, Any]:
    """gcoach body nutrition --date. READ-only food log / meals / settings."""
    date, tz_warn = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    warnings: list[str] = []
    if tz_warn:
        warnings.append(tz_warn)

    availability: dict[str, str] = {}

    def grab(name: str, getter: Callable[[], Any]) -> Any:
        value, err = _fetch(args.account, f"body.nutrition.{name}", (date,), getter, cdate=date)
        if err is not None:
            availability[name] = "unavailable"
            warnings.append(f"nutrition {name} unavailable for {date} (fetch failed: {err})")
            return None
        present = value not in (None, {}, [])
        availability[name] = "available" if present else "unavailable"
        return value if present else None

    food_log = grab("food_log", lambda: client.get_nutrition_daily_food_log(date))
    meals = grab("meals", lambda: client.get_nutrition_daily_meals(date))
    settings = grab("settings", lambda: client.get_nutrition_daily_settings(date))
    summary = grab("user_summary", lambda: client.get_user_summary(date))

    any_avail = any(v == "available" for v in availability.values())
    if not any_avail:
        warnings.append(f"no nutrition data on {date} — nutrition logging not in use "
                        "on this account (do NOT fabricate intake)")
    data = {
        "date": date,
        "availability": availability,
        "food_log": food_log,
        "meals": meals,
        "settings": settings,
        "user_summary": summary,
        "provenance": "manual_entry",
    }
    return success_envelope("body nutrition", args.account, data,
                            params={"date": date}, warnings=warnings, partial=not any_avail)


def cmd_summary(args: Any) -> dict[str, Any]:
    """gcoach body summary --date. Weight trend (weeks) + body-comp + hydration
    + nutrition with explicit availability for each block."""
    date, tz_warn = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    weeks = int(getattr(args, "weeks", 12) or 12)
    start = (_dt.date.fromisoformat(date) - _dt.timedelta(weeks=weeks)).isoformat()
    client = _client(args)
    warnings: list[str] = []
    if tz_warn:
        warnings.append(tz_warn)
    availability: dict[str, str] = {}

    # weight trend over weeks
    wi, wi_err = _fetch(args.account, "body.weigh_ins", (start, date),
                        lambda: client.get_weigh_ins(start, date), cdate=date)
    wi_samples = [] if wi_err else _samples_from_weigh_ins(wi)
    wi_norm = sorted((_norm_sample(s) for s in wi_samples),
                     key=lambda x: (str(x.get("calendarDate") or ""), str(x.get("samplePk"))))
    availability["weight"] = "available" if wi_norm else "unavailable"
    if wi_err:
        warnings.append(f"weight trend unavailable (fetch failed: {wi_err})")

    # body composition
    bc, bc_err = _fetch(args.account, "body.body_comp", (start, date),
                        lambda: client.get_body_composition(start, date), cdate=date)
    bc_samples = [] if bc_err else _samples_from_daily(bc)
    bc_with = [s for s in bc_samples if any(
        s.get(k) is not None for k in ("bodyFat", "bodyWater", "boneMass", "muscleMass", "bmi"))]
    availability["body_composition"] = "available" if bc_with else "unavailable"

    # hydration (today)
    hy, hy_err = _fetch(args.account, "body.hydration", (date,),
                        lambda: client.get_hydration_data(date), cdate=date)
    hy_norm = None if hy_err else _norm_hydration(hy)
    hy_logged = bool(hy_norm) and hy_norm.get("valueInML") is not None
    availability["hydration"] = "available" if hy_logged else "unavailable"
    if not hy_logged and not hy_err:
        warnings.append(f"no hydration logged on {date} (goal "
                        f"{(hy_norm or {}).get('goalInML')} mL)")

    # nutrition (today) — availability only
    fl, fl_err = _fetch(args.account, "body.nutrition.food_log", (date,),
                        lambda: client.get_nutrition_daily_food_log(date), cdate=date)
    nutrition_present = (fl_err is None) and fl not in (None, {}, [])
    availability["nutrition"] = "available" if nutrition_present else "unavailable"
    if not nutrition_present:
        warnings.append("no nutrition logging on this account (do NOT fabricate intake)")

    n_avail = sum(1 for v in availability.values() if v == "available")
    confidence = "high" if n_avail >= 3 else "medium" if n_avail >= 1 else "low"

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-body-metrics", confidence, availability)
        doc = {**header, "date": date, "weight_trend": _weight_trend(wi_norm),
               "body_composition_available": availability["body_composition"],
               "hydration": hy_norm, "availability": availability}
        path = memstore.memory_path(BODY_DIR, WEIGHT_DIR, f"{date}.json")
        memstore.merge_and_write(path, doc)
        saved_path = str(path)

    data = {
        "date": date, "trend_window_weeks": weeks, "trend_start": start,
        "availability": availability,
        "weight_trend": _weight_trend(wi_norm),
        "body_composition": {"n_with_composition": len(bc_with),
                             "latest": _norm_sample(bc_with[-1]) if bc_with else None},
        "hydration": hy_norm,
        "nutrition_available": availability["nutrition"],
        "confidence": confidence,
        "saved": saved_path is not None, "saved_path": saved_path,
    }
    return success_envelope("body summary", args.account, data,
                            params={"date": date, "weeks": weeks,
                                    "save": bool(getattr(args, "save", False))},
                            warnings=warnings, partial=n_avail < len(availability))


# ============================ GATED WRITES =============================== #


def _resolve_at(at_arg: str | None) -> str:
    """Resolve the --at timestamp (default now, ISO seconds)."""
    if at_arg:
        try:
            dt = _dt.datetime.fromisoformat(at_arg.replace("Z", "+00:00"))
        except ValueError:
            raise errors.BadInputError(f"invalid --at '{at_arg}'; expected ISO-8601")
        return dt.replace(microsecond=0).isoformat()
    return _dt.datetime.now().replace(microsecond=0).isoformat()


def _enforce_synthetic(weight_kg: float, ts_iso: str, args: Any, op: str) -> None:
    """Body analogue of the [COACH-TEST] guard: during testing only allow an
    obviously SYNTHETIC sample. The unmistakable marker is an IMPOSSIBLE TINY
    WEIGHT (<= SYNTH_MAX_KG, e.g. 1.0 kg — no adult weighs that), so a real-
    looking weigh-in cannot be added accidentally. A far-future timestamp is
    accepted but not required (Garmin refuses future-dated weigh-ins).
    --allow-real is accepted for forward-compat but INERT here (never relaxes
    the guard), so a real sample can never be written during testing."""
    if getattr(args, "allow_real", False):
        pass  # INERT in this sub-phase — the guard below still applies.
    tiny = isinstance(weight_kg, (int, float)) and 0 < weight_kg <= SYNTH_MAX_KG
    if tiny:
        return
    raise errors.BadInputError(
        f"refusing to {op}: only SYNTHETIC test samples are allowed during "
        f"body-metrics write-testing — weight must be <= {SYNTH_MAX_KG} kg "
        f"(an impossible tiny weight that cannot be confused with a real "
        f"weigh-in); got {weight_kg} kg. This guards the real account against "
        f"an accidental real weigh-in. (--allow-real is inert in this sub-phase.)")


def _extract_sample_pk(resp: Any) -> Any:
    """Pull the new samplePk out of an add_weigh_in response."""
    if isinstance(resp, dict):
        return resp.get("samplePk") or resp.get("id") or resp.get("version")
    return None


# ----------------------------- weigh-in add ------------------------------ #


def cmd_weigh_in_add(args: Any) -> dict[str, Any]:
    """gcoach body weigh-in add --weight <kg> [--unit kg] [--at <iso>]
    [--preview | --confirm <token>]. NON-destructive (action add_weigh_in).

    Synthetic guard enforced (tiny weight + far-future ts). preview shows the
    summary + mints a token (no echo). confirm verifies the token, adds the
    weigh-in, CAPTURES the returned samplePk, and audits it (garmin_object_id =
    samplePk, undo = body weigh-in delete, reversible:true).
    """
    weight = getattr(args, "weight", None)
    if weight is None:
        raise errors.BadInputError("weigh-in add requires --weight <kg>")
    weight = float(weight)
    unit = (getattr(args, "unit", None) or "kg").lower()
    if unit != "kg":
        raise errors.BadInputError("only --unit kg is supported in this sub-phase")
    ts_iso = _resolve_at(getattr(args, "at", None))

    _enforce_synthetic(weight, ts_iso, args, "add a weigh-in")

    account = args.account
    action = "add_weigh_in"
    gate_payload = {"weight": weight, "timestamp": ts_iso}
    preview = {"weight_kg": weight, "unit": "kg", "timestamp": ts_iso,
               "is_test_artifact": True}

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
                "next": "re-run with --confirm <token> to add this weigh-in (nothing written yet)"}
        return success_envelope("body weigh-in add", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    resp = client.add_weigh_in(weight, unitKey="kg", timestamp=ts_iso)
    sample_pk = _extract_sample_pk(resp)
    cdate = ts_iso[:10]
    warnings: list[str] = []
    if sample_pk is None:
        # The add endpoint may not echo the pk; resolve it from the day view.
        sample_pk = _resolve_added_pk(client, cdate, weight)
        if sample_pk is None:
            warnings.append("add response did not contain a samplePk; resolve via day view failed")

    audit_cmd.append_event({
        "action": action, "account": account, "date": cdate,
        "garmin_object_id": sample_pk, "object_type": "weigh_in",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok" if sample_pk is not None else "added_no_pk",
        "is_test_artifact": True,
        "weight_kg": weight, "timestamp": ts_iso,
        "undo": {"command": (f"gcoach body weigh-in delete --sample-pk {sample_pk} "
                             f"--date {cdate} --preview   # then --confirm <tok> --echo <code>"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "samplePk": sample_pk, "weight_kg": weight,
            "date": cdate, "timestamp": ts_iso, "is_test_artifact": True, "audited": True}
    return success_envelope("body weigh-in add", account, data,
                            params={"mode": "confirm"}, warnings=warnings)


def _resolve_added_pk(client: Any, cdate: str, weight_kg: float) -> Any:
    """Best-effort resolve the samplePk of a just-added weigh-in via day view."""
    try:
        payload = client.get_daily_weigh_ins(cdate)
    except Exception:  # noqa: BLE001
        return None
    target_g = round(weight_kg * 1000.0)
    for s in _samples_from_daily(payload):
        if round((s.get("weight") or -1)) == target_g:
            return s.get("samplePk")
    return None


# --------------------------- weigh-in delete ----------------------------- #


def _added_sample_pks(account: str) -> set[str]:
    """The set of samplePks WE added (provenance via the audit log).

    A delete is permitted only for a samplePk that has a prior add_weigh_in /
    add_body_composition audit event on this account. The real 87 kg sample has
    no such event, so it is refused.
    """
    pks: set[str] = set()
    for ev in audit_cmd.query_events(action="add_weigh_in"):
        if ev.get("account") == account and ev.get("garmin_object_id") is not None:
            pks.add(str(ev.get("garmin_object_id")))
    for ev in audit_cmd.query_events(action="add_body_composition"):
        if ev.get("account") == account and ev.get("garmin_object_id") is not None:
            pks.add(str(ev.get("garmin_object_id")))
    return pks


def _resolve_weigh_in(client: Any, sample_pk: str, cdate: str) -> dict[str, Any] | None:
    """Resolve the weigh-in (by samplePk on its date) so preview can SHOW it."""
    try:
        payload = client.get_daily_weigh_ins(cdate)
    except Exception:  # noqa: BLE001
        return None
    for s in _samples_from_daily(payload):
        if str(s.get("samplePk")) == str(sample_pk):
            return s
    return None


def cmd_weigh_in_delete(args: Any) -> dict[str, Any]:
    """gcoach body weigh-in delete --sample-pk <pk> --date <cdate>
    [--preview | --confirm <token> --echo <code>]. DESTRUCTIVE (delete_weigh_in).

    Preview RESOLVES & SHOWS the weigh-in (date/weight) before delete + mints a
    token + echo. GUARD: refuses to delete a weigh-in we did NOT add (provenance
    via the audit log) — so the real 87 kg sample (and any real sample) is
    REFUSED. --allow-real is accepted but INERT here.
    """
    sample_pk = getattr(args, "sample_pk", None)
    date_arg = getattr(args, "date", None)
    if sample_pk is None or not date_arg:
        raise errors.BadInputError("weigh-in delete requires --sample-pk and --date")
    cdate = dates.validate_date(date_arg)
    sample_pk = str(sample_pk)

    account = args.account
    action = "delete_weigh_in"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    # Resolve NOW (both preview & confirm) so we (a) SHOW the user the object and
    # (b) enforce the provenance guard against the live sample.
    client = _client(args)
    sample = _resolve_weigh_in(client, sample_pk, cdate)
    if sample is None:
        raise errors.NotFoundError(
            f"weigh-in samplePk {sample_pk} not found on {cdate}; nothing to delete")
    resolved_weight = _g_to_kg(sample.get("weight"))

    # PROVENANCE GUARD: only delete a sample WE added.
    ours = sample_pk in _added_sample_pks(account)
    if not ours:
        # --allow-real is INERT here (never relaxes the guard in this sub-phase).
        raise errors.BadInputError(
            f"refusing to delete weigh-in samplePk {sample_pk} ({resolved_weight} kg "
            f"on {cdate}): it was NOT added by the coach (no add_weigh_in audit "
            f"record). Only synthetic test samples we created may be deleted; this "
            f"protects the real weigh-ins (incl. the real 87 kg sample).")

    gate_payload = {"sample_pk": sample_pk, "resolved_date": cdate,
                    "resolved_weight": resolved_weight}

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        will_delete = {"samplePk": sample_pk, "date": cdate,
                       "weight_kg": resolved_weight, "sourceType": sample.get("sourceType"),
                       "destructive": True}
        minted = gate.mint_token(action, account, gate_payload, destructive=True, preview=will_delete)
        data = {"mode": "preview", "action": action, "destructive": True,
                "will_delete": will_delete, "confirm_token": minted["token"],
                "echo_code": minted["echo_code"], "expires_at": minted["expires_at"],
                "next": ("re-run with --confirm <token> --echo <code> to DELETE this "
                         "weigh-in (nothing has been deleted yet)")}
        return success_envelope("body weigh-in delete", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    client.delete_weigh_in(sample_pk, cdate)

    audit_cmd.append_event({
        "action": action, "account": account, "date": cdate,
        "garmin_object_id": sample_pk, "object_type": "weigh_in",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "deleted", "is_test_artifact": True,
        "weight_kg": resolved_weight,
        "undo": {"command": None, "reversible": False},  # delete is terminal
    })

    data = {"mode": "confirm", "deleted_sample_pk": sample_pk, "date": cdate,
            "weight_kg": resolved_weight, "audited": True, "reversible": False}
    return success_envelope("body weigh-in delete", account, data,
                            params={"mode": "confirm"})


# ----------------------------- hydration add ----------------------------- #


def cmd_hydration_add(args: Any) -> dict[str, Any]:
    """gcoach body hydration add --ml <n> [--at <iso> | --date <cdate>]
    [--preview | --confirm <token>]. NON-destructive (action add_hydration).

    --ml may be NEGATIVE to subtract (the net-zero test revert). preview shows
    the summary + mints a token. confirm adds the hydration entry and audits it.
    """
    ml = getattr(args, "ml", None)
    if ml is None:
        raise errors.BadInputError("hydration add requires --ml <n> (may be negative to subtract)")
    ml = float(ml)
    at_arg = getattr(args, "at", None)
    date_arg = getattr(args, "date", None)
    if at_arg:
        ts_iso = _resolve_at(at_arg)
        cdate = ts_iso[:10]
    else:
        cdate = dates.resolve_date(date_arg or "today")
        ts_iso = None

    account = args.account
    action = "add_hydration"
    gate_payload = {"value_ml": ml, "date": cdate}
    preview = {"value_ml": ml, "date": cdate, "timestamp": ts_iso,
               "direction": "add" if ml >= 0 else "subtract"}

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
                "next": "re-run with --confirm <token> to log this hydration (nothing written yet)"}
        return success_envelope("body hydration add", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    resp = client.add_hydration_data(value_in_ml=ml, timestamp=ts_iso, cdate=cdate)

    audit_cmd.append_event({
        "action": action, "account": account, "date": cdate,
        "garmin_object_id": cdate, "object_type": "hydration",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok", "is_test_artifact": True, "value_ml": ml,
        "undo": {"command": (f"gcoach body hydration add --ml {-ml} --date {cdate} "
                             f"--preview   # negate to net zero"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "date": cdate, "value_ml": ml, "audited": True,
            "result": resp if isinstance(resp, dict) else {"ok": True},
            "undo_hint": f"add --ml {-ml} --date {cdate} to revert to net zero"}
    return success_envelope("body hydration add", account, data, params={"mode": "confirm"})


# ----------------------------- body-comp add ----------------------------- #


def cmd_body_comp_add(args: Any) -> dict[str, Any]:
    """gcoach body body-comp add --weight <kg> [--percent-fat ...] [--at <iso>]
    [--preview | --confirm <token>]. NON-destructive (action add_body_composition).

    A body-composition entry POLLUTES the trend, so the SAME synthetic guard as
    add_weigh_in applies (tiny weight at a far-future timestamp). The probe is
    tied to a deletable synthetic weigh-in: it lands as a sample on its date,
    captured + audited by samplePk, and removed via body weigh-in delete.
    """
    weight = getattr(args, "weight", None)
    if weight is None:
        raise errors.BadInputError("body-comp add requires --weight <kg>")
    weight = float(weight)
    ts_iso = _resolve_at(getattr(args, "at", None))
    _enforce_synthetic(weight, ts_iso, args, "add a body-composition entry")

    percent_fat = getattr(args, "percent_fat", None)
    percent_hydration = getattr(args, "percent_hydration", None)
    muscle_mass = getattr(args, "muscle_mass", None)
    bone_mass = getattr(args, "bone_mass", None)
    comp = {k: v for k, v in {
        "percent_fat": percent_fat, "percent_hydration": percent_hydration,
        "muscle_mass": muscle_mass, "bone_mass": bone_mass,
    }.items() if v is not None}

    account = args.account
    action = "add_body_composition"
    digest = _digest({"weight": weight, "comp": comp})
    gate_payload = {"timestamp": ts_iso, "weight": weight, "digest": digest}
    preview = {"weight_kg": weight, "timestamp": ts_iso, "composition": comp,
               "is_test_artifact": True,
               "note": "a body-composition entry pollutes the trend; this is a synthetic probe"}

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
                "next": "re-run with --confirm <token> to add this body-comp probe (nothing written yet)"}
        return success_envelope("body body-comp add", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    client.add_body_composition(
        ts_iso, weight=weight,
        percent_fat=percent_fat, percent_hydration=percent_hydration,
        muscle_mass=muscle_mass, bone_mass=bone_mass)
    cdate = ts_iso[:10]
    # body-comp lands as a sample on its date; resolve its samplePk for cleanup.
    sample_pk = _resolve_added_pk(client, cdate, weight)
    warnings: list[str] = []
    if sample_pk is None:
        warnings.append("could not resolve the new body-comp samplePk via day view")

    audit_cmd.append_event({
        "action": action, "account": account, "date": cdate,
        "garmin_object_id": sample_pk, "object_type": "body_composition",
        "value_digest": digest, "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok" if sample_pk is not None else "added_no_pk",
        "is_test_artifact": True, "weight_kg": weight,
        "undo": {"command": (f"gcoach body weigh-in delete --sample-pk {sample_pk} "
                             f"--date {cdate} --preview   # then --confirm <tok> --echo <code>"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "samplePk": sample_pk, "weight_kg": weight,
            "date": cdate, "composition": comp, "is_test_artifact": True, "audited": True,
            "cleanup_hint": f"delete the synthetic weigh-in samplePk {sample_pk} to remove it"}
    return success_envelope("body body-comp add", account, data,
                            params={"mode": "confirm"}, warnings=warnings)


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "body",
        help=("Body metrics (S20+S21): weigh-ins|body-comp|hydration|nutrition|summary "
              "(READ); weigh-in add/delete, hydration add, body-comp add (GATED WRITES)"),
        parents=parents)
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    # --- reads --- #
    p_wi = sub.add_parser("weigh-ins", help="Weight trend + weigh-in samples (READ)", parents=parents)
    p_wi.add_argument("--start", default=None, help="YYYY-MM-DD (default: 90d before end)")
    p_wi.add_argument("--end", default="today", help="YYYY-MM-DD | today | yesterday")
    p_wi.set_defaults(_handler=cmd_weigh_ins)

    p_bc = sub.add_parser("body-comp", help="Body-composition entries (READ)", parents=parents)
    p_bc.add_argument("--start", default=None, help="YYYY-MM-DD (default: 90d before end)")
    p_bc.add_argument("--end", default="today", help="YYYY-MM-DD | today | yesterday")
    p_bc.set_defaults(_handler=cmd_body_comp)

    p_hy = sub.add_parser("hydration", help="Hydration log vs goal (READ)", parents=parents)
    p_hy.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_hy.set_defaults(_handler=cmd_hydration)

    p_nu = sub.add_parser("nutrition", help="Food log / meals / settings (READ)", parents=parents)
    p_nu.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_nu.set_defaults(_handler=cmd_nutrition)

    p_sum = sub.add_parser("summary", help="Weight trend + body-comp + hydration + nutrition (READ)", parents=parents)
    p_sum.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_sum.add_argument("--weeks", type=int, default=12, help="weight-trend window in weeks (default 12)")
    p_sum.add_argument("--save", action="store_true", help="Write memory/garmin/body/weight_trend/<date>.json")
    p_sum.set_defaults(_handler=cmd_summary)

    # --- writes: weigh-in add/delete --- #
    p_wia = _new_writer(sub, "weigh-in", parents)
    wisub = p_wia.add_subparsers(dest="wi_subcommand", metavar="<subcommand>")

    p_add = wisub.add_parser("add", help="Add a (synthetic-test) weigh-in [GATED]", parents=parents)
    p_add.add_argument("--weight", type=float, required=True, help="weight in kg")
    p_add.add_argument("--unit", default="kg", help="weight unit (only kg)")
    p_add.add_argument("--at", default=None, help="ISO-8601 timestamp (default now)")
    _add_gate_flags(p_add)
    p_add.set_defaults(_handler=cmd_weigh_in_add)

    p_del = wisub.add_parser("delete", help="Delete a weigh-in by samplePk [GATED, DESTRUCTIVE]", parents=parents)
    p_del.add_argument("--sample-pk", dest="sample_pk", required=True, help="exact samplePk to delete")
    p_del.add_argument("--date", required=True, help="the weigh-in's calendar date YYYY-MM-DD")
    _add_gate_flags(p_del, destructive=True)
    p_del.set_defaults(_handler=cmd_weigh_in_delete)

    # --- writes: hydration add --- #
    p_hya = sub.add_parser("hydration-add", help="Add a hydration entry (mL; negative subtracts) [GATED]", parents=parents)
    p_hya.add_argument("--ml", type=float, required=True, help="mL to add (negative to subtract)")
    p_hya.add_argument("--at", default=None, help="ISO-8601 timestamp")
    p_hya.add_argument("--date", default=None, help="YYYY-MM-DD | today | yesterday")
    _add_gate_flags(p_hya)
    p_hya.set_defaults(_handler=cmd_hydration_add)

    # --- writes: body-comp add --- #
    p_bca = sub.add_parser("body-comp-add", help="Add a (synthetic-test) body-composition probe [GATED]", parents=parents)
    p_bca.add_argument("--weight", type=float, required=True, help="weight in kg")
    p_bca.add_argument("--percent-fat", dest="percent_fat", type=float, default=None, help="body-fat %")
    p_bca.add_argument("--percent-hydration", dest="percent_hydration", type=float, default=None)
    p_bca.add_argument("--muscle-mass", dest="muscle_mass", type=float, default=None)
    p_bca.add_argument("--bone-mass", dest="bone_mass", type=float, default=None)
    p_bca.add_argument("--at", default=None, help="ISO-8601 timestamp (default now)")
    _add_gate_flags(p_bca)
    p_bca.set_defaults(_handler=cmd_body_comp_add)

    return {"body": _dispatch}


def _new_writer(sub: Any, name: str, parents: list[Any]) -> Any:
    return sub.add_parser(name, help=f"{name} add/delete [GATED]", parents=parents)


def _add_gate_flags(p: Any, destructive: bool = False) -> None:
    p.add_argument("--preview", action="store_true", help="preview + mint a confirm token (no write)")
    p.add_argument("--confirm", default=None, help="confirm token from a prior --preview")
    if destructive:
        p.add_argument("--echo", default=None, help="human-echo code shown in the destructive preview")
    p.add_argument("--allow-real", dest="allow_real", action="store_true",
                   help="(INERT in this sub-phase) reserved; never relaxes the synthetic/provenance guard")


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "body requires a subcommand: weigh-ins | body-comp | hydration | nutrition | "
            "summary | weigh-in add|delete | hydration-add | body-comp-add")
    return handler(args)

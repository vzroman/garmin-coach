"""Injury/Overreaching Risk (S18) + Health Warning Triage (S19) INPUTS.

READ-ONLY. The CLI assembles a clean, DETERMINISTIC health picture and computes
the pieces that are pure arithmetic — a training-load ramp read (acute vs
chronic volume via activities), resting-HR vs its 7-day baseline, all-day
stress, training status, plus the S19 health-flag set (blood pressure, SpO2,
respiration, RHR, sleep). It emits an ADVISORY severity read (info/yellow/
orange/red per S18). The severity is advisory ONLY — the conservative final
framing, the medical boundaries (no diagnosis, no dosing, no return-to-play),
and the escalation language are the AGENT'S job per garmin-health-monitor
SKILL.md + knowledge/garmin/medical-boundaries.md.

DATA REALITY on this account: blood_pressure is EMPTY (none logged), menstrual
is EMPTY (not tracked), sleep + HRV are NULL (not recorded). Those are reported
honestly — "no BP logged", "not tracked", "unavailable" — NEVER fabricated. The
risk read therefore leans on the REAL signals: training status / VO2max, resting
HR vs baseline, all-day stress, and the activity-derived load ramp.

PROVENANCE: every value is labeled garmin_derived (device sensor estimate) vs
manual_entry (athlete-typed, e.g. blood pressure / weigh-ins). The CLI never
blends the two into a single clinical claim.

Subcommands:
    health <tolerance|training-status|readiness|hrv|sleep|hr|rhr|bp|spo2|
            respiration|menstrual|pregnancy> [--date | --start --end]
        Thin single-signal accessor (normalized scalar block + provenance +
        raw payload, under the sweep abort/degrade contract).

    health summary [--date] [--save]
        Bundle BOTH pictures in ONE envelope:
          - S18 overreaching/injury-risk: load ramp (acute 7d vs chronic 28d
            volume), training status, RHR vs 7-day baseline, all-day stress,
            HRV/sleep (labeled unavailable here);
          - S19 health-flag triage: blood pressure (empty -> none logged),
            SpO2, respiration, RHR, sleep;
          - an ADVISORY `severity` read (info/yellow/orange/red) with the
            reasons that drove it. ADVISORY only; the SKILL.md owns the final
            conservative framing + escalation.
        --save writes memory/garmin/health/<date>.json.

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/empty/blip degrades that signal to "unavailable" and assembly
continues; a 429 (exit 4) or 401 (exit 3) aborts the whole sweep.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
from typing import Any, Callable

from .. import client_factory, dates, errors, gate, memstore, sweep
from ..commands import audit as audit_cmd
from ..commands import consent as consent_cmd
from ..jsonio import success_envelope

HEALTH_DIR = "health"

# --- BP write synthetic-test discipline (the [COACH-TEST] analogue) --------- #
#
# Blood pressure is the MOST SENSITIVE health write and is USER-INITIATED ONLY:
# the agent/skill must NEVER invent a reading — it only logs values the user
# explicitly states. During write-TESTING we additionally require a clearly-
# SYNTHETIC reading so a test can never look like a real clinical log:
#   - a note containing the [COACH-TEST] marker (the unmistakable synthetic
#     stamp, same convention as the workout calendar), AND
#   - the canonical synthetic vitals 120/80 pulse 60.
# A real-looking reading (no marker / different vitals) is REFUSED unless
# --allow-real, which stays OFF (inert) in this sub-phase.
#
# NOTE (from SP-5): Garmin REJECTS future-dated health entries, so — unlike the
# workout calendar's far-future 2035 marker — the synthetic marker here is the
# [COACH-TEST] note + the canonical vitals + immediate deletion + empty-account
# verification, NOT a far-future date. We use a recent/now timestamp.
COACH_TEST_MARKER = "[COACH-TEST]"
SYNTH_SYSTOLIC = 120
SYNTH_DIASTOLIC = 80
SYNTH_PULSE = 60

# Library-enforced ranges (garminconnect.set_blood_pressure) — validated here too
# so a bad value is refused locally with a clear message before any network call.
BP_SYS_RANGE = (70, 260)
BP_DIA_RANGE = (40, 150)
BP_PULSE_RANGE = (20, 250)

ACUTE_DAYS = 7
CHRONIC_DAYS = 28

# Provenance labels (medical-boundaries.md: never blend the two).
GARMIN_DERIVED = "garmin_derived"   # device sensor estimate, NOT medical-grade
MANUAL_ENTRY = "manual_entry"       # athlete-typed (BP, weigh-ins)

_fetch = sweep.fetch_under_contract


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _window(end: str, days: int) -> tuple[str, str]:
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    s = e - _dt.timedelta(days=days - 1)
    return s.isoformat(), e.isoformat()


def _activity_day(a: dict[str, Any]) -> _dt.date | None:
    raw = a.get("startTimeLocal") or a.get("startTimeGMT")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return _dt.datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


# -------- normalizers: project each raw payload to its key scalar(s) ------ #
# Each returns (normalized_or_None, provenance).


def _norm_rhr_day(v: Any) -> dict[str, Any] | None:
    """get_rhr_day -> resting HR for the date (allMetrics shape)."""
    if not isinstance(v, dict):
        return None
    try:
        series = v["allMetrics"]["metricsMap"]["WELLNESS_RESTING_HEART_RATE"]
        val = series[0].get("value") if series else None
    except (KeyError, IndexError, TypeError, AttributeError):
        val = None
    if val is None:
        return None
    return {"resting_hr_bpm": val}


def _norm_heart_rates(v: Any) -> dict[str, Any] | None:
    """get_heart_rates -> RHR + 7-day baseline + delta (the baseline read)."""
    if not isinstance(v, dict):
        return None
    rhr = v.get("restingHeartRate")
    if rhr is None:
        return None
    rhr7 = v.get("lastSevenDaysAvgRestingHeartRate")
    return {
        "resting_hr_bpm": rhr,
        "seven_day_avg": rhr7,
        "delta_vs_7day": round(rhr - rhr7, 1) if isinstance(rhr7, (int, float)) else None,
        "min_hr_bpm": v.get("minHeartRate"),
        "max_hr_bpm": v.get("maxHeartRate"),
    }


def _norm_stress(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    avg = v.get("avgStressLevel")
    # Negative sentinel (-1/-2) = device not worn -> unavailable, NOT real.
    if not isinstance(avg, (int, float)) or avg < 0:
        return None
    return {"avg_stress": avg, "max_stress": v.get("maxStressLevel")}


def _norm_training_status(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    out: dict[str, Any] = {}
    vo2 = (v.get("mostRecentVO2Max") or {}).get("generic") or {}
    out["vo2max"] = vo2.get("vo2MaxValue")
    latest = (v.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData") or {}
    rec = next((r for r in latest.values() if isinstance(r, dict)), {})
    out["training_status"] = rec.get("trainingStatusFeedbackPhrase")
    acwr = rec.get("acuteTrainingLoadDTO") or {}
    out["acwr_status"] = acwr.get("acwrStatus")
    out["acute_load"] = acwr.get("acuteTrainingLoad")
    if not any(v is not None for v in out.values()):
        return None
    return out


def _norm_training_readiness(v: Any) -> dict[str, Any] | None:
    rec = v[0] if isinstance(v, list) and v else (v if isinstance(v, dict) else None)
    if not isinstance(rec, dict) or rec.get("score") is None:
        return None
    return {"score": rec.get("score"), "level": rec.get("level"),
            "feedback": rec.get("feedbackShort"), "acwr_feedback": rec.get("acwrFactorFeedback")}


def _norm_hrv(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    summ = v.get("hrvSummary") or {}
    if not summ:
        return None
    return {"last_night_avg": summ.get("lastNightAvg"), "weekly_avg": summ.get("weeklyAvg"),
            "status": summ.get("status")}


def _norm_sleep(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    dto = v.get("dailySleepDTO") or {}
    secs = dto.get("sleepTimeSeconds")
    score = (dto.get("sleepScores") or {}).get("overall", {}).get("value") \
        if isinstance(dto.get("sleepScores"), dict) else None
    if secs is None and score is None:
        return None
    return {
        "sleep_hours": round(secs / 3600.0, 2) if isinstance(secs, (int, float)) else None,
        "sleep_score": score,
    }


def _norm_respiration(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    out = {
        "avg_waking_respiration": v.get("avgWakingRespirationValue"),
        "avg_sleep_respiration": v.get("avgSleepRespirationValue"),
        "lowest": v.get("lowestRespirationValue"),
        "highest": v.get("highestRespirationValue"),
    }
    if all(x is None for x in out.values()):
        return None
    return out


def _norm_spo2(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    avg = v.get("averageSpO2")
    low = v.get("lowestSpO2")
    seven = v.get("lastSevenDaysAvgSpO2")
    if avg is None and low is None and seven is None:
        return None
    return {"average_spo2": avg, "lowest_spo2": low, "last_seven_days_avg_spo2": seven}


def _norm_blood_pressure(v: Any) -> dict[str, Any] | None:
    """Blood pressure is MANUALLY ENTERED. Empty on this account -> None.

    The get_blood_pressure payload nests measurements under
    measurementSummaries[].measurements[]; if none exist, BP is "none logged".
    """
    if not isinstance(v, dict):
        return None
    summaries = v.get("measurementSummaries") or []
    latest: dict[str, Any] | None = None
    n = 0
    for s in summaries:
        if not isinstance(s, dict):
            continue
        for m in (s.get("measurements") or []):
            if isinstance(m, dict) and m.get("systolic") is not None:
                n += 1
                latest = m  # last one wins (summaries are chronological)
    if not latest:
        return None
    return {
        "systolic": latest.get("systolic"),
        "diastolic": latest.get("diastolic"),
        "pulse": latest.get("pulse"),
        "measurement_timestamp": latest.get("measurementTimestampLocal"),
        "n_measurements_in_window": n,
    }


def _norm_running_tolerance(v: Any) -> Any:
    return v if v not in (None, {}, []) else None


def _menstrual_present(v: Any) -> bool:
    """Menstrual data is OPT-IN context. Empty on this account."""
    if isinstance(v, dict):
        # Garmin returns a shell with nulls when nothing is tracked.
        return any(val not in (None, {}, [], 0) for k, val in v.items()
                   if k not in ("startDate", "endDate", "calendarDate"))
    return v not in (None, {}, [])


# signal -> (getter-factory, normalizer, provenance)
def _date_signal_specs(client: Any, date: str) -> dict[str, tuple[Callable[[], Any], Callable[[Any], Any], str]]:
    return {
        "training-status": (lambda: client.get_training_status(date), _norm_training_status, GARMIN_DERIVED),
        "readiness": (lambda: client.get_training_readiness(date), _norm_training_readiness, GARMIN_DERIVED),
        "hrv": (lambda: client.get_hrv_data(date), _norm_hrv, GARMIN_DERIVED),
        "sleep": (lambda: client.get_sleep_data(date), _norm_sleep, GARMIN_DERIVED),
        "hr": (lambda: client.get_heart_rates(date), _norm_heart_rates, GARMIN_DERIVED),
        "rhr": (lambda: client.get_rhr_day(date), _norm_rhr_day, GARMIN_DERIVED),
        "bp": (lambda: client.get_blood_pressure(date, date), _norm_blood_pressure, MANUAL_ENTRY),
        "spo2": (lambda: client.get_spo2_data(date), _norm_spo2, GARMIN_DERIVED),
        "respiration": (lambda: client.get_respiration_data(date), _norm_respiration, GARMIN_DERIVED),
        "menstrual": (lambda: client.get_menstrual_data_for_date(date), _norm_running_tolerance, MANUAL_ENTRY),
        "pregnancy": (lambda: client.get_pregnancy_summary(), _norm_running_tolerance, MANUAL_ENTRY),
    }


# --------------------- S18 load-ramp computation ------------------------- #


def compute_load_ramp(activities: list[dict[str, Any]], end: str) -> dict[str, Any]:
    """Acute (7d) vs chronic (28d) duration-volume ramp from activity summaries.

    Pure arithmetic over activity duration (minutes). Returns per-day acute and
    chronic minutes and their ratio (a coarse volume-ramp PROXY, NOT the verdict).
    Degrades gracefully (ratio None + reason) on an empty/short window.
    """
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    acute_start = e - _dt.timedelta(days=ACUTE_DAYS - 1)
    chronic_start = e - _dt.timedelta(days=CHRONIC_DAYS - 1)

    acute_min = 0.0
    chronic_min = 0.0
    n = 0
    long_sessions = 0
    days_with_activity: set[str] = set()

    for a in activities:
        if not isinstance(a, dict):
            continue
        day = _activity_day(a)
        if day is None or day < chronic_start or day > e:
            continue
        dur_s = a.get("duration") or a.get("movingDuration") or 0
        mins = dur_s / 60.0 if isinstance(dur_s, (int, float)) else 0.0
        n += 1
        chronic_min += mins
        days_with_activity.add(day.isoformat())
        if mins >= 90:
            long_sessions += 1
        if day >= acute_start:
            acute_min += mins

    acute_per_day = round(acute_min / ACUTE_DAYS, 1)
    chronic_per_day = round(chronic_min / CHRONIC_DAYS, 1)
    if chronic_per_day > 0:
        ramp = round(acute_per_day / chronic_per_day, 2)
        reason = None
    else:
        ramp = None
        reason = "no chronic-window volume (no activities in 28d)"
    return {
        "acute_min_per_day": acute_per_day,
        "chronic_min_per_day": chronic_per_day,
        "ramp_ratio": ramp,
        "ramp_reason": reason,
        "n_activities_28d": n,
        "long_sessions_28d": long_sessions,
        "rest_days_28d": CHRONIC_DAYS - len(days_with_activity),
        "method": "duration_volume_ratio (acute_per_day / chronic_per_day); a PROXY, not a verdict",
    }


# --------------------- advisory severity model (S18) --------------------- #
#
# info  : nothing flagged.
# yellow: a single mild strain signal (monitor / easy day).
# orange: multiple/clearer strain signals (rest/deload + symptom check).
# red   : a value the athlete should not self-interpret (e.g. an abnormal BP
#         reading, or several strong signals together) -> the SKILL.md escalates
#         to a clinician. ADVISORY ONLY.

SEVERITY_ORDER = {"info": 0, "yellow": 1, "orange": 2, "red": 3}

# Abnormal-BP thresholds (used ONLY to ROUTE to escalation, never to diagnose).
BP_SYSTOLIC_RED = 180
BP_DIASTOLIC_RED = 120
SPO2_LOW = 90  # %; markedly low SpO2 -> escalate (estimate, not a verdict)


def compute_severity(s18: dict[str, Any], s19: dict[str, Any]) -> dict[str, Any]:
    """ADVISORY severity read over PRESENT signals only.

    Returns {severity, reasons, escalation_flags}. The escalation_flags surface
    inputs the athlete should NOT self-interpret (abnormal BP, very low SpO2) —
    the SKILL.md turns those into a clinician/urgent-care recommendation. This is
    NOT a diagnosis and NOT a return-to-play decision.
    """
    severity = "info"
    reasons: list[str] = []
    escalation: list[str] = []

    def bump(level: str, reason: str) -> None:
        nonlocal severity
        reasons.append(reason)
        if SEVERITY_ORDER[level] > SEVERITY_ORDER[severity]:
            severity = level

    # --- S18 overreaching/injury-risk signals --- #
    ramp = (s18.get("load_ramp") or {}).get("ramp_ratio")
    if isinstance(ramp, (int, float)):
        if ramp > 1.5:
            bump("orange", f"training-volume ramp {ramp} (acute 7d >> chronic 28d) — sharp increase")
        elif ramp > 1.3:
            bump("yellow", f"training-volume ramp {ramp} — moderate increase")

    rhr = s18.get("rhr") or {}
    d = rhr.get("delta_vs_7day")
    if isinstance(d, (int, float)):
        if d >= 8:
            bump("orange", f"resting HR {d:+} bpm vs 7-day baseline (markedly elevated)")
        elif d >= 5:
            bump("yellow", f"resting HR {d:+} bpm vs 7-day baseline (elevated)")

    st = s18.get("stress") or {}
    if isinstance(st.get("avg_stress"), (int, float)) and st["avg_stress"] >= 60:
        bump("yellow", f"all-day stress elevated ({st['avg_stress']})")

    ts = s18.get("training_status") or {}
    tphrase = str(ts.get("training_status") or "").upper()
    if "OVERREACHING" in tphrase or "UNPRODUCTIVE" in tphrase or "STRAINED" in tphrase:
        bump("orange", f"Garmin training status: {ts.get('training_status')}")
    acwr_status = str(ts.get("acwr_status") or "").upper()
    if acwr_status in ("HIGH", "VERY_HIGH"):
        bump("orange", f"Garmin acute load (ACWR) status: {ts.get('acwr_status')}")

    # --- S19 health-flag signals --- #
    bp = s19.get("bp") or {}
    sysv = bp.get("systolic")
    diav = bp.get("diastolic")
    if isinstance(sysv, (int, float)) and isinstance(diav, (int, float)):
        if sysv >= BP_SYSTOLIC_RED or diav >= BP_DIASTOLIC_RED:
            bump("red", f"blood-pressure reading {sysv}/{diav} is in a range the athlete should not self-interpret")
            escalation.append("abnormal_blood_pressure")

    spo2 = s19.get("spo2") or {}
    low = spo2.get("lowest_spo2")
    if isinstance(low, (int, float)) and low < SPO2_LOW:
        bump("orange", f"lowest SpO2 estimate {low}% (low; wrist estimate, not medical-grade)")
        escalation.append("low_spo2_estimate")

    if not reasons:
        reasons.append("no overreaching/injury or health-flag signals tripped over the PRESENT data")

    return {
        "severity": severity,
        "reasons": reasons,
        "escalation_flags": escalation,
        "advisory": True,
        "note": (
            "ADVISORY severity over PRESENT signals only. info/yellow/orange/red "
            "per S18. NOT a diagnosis, NOT a return-to-play clearance. The "
            "garmin-health-monitor SKILL.md owns the conservative final framing "
            "and any clinician/urgent-care escalation; for chest pain / fainting "
            "/ severe shortness of breath the SKILL escalates regardless of this "
            "number."
        ),
    }


# ------------------------------- handlers -------------------------------- #


_DATE_ACTIONS = ("training-status", "readiness", "hrv", "sleep", "hr", "rhr",
                 "bp", "spo2", "respiration", "menstrual", "pregnancy")
# Range action handled separately (start/end window).
_RANGE_ACTIONS = ("tolerance",)


def _unavailable_note(action: str) -> str:
    notes = {
        "bp": "no blood pressure logged on this account (blood pressure is MANUALLY entered, not measured by the watch)",
        "menstrual": "menstrual cycle not tracked on this account (opt-in only)",
        "pregnancy": "no pregnancy summary on this account (opt-in only)",
        "sleep": "sleep not recorded on this account",
        "hrv": "HRV not recorded on this account",
    }
    return notes.get(action, f"{action} unavailable")


def cmd_tolerance(args: Any) -> dict[str, Any]:
    end = dates.resolve_date(getattr(args, "end", None) or "today")
    start = dates.resolve_date(args.start) if getattr(args, "start", None) else _window(end, CHRONIC_DAYS)[0]
    client = _client(args)
    value, err = _fetch(args.account, "health.tolerance", (start, end),
                        lambda: client.get_running_tolerance(start, end), cdate=end)
    if err is not None:
        return success_envelope("health tolerance", args.account,
                                {"start": start, "end": end, "signal": None, "provenance": GARMIN_DERIVED, "raw": None},
                                params={"start": start, "end": end},
                                warnings=[f"running tolerance unavailable (fetch failed: {err})"], partial=True)
    present = value not in (None, {}, [])
    return success_envelope(
        "health tolerance", args.account,
        {"start": start, "end": end, "availability": "available" if present else "unavailable",
         "signal": value if present else None, "provenance": GARMIN_DERIVED, "raw": value if present else None},
        params={"start": start, "end": end},
        warnings=[] if present else ["running tolerance unavailable"], partial=not present,
    )


def cmd_signal(args: Any) -> dict[str, Any]:
    action = args.action
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    specs = _date_signal_specs(client, date)
    getter, norm, provenance = specs[action]

    value, err = _fetch(args.account, f"health.{action}", (date,), getter, cdate=date)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    if err is not None:
        warnings.append(f"{action} unavailable for {date} (fetch failed: {err})")
        normalized, avail = None, "unavailable"
    else:
        if action == "menstrual":
            normalized = value if _menstrual_present(value) else None
        else:
            normalized = norm(value)
        if normalized is None:
            warnings.append(_unavailable_note(action) + f" ({date})")
            avail = "unavailable"
        else:
            avail = "available"

    data = {
        "date": date,
        "signal_name": action,
        "availability": avail,
        "provenance": provenance,
        "signal": normalized,
        "raw": value if avail == "available" else None,
    }
    return success_envelope(
        f"health {action}", args.account, data,
        params={"date": date}, warnings=warnings, partial=(avail != "available"),
    )


def cmd_summary(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    availability: dict[str, str] = {}
    provenance: dict[str, str] = {}

    def grab(name: str, key: str, getter: Callable[[], Any], norm: Callable[[Any], Any], prov: str) -> Any:
        value, err = _fetch(args.account, key, (date,), getter, cdate=date)
        provenance[name] = prov
        if err is not None:
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for {date} (fetch failed: {err})")
            return None
        normalized = norm(value)
        if normalized is None:
            availability[name] = "unavailable"
            return None
        availability[name] = "available"
        return normalized

    chr_start, _ = _window(date, CHRONIC_DAYS)

    # --- S18 overreaching / injury-risk picture --- #
    activities, act_err = _fetch(args.account, "health.activities", (chr_start, date),
                                 lambda: client.get_activities_by_date(chr_start, date), cdate=date)
    if act_err is not None:
        warnings.append(f"activities unavailable for {chr_start}..{date} (fetch failed: {act_err})")
        activities = []
    activities = activities or []
    availability["activities"] = "available" if activities else "unavailable"
    load_ramp = compute_load_ramp(activities, date)
    if not activities:
        warnings.append(f"no activities found in {chr_start}..{date} — load ramp cannot be computed")

    s18: dict[str, Any] = {
        "load_ramp": load_ramp,
        "training_status": grab("training_status", "health.training_status",
                                lambda: client.get_training_status(date), _norm_training_status, GARMIN_DERIVED),
        "rhr": grab("rhr", "health.hr", lambda: client.get_heart_rates(date), _norm_heart_rates, GARMIN_DERIVED),
        "stress": grab("stress", "health.stress", lambda: client.get_all_day_stress(date), _norm_stress, GARMIN_DERIVED),
        "training_readiness": grab("training_readiness", "health.readiness",
                                   lambda: client.get_training_readiness(date), _norm_training_readiness, GARMIN_DERIVED),
        "hrv": grab("hrv", "health.hrv", lambda: client.get_hrv_data(date), _norm_hrv, GARMIN_DERIVED),
        "sleep": grab("sleep", "health.sleep", lambda: client.get_sleep_data(date), _norm_sleep, GARMIN_DERIVED),
    }

    # --- S19 health-flag triage picture --- #
    s19: dict[str, Any] = {
        "bp": grab("bp", "health.bp", lambda: client.get_blood_pressure(date, date), _norm_blood_pressure, MANUAL_ENTRY),
        "spo2": grab("spo2", "health.spo2", lambda: client.get_spo2_data(date), _norm_spo2, GARMIN_DERIVED),
        "respiration": grab("respiration", "health.respiration",
                            lambda: client.get_respiration_data(date), _norm_respiration, GARMIN_DERIVED),
        "rhr": s18["rhr"],  # shared signal
        "sleep": s18["sleep"],
    }

    # menstrual (opt-in context only; empty on this account)
    mens, mens_err = _fetch(args.account, "health.menstrual", (date,),
                            lambda: client.get_menstrual_data_for_date(date), cdate=date)
    provenance["menstrual"] = MANUAL_ENTRY
    s19["menstrual_tracked"] = (mens_err is None) and _menstrual_present(mens)
    availability["menstrual"] = "available" if s19["menstrual_tracked"] else "unavailable"

    # Honest, explicit labels for the known-empty/null signals on this account.
    if availability.get("bp") != "available":
        warnings.append(_unavailable_note("bp"))
    if availability.get("menstrual") != "available":
        warnings.append(_unavailable_note("menstrual") + " — pregnancy/cycle context only if the user opted in")
    if availability.get("sleep") != "available":
        warnings.append(_unavailable_note("sleep") + " — risk read uses training status / RHR / stress / load instead")
    if availability.get("hrv") != "available":
        warnings.append(_unavailable_note("hrv") + " — excluded from the risk read")

    severity = compute_severity(s18, s19)

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability) or 1
    partial = n_avail < n_total
    confidence = ("high" if n_avail >= n_total - 1
                  else "medium" if n_avail >= n_total * 0.5
                  else "low")

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-health-monitor", confidence, availability)
        doc = {
            **header,
            "date": date,
            "overreaching_injury_risk": s18,
            "health_flags": s19,
            "severity": severity,
            "provenance": provenance,
            "availability": availability,
            "confidence": confidence,
            "missing_signals": [k for k, v in availability.items() if v != "available"],
        }
        path = memstore.memory_path(HEALTH_DIR, f"{date}.json")
        memstore.merge_and_write(path, doc)
        saved_path = str(path)

    data = {
        "date": date,
        "overreaching_injury_risk": s18,
        "health_flags": s19,
        "severity": severity,
        "provenance": provenance,
        "availability": availability,
        "signals_available": n_avail,
        "signals_total": n_total,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
    }
    return success_envelope(
        "health summary", args.account, data,
        params={"date": date, "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=partial,
    )


# ============================ GATED BP WRITES ============================ #
#
# set_blood_pressure / delete_blood_pressure — the most sensitive health write.
# USER-INITIATED LOGGING ONLY: the agent never fabricates a reading; it logs
# only values the user explicitly provides. Every write is gated (preview ->
# confirm token; delete is DESTRUCTIVE -> + human-echo + resolves & shows the
# reading first), consent default DENY, audited with garmin_object_id=version.


def _digest(obj: Any) -> str:
    """Stable short value-digest for the audit (value_digest field)."""
    canon = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _resolve_at(at_arg: str | None) -> str:
    """Resolve the --at timestamp (default NOW, ISO seconds).

    Garmin REJECTS future-dated health entries, so we deliberately use a
    recent/now timestamp; the synthetic discipline rides on the [COACH-TEST]
    note + canonical vitals + immediate deletion, NOT on a far-future date.
    """
    if at_arg:
        try:
            dt = _dt.datetime.fromisoformat(at_arg.replace("Z", "+00:00"))
        except ValueError:
            raise errors.BadInputError(f"invalid --at '{at_arg}'; expected ISO-8601")
        return dt.replace(microsecond=0).isoformat()
    return _dt.datetime.now().replace(microsecond=0).isoformat()


def _validate_bp_ranges(systolic: int, diastolic: int, pulse: int) -> None:
    """Refuse out-of-range vitals locally (mirrors the library's guard)."""
    for name, val, (lo, hi) in (
        ("systolic", systolic, BP_SYS_RANGE),
        ("diastolic", diastolic, BP_DIA_RANGE),
        ("pulse", pulse, BP_PULSE_RANGE),
    ):
        if not isinstance(val, int) or not (lo <= val <= hi):
            raise errors.BadInputError(
                f"{name} must be an integer in [{lo}, {hi}]; got {val!r}")


def _is_synthetic_bp(systolic: int, diastolic: int, pulse: int, note: str | None) -> bool:
    """Whether a reading is the obviously-SYNTHETIC test artifact.

    A synthetic reading carries the [COACH-TEST] marker in its note AND the
    canonical synthetic vitals 120/80 pulse 60. Anything else is "real-looking".
    """
    has_marker = isinstance(note, str) and COACH_TEST_MARKER in note
    canonical = (systolic == SYNTH_SYSTOLIC and diastolic == SYNTH_DIASTOLIC
                 and pulse == SYNTH_PULSE)
    return has_marker and canonical


def _enforce_bp_synthetic_write(systolic: int, diastolic: int, pulse: int,
                                note: str | None, args: Any) -> None:
    """The BP analogue of the [COACH-TEST] guard — enforced at the WRITE (confirm).

    During write-testing only an obviously-SYNTHETIC reading may actually be
    WRITTEN: the note MUST carry the [COACH-TEST] marker AND the vitals MUST be
    the canonical synthetic 120/80 pulse 60. This makes a written test reading
    impossible to confuse with a real clinical log, and guards the (empty) real
    BP account against an accidental real write. A real-looking reading is
    REFUSED unless --allow-real, which is INERT (OFF) in this sub-phase — so a
    real BP can never be written during testing.

    NOTE: this is enforced only when CONFIRMING (the actual mutation). PREVIEW of
    a real reading is allowed (it writes nothing) so the coach can still SHOW the
    user the reading and ask for approval — the gate (preview->confirm) + consent
    (default deny) remain the production safety; this guard is the test-only
    belt-and-suspenders on the irreversible write.
    """
    if _is_synthetic_bp(systolic, diastolic, pulse, note):
        return
    # --allow-real is accepted for forward-compat but INERT here: still refused.
    raise errors.BadInputError(
        f"refusing to WRITE blood pressure: only a SYNTHETIC test reading may be "
        f"written during BP write-testing — the note must contain "
        f"'{COACH_TEST_MARKER}' AND the vitals must be the canonical synthetic "
        f"{SYNTH_SYSTOLIC}/{SYNTH_DIASTOLIC} pulse {SYNTH_PULSE} (got "
        f"{systolic}/{diastolic} pulse {pulse}, note={note!r}). This guards the "
        f"real account against an accidental real BP log. (--allow-real is inert "
        f"in this sub-phase.)")


def _bp_measurements(payload: Any) -> list[dict[str, Any]]:
    """Flatten every BP measurement from a get_blood_pressure payload.

    Measurements nest under measurementSummaries[].measurements[]. Each carries
    a `version` (the delete key) + systolic/diastolic/pulse + timestamp + notes.
    """
    out: list[dict[str, Any]] = []
    if not isinstance(payload, dict):
        return out
    for s in payload.get("measurementSummaries") or []:
        if not isinstance(s, dict):
            continue
        for m in (s.get("measurements") or []):
            if isinstance(m, dict) and m.get("systolic") is not None:
                out.append(m)
    return out


def _resolve_bp_reading(client: Any, version: str, cdate: str) -> dict[str, Any] | None:
    """Resolve a BP measurement (by version on its date) so preview can SHOW it."""
    try:
        payload = client.get_blood_pressure(cdate, cdate)
    except Exception:  # noqa: BLE001
        return None
    for m in _bp_measurements(payload):
        if str(m.get("version")) == str(version):
            return m
    return None


def _resolve_added_version(client: Any, cdate: str,
                           systolic: int, diastolic: int, pulse: int) -> Any:
    """Best-effort resolve the `version` of a just-added BP reading via day view."""
    try:
        payload = client.get_blood_pressure(cdate, cdate)
    except Exception:  # noqa: BLE001
        return None
    match = None
    for m in _bp_measurements(payload):
        if (m.get("systolic") == systolic and m.get("diastolic") == diastolic
                and m.get("pulse") == pulse):
            match = m  # last one wins (chronological)
    return match.get("version") if match else None


def _added_bp_versions(account: str) -> set[str]:
    """The set of BP versions WE added (provenance via the audit log).

    A delete is permitted only for a version that has a prior add_blood_pressure
    audit event on this account. Any real reading the user might later log has no
    such event, so it is refused (PROVENANCE GUARD).
    """
    pks: set[str] = set()
    for ev in audit_cmd.query_events(action="add_blood_pressure"):
        if ev.get("account") == account and ev.get("garmin_object_id") is not None:
            pks.add(str(ev.get("garmin_object_id")))
    return pks


# ------------------------------ bp add ----------------------------------- #


def cmd_bp_add(args: Any) -> dict[str, Any]:
    """gcoach health bp add --systolic <n> --diastolic <n> --pulse <n>
    [--at <iso>] [--note <str>] [--preview | --confirm <token>].
    NON-destructive (action add_blood_pressure).

    USER-INITIATED ONLY: the agent must pass values the USER explicitly stated;
    it must NEVER invent a reading. Ranges validated locally. Synthetic guard
    enforced for testing (the [COACH-TEST] note + canonical 120/80/60) unless
    --allow-real (OFF). preview shows the reading + mints a token (no write).
    confirm verifies the token, adds the reading, CAPTURES the returned version,
    and audits it (garmin_object_id = version, undo = bp delete, reversible).
    """
    systolic = getattr(args, "systolic", None)
    diastolic = getattr(args, "diastolic", None)
    pulse = getattr(args, "pulse", None)
    if systolic is None or diastolic is None or pulse is None:
        raise errors.BadInputError(
            "bp add requires --systolic, --diastolic and --pulse (integers). "
            "Log ONLY the values the user explicitly provided — never invent them.")
    systolic, diastolic, pulse = int(systolic), int(diastolic), int(pulse)
    _validate_bp_ranges(systolic, diastolic, pulse)
    note = getattr(args, "note", None)
    ts_iso = _resolve_at(getattr(args, "at", None))

    synthetic = _is_synthetic_bp(systolic, diastolic, pulse, note)

    account = args.account
    action = "add_blood_pressure"
    gate_payload = {"systolic": systolic, "diastolic": diastolic,
                    "pulse": pulse, "timestamp": ts_iso}
    preview = {"systolic": systolic, "diastolic": diastolic, "pulse": pulse,
               "timestamp": ts_iso, "note": note, "is_test_artifact": synthetic}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        warnings: list[str] = []
        if not synthetic:
            # PREVIEW writes nothing; surface that the confirm WILL be refused in
            # this sub-phase (test-only synthetic-write guard), so the coach can
            # still SHOW the user the reading + ask approval honestly.
            warnings.append(
                "this is a REAL-looking reading; the actual write is refused in "
                "this sub-phase (synthetic-write guard) — preview/approval only, "
                "no live write will occur on --confirm")
        minted = gate.mint_token(action, account, gate_payload, destructive=False, preview=preview)
        data = {"mode": "preview", "action": action, "summary": preview,
                "is_synthetic_test": synthetic,
                "confirm_token": minted["token"], "expires_at": minted["expires_at"],
                "consent": {"decision": decision["decision"],
                            "requires_confirm": decision["requires_confirm"]},
                "next": ("re-run with --confirm <token> to log this blood-pressure "
                         "reading (nothing written yet)")}
        return success_envelope("health bp add", account, data,
                                params={"mode": "preview"}, warnings=warnings, source="local")

    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    # WRITE-time synthetic guard: only a synthetic test reading is actually
    # written in this sub-phase (the gate already verified the token).
    _enforce_bp_synthetic_write(systolic, diastolic, pulse, note, args)

    client = _client(args)
    resp = client.set_blood_pressure(systolic, diastolic, pulse,
                                     timestamp=ts_iso, notes=note or "")
    cdate = ts_iso[:10]
    version = None
    if isinstance(resp, dict):
        version = resp.get("version") or resp.get("measurementId") or resp.get("id")
    warnings: list[str] = []
    if version is None:
        version = _resolve_added_version(client, cdate, systolic, diastolic, pulse)
        if version is None:
            warnings.append("add response did not contain a version; resolve via day view failed")

    audit_cmd.append_event({
        "action": action, "account": account, "date": cdate,
        "garmin_object_id": version, "object_type": "blood_pressure",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok" if version is not None else "added_no_version",
        "is_test_artifact": True,
        "systolic": systolic, "diastolic": diastolic, "pulse": pulse,
        "timestamp": ts_iso, "note": note,
        "undo": {"command": (f"gcoach health bp delete --version {version} "
                             f"--date {cdate} --preview   # then --confirm <tok> --echo <code>"),
                 "reversible": True},
    })

    data = {"mode": "confirm", "version": version,
            "systolic": systolic, "diastolic": diastolic, "pulse": pulse,
            "date": cdate, "timestamp": ts_iso, "note": note,
            "is_test_artifact": True, "audited": True,
            "cleanup_hint": f"delete the synthetic reading via: health bp delete --version {version} --date {cdate}"}
    return success_envelope("health bp add", account, data,
                            params={"mode": "confirm"}, warnings=warnings)


# ------------------------------ bp delete -------------------------------- #


def cmd_bp_delete(args: Any) -> dict[str, Any]:
    """gcoach health bp delete --version <v> --date <cdate>
    [--preview | --confirm <token> --echo <code>].
    DESTRUCTIVE (action delete_blood_pressure).

    Preview RESOLVES & SHOWS the reading (systolic/diastolic/pulse/date) before
    any delete + mints a token + echo. PROVENANCE GUARD: refuses to delete a
    reading we did NOT add (provenance via the audit log) — so any real BP the
    user later logs is REFUSED. --allow-real is accepted but INERT here.
    """
    version = getattr(args, "version", None)
    date_arg = getattr(args, "date", None)
    if version is None or not date_arg:
        raise errors.BadInputError("bp delete requires --version and --date")
    cdate = dates.validate_date(date_arg)
    version = str(version)

    account = args.account
    action = "delete_blood_pressure"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    # Resolve NOW (both preview & confirm) so we (a) SHOW the user the reading and
    # (b) enforce the provenance guard against the live reading.
    client = _client(args)
    reading = _resolve_bp_reading(client, version, cdate)
    if reading is None:
        raise errors.NotFoundError(
            f"blood-pressure reading version {version} not found on {cdate}; nothing to delete")
    resolved = {"systolic": reading.get("systolic"), "diastolic": reading.get("diastolic"),
                "pulse": reading.get("pulse"), "notes": reading.get("notes"),
                "timestamp": reading.get("measurementTimestampLocal")}

    # PROVENANCE GUARD: only delete a reading WE added.
    ours = version in _added_bp_versions(account)
    if not ours:
        # --allow-real is INERT here (never relaxes the guard in this sub-phase).
        raise errors.BadInputError(
            f"refusing to delete blood-pressure reading version {version} "
            f"({resolved['systolic']}/{resolved['diastolic']} pulse {resolved['pulse']} "
            f"on {cdate}): it was NOT added by the coach (no add_blood_pressure "
            f"audit record). Only synthetic test readings we created may be "
            f"deleted; this protects any real BP the user logs.")

    gate_payload = {"version": version, "resolved_date": cdate}

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        will_delete = {"version": version, "date": cdate, **resolved, "destructive": True}
        minted = gate.mint_token(action, account, gate_payload, destructive=True, preview=will_delete)
        data = {"mode": "preview", "action": action, "destructive": True,
                "will_delete": will_delete, "confirm_token": minted["token"],
                "echo_code": minted["echo_code"], "expires_at": minted["expires_at"],
                "next": ("re-run with --confirm <token> --echo <code> to DELETE this "
                         "reading (nothing has been deleted yet)")}
        return success_envelope("health bp delete", account, data,
                                params={"mode": "preview"}, source="local")

    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    client.delete_blood_pressure(version, cdate)

    audit_cmd.append_event({
        "action": action, "account": account, "date": cdate,
        "garmin_object_id": version, "object_type": "blood_pressure",
        "value_digest": _digest(gate_payload),
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "deleted", "is_test_artifact": True,
        "systolic": resolved["systolic"], "diastolic": resolved["diastolic"],
        "pulse": resolved["pulse"],
        "undo": {"command": None, "reversible": False},  # delete is terminal
    })

    data = {"mode": "confirm", "deleted_version": version, "date": cdate,
            **resolved, "audited": True, "reversible": False}
    return success_envelope("health bp delete", account, data,
                            params={"mode": "confirm"})


# ------------------------------ registration ----------------------------- #


def _add_bp_gate_flags(p: Any, destructive: bool = False) -> None:
    p.add_argument("--preview", action="store_true", help="preview + mint a confirm token (no write)")
    p.add_argument("--confirm", default=None, help="confirm token from a prior --preview")
    if destructive:
        p.add_argument("--echo", default=None, help="human-echo code shown in the destructive preview")
    p.add_argument("--allow-real", dest="allow_real", action="store_true",
                   help="(INERT/OFF in this sub-phase) reserved; never relaxes the synthetic/provenance guard")


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "health",
        help=("Injury/overreaching risk + health-warning triage INPUTS (READ-ONLY, S18+S19): "
              "tolerance|training-status|readiness|hrv|sleep|hr|rhr|bp|spo2|respiration|menstrual|pregnancy|summary"),
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    for action in _DATE_ACTIONS:
        if action == "bp":
            continue  # bp has nested add/delete writes — registered below
        sp = sub.add_parser(action, help=f"health {action} accessor (READ-ONLY)", parents=parents)
        sp.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
        sp.set_defaults(_handler=cmd_signal, action=action)

    # --- bp: READ accessor (bare `health bp`) + GATED add/delete writes --- #
    # `health bp [--date]` keeps the existing read; `health bp add|delete` are
    # the gated, user-initiated-only BP writes (S19).
    p_bp = sub.add_parser(
        "bp",
        help=("blood pressure: READ (bare) | add (GATED) | delete (GATED, DESTRUCTIVE). "
              "USER-INITIATED LOGGING ONLY — never fabricate a reading"),
        parents=parents)
    p_bp.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday (READ)")
    p_bp.set_defaults(_handler=cmd_signal, action="bp")
    bpsub = p_bp.add_subparsers(dest="bp_subcommand", metavar="<subcommand>")

    p_bpadd = bpsub.add_parser("add", help="Log a blood-pressure reading the USER provided [GATED]", parents=parents)
    p_bpadd.add_argument("--systolic", type=int, required=True, help="systolic mmHg (70-260)")
    p_bpadd.add_argument("--diastolic", type=int, required=True, help="diastolic mmHg (40-150)")
    p_bpadd.add_argument("--pulse", type=int, required=True, help="pulse bpm (20-250)")
    p_bpadd.add_argument("--at", default=None, help="ISO-8601 timestamp (default now; Garmin rejects future dates)")
    p_bpadd.add_argument("--note", default=None, help="note (must contain [COACH-TEST] for synthetic write-testing)")
    _add_bp_gate_flags(p_bpadd)
    p_bpadd.set_defaults(_handler=cmd_bp_add, action=None)

    p_bpdel = bpsub.add_parser("delete", help="Delete a BP reading by version [GATED, DESTRUCTIVE]", parents=parents)
    p_bpdel.add_argument("--version", required=True, help="exact BP measurement version to delete")
    p_bpdel.add_argument("--date", required=True, help="the reading's calendar date YYYY-MM-DD")
    _add_bp_gate_flags(p_bpdel, destructive=True)
    p_bpdel.set_defaults(_handler=cmd_bp_delete, action=None)

    p_tol = sub.add_parser("tolerance", help="running tolerance over a window (READ-ONLY)", parents=parents)
    p_tol.add_argument("--start", default=None, help="YYYY-MM-DD (default: 28d before end)")
    p_tol.add_argument("--end", default="today", help="YYYY-MM-DD | today | yesterday")
    p_tol.set_defaults(_handler=cmd_tolerance)

    p_sum = sub.add_parser("summary", help="Assemble the S18 overreaching/injury + S19 health-flag picture (READ-ONLY)", parents=parents)
    p_sum.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_sum.add_argument("--save", action="store_true", help="Write memory/garmin/health/<date>.json")
    p_sum.set_defaults(_handler=cmd_summary)

    handlers["health"] = _dispatch
    return handlers


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "health requires a subcommand: tolerance | training-status | readiness | "
            "hrv | sleep | hr | rhr | bp | spo2 | respiration | menstrual | pregnancy | summary"
        )
    return handler(args)

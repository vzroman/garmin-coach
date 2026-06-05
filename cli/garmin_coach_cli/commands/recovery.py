"""Sleep & Recovery interpretation INPUTS (S09).

The CLI assembles a clean, DETERMINISTIC recovery picture for ONE date — sleep
(duration / quality / stages / score), stress, Body Battery, HRV status,
respiration, SpO2, and an optional multi-night recovery-debt read over the
trailing few nights. The narrative interpretation + the recovery-friendly
training adjustment are the AGENT'S job per the garmin-sleep-recovery SKILL.md.

DATA REALITY on this account: **sleep stages and HRV are NULL** (the device does
not record them). Those signals are reported `unavailable` honestly — never
fabricated, never substituted with 0 — and the recovery picture leans on the
signals that ARE present (stress, Body Battery, resting HR vs its 7-day mean,
respiration, SpO2). This mirrors the readiness/load modules' missing-data rule
(§2.3 "unavailable, not normal").

Subcommands:
    recovery <sleep|stress|bb|hrv|respiration|spo2|lifestyle> [--date]
        Thin single-signal accessor (normalized scalar block + raw payload).

    recovery summary [--date] [--nights N] [--save]
        Bundle the recovery picture for a date in ONE envelope: per-signal
        availability map (sleep/HRV -> unavailable on this account), a
        normalized `signals` block, a `multi_night` recovery-debt read over the
        trailing N nights (sleep-debt vs Garmin's sleep-need baseline when
        present; stress/Body-Battery drain trend), and a `suggested_focus`
        advisory hint (the SKILL.md remains the authority). --save writes
        memory/garmin/recovery/<date>.json.

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that signal to "unavailable" and assembly continues;
a 429 (exit 4) or 401 (exit 3) aborts the whole sweep.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from .. import client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

RECOVERY_DIR = "recovery"
DEFAULT_NIGHTS = 7


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


_fetch = sweep.fetch_under_contract


# -------- normalizers: project each raw payload to its key scalar(s) ------ #


def _norm_sleep(v: Any) -> dict[str, Any] | None:
    """Sleep duration / stages / score. On this account sleepTimeSeconds is
    NULL; we still surface the sleep-need baseline when present (informational,
    NOT a substitute for an actual measurement)."""
    if not isinstance(v, dict):
        return None
    dto = v.get("dailySleepDTO") or {}
    secs = dto.get("sleepTimeSeconds")
    need = dto.get("sleepNeed") or {}
    scores = dto.get("sleepScores") if isinstance(dto.get("sleepScores"), dict) else {}
    out: dict[str, Any] = {
        "sleep_hours": round(secs / 3600.0, 2) if isinstance(secs, (int, float)) else None,
        "deep_hours": _hrs(dto.get("deepSleepSeconds")),
        "light_hours": _hrs(dto.get("lightSleepSeconds")),
        "rem_hours": _hrs(dto.get("remSleepSeconds")),
        "awake_hours": _hrs(dto.get("awakeSleepSeconds")),
        "sleep_score": (scores.get("overall") or {}).get("value") if isinstance(scores.get("overall"), dict) else None,
        "sleep_need_baseline_min": need.get("baseline"),
        "sleep_need_actual_min": need.get("actual"),
        "sleep_need_feedback": need.get("feedback"),
    }
    # "Present" only if an actual measured duration exists. A bare sleepNeed
    # baseline (which Garmin returns even with no recording) does NOT count.
    if out["sleep_hours"] is None and out["sleep_score"] is None:
        return None
    return out


def _hrs(secs: Any) -> float | None:
    return round(secs / 3600.0, 2) if isinstance(secs, (int, float)) else None


def _norm_stress(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    avg = v.get("avgStressLevel")
    # Negative sentinel (-1/-2) = device not worn -> unavailable, NOT real.
    if not isinstance(avg, (int, float)) or avg < 0:
        return None
    return {"avg_stress": avg, "max_stress": v.get("maxStressLevel")}


def _bb_current_level(rec: dict[str, Any]) -> Any:
    arr = rec.get("bodyBatteryValuesArray") or []
    if arr and isinstance(arr[-1], (list, tuple)) and len(arr[-1]) >= 2:
        return arr[-1][1]
    return None


def _norm_bb(v: Any) -> dict[str, Any] | None:
    rec = v[0] if isinstance(v, list) and v else (v if isinstance(v, dict) else None)
    if not isinstance(rec, dict):
        return None
    cur = _bb_current_level(rec)
    if cur is None and rec.get("charged") is None and rec.get("drained") is None:
        return None
    arr = rec.get("bodyBatteryValuesArray") or []
    levels = [p[1] for p in arr if isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(p[1], (int, float))]
    return {
        "current_level": cur,
        "high": max(levels) if levels else None,
        "low": min(levels) if levels else None,
        "charged": rec.get("charged"),
        "drained": rec.get("drained"),
    }


def _norm_hrv(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    summ = v.get("hrvSummary") or {}
    if not summ:
        return None
    return {
        "last_night_avg": summ.get("lastNightAvg"),
        "weekly_avg": summ.get("weeklyAvg"),
        "status": summ.get("status"),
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


def _norm_rhr(v: Any) -> dict[str, Any] | None:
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
    }


def _norm_lifestyle(v: Any) -> Any:
    return v if v not in (None, {}, []) else None


# signal -> (getter-factory, normalizer)
def _signal_specs(client: Any, date: str) -> dict[str, tuple[Callable[[], Any], Callable[[Any], Any]]]:
    return {
        "sleep": (lambda: client.get_sleep_data(date), _norm_sleep),
        "hrv": (lambda: client.get_hrv_data(date), _norm_hrv),
        "stress": (lambda: client.get_all_day_stress(date), _norm_stress),
        "bb": (lambda: client.get_body_battery(date), _norm_bb),
        "rhr": (lambda: client.get_heart_rates(date), _norm_rhr),
        "respiration": (lambda: client.get_respiration_data(date), _norm_respiration),
        "spo2": (lambda: client.get_spo2_data(date), _norm_spo2),
        "lifestyle": (lambda: client.get_lifestyle_logging_data(date), _norm_lifestyle),
    }


# --------------------- multi-night recovery-debt read -------------------- #


def _prev_dates(date: str, nights: int) -> list[str]:
    end = _dt.datetime.strptime(date, "%Y-%m-%d").date()
    return [(end - _dt.timedelta(days=i)).isoformat() for i in range(nights)]


def compute_multi_night(per_night: list[dict[str, Any]]) -> dict[str, Any]:
    """Recovery-debt read over the trailing nights.

    Pure function over a list of per-night dicts (each {date, sleep, stress, bb}
    where each value is the normalized block or None). Computes:
      - sleep debt vs the Garmin sleep-need baseline (only when a MEASURED sleep
        duration exists for the night; unmeasured nights are skipped, never
        counted as 0 sleep);
      - the stress and Body-Battery drain trend over the window.
    Degrades gracefully (computed:false + reason) when nothing usable is present.
    """
    sleep_actuals: list[float] = []
    sleep_debt_min = 0.0
    debt_nights = 0
    stress_vals: list[float] = []
    bb_drains: list[float] = []
    bb_lows: list[float] = []
    n_sleep_measured = 0

    for n in per_night:
        sl = n.get("sleep") or {}
        hrs = sl.get("sleep_hours")
        if isinstance(hrs, (int, float)):
            n_sleep_measured += 1
            sleep_actuals.append(hrs)
            baseline = sl.get("sleep_need_baseline_min")
            if isinstance(baseline, (int, float)):
                deficit = baseline / 60.0 - hrs
                if deficit > 0:
                    sleep_debt_min += deficit * 60.0
                debt_nights += 1
        st = n.get("stress") or {}
        if isinstance(st.get("avg_stress"), (int, float)):
            stress_vals.append(st["avg_stress"])
        bb = n.get("bb") or {}
        if isinstance(bb.get("drained"), (int, float)):
            bb_drains.append(bb["drained"])
        if isinstance(bb.get("low"), (int, float)):
            bb_lows.append(bb["low"])

    out: dict[str, Any] = {"nights_examined": len(per_night)}

    if n_sleep_measured == 0:
        out["sleep_debt"] = {
            "computed": False,
            "reason": "no measured sleep duration on any night in the window "
                      "(sleep is not recorded on this account)",
            "nights_with_measured_sleep": 0,
        }
    else:
        out["sleep_debt"] = {
            "computed": True,
            "nights_with_measured_sleep": n_sleep_measured,
            "avg_sleep_hours": round(sum(sleep_actuals) / len(sleep_actuals), 2),
            "cumulative_debt_hours_vs_need": round(sleep_debt_min / 60.0, 1) if debt_nights else None,
            "nights_compared_to_need": debt_nights,
        }

    out["stress_trend"] = (
        {"computed": True, "avg_stress": round(sum(stress_vals) / len(stress_vals), 1),
         "n_days": len(stress_vals), "peak_day_avg": max(stress_vals)}
        if stress_vals else {"computed": False, "reason": "no usable all-day stress in window"}
    )
    out["body_battery_drain_trend"] = (
        {"computed": True, "avg_overnight_drained": round(sum(bb_drains) / len(bb_drains), 1),
         "avg_daily_low": round(sum(bb_lows) / len(bb_lows), 1) if bb_lows else None,
         "n_days": len(bb_drains)}
        if bb_drains else {"computed": False, "reason": "no usable Body Battery in window"}
    )
    out["note"] = (
        "Recovery debt over PRESENT nights only. Sleep debt is computed only for "
        "nights with a MEASURED sleep duration vs Garmin's sleep-need baseline; "
        "unmeasured nights are skipped (not counted as zero sleep). HRV is not "
        "recorded on this account and is excluded."
    )
    return out


# ------------------- advisory deterministic focus hint ------------------- #


def _suggested_focus(signals: dict[str, Any], multi: dict[str, Any]) -> dict[str, Any]:
    """Transparent advisory hint over PRESENT signals only. The SKILL.md makes
    the final recovery read. NOT a medical judgment."""
    reasons: list[str] = []
    flags = 0

    rhr = signals.get("rhr") or {}
    d = rhr.get("delta_vs_7day")
    if isinstance(d, (int, float)) and d >= 5:
        flags += 1
        reasons.append(f"resting HR {d:+} bpm vs 7-day mean (elevated)")

    bb = signals.get("bb") or {}
    if isinstance(bb.get("current_level"), (int, float)) and bb["current_level"] < 30:
        flags += 1
        reasons.append(f"Body Battery low ({bb['current_level']})")

    st = signals.get("stress") or {}
    if isinstance(st.get("avg_stress"), (int, float)) and st["avg_stress"] >= 50:
        flags += 1
        reasons.append(f"average all-day stress elevated ({st['avg_stress']})")

    sd = multi.get("sleep_debt") or {}
    debt = sd.get("cumulative_debt_hours_vs_need")
    if isinstance(debt, (int, float)) and debt >= 3:
        flags += 1
        reasons.append(f"cumulative sleep debt ~{debt}h vs need over the window")

    if flags >= 2:
        focus = "prioritize_recovery"
    elif flags == 1:
        focus = "ease_slightly"
    else:
        focus = "recovery_looks_adequate"
        reasons.append("present recovery signals within normal ranges")

    return {
        "focus": focus,
        "reasons": reasons,
        "advisory": True,
        "note": (
            "Advisory deterministic hint over PRESENT recovery signals only "
            "(sleep + HRV unavailable on this account). The garmin-sleep-recovery "
            "SKILL.md is the authority and must show its own evidence and label "
            "missing data + confidence."
        ),
    }


# ------------------------------- handlers -------------------------------- #


_SIGNAL_ACTIONS = ("sleep", "stress", "bb", "hrv", "respiration", "spo2", "lifestyle")


def cmd_signal(args: Any) -> dict[str, Any]:
    action = args.action
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    client = _client(args)
    specs = _signal_specs(client, date)
    getter, norm = specs[action]

    value, err = _fetch(args.account, f"recovery.{action}", (date,), getter, cdate=date)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    if err is not None:
        warnings.append(f"{action} unavailable for {date} (fetch failed: {err})")
        normalized, avail = None, "unavailable"
    else:
        normalized = norm(value)
        if normalized is None:
            warnings.append(f"{action} unavailable for {date}"
                            + (" (sleep/HRV are not recorded on this account)" if action in ("sleep", "hrv") else ""))
            avail = "unavailable"
        else:
            avail = "available"

    data = {
        "date": date,
        "signal_name": action,
        "availability": avail,
        "signal": normalized,
        "raw": value if avail == "available" else None,
    }
    return success_envelope(
        f"recovery {action}", args.account, data,
        params={"date": date}, warnings=warnings, partial=(avail != "available"),
    )


def cmd_summary(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(getattr(args, "date", None) or "today")
    nights = max(1, int(getattr(args, "nights", DEFAULT_NIGHTS) or DEFAULT_NIGHTS))
    client = _client(args)

    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    # --- single-date recovery picture --- #
    specs = _signal_specs(client, date)
    signals: dict[str, Any] = {}
    raw: dict[str, Any] = {}
    availability: dict[str, str] = {}
    for name, (getter, norm) in specs.items():
        value, err = _fetch(args.account, f"recovery.{name}", (date,), getter, cdate=date)
        if err is not None:
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for {date} (fetch failed: {err})")
            continue
        normalized = norm(value)
        if normalized is None:
            availability[name] = "unavailable"
            continue
        signals[name] = normalized
        raw[name] = value
        availability[name] = "available"

    # Honest, explicit labels for the known-null signals on this account.
    if availability.get("sleep") != "available":
        warnings.append("sleep unavailable (sleep duration/stages are not recorded on this account) — recovery read uses stress / Body Battery / resting HR instead")
    if availability.get("hrv") != "available":
        warnings.append("HRV unavailable (not recorded on this account) — excluded from the recovery read")

    # --- multi-night recovery-debt read --- #
    per_night: list[dict[str, Any]] = []
    night_dates = _prev_dates(date, nights)
    for nd in night_dates:
        nsleep, e1 = _fetch(args.account, "recovery.sleep", (nd,), lambda nd=nd: client.get_sleep_data(nd), cdate=nd)
        nstress, e2 = _fetch(args.account, "recovery.stress", (nd,), lambda nd=nd: client.get_all_day_stress(nd), cdate=nd)
        nbb, e3 = _fetch(args.account, "recovery.bb", (nd,), lambda nd=nd: client.get_body_battery(nd), cdate=nd)
        per_night.append({
            "date": nd,
            "sleep": _norm_sleep(nsleep) if e1 is None else None,
            "stress": _norm_stress(nstress) if e2 is None else None,
            "bb": _norm_bb(nbb) if e3 is None else None,
        })
    multi_night = compute_multi_night(per_night)

    suggested = _suggested_focus(signals, multi_night)

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability) or 1
    partial = n_avail < n_total
    # Confidence reflects how much of the recovery picture we actually have.
    # sleep+HRV null is the dominant case here, so a "full" picture is rare.
    confidence = ("high" if n_avail >= n_total - 1
                  else "medium" if n_avail >= n_total * 0.5
                  else "low")

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-sleep-recovery", confidence, availability)
        doc = {
            **header,
            "date": date,
            "signals": signals,
            "availability": availability,
            "multi_night": multi_night,
            "suggested_focus": suggested,
            "nights_window": night_dates,
            "confidence": confidence,
            "missing_signals": [k for k, v in availability.items() if v != "available"],
        }
        path = memstore.memory_path(RECOVERY_DIR, f"{date}.json")
        memstore.merge_and_write(path, doc)
        saved_path = str(path)

    data = {
        "date": date,
        "availability": availability,
        "signals_available": n_avail,
        "signals_total": n_total,
        "confidence": confidence,
        "signals": signals,
        "multi_night": multi_night,
        "suggested_focus": suggested,
        "nights_window": night_dates,
        "saved": saved_path is not None,
        "saved_path": saved_path,
        "raw": raw,
    }
    return success_envelope(
        "recovery summary", args.account, data,
        params={"date": date, "nights": nights, "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=partial,
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "recovery",
        help="Sleep & recovery interpretation inputs: sleep|stress|bb|hrv|respiration|spo2|lifestyle|summary (S09)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    for action in _SIGNAL_ACTIONS:
        sp = sub.add_parser(action, help=f"recovery {action} accessor", parents=parents)
        sp.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
        sp.set_defaults(_handler=cmd_signal, action=action)

    p_sum = sub.add_parser("summary", help="Bundle the recovery picture for a date (+ multi-night debt)", parents=parents)
    p_sum.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    p_sum.add_argument("--nights", type=int, default=DEFAULT_NIGHTS, help=f"trailing nights for the recovery-debt read (default {DEFAULT_NIGHTS})")
    p_sum.add_argument("--save", action="store_true", help="Write memory/garmin/recovery/<date>.json")
    p_sum.set_defaults(_handler=cmd_summary)

    handlers["recovery"] = _dispatch
    return handlers


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "recovery requires a subcommand: sleep | stress | bb | hrv | "
            "respiration | spo2 | lifestyle | summary"
        )
    return handler(args)

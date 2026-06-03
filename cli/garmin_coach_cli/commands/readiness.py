"""Daily Readiness Review inputs (S08, consuming S07 harvest).

The CLI's job here is to deliver clean, DETERMINISTIC inputs + a per-signal
availability map + lightweight rolling-baseline deltas. The readiness
CLASSIFICATION (green/yellow/orange/red + recommendation + evidence) is the
AGENT'S job per the garmin-daily-readiness SKILL.md tiered rules. We optionally
surface a transparent `suggested_tier` HINT, but the SKILL.md remains the
authority and the agent must show its own evidence-based reasoning.

Subcommands:
    readiness today [--date today|yesterday|YYYY-MM-DD] [--save]
        Fetch the S08 readiness signal set for the date in ONE envelope:
        morning-training-readiness, training-readiness, hrv, sleep, rhr,
        resting/overnight HR, body-battery, all-day-stress, respiration, spo2,
        training-status. Per-signal availability map; missing/null signals add a
        warnings[] entry ("<signal> unavailable for <date>") and set
        partial:true (§2.3 "unavailable, not normal"). A normalized `signals`
        block exposes the key scalar values, a `baseline` block exposes a short
        rolling reference (RHR / body-battery / stress trailing means + deltas),
        and `suggested_tier` is an advisory deterministic hint.

        Resilience (S32, DRY with harvest's sweep): a per-signal failure is
        recorded "unavailable" and the sweep continues, BUT a 429 (RateLimit ->
        exit 4 / retry_after) or 401 (Auth -> exit 3) ABORTS the whole sweep so
        we never storm a failing endpoint. The cache layer re-raises the raw
        garminconnect exception, so we map it via errors.map_library_exception()
        inside the per-signal loop.

        --save writes the readiness section of the Daily Snapshot (§7.4) to
        memory/garmin/snapshots/<date>.json (inputs + suggested_tier +
        data_confidence; the CLASSIFICATION itself is added by the agent).

    metric <hrv|sleep|rhr|body-battery|stress|spo2|respiration|
            training-status|training-readiness|morning-readiness> --date
        Thin single-signal accessor for targeted follow-ups.
"""

from __future__ import annotations

from typing import Any, Callable

from .. import client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

SNAPSHOT_DIR = "snapshots"

# Trailing window for the lightweight inline rolling baseline (S05 is built in
# SP6; this is a bounded, cached stop-gap so the agent has real deltas now).
BASELINE_DAYS = 21


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


# DRY: the per-signal abort/degrade contract now lives in sweep.py and is shared
# by load assess + activity debrief. This thin alias preserves the local name
# (and its existing tests) exactly.
_fetch = sweep.fetch_under_contract


def _present(signal: str, value: Any) -> bool:
    """Signal-aware presence test (mirrors harvest._is_present semantics)."""
    if value is None:
        return False
    if isinstance(value, (list, dict)) and len(value) == 0:
        return False
    if signal == "sleep" and isinstance(value, dict):
        dto = value.get("dailySleepDTO") or {}
        return dto.get("sleepTimeSeconds") is not None
    if signal == "hrv" and isinstance(value, dict):
        return bool(value.get("hrvSummary") or value.get("hrvReadings"))
    return True


# -------- normalizers: project each raw payload to its key scalar(s) ------ #


def _norm_training_readiness(v: Any) -> dict[str, Any] | None:
    if isinstance(v, list) and v:
        r = v[0]
    elif isinstance(v, dict):
        r = v
    else:
        return None
    if not isinstance(r, dict):
        return None
    return {
        "score": r.get("score"),
        "level": r.get("level"),
        "feedback_short": r.get("feedbackShort"),
        "recovery_time_min": r.get("recoveryTime"),
        "acwr_feedback": r.get("acwrFactorFeedback"),
        "valid_sleep": r.get("validSleep"),
    }


def _norm_morning_readiness(v: Any) -> dict[str, Any] | None:
    return _norm_training_readiness(v)


def _norm_rhr(v: Any) -> dict[str, Any] | None:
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
    if not isinstance(v, dict):
        return None
    return {
        "resting_hr_bpm": v.get("restingHeartRate"),
        "resting_hr_7day_avg": v.get("lastSevenDaysAvgRestingHeartRate"),
        "min_hr_bpm": v.get("minHeartRate"),
        "max_hr_bpm": v.get("maxHeartRate"),
    }


def _bb_current_level(rec: dict[str, Any]) -> Any:
    arr = rec.get("bodyBatteryValuesArray") or []
    if arr and isinstance(arr[-1], (list, tuple)) and len(arr[-1]) >= 2:
        return arr[-1][1]
    return None


def _norm_body_battery(v: Any) -> dict[str, Any] | None:
    if isinstance(v, list) and v:
        rec = v[0]
    elif isinstance(v, dict):
        rec = v
    else:
        return None
    if not isinstance(rec, dict):
        return None
    fb = rec.get("bodyBatteryDynamicFeedbackEvent") or {}
    return {
        "current_level": _bb_current_level(rec),
        "charged": rec.get("charged"),
        "drained": rec.get("drained"),
        "feedback_level": fb.get("bodyBatteryLevel"),
    }


def _norm_stress(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    avg = v.get("avgStressLevel")
    if avg is None:
        return None
    return {"avg_stress": avg, "max_stress": v.get("maxStressLevel")}


def _norm_respiration(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    return {
        "avg_waking_respiration": v.get("avgWakingRespirationValue"),
        "avg_sleep_respiration": v.get("avgSleepRespirationValue"),
        "lowest": v.get("lowestRespirationValue"),
        "highest": v.get("highestRespirationValue"),
    }


def _norm_spo2(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    avg = v.get("averageSpO2")
    low = v.get("lowestSpO2")
    seven = v.get("lastSevenDaysAvgSpO2")
    if avg is None and low is None and seven is None:
        return None
    return {
        "average_spo2": avg,
        "lowest_spo2": low,
        "last_seven_days_avg_spo2": seven,
    }


def _norm_sleep(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    dto = v.get("dailySleepDTO") or {}
    secs = dto.get("sleepTimeSeconds")
    if secs is None:
        return None
    return {
        "sleep_hours": round(secs / 3600.0, 2),
        "sleep_score": (dto.get("sleepScores") or {}).get("overall", {}).get("value")
        if isinstance(dto.get("sleepScores"), dict) else None,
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


def _norm_race_predictions(v: Any) -> dict[str, Any] | None:
    """Latest race predictions (5k/10k/half/marathon), seconds. Used by S04 goal
    feasibility (`gcoach metric race-predictions`) and load assess."""
    if not isinstance(v, dict):
        return None
    keys = {"time5K": "time_5k_s", "time10K": "time_10k_s",
            "timeHalfMarathon": "time_half_s", "timeMarathon": "time_marathon_s"}
    out = {dst: v.get(src) for src, dst in keys.items() if v.get(src) is not None}
    return out or None


def _norm_training_status(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    out: dict[str, Any] = {}
    vo2 = (v.get("mostRecentVO2Max") or {}).get("generic") or {}
    out["vo2max"] = vo2.get("vo2MaxValue")
    # latestTrainingStatusData is keyed by deviceId -> take the first record.
    latest = (v.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData") or {}
    rec = next((r for r in latest.values() if isinstance(r, dict)), {})
    out["training_status"] = rec.get("trainingStatusFeedbackPhrase")
    acwr = rec.get("acuteTrainingLoadDTO") or {}
    out["acwr_status"] = acwr.get("acwrStatus")
    if not any(out.values()):
        return None
    return out


# signal -> (getter-factory, normalizer)
def _signal_specs(client: Any, date: str) -> dict[str, tuple[Callable[[], Any], Callable[[Any], Any]]]:
    return {
        "morning_readiness": (lambda: client.get_morning_training_readiness(date), _norm_morning_readiness),
        "training_readiness": (lambda: client.get_training_readiness(date), _norm_training_readiness),
        "hrv": (lambda: client.get_hrv_data(date), _norm_hrv),
        "sleep": (lambda: client.get_sleep_data(date), _norm_sleep),
        "rhr": (lambda: client.get_rhr_day(date), _norm_rhr),
        "heart_rates": (lambda: client.get_heart_rates(date), _norm_heart_rates),
        "body_battery": (lambda: client.get_body_battery(date), _norm_body_battery),
        "stress": (lambda: client.get_all_day_stress(date), _norm_stress),
        "respiration": (lambda: client.get_respiration_data(date), _norm_respiration),
        "spo2": (lambda: client.get_spo2_data(date), _norm_spo2),
        "training_status": (lambda: client.get_training_status(date), _norm_training_status),
        # race-predictions is a latest/account-level metric (no date arg); the
        # goal-intake skill (S04) calls it via `gcoach metric race-predictions`.
        "race_predictions": (lambda: client.get_race_predictions(), _norm_race_predictions),
    }


# ------------------------- rolling baseline (R7) ------------------------- #


def _trailing_window(date: str, days: int) -> tuple[str, str]:
    import datetime as _dt

    end = _dt.datetime.strptime(date, "%Y-%m-%d").date() - _dt.timedelta(days=1)
    start = end - _dt.timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def _mean(vals: list[float]) -> float | None:
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 1) if vals else None


def _rolling_baseline(
    args: Any, client: Any, date: str, signals: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Compute a short, bounded, cached rolling reference for the key signals.

    Uses RANGE getters where Garmin provides them (body-battery accepts a date
    range; RHR has a free built-in 7-day mean in heart_rates). Reports current
    value + baseline mean + deviation for whatever could be computed. Clearly
    marks which baselines were computable vs not. Bounded (one range call) and
    cached (R7) so verification re-runs do not storm Garmin.
    """
    start, end = _trailing_window(date, BASELINE_DAYS)
    baseline: dict[str, Any] = {"window": {"start": start, "end": end, "days": BASELINE_DAYS}}
    warnings: list[str] = []

    # --- RHR baseline: prefer the free built-in 7-day avg from heart_rates. ---
    hr = signals.get("heart_rates") or {}
    rhr_now = (signals.get("rhr") or {}).get("resting_hr_bpm") or hr.get("resting_hr_bpm")
    rhr_7d = hr.get("resting_hr_7day_avg")
    if rhr_now is not None and rhr_7d is not None:
        baseline["rhr"] = {
            "current": rhr_now,
            "mean": rhr_7d,
            "delta": round(rhr_now - rhr_7d, 1),
            "window": "garmin_7day",
            "computed": True,
        }
    else:
        baseline["rhr"] = {"computed": False, "reason": "rhr or 7-day mean unavailable"}

    # --- Body Battery baseline: range getter over the trailing window. ---
    bb_now = (signals.get("body_battery") or {}).get("current_level")
    try:
        bb_series, bb_err = _fetch(
            args.account, "baseline.body_battery", (start, end),
            lambda: client.get_body_battery(start, end), cdate=end,
        )
    except (errors.RateLimitError, errors.AuthError):
        raise
    if bb_err:
        baseline["body_battery"] = {"computed": False, "reason": f"fetch failed: {bb_err}"}
        warnings.append(f"body-battery baseline unavailable for {start}..{end} ({bb_err})")
    else:
        daily_max = []
        for rec in (bb_series or []):
            if isinstance(rec, dict):
                arr = rec.get("bodyBatteryValuesArray") or []
                levels = [p[1] for p in arr if isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(p[1], (int, float))]
                if levels:
                    daily_max.append(max(levels))
        mean = _mean(daily_max)
        if mean is not None:
            baseline["body_battery"] = {
                "current": bb_now,
                "mean_daily_peak": mean,
                "delta": round(bb_now - mean, 1) if isinstance(bb_now, (int, float)) else None,
                "n_days": len(daily_max),
                "computed": True,
            }
        else:
            baseline["body_battery"] = {"computed": False, "reason": "no body-battery values in window"}

    # --- Stress baseline: weekly aggregate over the window. ---
    st_now = (signals.get("stress") or {}).get("avg_stress")
    try:
        weeks = max(1, BASELINE_DAYS // 7)
        wk_stress, wk_err = _fetch(
            args.account, "baseline.weekly_stress", (end, weeks),
            lambda: client.get_weekly_stress(end, weeks), cdate=end,
        )
    except (errors.RateLimitError, errors.AuthError):
        raise
    if wk_err:
        baseline["stress"] = {"computed": False, "reason": f"fetch failed: {wk_err}"}
        warnings.append(f"stress baseline unavailable ({wk_err})")
    else:
        vals = _weekly_stress_values(wk_stress)
        mean = _mean(vals)
        if mean is not None:
            baseline["stress"] = {
                "current": st_now,
                "mean": mean,
                "delta": round(st_now - mean, 1) if isinstance(st_now, (int, float)) else None,
                "n_weeks": len(vals),
                "computed": True,
            }
        else:
            baseline["stress"] = {"computed": False, "reason": "no weekly stress values in window"}

    baseline["note"] = (
        "Lightweight inline rolling baseline (S05 baseline builder is SP6). "
        "RHR uses Garmin's built-in 7-day mean; body-battery/stress use trailing-window means. "
        "HRV and sleep baselines are NOT computed on this account (both unavailable)."
    )
    return baseline, warnings


def _weekly_stress_values(wk: Any) -> list[float]:
    out: list[float] = []
    items = wk if isinstance(wk, list) else (wk.get("values") if isinstance(wk, dict) else None)
    for it in (items or []):
        if isinstance(it, dict):
            v = it.get("value") or it.get("avgStressLevel") or it.get("overallStressLevel")
            # Garmin uses a NEGATIVE sentinel (e.g. -1/-2) for "no stress data
            # recorded that week" (device not worn). Drop those so they do not
            # drag the trailing-window mean toward zero (§2.3 "unavailable, not
            # normal" — a missing week must not be counted as low stress).
            if isinstance(v, (int, float)) and v >= 0:
                out.append(v)
        elif isinstance(it, (list, tuple)) and len(it) >= 2 and isinstance(it[1], (int, float)):
            if it[1] >= 0:
                out.append(it[1])
    return out


# ------------------- advisory deterministic tier hint -------------------- #


def _suggested_tier(signals: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    """Transparent advisory hint ONLY. The SKILL.md makes the final call.

    A small monotone rule over the signals that ARE present. Returns the tier
    plus the concrete reasons, so the agent can see (and override) the logic.
    NOT a medical judgment — purely a convenience flag.
    """
    reasons: list[str] = []
    flags = 0  # count of "off" important signals
    red = False

    tr = signals.get("training_readiness") or {}
    score = tr.get("score")
    if isinstance(score, (int, float)):
        if score < 25:
            flags += 2
            reasons.append(f"training readiness very low ({score})")
        elif score < 50:
            flags += 1
            reasons.append(f"training readiness low ({score})")

    rhr_b = baseline.get("rhr") or {}
    if rhr_b.get("computed") and isinstance(rhr_b.get("delta"), (int, float)):
        d = rhr_b["delta"]
        if d >= 10:
            # ADVISORY ASYMMETRY (intentional): a markedly elevated RHR (>=10 bpm
            # over the 7-day mean) is a strong illness/overreaching flag, so it
            # forces red on its own here. A LOW RHR is never treated as a problem
            # (well-rested), hence no symmetric low-side branch.
            flags += 2
            red = True
            reasons.append(f"RHR {d:+} bpm vs 7-day mean (markedly elevated)")
        elif d >= 5:
            flags += 1
            reasons.append(f"RHR {d:+} bpm vs 7-day mean (elevated)")

    bb = signals.get("body_battery") or {}
    if isinstance(bb.get("current_level"), (int, float)) and bb["current_level"] < 25:
        flags += 1
        reasons.append(f"Body Battery low ({bb['current_level']})")

    st = signals.get("stress") or {}
    if isinstance(st.get("avg_stress"), (int, float)) and st["avg_stress"] >= 50:
        flags += 1
        reasons.append(f"average stress elevated ({st['avg_stress']})")

    sp = signals.get("spo2") or {}
    spo2v = sp.get("average_spo2") or sp.get("lowest_spo2")
    if isinstance(spo2v, (int, float)) and spo2v < 90:
        red = True
        reasons.append(f"SpO2 low ({spo2v})")

    resp = signals.get("respiration") or {}
    if isinstance(resp.get("avg_waking_respiration"), (int, float)) and resp["avg_waking_respiration"] >= 22:
        flags += 1
        reasons.append(f"waking respiration elevated ({resp['avg_waking_respiration']})")

    # tiering
    if red:
        tier = "red"
    elif flags >= 2:
        tier = "orange"
    elif flags == 1:
        tier = "yellow"
    else:
        tier = "green"
        reasons.append("present signals within normal ranges")

    return {
        "tier": tier,
        "reasons": reasons,
        "advisory": True,
        "note": (
            "Advisory deterministic hint over PRESENT signals only. The "
            "garmin-daily-readiness SKILL.md is the authority and must apply the "
            "full tiered rules with its own evidence and confidence labeling."
        ),
    }


# ------------------------------- handlers -------------------------------- #


def cmd_today(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(args.date)
    client = _client(args)
    specs = _signal_specs(client, date)

    raw: dict[str, Any] = {}
    signals: dict[str, Any] = {}
    availability: dict[str, str] = {}
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    for name, (getter, norm) in specs.items():
        value, err = _fetch(args.account, f"readiness.{name}", (date,), getter, cdate=date)
        if err is not None:
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for {date} (fetch failed: {err})")
            continue
        if _present(name, value):
            normalized = norm(value)
            if normalized is not None:
                signals[name] = normalized
                raw[name] = value
                availability[name] = "available"
            else:
                availability[name] = "unavailable"
                warnings.append(f"{name} unavailable for {date} (no usable value)")
        else:
            availability[name] = "unavailable"
            warnings.append(f"{name} unavailable for {date}")

    baseline, bl_warnings = _rolling_baseline(args, client, date, signals)
    warnings.extend(bl_warnings)

    suggested = _suggested_tier(signals, baseline)

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability)
    partial = n_avail < n_total
    # Confidence: HRV+sleep absent is the dominant case on this account; treat
    # confidence as data-completeness of the readiness inputs.
    confidence = (
        "high" if n_avail == n_total
        else "medium" if n_avail >= n_total * 0.6
        else "low"
    )

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-daily-readiness", confidence, availability)
        readiness_section = {
            "date": date,
            "readiness_inputs": {
                "signals": signals,
                "baseline": baseline,
                "availability": availability,
            },
            "suggested_tier": suggested,
            "data_confidence": confidence,
            # The CLASSIFICATION itself is added by the agent (the skill).
            "readiness_classification": None,
        }
        snapshot = {**header, "date": date, "readiness": readiness_section}
        path = memstore.memory_path(SNAPSHOT_DIR, f"{date}.json")
        memstore.merge_and_write(path, snapshot)
        saved_path = str(path)

    data = {
        "date": date,
        "availability": availability,
        "signals_available": n_avail,
        "signals_total": n_total,
        "confidence": confidence,
        "signals": signals,
        "baseline": baseline,
        "suggested_tier": suggested,
        "saved": saved_path is not None,
        "saved_path": saved_path,
        "raw": raw,
    }
    return success_envelope(
        "readiness today",
        args.account,
        data,
        params={"date": date, "save": bool(getattr(args, "save", False))},
        warnings=warnings,
        partial=partial,
    )


_METRIC_MAP = {
    "training-readiness": ("training_readiness", _norm_training_readiness),
    "morning-readiness": ("morning_readiness", _norm_morning_readiness),
    "hrv": ("hrv", _norm_hrv),
    "sleep": ("sleep", _norm_sleep),
    "rhr": ("rhr", _norm_rhr),
    "body-battery": ("body_battery", _norm_body_battery),
    "stress": ("stress", _norm_stress),
    "spo2": ("spo2", _norm_spo2),
    "respiration": ("respiration", _norm_respiration),
    "training-status": ("training_status", _norm_training_status),
    "race-predictions": ("race_predictions", _norm_race_predictions),
}


def cmd_metric(args: Any) -> dict[str, Any]:
    metric = args.metric
    if metric not in _METRIC_MAP:
        raise errors.BadInputError(
            f"unknown metric '{metric}'; choose: {', '.join(sorted(_METRIC_MAP))}"
        )
    date, tz_warning = dates.resolve_date_with_warning(args.date)
    client = _client(args)
    signal_name, norm = _METRIC_MAP[metric]
    specs = _signal_specs(client, date)
    getter = specs[signal_name][0]

    value, err = _fetch(args.account, f"readiness.{signal_name}", (date,), getter, cdate=date)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    if err is not None:
        warnings.append(f"{metric} unavailable for {date} (fetch failed: {err})")
        normalized = None
        avail = "unavailable"
    elif _present(signal_name, value):
        normalized = norm(value)
        if normalized is None:
            warnings.append(f"{metric} unavailable for {date} (no usable value)")
            avail = "unavailable"
        else:
            avail = "available"
    else:
        normalized = None
        warnings.append(f"{metric} unavailable for {date}")
        avail = "unavailable"

    data = {
        "date": date,
        "metric": metric,
        "availability": avail,
        "signal": normalized,
        "raw": value if avail == "available" else None,
    }
    return success_envelope(
        "metric",
        args.account,
        data,
        params={"metric": metric, "date": date},
        warnings=warnings,
        partial=(avail != "available"),
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    # readiness <today>
    p = subparsers.add_parser(
        "readiness",
        help="Daily readiness inputs envelope: signals + availability + baseline deltas (S08)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_today = sub.add_parser(
        "today",
        help="Fetch the readiness signal set + rolling baseline + suggested_tier for a date",
        parents=parents,
    )
    p_today.add_argument(
        "--date", default="today", help="YYYY-MM-DD | today | yesterday (default: today)"
    )
    p_today.add_argument(
        "--save", action="store_true",
        help="Write the readiness section of memory/garmin/snapshots/<date>.json",
    )
    p_today.set_defaults(_handler=cmd_today)

    handlers["readiness"] = _dispatch_readiness

    # metric <signal> --date  (top-level, mirrors PLAN §1.1 surface)
    pm = subparsers.add_parser(
        "metric",
        help="Single readiness signal accessor (hrv|sleep|rhr|body-battery|stress|...)",
        parents=parents,
    )
    pm.add_argument(
        "metric",
        help="hrv|sleep|rhr|body-battery|stress|spo2|respiration|"
        "training-status|training-readiness|morning-readiness|race-predictions",
    )
    pm.add_argument("--date", default="today", help="YYYY-MM-DD | today | yesterday")
    pm.set_defaults(_handler=cmd_metric)
    handlers["metric"] = cmd_metric

    return handlers


def _dispatch_readiness(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("readiness requires a subcommand: today")
    return handler(args)

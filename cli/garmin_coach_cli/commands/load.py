"""Training Load & Adaptation analysis INPUTS (S10).

The CLI assembles clean, DETERMINISTIC load/adaptation inputs and computes the
quantitative pieces that are pure arithmetic — acute (7-day) vs chronic
(28-day) load, the ACWR (acute:chronic ratio) injury-risk PROXY, weekly volume
by sport, intensity distribution, rest days, monotony, and a recovery-index
summary. The RISK CLASSIFICATION + adjustment recommendations are the AGENT'S
job per the garmin-load SKILL.md. ACWR is a proxy, not a verdict.

Subcommands:
    load progress --start --end [--metric distance|duration|elevationGain|movingDuration]
        get_progress_summary_between_dates passthrough (volume by activity type).

    load assess [--save] [--end today|YYYY-MM-DD]
        The core S10 analysis inputs in ONE envelope:
          - acute (trailing 7d) vs chronic (trailing 28d) training load + ACWR
            (acute_per_day / chronic_per_day). Load proxy per activity = Garmin's
            activityTrainingLoad when present; else a documented duration*intensity
            fallback.
          - weekly volume by sport (duration + distance), intensity distribution
            (easy vs hard by HR/training-effect), long-session exposure, rest days.
          - adaptation metrics: VO2max + training status (from get_training_status),
            race predictions, endurance score, hill score, running tolerance,
            lactate threshold (each fetched under the abort/degrade contract).
          - recovery_index: reuses readiness signals (RHR vs 7-day mean, Body
            Battery, all-day stress, training readiness). HRV + sleep are NULL on
            this account -> labeled, not substituted.
          - flags: load spike (sharp acute increase), monotony (too-similar /
            too-little-easy), missing recovery week.
        --save writes load_state.json (§7.7).

weekly <steps|stress|intensity> --weeks N
    Weekly aggregates passthrough (get_weekly_steps/stress/intensity_minutes).

metric <running-tolerance|endurance-score|hill-score> [--start --end]
    Adaptation-metric accessors. (Readiness owns the daily-signal `metric`;
    these three adaptation metrics live HERE under `load metric` to avoid a
    top-level `metric` registration collision — documented in SKILL.md.)

Resilience (S32): every getter runs under sweep.fetch_under_contract — an
ordinary null/blip degrades that signal to "unavailable" and the assembly
continues; a 429 (exit 4) or 401 (exit 3) aborts the whole assembly.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from .. import cache, client_factory, dates, errors, memstore, sweep
from ..jsonio import success_envelope

LOAD_STATE_FILE = "load_state.json"

ACUTE_DAYS = 7
CHRONIC_DAYS = 28
LONG_SESSION_MIN = 90  # minutes; a "long" endurance session
PROGRESS_METRICS = {"distance", "duration", "elevationGain", "movingDuration"}


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _window(end: str, days: int) -> tuple[str, str]:
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    s = e - _dt.timedelta(days=days - 1)
    return s.isoformat(), e.isoformat()


def _act_type(a: dict[str, Any]) -> str:
    at = a.get("activityType") or {}
    if isinstance(at, dict):
        return at.get("typeKey") or "unknown"
    return "unknown"


def _activity_load_proxy(a: dict[str, Any]) -> tuple[float, str]:
    """Per-activity load value + the SOURCE used.

    Prefer Garmin's activityTrainingLoad. Fallback (documented): duration in
    minutes scaled by an intensity factor derived from aerobic+anaerobic
    training effect (TE 0-5 -> factor ~0.5..1.5), so a hard hour weighs more
    than an easy hour. If even duration is missing, contributes 0.
    """
    tl = a.get("activityTrainingLoad")
    if isinstance(tl, (int, float)) and tl > 0:
        return float(tl), "activityTrainingLoad"
    dur_s = a.get("duration") or a.get("movingDuration") or 0
    if not isinstance(dur_s, (int, float)) or dur_s <= 0:
        return 0.0, "none"
    minutes = dur_s / 60.0
    ate = a.get("aerobicTrainingEffect") or 0
    nte = a.get("anaerobicTrainingEffect") or 0
    te = max(ate if isinstance(ate, (int, float)) else 0,
             nte if isinstance(nte, (int, float)) else 0)
    factor = 0.5 + (te / 5.0) if te else 1.0  # 0.5..1.5
    return round(minutes * factor, 1), "duration_x_intensity_fallback"


# TE-based easy/hard threshold. NOTE (S1 review): aerobicTrainingEffect is a
# WEAK proxy for "hard" — a long EASY/aerobic run accumulates TE>=3.0 from
# duration alone, so a pure-TE threshold over-counts long easy runs as "hard"
# and inflates the `too_little_easy` flag. Raised 3.0 -> 3.5 to reduce the most
# common false positives, but the split stays LOW confidence and is hedged in
# the envelope + garmin-load SKILL.md. Prefer HR-zone share when available.
HARD_TE_THRESHOLD = 3.5


def _is_hard(a: dict[str, Any]) -> bool | None:
    """Easy/hard classification from training effect, else None (unknown).

    LOW-CONFIDENCE proxy: TE rises with duration, so long easy runs can cross
    the threshold. The agent must hedge per garmin-load SKILL.md, not assert
    "too little easy" as fact.
    """
    ate = a.get("aerobicTrainingEffect")
    nte = a.get("anaerobicTrainingEffect")
    te = None
    for v in (ate, nte):
        if isinstance(v, (int, float)):
            te = v if te is None else max(te, v)
    if te is None:
        return None
    return te >= HARD_TE_THRESHOLD


def _mean(vals: list[float]) -> float | None:
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 2) if vals else None


def _stdev(vals: list[float]) -> float | None:
    vals = [v for v in vals if isinstance(v, (int, float))]
    if len(vals) < 2:
        return None
    m = sum(vals) / len(vals)
    var = sum((v - m) ** 2 for v in vals) / len(vals)
    return round(var ** 0.5, 2)


# ---------------------- core load / ACWR computation --------------------- #


def compute_load(activities: list[dict[str, Any]], end: str) -> dict[str, Any]:
    """Compute acute/chronic load, ACWR, weekly volume, intensity, monotony.

    Pure function over a list of activity summaries (each a dict with the
    get_activities_by_date fields). Deterministic and unit-tested directly.
    Empty/short windows degrade gracefully (None ACWR + a reason).
    """
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    acute_start = e - _dt.timedelta(days=ACUTE_DAYS - 1)
    chronic_start = e - _dt.timedelta(days=CHRONIC_DAYS - 1)

    acute_load = 0.0
    chronic_load = 0.0
    sources: set[str] = set()
    by_sport: dict[str, dict[str, float]] = {}
    daily_load: dict[str, float] = {}
    days_with_activity: set[str] = set()
    long_sessions = 0
    hard_n = 0
    easy_n = 0
    unknown_intensity_n = 0
    n_in_chronic = 0

    for a in activities:
        if not isinstance(a, dict):
            continue
        day = _activity_day(a)
        if day is None:
            continue
        if day < chronic_start or day > e:
            continue
        n_in_chronic += 1
        load, src = _activity_load_proxy(a)
        sources.add(src)
        chronic_load += load
        daily_load[day.isoformat()] = daily_load.get(day.isoformat(), 0.0) + load
        days_with_activity.add(day.isoformat())
        if day >= acute_start:
            acute_load += load

        sport = _act_type(a)
        rec = by_sport.setdefault(sport, {"count": 0, "duration_min": 0.0, "distance_km": 0.0, "load": 0.0})
        rec["count"] += 1
        dur_s = a.get("duration") or 0
        if isinstance(dur_s, (int, float)):
            rec["duration_min"] += round(dur_s / 60.0, 1)
            if dur_s / 60.0 >= LONG_SESSION_MIN:
                long_sessions += 1
        dist_m = a.get("distance") or 0
        if isinstance(dist_m, (int, float)):
            rec["distance_km"] += round(dist_m / 1000.0, 2)
        rec["load"] += load

        hard = _is_hard(a)
        if hard is True:
            hard_n += 1
        elif hard is False:
            easy_n += 1
        else:
            unknown_intensity_n += 1

    acute_per_day = round(acute_load / ACUTE_DAYS, 2)
    chronic_per_day = round(chronic_load / CHRONIC_DAYS, 2)
    if chronic_per_day > 0:
        acwr = round(acute_per_day / chronic_per_day, 2)
        acwr_reason = None
    else:
        acwr = None
        acwr_reason = "no chronic-window load (no activities in 28d, or no load values)"

    rest_days = CHRONIC_DAYS - len(days_with_activity)

    # monotony (Foster): mean daily load / stdev of daily load over the chronic
    # window, counting zero-load days. High monotony = too-similar daily load.
    daily_series = [daily_load.get((chronic_start + _dt.timedelta(days=i)).isoformat(), 0.0)
                    for i in range(CHRONIC_DAYS)]
    dmean = _mean(daily_series)
    dstd = _stdev(daily_series)
    monotony = round(dmean / dstd, 2) if (dmean and dstd and dstd > 0) else None

    classified = hard_n + easy_n
    easy_pct = round(100.0 * easy_n / classified, 1) if classified else None

    for rec in by_sport.values():
        rec["duration_min"] = round(rec["duration_min"], 1)
        rec["distance_km"] = round(rec["distance_km"], 2)
        rec["load"] = round(rec["load"], 1)

    return {
        "end": end,
        "acute_window": {"start": acute_start.isoformat(), "end": end, "days": ACUTE_DAYS, "load": round(acute_load, 1), "per_day": acute_per_day},
        "chronic_window": {"start": chronic_start.isoformat(), "end": end, "days": CHRONIC_DAYS, "load": round(chronic_load, 1), "per_day": chronic_per_day},
        "acwr": acwr,
        "acwr_reason": acwr_reason,
        "n_activities_28d": n_in_chronic,
        "load_source": sorted(sources) or ["none"],
        "weekly_volume_by_sport": by_sport,
        "intensity_distribution": {
            "easy_sessions": easy_n,
            "hard_sessions": hard_n,
            "unknown_intensity_sessions": unknown_intensity_n,
            "easy_pct_of_classified": easy_pct,
            "classification_method": f"training_effect>={HARD_TE_THRESHOLD}",
            "confidence": "low",
            "caveat": (
                "TE-based easy/hard split is a LOW-confidence proxy: training "
                "effect rises with duration, so long EASY runs can be miscounted "
                "as hard. Prefer per-activity HR-zone share when available; do "
                "NOT assert 'too little easy' as fact (garmin-load SKILL.md)."
            ),
        },
        "long_sessions_28d": long_sessions,
        "rest_days_28d": rest_days,
        "monotony": monotony,
        "daily_load_series": {(chronic_start + _dt.timedelta(days=i)).isoformat(): round(daily_series[i], 1) for i in range(CHRONIC_DAYS)},
    }


def _activity_day(a: dict[str, Any]) -> _dt.date | None:
    raw = a.get("startTimeLocal") or a.get("startTimeGMT")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return _dt.datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def detect_flags(load: dict[str, Any]) -> dict[str, Any]:
    """Deterministic load flags. The agent does the final risk verdict."""
    flags: list[str] = []
    acwr = load.get("acwr")
    acwr_band = None
    if isinstance(acwr, (int, float)):
        if acwr > 1.5:
            acwr_band = "high (>1.5): markedly elevated injury-risk proxy"
            flags.append("acwr_high")
        elif acwr > 1.3:
            acwr_band = "elevated (1.3-1.5): caution zone"
            flags.append("acwr_elevated")
        elif acwr < 0.8:
            acwr_band = "low (<0.8): detraining/undertraining zone"
            flags.append("acwr_low")
        else:
            acwr_band = "optimal (0.8-1.3): sweet spot"

    # spike: acute per-day >> chronic per-day even if ACWR not yet computed band
    ac = load.get("acute_window", {}).get("per_day")
    ch = load.get("chronic_window", {}).get("per_day")
    if isinstance(ac, (int, float)) and isinstance(ch, (int, float)) and ch > 0 and ac > 1.5 * ch:
        flags.append("acute_load_spike")

    mono = load.get("monotony")
    if isinstance(mono, (int, float)) and mono >= 2.0:
        flags.append("high_monotony")

    idist = load.get("intensity_distribution", {})
    easy_pct = idist.get("easy_pct_of_classified")
    if isinstance(easy_pct, (int, float)) and easy_pct < 50 and (idist.get("easy_sessions", 0) + idist.get("hard_sessions", 0)) >= 4:
        # LOW confidence (S1): the TE-based hard count over-classifies long easy
        # runs. Suffix marks it so the agent hedges instead of asserting.
        flags.append("too_little_easy_low_confidence")

    if isinstance(load.get("rest_days_28d"), int) and load["rest_days_28d"] <= 2:
        flags.append("few_rest_days")

    return {
        "acwr_band": acwr_band,
        "flags": flags,
        "note": (
            "Deterministic flags over the computed inputs ONLY. ACWR is an "
            "injury-risk PROXY, not a verdict; the garmin-load SKILL.md applies "
            "the full risk classification with its own evidence."
        ),
    }


# ---------------------- adaptation + recovery inputs --------------------- #


def _adaptation_metrics(args: Any, client: Any, end: str) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Fetch adaptation metrics under the abort/degrade contract."""
    chr_start, _ = _window(end, CHRONIC_DAYS)
    specs: dict[str, tuple[tuple, Callable[[], Any]]] = {
        "training_status": ((end,), lambda: client.get_training_status(end)),
        "race_predictions": ((), lambda: client.get_race_predictions()),
        "endurance_score": ((end,), lambda: client.get_endurance_score(end)),
        "hill_score": ((end,), lambda: client.get_hill_score(end)),
        "running_tolerance": ((chr_start, end), lambda: client.get_running_tolerance(chr_start, end)),
        "lactate_threshold": (("latest",), lambda: client.get_lactate_threshold(latest=True)),
    }
    out: dict[str, Any] = {}
    avail: dict[str, str] = {}
    warnings: list[str] = []
    for name, (key, fn) in specs.items():
        value, err = sweep.fetch_under_contract(args.account, f"load.{name}", key, fn, cdate=end)
        if err is not None:
            avail[name] = "unavailable"
            warnings.append(f"{name} unavailable for {end} (fetch failed: {err})")
            continue
        if value in (None, {}, []):
            avail[name] = "unavailable"
            warnings.append(f"{name} unavailable for {end}")
            continue
        out[name] = _norm_adaptation(name, value)
        avail[name] = "available"
    return out, avail, warnings


def _norm_adaptation(name: str, v: Any) -> Any:
    if name == "training_status" and isinstance(v, dict):
        vo2 = (v.get("mostRecentVO2Max") or {}).get("generic") or {}
        latest = (v.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData") or {}
        rec = next((r for r in latest.values() if isinstance(r, dict)), {})
        acwr = rec.get("acuteTrainingLoadDTO") or {}
        return {
            "vo2max": vo2.get("vo2MaxValue"),
            "training_status": rec.get("trainingStatusFeedbackPhrase"),
            "acwr_status": acwr.get("acwrStatus"),
            "acute_load": acwr.get("acuteTrainingLoad"),
            "weekly_avg_load": acwr.get("dailyTrainingLoadAcute") or acwr.get("dailyAcuteChronicWorkloadRatio"),
        }
    if name == "race_predictions" and isinstance(v, dict):
        return {k: v.get(k) for k in ("time5K", "time10K", "timeHalfMarathon", "timeMarathon") if k in v}
    return v  # endurance/hill/tolerance/lactate: pass the payload through


def _recovery_index(args: Any, client: Any, end: str) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Recovery-index inputs reusing readiness signals (RHR/BB/stress/TR).

    HRV + sleep are NULL on this account -> explicitly labeled, never substituted.
    """
    avail: dict[str, str] = {}
    warnings: list[str] = []
    signals: dict[str, Any] = {}

    hr, hr_err = sweep.fetch_under_contract(args.account, "load.heart_rates", (end,), lambda: client.get_heart_rates(end), cdate=end)
    if hr_err or not isinstance(hr, dict):
        avail["rhr"] = "unavailable"
        warnings.append(f"resting HR unavailable for {end}")
    else:
        rhr = hr.get("restingHeartRate")
        rhr7 = hr.get("lastSevenDaysAvgRestingHeartRate")
        if rhr is not None:
            signals["rhr"] = {"resting_hr_bpm": rhr, "seven_day_avg": rhr7,
                              "delta_vs_7day": round(rhr - rhr7, 1) if isinstance(rhr7, (int, float)) else None}
            avail["rhr"] = "available"
        else:
            avail["rhr"] = "unavailable"
            warnings.append(f"resting HR unavailable for {end}")

    bb, bb_err = sweep.fetch_under_contract(args.account, "load.body_battery", (end,), lambda: client.get_body_battery(end), cdate=end)
    if bb_err or not bb:
        avail["body_battery"] = "unavailable"
        warnings.append(f"body battery unavailable for {end}")
    else:
        rec = bb[0] if isinstance(bb, list) and bb else (bb if isinstance(bb, dict) else {})
        arr = rec.get("bodyBatteryValuesArray") or [] if isinstance(rec, dict) else []
        cur = arr[-1][1] if arr and isinstance(arr[-1], (list, tuple)) and len(arr[-1]) >= 2 else None
        if cur is not None:
            signals["body_battery"] = {"current_level": cur, "charged": rec.get("charged"), "drained": rec.get("drained")}
            avail["body_battery"] = "available"
        else:
            avail["body_battery"] = "unavailable"
            warnings.append(f"body battery unavailable for {end}")

    st, st_err = sweep.fetch_under_contract(args.account, "load.stress", (end,), lambda: client.get_all_day_stress(end), cdate=end)
    # Garmin uses a NEGATIVE sentinel (e.g. -1/-2) for "no stress data recorded"
    # (device not worn that day). Treat it as unavailable, NOT as a real stress
    # value of -1 (§2.3 "unavailable, not normal") — mirrors the readiness module.
    _avg_stress = st.get("avgStressLevel") if isinstance(st, dict) else None
    if st_err or not isinstance(st, dict) or not isinstance(_avg_stress, (int, float)) or _avg_stress < 0:
        avail["stress"] = "unavailable"
        warnings.append(f"all-day stress unavailable for {end}")
    else:
        signals["stress"] = {"avg_stress": _avg_stress, "max_stress": st.get("maxStressLevel")}
        avail["stress"] = "available"

    tr, tr_err = sweep.fetch_under_contract(args.account, "load.training_readiness", (end,), lambda: client.get_training_readiness(end), cdate=end)
    trrec = tr[0] if isinstance(tr, list) and tr else (tr if isinstance(tr, dict) else None)
    if tr_err or not isinstance(trrec, dict) or trrec.get("score") is None:
        avail["training_readiness"] = "unavailable"
        warnings.append(f"training readiness unavailable for {end}")
    else:
        signals["training_readiness"] = {"score": trrec.get("score"), "level": trrec.get("level"),
                                         "acwr_feedback": trrec.get("acwrFactorFeedback")}
        avail["training_readiness"] = "available"

    # HRV + sleep: known-NULL on this account; label, do not substitute.
    avail["hrv"] = "unavailable"
    avail["sleep"] = "unavailable"
    warnings.append("HRV unavailable on this account (not recorded) — recovery index computed without it")
    warnings.append("sleep unavailable on this account (not recorded) — recovery index computed without it")

    # A coarse recovery score over PRESENT signals only (0-100; higher=better).
    score, score_n = _recovery_score(signals)
    return {
        "inputs": signals,
        "availability": avail,
        "score": score,
        "score_basis_signals": score_n,
        "note": "Recovery index over PRESENT signals only (HRV+sleep null here). Higher is better.",
    }, avail, warnings


def _recovery_score(signals: dict[str, Any]) -> tuple[int | None, int]:
    parts: list[float] = []
    tr = (signals.get("training_readiness") or {}).get("score")
    if isinstance(tr, (int, float)):
        parts.append(float(tr))
    bb = (signals.get("body_battery") or {}).get("current_level")
    if isinstance(bb, (int, float)):
        parts.append(float(bb))
    st = (signals.get("stress") or {}).get("avg_stress")
    if isinstance(st, (int, float)):
        parts.append(max(0.0, 100.0 - float(st)))  # invert: low stress -> high recovery
    rhr_d = (signals.get("rhr") or {}).get("delta_vs_7day")
    if isinstance(rhr_d, (int, float)):
        parts.append(max(0.0, min(100.0, 75.0 - rhr_d * 5.0)))  # at-baseline ~75, +5bpm ~50
    if not parts:
        return None, 0
    return round(sum(parts) / len(parts)), len(parts)


# ------------------------------- handlers -------------------------------- #


def cmd_progress(args: Any) -> dict[str, Any]:
    metric = args.metric
    if metric not in PROGRESS_METRICS:
        raise errors.BadInputError(f"unknown --metric '{metric}'; choose: {', '.join(sorted(PROGRESS_METRICS))}")
    start = dates.resolve_date(args.start)
    end = dates.resolve_date(args.end)
    if start > end:
        raise errors.BadInputError(f"start ({start}) is after end ({end})")
    client = _client(args)
    value = cache.cached(args.account, f"load.progress.{metric}", (start, end), lambda: client.get_progress_summary_between_dates(start, end, metric=metric), cdate=end)
    present = value not in (None, {}, [])
    return success_envelope(
        "load progress", args.account,
        {"metric": metric, "start": start, "end": end, "summary": value},
        params={"metric": metric, "start": start, "end": end},
        warnings=[] if present else [f"progress summary unavailable for {start}..{end}"],
        partial=not present,
    )


def cmd_weekly(args: Any) -> dict[str, Any]:
    kind = args.kind
    weeks = max(1, int(args.weeks))
    end, tz_warning = dates.resolve_date_with_warning("today")
    client = _client(args)
    start, _ = _window(end, weeks * 7)
    fetchers: dict[str, Callable[[], Any]] = {
        "steps": lambda: client.get_weekly_steps(end, weeks),
        "stress": lambda: client.get_weekly_stress(end, weeks),
        "intensity": lambda: client.get_weekly_intensity_minutes(start, end),
    }
    if kind not in fetchers:
        raise errors.BadInputError(f"unknown weekly kind '{kind}'; choose: steps | stress | intensity")
    value = cache.cached(args.account, f"weekly.{kind}", (start, end, weeks), fetchers[kind], cdate=end)
    present = value not in (None, {}, [])
    warnings = [] if present else [f"weekly {kind} unavailable"]
    if tz_warning:
        warnings.append(tz_warning)
    return success_envelope(
        "weekly", args.account,
        {"kind": kind, "weeks": weeks, "end": end, "values": value},
        params={"kind": kind, "weeks": weeks},
        warnings=warnings,
        partial=not present,
    )


_LOAD_METRIC_MAP = {
    "running-tolerance": "running_tolerance",
    "endurance-score": "endurance_score",
    "hill-score": "hill_score",
}


def cmd_metric(args: Any) -> dict[str, Any]:
    metric = args.metric
    if metric not in _LOAD_METRIC_MAP:
        raise errors.BadInputError(f"unknown load metric '{metric}'; choose: {', '.join(sorted(_LOAD_METRIC_MAP))}")
    end = dates.resolve_date(getattr(args, "end", None) or "today")
    start = dates.resolve_date(args.start) if getattr(args, "start", None) else _window(end, CHRONIC_DAYS)[0]
    client = _client(args)
    fetchers: dict[str, Callable[[], Any]] = {
        "running-tolerance": lambda: client.get_running_tolerance(start, end),
        "endurance-score": lambda: client.get_endurance_score(end),
        "hill-score": lambda: client.get_hill_score(end),
    }
    value, err = sweep.fetch_under_contract(args.account, f"load.metric.{metric}", (start, end), fetchers[metric], cdate=end)
    if err is not None:
        return success_envelope("load metric", args.account, {"metric": metric, "value": None},
                                params={"metric": metric, "start": start, "end": end},
                                warnings=[f"{metric} unavailable (fetch failed: {err})"], partial=True)
    present = value not in (None, {}, [])
    return success_envelope(
        "load metric", args.account, {"metric": metric, "start": start, "end": end, "value": value},
        params={"metric": metric, "start": start, "end": end},
        warnings=[] if present else [f"{metric} unavailable"],
        partial=not present,
    )


def cmd_assess(args: Any) -> dict[str, Any]:
    end, tz_warning = dates.resolve_date_with_warning(getattr(args, "end", None) or "today")
    client = _client(args)
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    chr_start, _ = _window(end, CHRONIC_DAYS)
    activities, act_err = sweep.fetch_under_contract(
        args.account, "load.activities", (chr_start, end),
        lambda: client.get_activities_by_date(chr_start, end), cdate=end,
    )
    if act_err is not None:
        warnings.append(f"activities unavailable for {chr_start}..{end} (fetch failed: {act_err})")
        activities = []
    activities = activities or []

    load = compute_load(activities, end)
    flags = detect_flags(load)
    adaptation, adapt_avail, adapt_warn = _adaptation_metrics(args, client, end)
    warnings.extend(adapt_warn)
    recovery, rec_avail, rec_warn = _recovery_index(args, client, end)
    warnings.extend(rec_warn)

    if not activities:
        warnings.append(f"no activities found in {chr_start}..{end} — load/ACWR cannot be computed")

    availability: dict[str, str] = {
        "activities": "available" if activities else "unavailable",
        **{f"adaptation.{k}": v for k, v in adapt_avail.items()},
        **{f"recovery.{k}": v for k, v in rec_avail.items()},
    }
    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability)
    partial = n_avail < n_total
    confidence = ("high" if load.get("acwr") is not None and n_avail >= n_total * 0.7
                  else "medium" if load.get("acwr") is not None or n_avail >= n_total * 0.5
                  else "low")

    trend = _trend_direction(load, flags)

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-load", confidence, availability)
        state = {
            **header,
            "date_range": {"start": chr_start, "end": end},
            "acute_window": load["acute_window"],
            "chronic_window": load["chronic_window"],
            "acwr": load["acwr"],
            "acwr_reason": load["acwr_reason"],
            "acwr_band": flags["acwr_band"],
            "load_source": load["load_source"],
            "weekly_volume_by_sport": load["weekly_volume_by_sport"],
            "intensity_distribution": load["intensity_distribution"],
            "long_sessions_28d": load["long_sessions_28d"],
            "rest_days_28d": load["rest_days_28d"],
            "monotony": load["monotony"],
            "flags": flags["flags"],
            "adaptation_metrics": adaptation,
            "recovery_index": {"inputs": recovery["inputs"], "score": recovery["score"],
                               "availability": recovery["availability"]},
            "trend_direction": trend,
            "confidence": confidence,
            "missing_signals": [k for k, v in availability.items() if v != "available"],
        }
        path = memstore.memory_path(LOAD_STATE_FILE)
        memstore.merge_and_write(path, state)
        saved_path = str(path)

    data = {
        "date_range": {"start": chr_start, "end": end},
        "load": load,
        "flags": flags,
        "trend_direction": trend,
        "adaptation_metrics": adaptation,
        "recovery_index": recovery,
        "availability": availability,
        "signals_available": n_avail,
        "signals_total": n_total,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
    }
    return success_envelope(
        "load assess", args.account, data,
        params={"end": end, "save": bool(getattr(args, "save", False))},
        warnings=warnings, partial=partial,
    )


def _trend_direction(load: dict[str, Any], flags: dict[str, Any]) -> str:
    acwr = load.get("acwr")
    if not isinstance(acwr, (int, float)):
        return "unknown"
    if "acute_load_spike" in flags["flags"] or acwr > 1.5:
        return "ramping_up_sharply"
    if acwr > 1.3:
        return "ramping_up"
    if acwr < 0.8:
        return "detraining"
    return "stable"


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "load",
        help="Training load & adaptation analysis: progress, assess (ACWR), metric (S10)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_prog = sub.add_parser("progress", help="Progress summary (volume by activity type) between dates", parents=parents)
    p_prog.add_argument("--start", required=True, help="YYYY-MM-DD | today | yesterday")
    p_prog.add_argument("--end", required=True, help="YYYY-MM-DD | today | yesterday")
    p_prog.add_argument("--metric", default="distance", help="distance | duration | elevationGain | movingDuration")
    p_prog.set_defaults(_handler=cmd_progress)

    p_assess = sub.add_parser("assess", help="Core S10 analysis inputs: acute/chronic load + ACWR + recovery index", parents=parents)
    p_assess.add_argument("--end", default="today", help="YYYY-MM-DD | today | yesterday (window end; default today)")
    p_assess.add_argument("--save", action="store_true", help="Write memory/garmin/load_state.json (§7.7)")
    p_assess.set_defaults(_handler=cmd_assess)

    p_metric = sub.add_parser("metric", help="Adaptation metric: running-tolerance | endurance-score | hill-score", parents=parents)
    p_metric.add_argument("metric", help="running-tolerance | endurance-score | hill-score")
    p_metric.add_argument("--start", default=None, help="YYYY-MM-DD (default: 28d before end)")
    p_metric.add_argument("--end", default="today", help="YYYY-MM-DD | today | yesterday")
    p_metric.set_defaults(_handler=cmd_metric)

    handlers["load"] = _dispatch_load

    # weekly <steps|stress|intensity> --weeks N  (top-level, mirrors PLAN §1.1)
    pw = subparsers.add_parser("weekly", help="Weekly aggregates: steps | stress | intensity --weeks N", parents=parents)
    pw.add_argument("kind", help="steps | stress | intensity")
    pw.add_argument("--weeks", type=int, default=6, help="number of trailing weeks (default 6)")
    pw.set_defaults(_handler=cmd_weekly)
    handlers["weekly"] = cmd_weekly

    return handlers


def _dispatch_load(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError("load requires a subcommand: progress | assess | metric")
    return handler(args)

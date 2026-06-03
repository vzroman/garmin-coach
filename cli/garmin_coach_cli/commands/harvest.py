"""Historical Data Harvester (S07) — infrastructure, not a standalone skill.

Subcommands:
    harvest daily-sync --date <YYYY-MM-DD|today|yesterday> [--save]
        The morning sweep: summary, heart-rates, rhr, hrv, sleep, stress
        (all-day), body-battery, respiration, spo2, intensity-minutes,
        training-readiness, training-status, and activities for the date.
        ONE envelope with a per-metric availability map. Each missing/null
        metric -> a warnings[] entry ("<metric> unavailable for <date>") and
        sets partial:true (§2.3 "unavailable, not normal").

        Degrade-gracefully (S32) vs. abort (S07/R7): an ordinary per-metric
        failure (null/empty data, a transient connection blip) is recorded as
        "unavailable" and the sweep continues. But TWO failure classes abort
        the whole sweep immediately, because continuing would just be a retry
        storm against an endpoint that will keep failing:
          - RateLimitError (HTTP 429): re-raised -> CLI exits 4 (rate_limit)
            with retry_after. A 429 is a pause signal for the WHOLE account.
          - AuthError (HTTP 401): re-raised -> CLI exits 3 (auth). A 401 means
            the session is dead, so every subsequent call would also 401.
        The raw garminconnect exception is mapped via
        errors.map_library_exception() inside the per-metric loop so these
        classes are detected reliably (the cache layer re-raises the raw lib
        exception, not a GcoachError).
        --save writes the canonical Daily Snapshot (§7.4) to
        memory/garmin/snapshots/<date>.json.

    harvest range --metric <steps|stress|intensity|body-battery> --start --end
        Range fetch. steps uses get_daily_steps (auto-chunks >28 days).

    harvest reload --date <date>
        request_reload for stale historical days.

Reads go through a simple file cache (cache.py, long TTL for past dates).
"""

from __future__ import annotations

from typing import Any, Callable

from .. import cache, client_factory, dates, errors, memstore
from ..jsonio import success_envelope

SNAPSHOT_DIR = "snapshots"


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _is_present(metric: str, value: Any) -> bool:
    """Metric-aware presence test.

    Garmin returns empty containers (`{}`, `[]`) for unavailable metrics, and
    for sleep a populated dict whose core value (sleepTimeSeconds) is null.
    """
    if value is None:
        return False
    if isinstance(value, (list, dict)) and len(value) == 0:
        return False
    if metric == "sleep" and isinstance(value, dict):
        dto = value.get("dailySleepDTO") or {}
        return dto.get("sleepTimeSeconds") is not None
    if metric == "hrv" and isinstance(value, dict):
        # hrv payload has hrvSummary when present; {} when absent.
        return bool(value.get("hrvSummary") or value.get("hrvReadings"))
    return True


# Metric -> callable factory keyed on the resolved date. Each entry is a single
# Garmin getter; the sweep runs them all under per-metric isolation.
def _metric_fetchers(client: Any, date: str) -> dict[str, Callable[[], Any]]:
    return {
        "summary": lambda: client.get_user_summary(date),
        "heart_rates": lambda: client.get_heart_rates(date),
        "rhr": lambda: client.get_rhr_day(date),
        "hrv": lambda: client.get_hrv_data(date),
        "sleep": lambda: client.get_sleep_data(date),
        "stress": lambda: client.get_all_day_stress(date),
        "body_battery": lambda: client.get_body_battery(date),
        "respiration": lambda: client.get_respiration_data(date),
        "spo2": lambda: client.get_spo2_data(date),
        "intensity_minutes": lambda: client.get_intensity_minutes_data(date),
        "training_readiness": lambda: client.get_training_readiness(date),
        "training_status": lambda: client.get_training_status(date),
        "activities": lambda: client.get_activities_by_date(date, date),
    }


def _snapshot_from_metrics(date: str, metrics: dict[str, Any]) -> dict[str, Any]:
    """Project the raw metric payloads into the canonical Daily Snapshot (§7.4).

    We keep this conservative: store the raw payloads under `metrics` (audit /
    raw pointer) plus a small normalized header. Downstream readiness/baseline
    skills derive their own interpretations.
    """
    return {
        "date": date,
        "metrics": metrics,
    }


# ------------------------------- handlers -------------------------------- #


def cmd_daily_sync(args: Any) -> dict[str, Any]:
    date, tz_warning = dates.resolve_date_with_warning(args.date)
    client = _client(args)
    fetchers = _metric_fetchers(client, date)

    metrics: dict[str, Any] = {}
    availability: dict[str, str] = {}
    warnings: list[str] = []
    if tz_warning:
        warnings.append(tz_warning)

    for metric, fn in fetchers.items():
        try:
            value = cache.cached(
                args.account, f"daily.{metric}", (date,), fn, cdate=date
            )
        except Exception as exc:  # noqa: BLE001 - per-metric isolation (S32)
            # The cache layer re-raises the RAW garminconnect exception, so map
            # it to our taxonomy here. A 429 (rate_limit) or 401 (auth) is a
            # whole-sweep abort signal — re-raise so __main__ emits the right
            # error envelope and exit code (4 / 3). Everything else (null data,
            # transient connection blips) degrades gracefully and continues.
            mapped = errors.map_library_exception(exc)
            if isinstance(mapped, (errors.RateLimitError, errors.AuthError)):
                raise mapped from exc
            metrics[metric] = None
            availability[metric] = "unavailable"
            warnings.append(
                f"{metric} unavailable for {date} (fetch failed: {type(exc).__name__})"
            )
            continue

        if _is_present(metric, value):
            metrics[metric] = value
            availability[metric] = "available"
        else:
            metrics[metric] = value if value not in (None,) else None
            availability[metric] = "unavailable"
            warnings.append(f"{metric} unavailable for {date}")

    n_avail = sum(1 for v in availability.values() if v == "available")
    n_total = len(availability)
    partial = n_avail < n_total
    confidence = (
        "high" if n_avail == n_total
        else "medium" if n_avail >= n_total * 0.6
        else "low"
    )

    saved_path: str | None = None
    if getattr(args, "save", False):
        header = memstore.common_header("garmin-harvest", confidence, availability)
        snapshot = {**header, **_snapshot_from_metrics(date, metrics)}
        path = memstore.memory_path(SNAPSHOT_DIR, f"{date}.json")
        memstore.merge_and_write(path, snapshot)
        saved_path = str(path)

    data = {
        "date": date,
        "availability": availability,
        "metrics_available": n_avail,
        "metrics_total": n_total,
        "confidence": confidence,
        "saved": saved_path is not None,
        "saved_path": saved_path,
        "metrics": metrics,
    }
    return success_envelope(
        "harvest daily-sync",
        args.account,
        data,
        params={"date": date, "save": bool(getattr(args, "save", False))},
        warnings=warnings,
        partial=partial,
    )


def cmd_range(args: Any) -> dict[str, Any]:
    metric = args.metric
    start = dates.resolve_date(args.start)
    end = dates.resolve_date(args.end)
    if start > end:
        raise errors.BadInputError(f"start ({start}) is after end ({end})")
    client = _client(args)

    fetchers: dict[str, Callable[[], Any]] = {
        # get_daily_steps auto-chunks ranges > 28 days (verified).
        "steps": lambda: client.get_daily_steps(start, end),
        "body-battery": lambda: client.get_body_battery(start, end),
        # weekly aggregates: weeks span back from `end`.
        "stress": lambda: client.get_weekly_stress(end, _weeks_between(start, end)),
        "intensity": lambda: client.get_weekly_intensity_minutes(start, end),
    }
    if metric not in fetchers:
        raise errors.BadInputError(
            f"unknown --metric '{metric}'; choose: {', '.join(sorted(fetchers))}"
        )

    value = cache.cached(
        args.account, f"range.{metric}", (start, end), fetchers[metric], cdate=end
    )
    present = value not in (None, {}, [])
    warnings = [] if present else [f"{metric} unavailable for {start}..{end}"]
    return success_envelope(
        "harvest range",
        args.account,
        {"metric": metric, "start": start, "end": end, "values": value},
        params={"metric": metric, "start": start, "end": end},
        warnings=warnings,
        partial=not present,
    )


def _weeks_between(start: str, end: str) -> int:
    import datetime as _dt

    s = _dt.datetime.strptime(start, "%Y-%m-%d").date()
    e = _dt.datetime.strptime(end, "%Y-%m-%d").date()
    return max(1, (e - s).days // 7 + 1)


def cmd_reload(args: Any) -> dict[str, Any]:
    date = dates.resolve_date(args.date)
    client = _client(args)
    result = client.request_reload(date)
    return success_envelope(
        "harvest reload",
        args.account,
        {"date": date, "result": result},
        params={"date": date},
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "harvest",
        help="Fetch/normalize Garmin data: daily-sync, range, reload (S07 infra)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_sync = sub.add_parser(
        "daily-sync",
        help="Morning sweep of all daily metrics for a date; --save writes snapshot",
        parents=parents,
    )
    p_sync.add_argument("--date", required=True, help="YYYY-MM-DD | today | yesterday")
    p_sync.add_argument(
        "--save", action="store_true", help="Write memory/garmin/snapshots/<date>.json"
    )
    p_sync.set_defaults(_handler=cmd_daily_sync)

    p_range = sub.add_parser(
        "range",
        help="Range fetch for one metric (steps auto-chunks >28 days)",
        parents=parents,
    )
    p_range.add_argument(
        "--metric", required=True, help="steps | stress | intensity | body-battery"
    )
    p_range.add_argument("--start", required=True, help="YYYY-MM-DD | today | yesterday")
    p_range.add_argument("--end", required=True, help="YYYY-MM-DD | today | yesterday")
    p_range.set_defaults(_handler=cmd_range)

    p_reload = sub.add_parser(
        "reload", help="request_reload for a stale historical day", parents=parents
    )
    p_reload.add_argument("--date", required=True, help="YYYY-MM-DD | today | yesterday")
    p_reload.set_defaults(_handler=cmd_reload)

    handlers["harvest"] = _dispatch_harvest
    return handlers


def _dispatch_harvest(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "harvest requires a subcommand: daily-sync | range | reload"
        )
    return handler(args)

"""S14 reconciler (PURE / NO NETWORK) — the rolling-window batch diff brain.

`apply-window` compares a plan's DESIRED workouts in a date window against what
is ACTUALLY on the Garmin calendar, and classifies each desired item into one of
four actions. This module is the deterministic, heavily-unit-tested core; it
makes ZERO network calls and has NO side effects. `commands/workout.py` feeds it
desired items, the actual schedule list, and our provenance records, then
executes the resulting batch under the gate.

## Classification (per DESIRED item)
  - CREATE_AND_SCHEDULE : no template uploaded yet (no garmin_workout_id) and no
        matching calendar entry -> upload the template, then schedule it.
  - SCHEDULE            : the template already exists (garmin_workout_id known)
        but it is not on the calendar in the window -> just schedule it.
  - LEAVE               : a matching calendar entry already exists on the right
        date+sport+name -> idempotent no-op (re-runs converge here).
  - REPLACE             : a COACH-AUTHORED calendar entry exists on that date+sport
        but its workout CHANGED (name differs) -> unschedule the old (destructive)
        + schedule the new. Only ever proposed for items WE authored (provenance).

## SAFETY INVARIANTS (R2/R3/R10)
  1. **Provenance is authoritative for removal.** We only ever REPLACE/unschedule
     a calendar entry whose scheduledWorkoutId appears in OUR provenance
     (audit/plan record). A calendar item we did NOT author is ALWAYS LEAVE — it
     can never be removed or replaced, even if its name/date/sport look identical
     to a desired item. Names only ever PREVENT duplicate creation; they never
     authorize removal.
  2. **Match key** = (date, normalized_sport, normalized_name) where the name is
     lowercased, the `[COACH-TEST]` prefix stripped, and whitespace collapsed.
  3. **Ambiguity is LEAVE.** If a desired item matches >1 calendar entry, or two
     desired items collide on the same match key, we LEAVE (no write) and warn —
     never guess.
  4. **Deterministic ordering + stable fingerprint.** The batch is ordered by
     (date, sport, normalized_name); the fingerprint hashes the ordered
     (action, match_key, ids) tuples so a confirm can detect any drift in either
     the plan or the calendar since the preview.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

# The four batch actions.
CREATE_AND_SCHEDULE = "CREATE_AND_SCHEDULE"
SCHEDULE = "SCHEDULE"
LEAVE = "LEAVE"
REPLACE = "REPLACE"

# Sport aliasing mirrors plan.py so a "run" desired item matches a "running"
# calendar entry. Kept local so reconcile.py stays import-light and pure.
_SPORT_ALIASES = {
    "run": "running", "running": "running", "treadmill_running": "running",
    "trail_running": "running", "track_running": "running",
    "bike": "cycling", "cycling": "cycling", "road_biking": "cycling",
    "indoor_cycling": "cycling", "virtual_ride": "cycling",
    "swim": "swimming", "swimming": "swimming", "lap_swimming": "swimming",
    "open_water_swimming": "swimming", "walk": "walking", "walking": "walking",
    "hike": "hiking", "hiking": "hiking",
}

_TEST_PREFIX = "[COACH-TEST]"
_WS_RE = re.compile(r"\s+")


# ------------------------------ normalization --------------------------- #


def canon_sport(sport: Any) -> str:
    s = str(sport or "").strip().lower()
    return _SPORT_ALIASES.get(s, s)


def normalize_name(name: Any) -> str:
    """Match-key name: strip [COACH-TEST], lowercase, collapse whitespace."""
    n = str(name or "")
    # remove the test prefix (case-insensitively) wherever it leads
    if n.strip().upper().startswith(_TEST_PREFIX):
        n = n.strip()[len(_TEST_PREFIX):]
    n = _WS_RE.sub(" ", n).strip().lower()
    return n


def match_key(date: Any, sport: Any, name: Any) -> tuple[str, str, str]:
    """The (date, normalized_sport, normalized_name) match key."""
    return (str(date or "")[:10], canon_sport(sport), normalize_name(name))


# ------------------------------ indexing -------------------------------- #


def _index_actual(actual: list[dict[str, Any]]) -> dict[tuple, list[dict[str, Any]]]:
    """Index actual calendar entries by match key (date, sport, name)."""
    idx: dict[tuple, list[dict[str, Any]]] = {}
    for a in actual or []:
        if not isinstance(a, dict):
            continue
        k = match_key(a.get("date"), a.get("sport"), a.get("name"))
        idx.setdefault(k, []).append(a)
    return idx


def _index_actual_by_datesport(
    actual: list[dict[str, Any]],
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Index actual calendar entries by (date, sport) — for REPLACE detection."""
    idx: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for a in actual or []:
        if not isinstance(a, dict):
            continue
        k = (str(a.get("date") or "")[:10], canon_sport(a.get("sport")))
        idx.setdefault(k, []).append(a)
    return idx


def _provenance_ids(provenance: list[dict[str, Any]] | None) -> set[str]:
    """The set of scheduledWorkoutIds WE authored (authoritative for removal).

    Accepts a list of records each carrying `garmin_scheduled_workout_id` (e.g.
    our `schedule_workout` audit events) and returns their ids as strings. Only
    these calendar entries may ever be REPLACE'd/unscheduled.
    """
    out: set[str] = set()
    for rec in provenance or []:
        if not isinstance(rec, dict):
            continue
        sid = rec.get("garmin_scheduled_workout_id")
        if sid is not None:
            out.add(str(sid))
    return out


# ------------------------------- classify ------------------------------- #


def reconcile_window(
    desired: list[dict[str, Any]],
    actual: list[dict[str, Any]],
    provenance: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Classify each desired item vs the actual calendar. PURE.

    Args:
      desired: plan workouts in the window, each:
        {agent_workout_id, date, sport, name,
         garmin_workout_id?, garmin_scheduled_workout_id?}
      actual: normalized calendar entries (workout.py _normalize_scheduled shape):
        {scheduledWorkoutId, workoutId, name, date, sport}
      provenance: records proving WE authored a calendar entry (each carries
        garmin_scheduled_workout_id). Authoritative for removal (R2).

    Returns:
      {
        items: [ {action, agent_workout_id, date, sport, name, match_key,
                  garmin_workout_id?, scheduledWorkoutId?,            # for SCHEDULE/LEAVE/REPLACE
                  replace_scheduled_id?, replace_workout_id?,         # REPLACE only
                  reason} ... ]  (deterministically ordered)
        warnings: [...],
        destructive: bool,                # any REPLACE present
        counts: {CREATE_AND_SCHEDULE, SCHEDULE, LEAVE, REPLACE},
        fingerprint_input: <canonical str>,   # what the batch token hashes
        fingerprint: <24-hex>,                # stable batch fingerprint
      }
    """
    warnings: list[str] = []
    our_sids = _provenance_ids(provenance)
    actual_by_key = _index_actual(actual)
    actual_by_ds = _index_actual_by_datesport(actual)

    # Detect desired-item collisions on the same match key (R3 dedup): such
    # items are ambiguous -> LEAVE + warn (never create a duplicate or guess).
    seen_keys: dict[tuple, int] = {}
    for d in desired or []:
        if not isinstance(d, dict):
            continue
        k = match_key(d.get("date"), d.get("sport"), d.get("name"))
        seen_keys[k] = seen_keys.get(k, 0) + 1
    dup_keys = {k for k, n in seen_keys.items() if n > 1}

    items: list[dict[str, Any]] = []
    for d in desired or []:
        if not isinstance(d, dict):
            warnings.append(f"skipping non-object desired item: {d!r}")
            continue
        items.append(
            _classify_one(d, actual_by_key, actual_by_ds, our_sids, dup_keys, warnings)
        )

    # Deterministic ordering: by (date, sport, normalized_name).
    items.sort(key=lambda it: it["match_key"])

    counts = {CREATE_AND_SCHEDULE: 0, SCHEDULE: 0, LEAVE: 0, REPLACE: 0}
    for it in items:
        counts[it["action"]] = counts.get(it["action"], 0) + 1
    destructive = counts[REPLACE] > 0

    fp_input = _fingerprint_input(items)
    fingerprint = hashlib.sha256(fp_input.encode("utf-8")).hexdigest()[:24]

    return {
        "items": items,
        "warnings": warnings,
        "destructive": destructive,
        "counts": counts,
        "fingerprint_input": fp_input,
        "fingerprint": fingerprint,
    }


def _classify_one(
    d: dict[str, Any],
    actual_by_key: dict[tuple, list[dict[str, Any]]],
    actual_by_ds: dict[tuple[str, str], list[dict[str, Any]]],
    our_sids: set[str],
    dup_keys: set[tuple],
    warnings: list[str],
) -> dict[str, Any]:
    date = str(d.get("date") or "")[:10]
    sport = canon_sport(d.get("sport"))
    name = d.get("name")
    k = match_key(date, sport, name)
    base = {
        "agent_workout_id": d.get("agent_workout_id"),
        "date": date,
        "sport": sport,
        "name": name,
        "match_key": list(k),
        "garmin_workout_id": d.get("garmin_workout_id"),
    }

    # Ambiguous: two desired items share this exact match key -> LEAVE + warn.
    if k in dup_keys:
        warnings.append(
            f"ambiguous: multiple desired items share key {k}; leaving "
            f"(no duplicate created)")
        return {**base, "action": LEAVE, "scheduledWorkoutId": None,
                "reason": "ambiguous_desired_duplicate"}

    matches = actual_by_key.get(k, [])
    if len(matches) > 1:
        # The calendar already has >1 entry matching this key -> ambiguous; never
        # guess which to keep/replace. LEAVE + warn.
        warnings.append(
            f"ambiguous: {len(matches)} calendar entries match key {k}; leaving "
            f"(manual review)")
        return {**base, "action": LEAVE,
                "scheduledWorkoutId": matches[0].get("scheduledWorkoutId"),
                "reason": "ambiguous_multiple_calendar_matches"}

    if len(matches) == 1:
        # Exact match (date+sport+name) already on the calendar -> idempotent LEAVE.
        m = matches[0]
        return {**base, "action": LEAVE,
                "scheduledWorkoutId": m.get("scheduledWorkoutId"),
                "reason": "already_scheduled_matching"}

    # No exact name match on that day. Is there a COACH-AUTHORED entry on the same
    # (date, sport) whose name DIFFERS? -> REPLACE (only if WE authored it, R2).
    same_ds = actual_by_ds.get((date, sport), [])
    coach_same_ds = [
        a for a in same_ds if str(a.get("scheduledWorkoutId")) in our_sids
    ]
    noncoach_same_ds = [
        a for a in same_ds if str(a.get("scheduledWorkoutId")) not in our_sids
    ]

    if len(coach_same_ds) == 1 and not _name_matches(coach_same_ds[0], k):
        old = coach_same_ds[0]
        return {
            **base,
            "action": REPLACE,
            "replace_scheduled_id": old.get("scheduledWorkoutId"),
            "replace_workout_id": old.get("workoutId"),
            "replace_old_name": old.get("name"),
            "reason": "coach_authored_changed",
        }

    if len(coach_same_ds) > 1:
        # >1 coach entry on the same day+sport with no exact name match: ambiguous
        # which to replace -> LEAVE + warn (never guess a destructive removal).
        warnings.append(
            f"ambiguous: {len(coach_same_ds)} coach-authored entries on "
            f"{date}/{sport} with no exact name match; leaving (manual review)")
        return {**base, "action": LEAVE, "scheduledWorkoutId": None,
                "reason": "ambiguous_multiple_coach_same_date_sport"}

    # There may be a NON-coach entry on the same day+sport. It is NEVER touched
    # (R2): we do not REPLACE it. The desired item simply gets created+scheduled
    # alongside (different name), OR scheduled if its template already exists.
    if noncoach_same_ds:
        warnings.append(
            f"non-coach calendar entry present on {date}/{sport} "
            f"({noncoach_same_ds[0].get('name')!r}); leaving it untouched and "
            f"adding the coach session alongside")

    if d.get("garmin_workout_id"):
        return {**base, "action": SCHEDULE, "scheduledWorkoutId": None,
                "reason": "template_exists_not_scheduled"}
    return {**base, "action": CREATE_AND_SCHEDULE, "scheduledWorkoutId": None,
            "reason": "new_session"}


def _name_matches(actual_entry: dict[str, Any], desired_key: tuple) -> bool:
    """Whether an actual entry's normalized name == the desired item's."""
    return normalize_name(actual_entry.get("name")) == desired_key[2]


# ------------------------------ fingerprint ----------------------------- #


def _fingerprint_input(items: list[dict[str, Any]]) -> str:
    """Canonical string the batch token hashes (R10 stale-confirm detection).

    Encodes the ORDERED list of (action, match_key, the ids that the action will
    act on). Any change to the plan (a renamed/added/removed desired item) OR the
    calendar (an entry appeared/disappeared, changing an action or an id) shifts
    this string, so a confirm recomputed from the CURRENT reconcile will refuse a
    stale token.
    """
    rows: list[list[Any]] = []
    for it in items:
        rows.append([
            it["action"],
            it["match_key"],
            it.get("garmin_workout_id"),
            it.get("scheduledWorkoutId"),
            it.get("replace_scheduled_id"),
        ])
    return json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

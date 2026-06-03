"""SP-F PURE reconciler unit tests (NO NETWORK).

Covers the four classifications (CREATE_AND_SCHEDULE / SCHEDULE / LEAVE /
REPLACE), idempotency (re-run -> all LEAVE), a changed item -> REPLACE + others
LEAVE, the user-item-safety invariant (an in-window NON-coach calendar item is
ALWAYS LEAVE and never removed/replaced, even with an identical name), dedup /
ambiguous -> LEAVE + warn, provenance-authoritative removal, deterministic
ordering, and the batch fingerprint changing when the plan or calendar drifts.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import reconcile  # noqa: E402

R = reconcile


def _desired(awid, date, sport="running", name=None, wid=None, sid=None):
    return {
        "agent_workout_id": awid, "date": date, "sport": sport,
        "name": name or f"[COACH-TEST] {awid}",
        "garmin_workout_id": wid, "garmin_scheduled_workout_id": sid,
    }


def _actual(sid, date, sport="running", name=None, wid=None):
    return {"scheduledWorkoutId": sid, "workoutId": wid, "date": date,
            "sport": sport, "name": name}


def _prov(sid, wid=None):
    return {"action": "schedule_workout", "garmin_scheduled_workout_id": sid,
            "garmin_workout_id": wid}


def _by_awid(rec):
    return {it["agent_workout_id"]: it for it in rec["items"]}


# ------------------------------ normalization --------------------------- #


def test_normalize_name_strips_prefix_and_collapses():
    assert R.normalize_name("[COACH-TEST]  Easy   Run ") == "easy run"
    assert R.normalize_name("Easy Run") == "easy run"
    assert R.match_key("2035-01-13", "run", "[COACH-TEST] Easy Run") == (
        "2035-01-13", "running", "easy run")


# ------------------------------ classification -------------------------- #


def test_create_and_schedule_when_nothing_exists():
    desired = [_desired("a", "2035-01-13")]
    rec = R.reconcile_window(desired, actual=[], provenance=[])
    it = rec["items"][0]
    assert it["action"] == R.CREATE_AND_SCHEDULE
    assert rec["counts"][R.CREATE_AND_SCHEDULE] == 1
    assert rec["destructive"] is False


def test_schedule_when_template_exists_but_not_on_calendar():
    desired = [_desired("a", "2035-01-13", wid=111)]
    rec = R.reconcile_window(desired, actual=[], provenance=[])
    it = rec["items"][0]
    assert it["action"] == R.SCHEDULE
    assert it["garmin_workout_id"] == 111


def test_leave_when_matching_entry_present():
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run", wid=111)]
    actual = [_actual(9000, "2035-01-13", name="[COACH-TEST] Easy Run", wid=111)]
    rec = R.reconcile_window(desired, actual, provenance=[_prov(9000, 111)])
    it = rec["items"][0]
    assert it["action"] == R.LEAVE
    assert it["scheduledWorkoutId"] == 9000


def test_idempotent_rerun_all_leave():
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run"),
               _desired("b", "2035-01-15", name="[COACH-TEST] Tempo")]
    actual = [_actual(9000, "2035-01-13", name="[COACH-TEST] Easy Run"),
              _actual(9001, "2035-01-15", name="[COACH-TEST] Tempo")]
    rec = R.reconcile_window(desired, actual, provenance=[_prov(9000), _prov(9001)])
    assert all(it["action"] == R.LEAVE for it in rec["items"])
    assert rec["counts"][R.LEAVE] == 2
    assert rec["destructive"] is False


def test_changed_item_replace_others_leave():
    # b's name changed in the plan; its coach-authored calendar entry has the old
    # name on the same date+sport -> REPLACE. a is unchanged -> LEAVE.
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run"),
               _desired("b", "2035-01-15", name="[COACH-TEST] Tempo v2", wid=222)]
    actual = [_actual(9000, "2035-01-13", name="[COACH-TEST] Easy Run"),
              _actual(9001, "2035-01-15", name="[COACH-TEST] Tempo v1", wid=222)]
    rec = R.reconcile_window(desired, actual, provenance=[_prov(9000), _prov(9001, 222)])
    by = _by_awid(rec)
    assert by["a"]["action"] == R.LEAVE
    assert by["b"]["action"] == R.REPLACE
    assert by["b"]["replace_scheduled_id"] == 9001
    assert by["b"]["replace_workout_id"] == 222
    assert rec["destructive"] is True


# --------------------------- USER-ITEM SAFETY (R2) ---------------------- #


def test_non_coach_in_window_item_is_left_never_removed():
    # A NON-coach calendar entry on the same date+sport whose name DIFFERS from
    # the desired item. It must NEVER be REPLACE'd/removed (no provenance); the
    # desired item gets created alongside it.
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run")]
    actual = [_actual(5555, "2035-01-13", name="User Personal Long Run")]
    rec = R.reconcile_window(desired, actual, provenance=[])  # NOT coach-authored
    it = rec["items"][0]
    assert it["action"] == R.CREATE_AND_SCHEDULE          # added alongside
    assert rec["counts"][R.REPLACE] == 0                   # never replaced
    assert rec["destructive"] is False
    assert any("non-coach" in w for w in rec["warnings"])


def test_non_coach_item_with_identical_name_is_leave_not_replace():
    # Even when a non-coach entry's name LOOKS identical to the desired item, it
    # is LEAVE (a match), never a removal. Names only prevent duplicate creation.
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run")]
    actual = [_actual(5555, "2035-01-13", name="[COACH-TEST] Easy Run")]
    rec = R.reconcile_window(desired, actual, provenance=[])  # no provenance
    it = rec["items"][0]
    assert it["action"] == R.LEAVE                         # idempotent no-op
    assert rec["counts"][R.REPLACE] == 0
    assert rec["destructive"] is False


def test_changed_name_but_noncoach_entry_is_not_replaced():
    # Same date+sport, name differs, but the existing entry is NOT ours -> we do
    # NOT REPLACE it; we add the coach session alongside.
    desired = [_desired("a", "2035-01-15", name="[COACH-TEST] Tempo v2", wid=222)]
    actual = [_actual(5555, "2035-01-15", name="Someone Elses Tempo", wid=999)]
    rec = R.reconcile_window(desired, actual, provenance=[])  # 5555 NOT ours
    it = rec["items"][0]
    assert it["action"] == R.SCHEDULE          # template exists -> schedule alongside
    assert rec["counts"][R.REPLACE] == 0


# ------------------------------ dedup / ambiguity ----------------------- #


def test_duplicate_desired_keys_leave_and_warn():
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run"),
               _desired("b", "2035-01-13", name="[COACH-TEST] easy run")]  # same key
    rec = R.reconcile_window(desired, actual=[], provenance=[])
    assert all(it["action"] == R.LEAVE for it in rec["items"])
    assert any("ambiguous" in w for w in rec["warnings"])


def test_ambiguous_multiple_calendar_matches_leave_and_warn():
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run")]
    actual = [_actual(9000, "2035-01-13", name="[COACH-TEST] Easy Run"),
              _actual(9001, "2035-01-13", name="[COACH-TEST] Easy Run")]
    rec = R.reconcile_window(desired, actual, provenance=[_prov(9000), _prov(9001)])
    it = rec["items"][0]
    assert it["action"] == R.LEAVE
    assert any("ambiguous" in w for w in rec["warnings"])


# ------------------------- ordering + fingerprint ----------------------- #


def test_deterministic_ordering():
    desired = [_desired("z", "2035-01-17", name="[COACH-TEST] Z"),
               _desired("a", "2035-01-13", name="[COACH-TEST] A"),
               _desired("m", "2035-01-15", name="[COACH-TEST] M")]
    rec = R.reconcile_window(desired, actual=[], provenance=[])
    dates = [it["date"] for it in rec["items"]]
    assert dates == ["2035-01-13", "2035-01-15", "2035-01-17"]


def test_fingerprint_stable_and_drift_sensitive():
    desired = [_desired("a", "2035-01-13", name="[COACH-TEST] Easy Run")]
    rec1 = R.reconcile_window(desired, actual=[], provenance=[])
    rec2 = R.reconcile_window(desired, actual=[], provenance=[])
    assert rec1["fingerprint"] == rec2["fingerprint"]      # stable

    # Calendar drift: the item now matches -> action flips to LEAVE -> new fp.
    actual = [_actual(9000, "2035-01-13", name="[COACH-TEST] Easy Run")]
    rec3 = R.reconcile_window(desired, actual, provenance=[_prov(9000)])
    assert rec3["fingerprint"] != rec1["fingerprint"]

    # Plan drift: an added desired item -> new fp.
    desired2 = desired + [_desired("b", "2035-01-15", name="[COACH-TEST] Tempo")]
    rec4 = R.reconcile_window(desired2, actual=[], provenance=[])
    assert rec4["fingerprint"] != rec1["fingerprint"]

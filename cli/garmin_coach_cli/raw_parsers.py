"""Confidence-tested PURE parsers for raw/promoted payloads (Phase 4 §5).

Each parser is a small, side-effect-free function that:
  - asserts the validated shape of a representative Garmin payload,
  - extracts the coaching-relevant fields,
  - returns `{confidence, fields, warnings}` where confidence follows the rubric
    (`promoted` for a payload the promoted typed command produced; `validated`
    only if its shape passed; `unvalidated` otherwise), and
  - **FAILS CLOSED**: on any shape mismatch / missing required field / wrong type
    it returns `confidence:"unvalidated"`, `fields:null`, and a warning — it
    NEVER fabricates a value.

The spec names three representative payloads: activity details, workout targets,
and readiness. We provide one parser each PLUS a parser for the promoted
activity-export envelope (so at least one parser serves the newly-promoted
endpoint). All are unit-tested against the SP-1 sanitized real fixtures.
"""

from __future__ import annotations

from typing import Any

# Plausible coaching-field bounds (fail-closed guards, not fabrication).
_HR_MIN, _HR_MAX = 20, 250
_PACE_MIN_S_PER_KM, _PACE_MAX_S_PER_KM = 120.0, 1800.0


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def _fail(reason: str) -> dict[str, Any]:
    """The canonical fail-closed return — never a fabricated value."""
    return {"confidence": "unvalidated", "fields": None, "warnings": [reason]}


# --------------------------- 1) activity details ------------------------- #


def parse_activity_details(payload: Any, *, confidence: str = "promoted") -> dict[str, Any]:
    """Extract coaching fields from a Garmin activity summary (summaryDTO shape).

    Representative payload: `get_activity(id)` / `/activity-service/activity/<id>`.
    Required: activityId (number), summaryDTO with distance/duration/averageHR (in
    plausible bounds). Returns distance_km, duration_min, avg_hr, max_hr,
    avg_pace_s_per_km (derived only when distance>0), training_load,
    training_effect. Fail-closed on any missing/implausible required field.
    """
    if not isinstance(payload, dict):
        return _fail("activity details payload is not an object")
    aid = payload.get("activityId")
    if not isinstance(aid, (int, float)) or isinstance(aid, bool):
        return _fail("activity details missing a numeric activityId")
    s = payload.get("summaryDTO")
    if not isinstance(s, dict):
        return _fail("activity details missing summaryDTO")
    dist = _num(s.get("distance"))
    dur = _num(s.get("duration"))
    avg_hr = _num(s.get("averageHR"))
    if dist is None or dur is None:
        return _fail("activity details missing distance/duration")
    if dur <= 0:
        return _fail("activity details has non-positive duration")
    if avg_hr is None or not (_HR_MIN <= avg_hr <= _HR_MAX):
        return _fail(f"activity details averageHR missing or out of bounds [{_HR_MIN},{_HR_MAX}]")
    fields: dict[str, Any] = {
        "activity_id": int(aid),
        "distance_km": round(dist / 1000.0, 3),
        "duration_min": round(dur / 60.0, 2),
        "avg_hr": round(avg_hr, 1),
    }
    max_hr = _num(s.get("maxHR"))
    if max_hr is not None and _HR_MIN <= max_hr <= _HR_MAX:
        fields["max_hr"] = round(max_hr, 1)
    # pace only when distance is meaningful, and only if plausible
    if dist > 0:
        pace = dur / (dist / 1000.0)
        if _PACE_MIN_S_PER_KM <= pace <= _PACE_MAX_S_PER_KM:
            fields["avg_pace_s_per_km"] = round(pace, 1)
    tl = _num(s.get("activityTrainingLoad"))
    if tl is not None and tl >= 0:
        fields["training_load"] = round(tl, 1)
    te = _num(s.get("trainingEffect"))
    if te is not None and 0 <= te <= 6:
        fields["aerobic_training_effect"] = round(te, 2)
    return {"confidence": confidence, "fields": fields, "warnings": []}


# --------------------------- 2) workout targets -------------------------- #


def parse_workout_targets(payload: Any, *, confidence: str = "validated") -> dict[str, Any]:
    """Extract the per-step targets of a Garmin workout template.

    Representative payload: `get_workout_by_id(id)` →
    {workoutSegments:[{workoutSteps:[{stepType,endCondition,targetType,
    targetValueOne,targetValueTwo,zoneNumber}, ...]}]}. Returns a flat list of
    {order, step_type, end, target_type, target_low, target_high, zone}.
    Fail-closed if no well-formed steps are present (never invents a target).
    """
    if not isinstance(payload, dict):
        return _fail("workout payload is not an object")
    segments = payload.get("workoutSegments")
    if not isinstance(segments, list) or not segments:
        return _fail("workout payload has no workoutSegments")
    steps_out: list[dict[str, Any]] = []

    def _walk(steps: Any) -> None:
        if not isinstance(steps, list):
            return
        for st in steps:
            if not isinstance(st, dict):
                continue
            # recurse into repeat groups
            if isinstance(st.get("workoutSteps"), list):
                _walk(st["workoutSteps"])
                continue
            order = st.get("stepOrder")
            stype = (st.get("stepType") or {}).get("stepTypeKey") if isinstance(st.get("stepType"), dict) else None
            end = (st.get("endCondition") or {}).get("conditionTypeKey") if isinstance(st.get("endCondition"), dict) else None
            ttype = (st.get("targetType") or {}).get("workoutTargetTypeKey") if isinstance(st.get("targetType"), dict) else None
            if stype is None and end is None and ttype is None:
                continue
            steps_out.append({
                "order": order,
                "step_type": stype,
                "end": end,
                "target_type": ttype,
                "target_low": _num(st.get("targetValueOne")),
                "target_high": _num(st.get("targetValueTwo")),
                "zone": st.get("zoneNumber"),
            })

    for seg in segments:
        if isinstance(seg, dict):
            _walk(seg.get("workoutSteps"))
    if not steps_out:
        return _fail("workout payload had no well-formed steps")
    return {"confidence": confidence, "fields": {"steps": steps_out, "step_count": len(steps_out)}, "warnings": []}


# ------------------------------ 3) readiness ----------------------------- #


def parse_readiness(payload: Any, *, confidence: str = "validated") -> dict[str, Any]:
    """Extract a Garmin training-readiness record's coaching fields.

    Representative payload: a daily-readiness record {score, level,
    feedbackShort?}. Garmin returns readiness as a LIST or a single object; we
    accept either. FAIL-CLOSED when readiness is null/empty (this account returns
    null over REST/GraphQL) — we report it unavailable, NEVER a fabricated score.
    """
    rec = payload
    if isinstance(payload, list):
        rec = next((x for x in payload if isinstance(x, dict)), None)
    if not isinstance(rec, dict):
        return _fail("readiness payload empty/unavailable — no score to report (not fabricated)")
    score = _num(rec.get("score"))
    level = rec.get("level")
    if score is None or not (0 <= score <= 100):
        return _fail("readiness score missing or out of bounds [0,100] — reported unavailable")
    if not isinstance(level, str) or not level:
        return _fail("readiness level missing — reported unavailable")
    fields = {"score": int(score), "level": level}
    fb = rec.get("feedbackShort") or rec.get("feedbackLong")
    if isinstance(fb, str) and fb:
        fields["feedback"] = fb
    return {"confidence": confidence, "fields": fields, "warnings": []}


# ----------------------- 4) promoted: activity export -------------------- #


def parse_activity_export(envelope: Any, *, confidence: str = "promoted") -> dict[str, Any]:
    """Parse the promoted activity-export envelope (the SP-4 endpoint).

    Representative payload: the `data` block of `gcoach activity export` /
    `gcoach raw download` → {written:bool, bytes:number, sha256:str, format?,
    out?}. Returns {format, bytes, sha256, out}. FAIL-CLOSED when nothing was
    written or the size/sha is missing (never claims a successful export).
    """
    if not isinstance(envelope, dict):
        return _fail("export envelope is not an object")
    if envelope.get("written") is not True:
        return _fail("export reports nothing was written — no file to surface")
    nbytes = _num(envelope.get("bytes"))
    sha = envelope.get("sha256")
    if nbytes is None or nbytes <= 0:
        return _fail("export missing a positive byte count")
    if not isinstance(sha, str) or len(sha) != 64:
        return _fail("export missing a valid sha256")
    fields = {
        "format": envelope.get("format") or "fit",
        "bytes": int(nbytes),
        "sha256": sha,
        "out": envelope.get("out"),
    }
    return {"confidence": confidence, "fields": fields, "warnings": []}

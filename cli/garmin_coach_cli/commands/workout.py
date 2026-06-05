"""S13 workout-payload compiler — build + validate (SP-A scope ONLY).

This sub-phase is OFFLINE: it compiles an intent spec into a correct Garmin
workout payload and validates it. **NO NETWORK. NO GARMIN WRITES.** The write
subcommands (upload / schedule / delete / apply-window) are deferred to
SP-C/D/F; this module stubs the registry so they slot in cleanly later.

Subcommands implemented here:
    workout build    --spec <file|-> [--save] [--plan <id>]
    workout validate --spec <file|->

Intent spec (JSON) consumed by both:
    {
      "name": "W06 Tue - 4x800m Threshold",   # optional; auto-named if absent
      "sport": "running",                       # running|cycling|swimming|
                                                #   walking|hiking|multi_sport|
                                                #   fitness_equipment
      "plan_id": "<plan id>",                  # optional (used by --save)
      "agent_workout_id": "<id>",              # optional (generated if absent)
      "description": "...",                     # optional
      "estimated_duration_secs": 2400,          # optional; computed if absent
      "is_test_artifact": false,                # optional (gets [COACH-TEST])
      "steps": [
        {"type": "warmup",   "end": {"type":"time","value":600},
         "target": {"type":"heart.rate.zone","zone":2}},
        {"type": "repeat", "iterations": 4, "children": [
           {"type":"interval","end":{"type":"distance","value":800},
            "target":{"type":"pace","low_mps":3.4,"high_mps":3.6}},
           {"type":"recovery","end":{"type":"distance","value":400},
            "target":{"type":"heart.rate.zone","zone":1}}
        ]},
        {"type": "cooldown", "end": {"type":"time","value":600},
         "target": {"type":"no.target"}}
      ]
    }

Each step's `target`/`end` value resolution is the caller's job: the skill
reads athlete zones (LT HR/pace, FTP, easy/race pace) from
athlete_profile.json / baseline and supplies bpm/watt/m·s⁻¹ numbers here. This
module never queries Garmin for zones.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re as _re
import sys
import uuid
from pathlib import Path
from typing import Any

from .. import client_factory, dates, errors, gate, memstore, reconcile, step_builders
from ..commands import audit as audit_cmd
from ..commands import consent as consent_cmd
from ..jsonio import success_envelope, utc_now_iso

# Garmin's workout-name length limit (server rejects longer).
MAX_NAME_LEN = 80
TEST_PREFIX = "[COACH-TEST]"
_DATE_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}$")

# sports that have a typed upload_* method (typed-first path)
TYPED_SPORTS = {"running", "cycling", "swimming", "walking", "hiking"}
# sports with NO typed upload method -> raw upload_workout(dict)
RAW_SPORTS = {"multi_sport", "fitness_equipment"}
ALL_SPORTS = TYPED_SPORTS | RAW_SPORTS


# ------------------------------ spec input ------------------------------ #


def _read_spec(spec_arg: str) -> dict[str, Any]:
    """Read + parse the intent spec from a file path or '-' (stdin)."""
    if spec_arg is None:
        raise errors.BadInputError("--spec is required (a JSON file path or '-' for stdin)")
    try:
        if spec_arg == "-":
            raw = sys.stdin.read()
        else:
            raw = Path(spec_arg).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise errors.InvalidFileError(f"spec file not found: {spec_arg}")
    except OSError as exc:
        raise errors.InvalidFileError(f"cannot read spec {spec_arg}: {exc}")
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise errors.InvalidFileError(f"spec is not valid JSON: {exc}")
    if not isinstance(obj, dict):
        raise errors.BadInputError("spec must be a JSON object")
    return obj


# --------------------------- payload assembly --------------------------- #


def _resolve_name(spec: dict[str, Any]) -> tuple[str, list[str]]:
    """Resolve the workout name (deterministic naming + test prefix)."""
    warnings: list[str] = []
    name = (spec.get("name") or "").strip()
    if not name:
        name = _auto_name(spec)
        warnings.append(f"spec has no name; auto-named {name!r}")
    if spec.get("is_test_artifact") and not name.startswith(TEST_PREFIX):
        name = f"{TEST_PREFIX} {name}"
    if len(name) > MAX_NAME_LEN:
        warnings.append(
            f"name length {len(name)} exceeds Garmin limit {MAX_NAME_LEN}; will fail lint")
    return name, warnings


def _auto_name(spec: dict[str, Any]) -> str:
    """Deterministic fallback name, e.g. 'running - 6 steps'."""
    sport = (spec.get("sport") or "workout").strip().lower()
    n = len(spec.get("steps") or [])
    return f"{sport} - {n} steps"


def _build_steps(
    raw_steps: list[Any], sport: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build the ordered step/repeat dicts with contiguous global stepOrder.

    stepOrder is assigned contiguously across the whole workout, descending into
    repeat-group children (Garmin numbers child steps in the same global order).
    """
    warnings: list[str] = []
    order = _Counter()
    out: list[dict[str, Any]] = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            raise step_builders.StepBuildError(f"step is not an object: {raw!r}")
        stype = str(raw.get("type") or "").strip().lower()
        if stype == "repeat":
            grp, w = _build_repeat(raw, sport, order)
            warnings += w
            out.append(grp)
        elif stype in step_builders.EXECUTABLE_STEP_TYPES:
            step, w = step_builders.build_executable_step(
                stype, order.next(), raw.get("end"), raw.get("target"), sport=sport)
            warnings += w
            out.append(step)
        else:
            raise step_builders.StepBuildError(
                f"unknown step type {stype!r}; expected "
                f"{sorted(step_builders.EXECUTABLE_STEP_TYPES | {'repeat'})}")
    return out, warnings


def _build_repeat(
    raw: dict[str, Any], sport: str, order: _Counter
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    group_order = order.next()
    children_raw = raw.get("children") or raw.get("steps") or []
    if not isinstance(children_raw, list) or not children_raw:
        raise step_builders.StepBuildError("repeat group requires a non-empty 'children' list")
    children: list[dict[str, Any]] = []
    for craw in children_raw:
        if not isinstance(craw, dict):
            raise step_builders.StepBuildError(f"repeat child is not an object: {craw!r}")
        ctype = str(craw.get("type") or "").strip().lower()
        if ctype == "repeat":
            # nested repeat (rare but Garmin supports it)
            cgrp, w = _build_repeat(craw, sport, order)
            warnings += w
            children.append(cgrp)
        elif ctype in step_builders.EXECUTABLE_STEP_TYPES:
            cstep, w = step_builders.build_executable_step(
                ctype, order.next(), craw.get("end"), craw.get("target"), sport=sport)
            warnings += w
            children.append(cstep)
        else:
            raise step_builders.StepBuildError(
                f"unknown repeat-child step type {ctype!r}")
    iterations = raw.get("iterations", raw.get("numberOfIterations", 1))
    grp, w = step_builders.build_repeat_group(group_order, iterations, children)
    return grp, warnings + w


class _Counter:
    """Monotonic stepOrder counter (1-based, contiguous across the workout)."""

    def __init__(self) -> None:
        self._n = 0

    def next(self) -> int:
        self._n += 1
        return self._n


def _iter_executable(steps: list[dict[str, Any]]):
    """Yield every executable (non-repeat) step dict, descending into groups."""
    for s in steps:
        if (s.get("stepType") or {}).get("stepTypeKey") == "repeat":
            yield from _iter_executable(s.get("workoutSteps") or [])
        else:
            yield s


def _estimate_duration(steps: list[dict[str, Any]], sport: str) -> int:
    """Sum step durations, multiplying repeat-group children by iterations."""
    total = 0.0
    for s in steps:
        if (s.get("stepType") or {}).get("stepTypeKey") == "repeat":
            iters = s.get("numberOfIterations") or 1
            total += iters * _estimate_duration(s.get("workoutSteps") or [], sport)
        else:
            total += step_builders.estimate_step_duration_secs(s, sport)
    return int(round(total))


def _target_summary(step: dict[str, Any]) -> str | None:
    tt = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    if not tt or tt == "no.target":
        return None
    if "zoneNumber" in step:
        return f"{tt} Z{step['zoneNumber']}"
    one = step.get("targetValueOne")
    two = step.get("targetValueTwo")
    if one is not None or two is not None:
        return f"{tt} {one}-{two}"
    return tt


def _human_summary(name: str, sport: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    """A readable summary of the compiled workout."""
    lines: list[str] = []

    def render(seq: list[dict[str, Any]], indent: str = "") -> None:
        for s in seq:
            stype = (s.get("stepType") or {}).get("stepTypeKey")
            if stype == "repeat":
                lines.append(f"{indent}{s.get('numberOfIterations')}x:")
                render(s.get("workoutSteps") or [], indent + "  ")
            else:
                end = s.get("endCondition") or {}
                ek = end.get("conditionTypeKey")
                ev = s.get("endConditionValue")
                if ek == "time" and ev:
                    span = f"{int(ev)}s"
                elif ek == "distance" and ev:
                    span = f"{int(ev)}m"
                else:
                    span = ek or "open"
                tgt = _target_summary(s)
                tgt_s = f" @ {tgt}" if tgt else ""
                lines.append(f"{indent}- {stype} {span}{tgt_s}")

    render(steps)
    n_exec = sum(1 for _ in _iter_executable(steps))
    return {"name": name, "sport": sport, "n_steps_executable": n_exec, "outline": lines}


def _target_zones(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """List the distinct targets used (for the envelope's target-zone summary)."""
    seen: list[dict[str, Any]] = []
    for s in _iter_executable(steps):
        tt = (s.get("targetType") or {}).get("workoutTargetTypeKey")
        if not tt or tt == "no.target":
            continue
        entry: dict[str, Any] = {"target_type": tt}
        if "zoneNumber" in s:
            entry["zone"] = s["zoneNumber"]
        if "targetValueOne" in s:
            entry["low"] = s["targetValueOne"]
            entry["high"] = s.get("targetValueTwo")
        if entry not in seen:
            seen.append(entry)
    return seen


def compile_workout(spec: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Compile an intent spec into a Garmin payload + metadata.

    Returns (result, warnings) where result has:
        sport, sport_path ("typed"|"raw"), payload (Garmin to_dict), summary,
        estimated_duration_secs, target_zones, name, used_typed_model (bool).
    Raises BadInputError / StepBuildError for structurally impossible specs.
    NO NETWORK.
    """
    warnings: list[str] = []
    sport = str(spec.get("sport") or "").strip().lower()
    if sport not in ALL_SPORTS:
        raise errors.BadInputError(
            f"unknown sport {sport!r}; expected one of {sorted(ALL_SPORTS)}")

    raw_steps = spec.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise errors.BadInputError("spec.steps must be a non-empty list")

    name, name_w = _resolve_name(spec)
    warnings += name_w

    steps, step_w = _build_steps(raw_steps, sport)
    warnings += step_w

    est = spec.get("estimated_duration_secs")
    computed_est = _estimate_duration(steps, sport)
    if not isinstance(est, (int, float)) or est <= 0:
        est = computed_est
    else:
        est = int(est)
        if abs(est - computed_est) > max(60, 0.2 * computed_est):
            warnings.append(
                f"supplied estimated_duration_secs {est} differs from computed "
                f"{computed_est} by >20%")

    segment = {
        "segmentOrder": 1,
        "sportType": dict(step_builders.SPORT_TYPE[sport]),
        "workoutSteps": steps,
    }
    description = spec.get("description")

    used_typed, payload = _assemble_payload(
        sport, name, est, [segment], description, warnings)

    result = {
        "name": name,
        "sport": sport,
        "sport_path": "typed" if sport in TYPED_SPORTS else "raw",
        "used_typed_model": used_typed,
        "estimated_duration_secs": est,
        "computed_duration_secs": computed_est,
        "target_zones": _target_zones(steps),
        "summary": _human_summary(name, sport, steps),
        "payload": payload,
    }
    return result, warnings


def _assemble_payload(
    sport: str,
    name: str,
    est: int,
    segments: list[dict[str, Any]],
    description: str | None,
    warnings: list[str],
) -> tuple[bool, dict[str, Any]]:
    """Build the Garmin payload via the typed model when available, else raw.

    Returns (used_typed_model, payload_dict). When pydantic is installed and the
    sport has a typed model, we build the model and call .to_dict() so the
    payload exactly matches what the typed upload_* methods would send. When
    pydantic is absent (BaseModel is `object`), or for raw sports, we assemble
    the equivalent dict directly.
    """
    model_cls = _typed_model_class(sport)
    if model_cls is not None and _pydantic_available():
        kwargs: dict[str, Any] = {
            "workoutName": name,
            "estimatedDurationInSecs": est,
            "workoutSegments": segments,
        }
        if description:
            kwargs["description"] = description
        model = model_cls(**kwargs)
        return True, model.to_dict()

    # Raw / no-pydantic path: hand-assemble the same dict shape.
    if model_cls is None and sport not in RAW_SPORTS:
        warnings.append(
            f"no typed model for {sport!r}; emitting raw dict payload")
    payload: dict[str, Any] = {
        "workoutName": name,
        "sportType": dict(step_builders.SPORT_TYPE[sport]),
        "estimatedDurationInSecs": est,
        "workoutSegments": segments,
    }
    if description:
        payload["description"] = description
    return False, payload


def _pydantic_available() -> bool:
    try:
        import pydantic  # noqa: F401
        from garminconnect.workout import BaseWorkout

        # When pydantic is absent the fallback makes BaseModel == object, so
        # BaseWorkout would lack model_dump. Confirm it is a real model.
        return hasattr(BaseWorkout, "model_dump")
    except Exception:
        return False


def _typed_model_class(sport: str):
    """Return the typed-model class for a sport, or None for raw sports."""
    try:
        from garminconnect import workout as wk
    except Exception:
        return None
    mapping = {
        "running": "RunningWorkout",
        "cycling": "CyclingWorkout",
        "swimming": "SwimmingWorkout",
        "walking": "WalkingWorkout",
        "hiking": "HikingWorkout",
    }
    cls_name = mapping.get(sport)
    return getattr(wk, cls_name, None) if cls_name else None


# ------------------------------- validate ------------------------------- #


def lint_payload(result: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Structural lint of a compiled result. Returns (errors, warnings).

    Rules (SP-A spec):
      - name non-empty and within Garmin length
      - sportType matches the requested sport
      - stepOrders contiguous 1..N across the whole workout
      - repeat groups well-formed (>=1 iteration, non-empty children)
      - estimatedDurationInSecs ≈ Σ step durations (within 20% / 60s)
      - target values in sane bounds
    """
    errs: list[str] = []
    warns: list[str] = []
    payload = result["payload"]
    sport = result["sport"]

    name = payload.get("workoutName") or ""
    if not name.strip():
        errs.append("workoutName is empty")
    if len(name) > MAX_NAME_LEN:
        errs.append(f"workoutName length {len(name)} exceeds Garmin limit {MAX_NAME_LEN}")

    expected_sid = step_builders.SPORT_TYPE[sport]["sportTypeId"]
    got_sid = (payload.get("sportType") or {}).get("sportTypeId")
    if got_sid != expected_sid:
        errs.append(f"sportType id {got_sid} != expected {expected_sid} for {sport}")

    segments = payload.get("workoutSegments") or []
    if not segments:
        errs.append("workout has no segments")

    # contiguous global stepOrder check
    orders: list[int] = []
    _collect_orders(segments, orders)
    if orders:
        orders_sorted = sorted(orders)
        if orders_sorted != list(range(1, len(orders) + 1)):
            errs.append(f"stepOrders not contiguous 1..N: {orders}")
        if len(set(orders)) != len(orders):
            errs.append(f"duplicate stepOrders: {orders}")

    # repeat-group + target lint
    for seg in segments:
        _lint_steps(seg.get("workoutSteps") or [], errs, warns)

    # duration sanity
    est = payload.get("estimatedDurationInSecs")
    computed = result.get("computed_duration_secs")
    if isinstance(est, (int, float)) and isinstance(computed, (int, float)):
        if computed > 0 and abs(est - computed) > max(60, 0.2 * computed):
            errs.append(
                f"estimatedDurationInSecs {est} not ≈ Σ step durations {computed}")
    return errs, warns


def _collect_orders(node: Any, out: list[int]) -> None:
    if isinstance(node, list):
        for x in node:
            _collect_orders(x, out)
    elif isinstance(node, dict):
        if "stepOrder" in node and isinstance(node["stepOrder"], int):
            out.append(node["stepOrder"])
        for key in ("workoutSteps",):
            if key in node:
                _collect_orders(node[key], out)


def _lint_steps(steps: list[dict[str, Any]], errs: list[str], warns: list[str]) -> None:
    for s in steps:
        if (s.get("stepType") or {}).get("stepTypeKey") == "repeat":
            iters = s.get("numberOfIterations")
            if not isinstance(iters, int) or iters < 1:
                errs.append(f"repeat group iterations invalid: {iters!r}")
            children = s.get("workoutSteps") or []
            if not children:
                errs.append("repeat group has no child steps")
            _lint_steps(children, errs, warns)
        else:
            _lint_target_bounds(s, errs, warns)


def _lint_target_bounds(step: dict[str, Any], errs: list[str], warns: list[str]) -> None:
    tt = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    if not tt or tt in ("no.target", "open"):
        return
    bound_map = {
        "heart.rate.zone": ("hr_bpm", "hr_zone"),
        "power.zone": ("power_w", "power_zone"),
        "speed.zone": ("speed_mps", None),
        "cadence": ("cadence", None),
    }
    if tt not in bound_map:
        warns.append(f"unrecognized targetType {tt!r}")
        return
    range_key, zone_key = bound_map[tt]
    if "zoneNumber" in step and zone_key:
        z = step["zoneNumber"]
        lo, hi = step_builders.BOUNDS[zone_key]
        if not isinstance(z, int) or z < lo or z > hi:
            errs.append(f"{tt} zoneNumber {z!r} out of bounds [{lo},{hi}]")
    if "targetValueOne" in step or "targetValueTwo" in step:
        lo, hi = step_builders.BOUNDS[range_key]
        for fld in ("targetValueOne", "targetValueTwo"):
            v = step.get(fld)
            if v is None:
                continue
            if not isinstance(v, (int, float)) or v < lo or v > hi:
                errs.append(f"{tt} {fld} {v!r} out of sane bounds [{lo},{hi}]")


def pydantic_validate(result: dict[str, Any]) -> tuple[bool, list[str]]:
    """Round-trip the payload through the typed model for pydantic validation.

    Returns (ran, errors):
      - ran=False, errors=[]   -> pydantic unavailable; validation was SKIPPED
        (the caller records pydantic_validated=False, NOT a failure).
      - ran=True,  errors=[]   -> the model accepted the payload (passed).
      - ran=True,  errors=[..] -> pydantic ran but REJECTED the payload; the
        messages are surfaced as validation errors by the caller.
    `ran` therefore means "pydantic actually executed", not "the payload is
    valid"; validity is conveyed by `errors` being empty.
    """
    if not _pydantic_available():
        return False, []
    sport = result["sport"]
    payload = result["payload"]
    try:
        if sport in TYPED_SPORTS:
            cls = _typed_model_class(sport)
            cls(**payload)
        else:
            from garminconnect.workout import MultiSportWorkout, FitnessEquipmentWorkout

            cls = MultiSportWorkout if sport == "multi_sport" else FitnessEquipmentWorkout
            cls(**payload)
        return True, []
    except Exception as exc:  # pydantic.ValidationError or TypeError
        return True, [f"pydantic validation failed: {exc}"]


# ------------------------------- handlers ------------------------------- #


def cmd_build(args: Any) -> dict[str, Any]:
    """gcoach workout build --spec <file|-> [--save] [--plan <id>]. OFFLINE."""
    spec = _read_spec(getattr(args, "spec", None))
    result, warnings = compile_workout(spec)

    saved_path: str | None = None
    if getattr(args, "save", False):
        saved_path, save_w = _save_draft(spec, result, getattr(args, "plan", None))
        warnings += save_w

    data = {
        "name": result["name"],
        "sport": result["sport"],
        "sport_path": result["sport_path"],
        "used_typed_model": result["used_typed_model"],
        "estimated_duration_secs": result["estimated_duration_secs"],
        "target_zones": result["target_zones"],
        "summary": result["summary"],
        "payload": result["payload"],
        "saved_draft_path": saved_path,
    }
    return success_envelope(
        "workout build", args.account, data,
        params={"spec": getattr(args, "spec", None), "save": bool(getattr(args, "save", False))},
        warnings=warnings, source="local")


def cmd_validate(args: Any) -> dict[str, Any]:
    """gcoach workout validate --spec <file|->. Build + lint + pydantic. OFFLINE."""
    spec = _read_spec(getattr(args, "spec", None))
    build_errors: list[str] = []
    warnings: list[str] = []
    result = None
    try:
        result, warnings = compile_workout(spec)
    except (errors.BadInputError, errors.InvalidFileError, step_builders.StepBuildError) as exc:
        build_errors.append(str(exc))

    lint_errors: list[str] = []
    if result is not None:
        lint_errors, lint_warns = lint_payload(result)
        warnings += lint_warns
        pyd_validated, pyd_errors = pydantic_validate(result)
        lint_errors += pyd_errors
    else:
        pyd_validated = False

    all_errors = build_errors + lint_errors
    ok = not all_errors
    data = {
        "valid": ok,
        "errors": all_errors,
        "pydantic_validated": pyd_validated,
        "name": result["name"] if result else None,
        "sport": result["sport"] if result else None,
        "estimated_duration_secs": result["estimated_duration_secs"] if result else None,
        "computed_duration_secs": result["computed_duration_secs"] if result else None,
        "summary": result["summary"] if result else None,
    }
    return success_envelope(
        "workout validate", args.account, data,
        params={"spec": getattr(args, "spec", None)},
        warnings=warnings, source="local", partial=not ok)


def _save_draft(
    spec: dict[str, Any], result: dict[str, Any], plan_arg: str | None
) -> tuple[str, list[str]]:
    """Persist a §7.5 Workout draft (garmin ids null; approval_status=draft).

    Path: memory/garmin/plans/<plan_id>/workouts/<agent_workout_id>.json
    """
    warnings: list[str] = []
    plan_id = plan_arg or spec.get("plan_id") or "unassigned"
    agent_workout_id = spec.get("agent_workout_id") or f"awk_{uuid.uuid4().hex[:12]}"
    if not spec.get("plan_id") and not plan_arg:
        warnings.append("no plan id supplied; saving draft under plan 'unassigned'")

    path = memstore.memory_path(
        "plans", str(plan_id), "workouts", f"{agent_workout_id}.json")

    draft = {
        "schema_version": memstore.SCHEMA_VERSION,
        "produced_by": "garmin-workout-builder",
        "produced_at": utc_now_iso(),
        "confidence": "high",
        "data_availability": {"payload": "available"},
        "agent_workout_id": agent_workout_id,
        "plan_id": plan_id,
        "approval_status": "draft",
        "is_test_artifact": bool(spec.get("is_test_artifact", False)),
        # Garmin ids are null until SP-C/D upload/schedule this draft.
        "garmin_workout_id": None,
        "garmin_scheduled_workout_id": None,
        "scheduled_date": None,
        "name": result["name"],
        "sport": result["sport"],
        "estimated_duration_secs": result["estimated_duration_secs"],
        "target_zones": result["target_zones"],
        "summary": result["summary"],
        "spec": spec,
        "payload": result["payload"],
    }
    memstore.merge_and_write(path, draft)
    return str(path), warnings


# ====================================================================== #
# SP-C — LIVE WRITES: list / get (read) + upload / delete (gated+audited)  #
# ====================================================================== #
#
# These subcommands touch the user's real Garmin account (PRODUCTION).
# Every mutating path is dry-run by default (gate.resolve_write_mode), goes
# preview -> confirm (single-use token; delete also requires the human-echo
# code), and writes an audit event. REAL (non-`[COACH-TEST]`) workout names are
# allowed: safety is the gate + consent(ask) + audit + the preview SHOWING the
# exact real object before any write. The `--allow-real` flag is a vestigial
# accepted no-op (kept for back-compat; no longer required for anything).

# The library has typed upload_* methods for these sports; others use raw
# upload_workout(dict).
_TYPED_UPLOAD_METHOD = {
    "running": "upload_running_workout",
    "cycling": "upload_cycling_workout",
    "swimming": "upload_swimming_workout",
    "walking": "upload_walking_workout",
    "hiking": "upload_hiking_workout",
}


def _client(args: Any) -> Any:
    """Authenticate a Garmin client from the token store (online)."""
    return client_factory.login_with_tokens(
        args.account, retries=getattr(args, "retries", 2))


def _normalize_workout(w: dict[str, Any]) -> dict[str, Any]:
    """Reduce a raw Garmin workout-list entry to the fields callers need."""
    if not isinstance(w, dict):
        return {}
    sport = w.get("sportType") or {}
    return {
        "workoutId": w.get("workoutId"),
        "name": w.get("workoutName"),
        "sportType": sport.get("sportTypeKey") if isinstance(sport, dict) else sport,
        "sportTypeId": sport.get("sportTypeId") if isinstance(sport, dict) else None,
        "estimatedDurationInSecs": w.get("estimatedDurationInSecs"),
        "updatedDate": w.get("updateDate") or w.get("updatedDate"),
        "ownerId": w.get("ownerId"),
    }


# ------------------------------- list / get ----------------------------- #


def cmd_list(args: Any) -> dict[str, Any]:
    """gcoach workout list [--prefix <str>] [--mine] [--limit N]. READ-only.

    Pages get_workouts(start, limit) until exhausted, normalizes, and (optionally)
    filters by name prefix. `--mine` is advisory: the workout library already
    returns only the authenticated account's templates, so it is a no-op filter
    kept for forward-compatibility / explicitness.
    """
    client = _client(args)
    prefix = getattr(args, "prefix", None)
    page = int(getattr(args, "page_size", 100) or 100)
    hard_cap = int(getattr(args, "limit", 0) or 0)  # 0 = no cap (page everything)

    raw: list[dict[str, Any]] = []
    start = 0
    while True:
        batch = client.get_workouts(start, page)
        if not batch:
            break
        raw.extend(batch)
        if len(batch) < page:
            break
        start += page
        if hard_cap and len(raw) >= hard_cap:
            break

    items = [_normalize_workout(w) for w in raw if isinstance(w, dict)]
    if prefix:
        items = [w for w in items if (w.get("name") or "").startswith(prefix)]
    if hard_cap:
        items = items[:hard_cap]

    data = {
        "count": len(items),
        "workouts": items,
        # Stable id+name fingerprint of the whole list — the zero-collateral
        # before/after proof compares this.
        "ids": sorted(str(w.get("workoutId")) for w in items),
    }
    return success_envelope(
        "workout list", args.account, data,
        params={"prefix": prefix, "mine": bool(getattr(args, "mine", False))},
        partial=not items)


def cmd_get(args: Any) -> dict[str, Any]:
    """gcoach workout get <workout_id>. READ-only (get_workout_by_id)."""
    wid = getattr(args, "workout_id", None)
    if wid is None:
        raise errors.BadInputError("workout get requires a <workout_id>")
    client = _client(args)
    workout = client.get_workout_by_id(wid)
    if not workout:
        return success_envelope(
            "workout get", args.account, {"workout": None, "workoutId": wid},
            warnings=[f"workout {wid} not found"], partial=True)
    data = {
        "workoutId": workout.get("workoutId", wid),
        "name": workout.get("workoutName"),
        "sportType": (workout.get("sportType") or {}).get("sportTypeKey"),
        "estimatedDurationInSecs": workout.get("estimatedDurationInSecs"),
        "workout": workout,
    }
    return success_envelope(
        "workout get", args.account, data, params={"workout_id": wid})


# -------------------------------- upload -------------------------------- #


def _extract_workout_id(resp: Any) -> Any:
    """Pull the new workoutId out of an upload response (dict or list)."""
    if isinstance(resp, dict):
        wid = resp.get("workoutId")
        if wid is None and isinstance(resp.get("workout"), dict):
            wid = resp["workout"].get("workoutId")
        return wid
    if isinstance(resp, list) and resp and isinstance(resp[0], dict):
        return resp[0].get("workoutId")
    return None


def _upload_summary(result: dict[str, Any]) -> dict[str, Any]:
    """The human-facing preview summary for an upload (name/sport/dur/targets)."""
    return {
        "name": result["name"],
        "sport": result["sport"],
        "estimated_duration_secs": result["estimated_duration_secs"],
        "target_zones": result["target_zones"],
        "outline": result["summary"].get("outline"),
        "is_test_artifact": str(result.get("name") or "").startswith(TEST_PREFIX),
    }


def cmd_upload(args: Any) -> dict[str, Any]:
    """gcoach workout upload --spec <file> [--preview | --confirm <token>].

    Non-destructive (creates a new template). preview shows the summary + mints a
    token (no echo). confirm verifies the token against the CURRENT spec, builds
    the payload (SP-A compiler), uploads via the typed upload_* method (raw for
    multisport/fitness), captures the new workoutId, writes an audit event, and
    updates the §7.5 draft (garmin_workout_id, approval_status=approved).
    """
    spec = _read_spec(getattr(args, "spec", None))
    result, warnings = compile_workout(spec)
    name = result["name"]
    sport = result["sport"]

    # Lint must pass before we are willing to send anything to Garmin.
    lint_errors, lint_warns = lint_payload(result)
    warnings += lint_warns
    if lint_errors:
        raise errors.BadInputError(
            "workout payload failed validation; fix before upload: "
            + "; ".join(lint_errors))

    account = args.account
    action = "upload_workout"
    # Fingerprint identity for the gate: name + sport + full payload body hash.
    gate_payload = {"name": name, "sport": sport, "payload": result["payload"]}

    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(
        getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload,
                                 destructive=False, preview=_upload_summary(result))
        data = {
            "mode": "preview",
            "action": action,
            "summary": _upload_summary(result),
            "confirm_token": minted["token"],
            "expires_at": minted["expires_at"],
            "consent": {"decision": decision["decision"],
                        "requires_confirm": decision["requires_confirm"]},
            "next": ("re-run with --confirm <token> to create this template "
                     "(nothing has been written yet)"),
        }
        return success_envelope(
            "workout upload", account, data,
            params={"spec": getattr(args, "spec", None), "mode": "preview"},
            warnings=warnings, source="local")

    # --- confirm: verify+consume the token, then upload (the only write) ---
    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    client = _client(args)
    resp = _upload(client, sport, name, result["payload"])
    new_id = _extract_workout_id(resp)
    if new_id is None:
        warnings.append("upload response did not contain a workoutId")

    # Audit (action upload_workout; reversible:false — delete is terminal).
    plan_id = spec.get("plan_id")
    agent_workout_id = spec.get("agent_workout_id")
    audit_cmd.append_event({
        "action": action,
        "account": account,
        "plan_id": plan_id,
        "agent_workout_id": agent_workout_id,
        "garmin_workout_id": new_id,
        "sport": sport,
        "name": name,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "ok" if new_id is not None else "uploaded_no_id",
        "is_test_artifact": str(name or "").startswith(TEST_PREFIX),
        "undo": {
            "command": (f"gcoach workout delete --workout-id {new_id} "
                        f"--preview   # then --confirm <tok> --echo <code>"),
            "reversible": False,
        },
    })

    # Update the §7.5 draft if one was supplied/can be located.
    draft_path = _mark_draft_uploaded(spec, result, new_id, plan_id)

    data = {
        "mode": "confirm",
        "workoutId": new_id,
        "name": name,
        "sport": sport,
        "is_test_artifact": str(name or "").startswith(TEST_PREFIX),
        "audited": True,
        "draft_updated_path": draft_path,
    }
    return success_envelope(
        "workout upload", account, data,
        params={"spec": getattr(args, "spec", None), "mode": "confirm"},
        warnings=warnings)


def _upload(client: Any, sport: str, name: str, payload: dict[str, Any]) -> Any:
    """Send the payload to Garmin via the typed upload_* method, raw fallback.

    Typed sports build the pydantic model from the compiled payload and call the
    matching upload_* method. multisport/fitness (and any path where pydantic is
    unavailable) use raw upload_workout(dict).
    """
    method_name = _TYPED_UPLOAD_METHOD.get(sport)
    if method_name and _pydantic_available():
        model_cls = _typed_model_class(sport)
        if model_cls is not None:
            model = model_cls(**payload)
            return getattr(client, method_name)(model)
    # Raw path (multisport/fitness, or pydantic absent).
    return client.upload_workout(payload)


def _mark_draft_uploaded(
    spec: dict[str, Any], result: dict[str, Any], new_id: Any, plan_id: str | None
) -> str | None:
    """Set garmin_workout_id + approval_status=approved on the §7.5 draft.

    Only acts when the spec identifies a draft (plan_id + agent_workout_id);
    otherwise there is no draft on disk to update and we skip (returning None).
    """
    agent_workout_id = spec.get("agent_workout_id")
    if not agent_workout_id:
        return None
    pid = plan_id or spec.get("plan_id") or "unassigned"
    path = memstore.memory_path(
        "plans", str(pid), "workouts", f"{agent_workout_id}.json")
    if not path.exists():
        return None
    memstore.merge_and_write(path, {
        "garmin_workout_id": new_id,
        "approval_status": "approved",
        "approved_at": utc_now_iso(),
    })
    return str(path)


# -------------------------------- delete -------------------------------- #


def _created_workout_ids(account: str) -> set[str]:
    """The set of workoutIds WE created (provenance via the audit log).

    A template delete is permitted only for a workoutId that has a prior
    upload_workout audit event on this account (the only path by which the coach
    creates a template). The account's pre-existing real templates have no such
    event, so each is REFUSED — mirrors activity._created_activity_ids.
    """
    ids: set[str] = set()
    for ev in audit_cmd.query_events(action="upload_workout"):
        if (ev.get("account") == account
                and ev.get("garmin_workout_id") is not None):
            ids.add(str(ev.get("garmin_workout_id")))
    return ids


def cmd_delete(args: Any) -> dict[str, Any]:
    """gcoach workout delete --workout-id <id> [--preview | --confirm <tok> --echo <code>].

    DESTRUCTIVE. preview RESOLVES the workout (get_workout_by_id) and SHOWS its
    name+sport so the user sees exactly WHAT will be deleted (R1), then mints a
    token + human-echo code. confirm requires the token AND the echoed code,
    deletes via delete_workout, and audits (reversible:false).

    PROVENANCE GUARD (REAL safety, preserved): only a template the coach CREATED
    (a prior upload_workout audit event on this account) may be deleted. A
    pre-existing real template has no such event, so it is REFUSED at BOTH
    preview AND confirm — even with a valid token + correct echo. The coach can
    NEVER delete a template it did not upload; this protects the account's
    pre-existing real templates (the PRESERVE invariant).
    """
    wid = getattr(args, "workout_id", None)
    if wid is None:
        raise errors.BadInputError("workout delete requires --workout-id")

    account = args.account
    action = "delete_workout"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(
        getattr(args, "preview", False), getattr(args, "confirm", None))

    # Resolve the workout NOW (both preview and confirm) so we (a) show the user
    # the object and (b) enforce the PROVENANCE guard against the live name.
    client = _client(args)
    workout = client.get_workout_by_id(wid)
    if not workout:
        raise errors.NotFoundError(f"workout {wid} not found; nothing to delete")
    resolved_name = workout.get("workoutName")
    resolved_sport = (workout.get("sportType") or {}).get("sportTypeKey")

    # PROVENANCE GUARD (REAL safety, preserved): only delete a template WE
    # created (a prior upload_workout audit event). A pre-existing real template
    # has no such event, so it is REFUSED at BOTH preview and confirm — the coach
    # can NEVER delete a template it did not upload, even with a valid token +
    # echo. This fires on the preview path too so a token can never even be
    # minted for a non-coach template, and a forged/old token can't slip through.
    if str(wid) not in _created_workout_ids(account):
        raise errors.BadInputError(
            f"refusing to delete workout {wid} ({resolved_name!r}): it was NOT "
            f"created by the coach (no upload_workout audit record). This "
            f"protects the account's pre-existing real templates.")

    # Gate identity includes the resolved name so a preview of THIS object is
    # required; if the id later resolves to something else the fp won't match.
    gate_payload = {"workout_id": str(wid), "resolved_name": resolved_name}

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        preview = {
            "workoutId": workout.get("workoutId", wid),
            "name": resolved_name,
            "sport": resolved_sport,
            "destructive": True,
        }
        minted = gate.mint_token(action, account, gate_payload,
                                 destructive=True, preview=preview)
        data = {
            "mode": "preview",
            "action": action,
            "destructive": True,
            "will_delete": preview,
            "confirm_token": minted["token"],
            "echo_code": minted["echo_code"],
            "expires_at": minted["expires_at"],
            "next": ("re-run with --confirm <token> --echo <code> to DELETE this "
                     "template (irreversible; nothing has been deleted yet)"),
        }
        return success_envelope(
            "workout delete", account, data,
            params={"workout_id": wid, "mode": "preview"},
            source="local")

    # --- confirm: verify+consume (token + echo), then delete (the only write) ---
    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    client.delete_workout(wid)

    audit_cmd.append_event({
        "action": action,
        "account": account,
        "garmin_workout_id": wid,
        "sport": resolved_sport,
        "name": resolved_name,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "deleted",
        "is_test_artifact": str(resolved_name or "").startswith(TEST_PREFIX),
        "undo": {
            "command": None,
            "reversible": False,  # delete is terminal
        },
    })

    data = {
        "mode": "confirm",
        "deleted_workout_id": wid,
        "name": resolved_name,
        "sport": resolved_sport,
        "audited": True,
        "reversible": False,
    }
    return success_envelope(
        "workout delete", account, data,
        params={"workout_id": wid, "mode": "confirm"})


# ====================================================================== #
# SP-D — CALENDAR SCHEDULING: schedule list/add/remove (gated + audited)   #
# ====================================================================== #
#
# schedule add    = NON-DESTRUCTIVE (preview -> confirm token)
# schedule remove = DESTRUCTIVE     (preview -> confirm token + human-echo)
# schedule list   = READ-only
#
# Two distinct IDs (R1): a WORKOUT (template) has a `workoutId`; putting it on a
# date creates a CALENDAR ENTRY with its OWN `scheduledWorkoutId`. `schedule add`
# takes the workoutId and CAPTURES the returned scheduledWorkoutId; `schedule
# remove` takes the scheduledWorkoutId (NOT the workoutId) and resolves+shows the
# object before unscheduling. `delete_workout` (SP-C) takes the workoutId.
#
# Cross-month (R12): get_scheduled_workouts(year, month) is 1-based on input and
# the library subtracts 1 internally. A date window that spans two months needs
# TWO calls (one per month) which we then MERGE + dedupe (§1.1 / R12).
#
# Date guards (PRODUCTION): `schedule add` refuses only a strictly-PAST date —
# today and any future date are allowed. `schedule remove` runs a GUARD that
# refuses today/past dates AND any item not coach-authored (proven via the
# audit/our-records provenance check — a REAL safety guard, preserved).
#
# `_test_week` / `_in_test_week` below are an OPTIONAL convenience kept for
# future manual testing (env GCOACH_TEST_WEEK). They DO NOT gate any real write.

# Default far-future test week (inclusive). Overridable via GCOACH_TEST_WEEK as
# "YYYY-MM-DD..YYYY-MM-DD". OPTIONAL convenience only — never gates real writes.
_DEFAULT_TEST_WEEK = ("2035-01-13", "2035-01-19")


def _test_week() -> tuple[str, str]:
    """Resolve the optional convenience test week (start, end) inclusive.

    Not used to gate any real write; kept for future manual testing only.
    """
    raw = os.getenv("GCOACH_TEST_WEEK")
    if raw and ".." in raw:
        start, _, end = raw.partition("..")
        start, end = start.strip(), end.strip()
        try:
            dates.validate_date(start)
            dates.validate_date(end)
            return start, end
        except errors.BadInputError:
            pass  # malformed env -> fall back to the default test week
    return _DEFAULT_TEST_WEEK


def _in_test_week(date_str: str) -> bool:
    start, end = _test_week()
    return start <= date_str <= end


def _months_spanned(start: str, end: str) -> list[tuple[int, int]]:
    """The (year, month) pairs a [start, end] inclusive window touches.

    Both bounds are YYYY-MM-DD. Returns 1-based months, in chronological order,
    so the caller knows exactly how many get_scheduled_workouts calls to make and
    can MERGE them (R12 cross-month). A window inside one month -> one pair.
    """
    s = _dt.date.fromisoformat(start)
    e = _dt.date.fromisoformat(end)
    if e < s:
        raise errors.BadInputError(f"end date {end} is before start date {start}")
    out: list[tuple[int, int]] = []
    y, m = s.year, s.month
    while (y, m) <= (e.year, e.month):
        out.append((y, m))
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1
    return out


def _normalize_scheduled(item: Any) -> dict[str, Any] | None:
    """Reduce a raw scheduled-workout entry to the fields callers need.

    Garmin returns TWO different shapes for the same logical object:
      - the LIST endpoint (get_scheduled_workouts -> calendarItems[]) gives a flat
        item: id, itemType, title, date, sportTypeKey, workoutId.
      - the SINGLE endpoint (get_scheduled_workout_by_id) gives: workoutScheduleId,
        calendarDate, and a NESTED `workout` object (workoutId, workoutName,
        sportType.sportTypeKey) with no itemType.
    We read the scheduled-workout id, the underlying template id, the name, the
    date, and the sport defensively across BOTH shapes. Returns None for anything
    that is not a genuine scheduled WORKOUT (e.g. a completed activity item on the
    calendar), so list never mixes the two.
    """
    if not isinstance(item, dict):
        return None
    nested = item.get("workout") if isinstance(item.get("workout"), dict) else {}
    # The scheduled (calendar-entry) id, across both shapes.
    sched_id = (
        item.get("scheduledWorkoutId")
        or item.get("workoutScheduleId")
        or item.get("id")
        or item.get("calendarItemId")
    )
    if sched_id is None:
        return None
    # itemType (LIST shape only), when present, must be a workout (not
    # 'activity'/'note'). The SINGLE shape has no itemType -> accepted.
    item_type = item.get("itemType")
    if item_type is not None and str(item_type).lower() not in ("workout", "scheduledworkout"):
        return None
    workout_id = item.get("workoutId") or nested.get("workoutId")
    name = (
        item.get("title")
        or item.get("workoutName")
        or item.get("newName")
        or nested.get("workoutName")
    )
    date = (
        item.get("date")
        or item.get("scheduledDate")
        or item.get("calendarDate")
    )
    # sport: flat `sportTypeKey` (LIST) or nested sportType dict (SINGLE).
    sport = item.get("sportTypeKey")
    if not sport:
        st = item.get("sportType") or nested.get("sportType")
        if isinstance(st, dict):
            sport = st.get("sportTypeKey")
        elif isinstance(st, str):
            sport = st
    return {
        "scheduledWorkoutId": sched_id,
        "workoutId": workout_id,
        "name": name,
        "date": date,
        "sport": sport,
    }


def _iter_scheduled_raw(payload: Any):
    """Yield the raw scheduled-item dicts out of a get_scheduled_workouts result.

    The library returns either a list, or a dict wrapping the list under one of
    a few keys (calendarItems / workoutScheduleList / scheduledWorkouts). Handle
    all shapes defensively.
    """
    if isinstance(payload, list):
        yield from payload
        return
    if isinstance(payload, dict):
        for key in ("calendarItems", "workoutScheduleList", "scheduledWorkouts", "items"):
            seq = payload.get(key)
            if isinstance(seq, list):
                yield from seq
                return
        # A single scheduled object (e.g. from get_scheduled_workout_by_id).
        yield payload


def _fetch_scheduled_window(client: Any, start: str, end: str) -> list[dict[str, Any]]:
    """Fetch + merge + filter scheduled workouts across the window's months (R12).

    One get_scheduled_workouts(year, month) call per month the [start,end] window
    spans (1-based month; the library subtracts 1 internally). Results are merged,
    deduped by scheduledWorkoutId, normalized, filtered to genuine workouts, and
    clipped to the [start, end] date range.
    """
    seen: dict[str, dict[str, Any]] = {}
    for year, month in _months_spanned(start, end):
        payload = client.get_scheduled_workouts(year, month)
        for raw in _iter_scheduled_raw(payload):
            norm = _normalize_scheduled(raw)
            if norm is None:
                continue
            d = norm.get("date")
            if d and not (start <= str(d) <= end):
                continue
            key = str(norm["scheduledWorkoutId"])
            seen[key] = norm
    return sorted(seen.values(), key=lambda x: (str(x.get("date") or ""), str(x["scheduledWorkoutId"])))


# ------------------------------ schedule list --------------------------- #


def cmd_schedule_list(args: Any) -> dict[str, Any]:
    """gcoach workout schedule list --start <date> --end <date>. READ-only.

    Wraps get_scheduled_workouts across every month the [start,end] window spans
    (R12 cross-month + 1-based-month quirk handled in _fetch_scheduled_window),
    merges + dedupes, and returns normalized entries plus a stable sorted id
    fingerprint for before/after snapshots.
    """
    start_arg = getattr(args, "start", None)
    end_arg = getattr(args, "end", None)
    if not start_arg or not end_arg:
        raise errors.BadInputError("schedule list requires --start and --end (YYYY-MM-DD)")
    start = dates.validate_date(start_arg)
    end = dates.validate_date(end_arg)

    client = _client(args)
    items = _fetch_scheduled_window(client, start, end)
    data = {
        "start": start,
        "end": end,
        "months_queried": [f"{y:04d}-{m:02d}" for (y, m) in _months_spanned(start, end)],
        "count": len(items),
        "scheduled": items,
        # Stable id fingerprint of the calendar window — the before/after proof.
        "scheduled_ids": sorted(str(w["scheduledWorkoutId"]) for w in items),
    }
    return success_envelope(
        "workout schedule list", args.account, data,
        params={"start": start, "end": end}, partial=not items)


# ------------------------------ schedule add ---------------------------- #


def cmd_schedule_add(args: Any) -> dict[str, Any]:
    """gcoach workout schedule add --workout-id <id> --date <YYYY-MM-DD> [--preview|--confirm <tok>].

    NON-DESTRUCTIVE (puts an existing template on the calendar). preview resolves
    the template (get_workout_by_id) and shows name+date+sport+workoutId + mints a
    token (no echo). confirm verifies the token against the CURRENT (workout_id,
    date), calls schedule_workout, CAPTURES the returned scheduledWorkoutId (R1),
    audits (schedule_workout, garmin_workout_id, garmin_scheduled_workout_id,
    date, undo=schedule remove, reversible:true, is_test_artifact), and updates the
    §7.5 workout object (garmin_scheduled_workout_id, approval_status=scheduled).

    Date GUARD: refuses a strictly-PAST date; today and any future date are
    allowed (production). Safety is the gate + consent(ask) + audit + the
    preview SHOWING the real template+date before any write.
    """
    wid = getattr(args, "workout_id", None)
    date_arg = getattr(args, "date", None)
    if wid is None or not date_arg:
        raise errors.BadInputError("schedule add requires --workout-id and --date")
    date = dates.validate_date(date_arg)

    account = args.account
    action = "schedule_workout"

    # --- past-date sanity guard (applies to BOTH preview and confirm so a
    # preview can never mint a token for a forbidden date). Today and future
    # are ALLOWED; only a strictly-past date is refused. ---
    today = dates.resolve_date("today")
    if date < today:
        raise errors.BadInputError(
            f"refusing to schedule on {date}: it is in the past (today={today}). "
            f"Scheduling today or any future date is allowed.")

    # Resolve the template NOW so preview SHOWS the real object before any write.
    client = _client(args)
    workout = client.get_workout_by_id(wid)
    if not workout:
        raise errors.NotFoundError(f"workout {wid} not found; nothing to schedule")
    resolved_name = workout.get("workoutName")
    resolved_sport = (workout.get("sportType") or {}).get("sportTypeKey")

    gate_payload = {"workout_id": str(wid), "date": date}
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(
        getattr(args, "preview", False), getattr(args, "confirm", None))

    summary = {
        "workoutId": workout.get("workoutId", wid),
        "name": resolved_name,
        "sport": resolved_sport,
        "date": date,
        "destructive": False,
    }

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload,
                                 destructive=False, preview=summary)
        data = {
            "mode": "preview",
            "action": action,
            "summary": summary,
            "confirm_token": minted["token"],
            "expires_at": minted["expires_at"],
            "consent": {"decision": decision["decision"],
                        "requires_confirm": decision["requires_confirm"]},
            "next": ("re-run with --confirm <token> to put this workout on the "
                     "calendar (nothing has been scheduled yet)"),
        }
        return success_envelope(
            "workout schedule add", account, data,
            params={"workout_id": wid, "date": date, "mode": "preview"},
            source="local")

    # --- confirm: verify+consume the token, then schedule (the only write) ---
    token = getattr(args, "confirm")
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=None)

    resp = client.schedule_workout(wid, date)
    scheduled_id = _extract_scheduled_id(resp)
    warnings: list[str] = []
    if scheduled_id is None:
        warnings.append("schedule response did not contain a scheduledWorkoutId")

    is_test = str(resolved_name or "").startswith(TEST_PREFIX)
    audit_cmd.append_event({
        "action": action,
        "account": account,
        "garmin_workout_id": wid,
        "garmin_scheduled_workout_id": scheduled_id,
        "date": date,
        "sport": resolved_sport,
        "name": resolved_name,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "scheduled" if scheduled_id is not None else "scheduled_no_id",
        "is_test_artifact": is_test,
        "undo": {
            "command": (f"gcoach workout schedule remove --scheduled-id {scheduled_id} "
                        f"--preview   # then --confirm <tok> --echo <code>"),
            "reversible": True,
        },
    })

    draft_path = _mark_draft_scheduled(wid, scheduled_id, date)

    data = {
        "mode": "confirm",
        "workoutId": wid,
        "scheduledWorkoutId": scheduled_id,
        "date": date,
        "name": resolved_name,
        "sport": resolved_sport,
        "is_test_artifact": is_test,
        "audited": True,
        "draft_updated_path": draft_path,
    }
    return success_envelope(
        "workout schedule add", account, data,
        params={"workout_id": wid, "date": date, "mode": "confirm"},
        warnings=warnings)


def _extract_scheduled_id(resp: Any) -> Any:
    """Pull the scheduledWorkoutId out of a schedule_workout response."""
    if isinstance(resp, dict):
        sid = (
            resp.get("scheduledWorkoutId")
            or resp.get("workoutScheduleId")
            or resp.get("id")
        )
        if sid is None and isinstance(resp.get("workoutSchedule"), dict):
            sid = resp["workoutSchedule"].get("scheduledWorkoutId")
        return sid
    if isinstance(resp, list) and resp and isinstance(resp[0], dict):
        return resp[0].get("scheduledWorkoutId") or resp[0].get("id")
    return None


def _mark_draft_scheduled(wid: Any, scheduled_id: Any, date: str) -> str | None:
    """Update the §7.5 draft (by garmin_workout_id) with the schedule result.

    Searches the plans/*/workouts/*.json drafts for one whose garmin_workout_id
    matches; if found, sets garmin_scheduled_workout_id + scheduled_date +
    approval_status=scheduled. Returns the path updated, or None if no draft
    references this template (e.g. an ad-hoc upload with no saved draft).
    """
    if scheduled_id is None:
        return None
    plans_root = memstore.memory_path("plans")
    if not plans_root.is_dir():
        return None
    for draft_file in plans_root.glob("*/workouts/*.json"):
        rec = memstore.read_existing(draft_file)
        if rec and str(rec.get("garmin_workout_id")) == str(wid):
            memstore.merge_and_write(draft_file, {
                "garmin_scheduled_workout_id": scheduled_id,
                "scheduled_date": date,
                "approval_status": "scheduled",
                "scheduled_at": utc_now_iso(),
            })
            return str(draft_file)
    return None


# ----------------------------- schedule remove -------------------------- #


def _resolve_scheduled_entry(client: Any, sid: Any) -> dict[str, Any] | None:
    """Resolve a calendar entry by scheduledWorkoutId, SAFELY.

    The library's get_scheduled_workout_by_id raises an HTTP error (not None) for
    an id that does not exist (404) or that the account is not authorized for
    (403 — e.g. when a TEMPLATE workoutId is passed by mistake, R1). We catch
    those and return None so the caller can issue ONE clear refusal instead of
    leaking a raw connection/HTTP error. Any other error (auth/rate-limit/真
    connection) is re-raised mapped so the resilience contract still holds.
    """
    try:
        return client.get_scheduled_workout_by_id(sid)
    except errors.GcoachError:
        raise
    except Exception as exc:  # library HTTP error
        msg = str(exc)
        if "404" in msg or "403" in msg or "not authorized" in msg.lower() or "no workout found" in msg.lower():
            return None
        raise errors.map_library_exception(exc)


def _coach_authored_schedule(scheduled_id: Any) -> dict[str, Any] | None:
    """Provenance check: did WE schedule this entry? (audit/records authoritative).

    Returns the matching schedule_workout audit event (proving coach authorship)
    or None. Provenance is the authority for removal (R2): we NEVER unschedule an
    entry we did not create, even on a test date.
    """
    events = audit_cmd.query_events(action="schedule_workout")
    for ev in events:
        if str(ev.get("garmin_scheduled_workout_id")) == str(scheduled_id):
            return ev
    return None


def cmd_schedule_remove(args: Any) -> dict[str, Any]:
    """gcoach workout schedule remove --scheduled-id <id> [--preview|--confirm <tok> --echo <code>].

    DESTRUCTIVE (removes an existing calendar entry). Takes the scheduledWorkoutId
    (the CALENDAR-ENTRY id), NOT the workoutId (R1). preview RESOLVES the entry via
    get_scheduled_workout_by_id and SHOWS name+date+sport+scheduledWorkoutId, runs
    the GUARD, and mints a token+echo. confirm requires token+echo, calls
    unschedule_workout, and audits (result unscheduled, reversible:true).

    GUARD (§3, refuses with a clear message + proven by a negative test):
      - the scheduled date must be >= today (never unschedule today/past);
      - the entry must be COACH-AUTHORED (provenance via our schedule_workout
        audit record) — we never touch a pre-existing / user-planned entry.
    """
    sid = getattr(args, "scheduled_id", None)
    if sid is None:
        raise errors.BadInputError("schedule remove requires --scheduled-id (the calendar-entry id)")

    account = args.account
    action = "unschedule_workout"
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(
        getattr(args, "preview", False), getattr(args, "confirm", None))

    # Resolve the calendar entry NOW (both preview and confirm) so we show the
    # object (R1) and the GUARD reasons over the LIVE resolved date. A 404/403
    # (unknown id, or a workoutId passed by mistake) comes back as None -> a
    # single clear refusal below (never a raw HTTP error).
    client = _client(args)
    resolved = _resolve_scheduled_entry(client, sid)
    norm = _normalize_scheduled(resolved) if resolved else None
    if not norm:
        # A workoutId passed by mistake (R1) typically does not resolve to a
        # scheduled entry -> we refuse here rather than unscheduling anything.
        raise errors.NotFoundError(
            f"no scheduled calendar entry with scheduledWorkoutId {sid}. "
            f"NOTE: schedule remove takes the scheduledWorkoutId (the calendar "
            f"entry), NOT the workoutId (the template). If you passed a template "
            f"id, use `workout delete --workout-id` instead.")

    resolved_name = norm.get("name")
    resolved_date = norm.get("date")
    resolved_sport = norm.get("sport")

    will_remove = {
        "scheduledWorkoutId": norm.get("scheduledWorkoutId", sid),
        "workoutId": norm.get("workoutId"),
        "name": resolved_name,
        "date": resolved_date,
        "sport": resolved_sport,
        "destructive": True,
    }

    # --- GUARD (runs on BOTH preview and confirm so a preview can never mint a
    # token for a forbidden removal) ---
    today = dates.resolve_date("today")
    if not resolved_date or str(resolved_date) <= today:
        raise errors.BadInputError(
            f"refusing to unschedule scheduledWorkoutId {sid}: its date "
            f"({resolved_date}) is today or in the past (today={today}). The "
            f"coach never removes a calendar entry on/before today.")
    provenance = _coach_authored_schedule(norm.get("scheduledWorkoutId", sid))
    if provenance is None:
        raise errors.BadInputError(
            f"refusing to unschedule scheduledWorkoutId {sid}: it is NOT "
            f"coach-authored (no schedule_workout audit record links it to this "
            f"coach). The coach never removes a pre-existing/user-planned entry.")

    # Gate identity binds the resolved date+name so a preview of THIS object is
    # required; if the id later resolves to something else the fp won't match.
    gate_payload = {
        "scheduled_id": str(sid),
        "resolved_date": resolved_date,
        "resolved_name": resolved_name,
    }

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(action, account, gate_payload,
                                 destructive=True, preview=will_remove)
        data = {
            "mode": "preview",
            "action": action,
            "destructive": True,
            "will_remove": will_remove,
            "guard": {"date_ok": True, "coach_authored": True},
            "confirm_token": minted["token"],
            "echo_code": minted["echo_code"],
            "expires_at": minted["expires_at"],
            "next": ("re-run with --confirm <token> --echo <code> to REMOVE this "
                     "calendar entry (reversible via re-schedule; nothing removed yet)"),
        }
        return success_envelope(
            "workout schedule remove", account, data,
            params={"scheduled_id": sid, "mode": "preview"},
            source="local")

    # --- confirm: verify+consume (token + echo), then unschedule (the only write) ---
    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    client.unschedule_workout(sid)

    is_test = str(resolved_name or "").startswith(TEST_PREFIX)
    audit_cmd.append_event({
        "action": action,
        "account": account,
        "garmin_workout_id": norm.get("workoutId"),
        "garmin_scheduled_workout_id": norm.get("scheduledWorkoutId", sid),
        "date": resolved_date,
        "sport": resolved_sport,
        "name": resolved_name,
        "confirm_token": token,
        "consent_state": consent_cmd.effective_decision(consent, action)["decision"],
        "inputs_digest": gate.action_fingerprint(action, account, gate_payload),
        "result": "unscheduled",
        "is_test_artifact": is_test,
        "undo": {
            "command": (f"gcoach workout schedule add --workout-id "
                        f"{norm.get('workoutId')} --date {resolved_date} --preview"),
            "reversible": True,  # re-schedulable
        },
    })

    data = {
        "mode": "confirm",
        "unscheduled_scheduled_workout_id": norm.get("scheduledWorkoutId", sid),
        "workoutId": norm.get("workoutId"),
        "date": resolved_date,
        "name": resolved_name,
        "sport": resolved_sport,
        "audited": True,
        "reversible": True,
    }
    return success_envelope(
        "workout schedule remove", account, data,
        params={"scheduled_id": sid, "mode": "confirm"})


# ====================================================================== #
# SP-F — apply-window: idempotent rolling-window batch reconciler          #
# ====================================================================== #
#
# Diffs a plan's DESIRED workouts in a window against the Garmin calendar and
# executes CREATE_AND_SCHEDULE / SCHEDULE / LEAVE / REPLACE, idempotently, with
# ONE batch token over the WHOLE ordered item-action list (the reconcile
# fingerprint). A batch containing any destructive action (REPLACE -> unschedule
# an existing coach entry) requires destructive consent + a human-echo code.
#
# preview = never writes; mints ONE batch token (+echo if destructive).
# confirm = recomputes the batch fingerprint from the CURRENT reconcile (refusing
#   a stale token if the plan/calendar drifted), then executes item-by-item,
#   auditing EACH item as a single-line event the moment it completes. On ANY
#   mid-batch failure it STOPS, marks the rest not-done, and emits a rollback
#   manifest of exact `gcoach` undo commands (most-recent-first) for the items
#   already done. No silent partial state.
#
# Date guard (PRODUCTION): every written item's date must be today or future
# (only strictly-past is refused). The rolling start is clamped to
# max(start, athlete_today) so we never act on the past. Real plan workouts are
# allowed; provenance still governs REPLACE (only coach-scheduled entries are
# removable; non-coach calendar items are always LEFT).


def _desired_window(plan_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Collect the plan's DESIRED workouts in [start, end]. Pure local read.

    Reads inline plan.workouts[] AND the §7.5 drafts under plans/<id>/workouts/
    (the canonical source uploaded/scheduled state lives in), de-duping by
    agent_workout_id. Each desired item carries the scheduling identity the
    reconciler needs: agent_workout_id, date, sport, name, and the Garmin ids
    captured so far (garmin_workout_id / garmin_scheduled_workout_id).
    """
    warnings: list[str] = []
    plan_path = memstore.memory_path("plans", plan_id, "plan.json")
    plan = memstore.read_existing(plan_path)
    if not plan:
        raise errors.NotFoundError(f"no plan '{plan_id}' in memory ({plan_path})")

    desired: dict[str, dict[str, Any]] = {}

    def _consider(rec: dict[str, Any]) -> None:
        date = str(rec.get("scheduled_date") or rec.get("date") or "")[:10]
        if not _DATE_RE.match(date):
            return
        if not (start <= date <= end):
            return
        awid = rec.get("agent_workout_id") or f"inline_{date}_{rec.get('name')}"
        desired[awid] = {
            "agent_workout_id": awid,
            "date": date,
            "sport": rec.get("sport"),
            "name": rec.get("name"),
            "garmin_workout_id": rec.get("garmin_workout_id"),
            "garmin_scheduled_workout_id": rec.get("garmin_scheduled_workout_id"),
            "spec": rec.get("spec"),
            "payload": rec.get("payload"),
        }

    for w in plan.get("workouts") or []:
        if isinstance(w, dict):
            _consider(w)
    wdir = memstore.memory_path("plans", plan_id, "workouts")
    if wdir.is_dir():
        for f in sorted(wdir.glob("*.json")):
            rec = memstore.read_existing(f)
            if rec:
                _consider(rec)

    return list(desired.values()), warnings


def _coach_provenance(account: str) -> list[dict[str, Any]]:
    """Our provenance records (schedule_workout audit events) — authoritative."""
    return audit_cmd.query_events(action="schedule_workout")


def _batch_preview_rows(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """The per-item rows shown in the preview (no ids that would confuse)."""
    rows: list[dict[str, Any]] = []
    for it in rec["items"]:
        rows.append({
            "action": it["action"],
            "name": it.get("name"),
            "date": it.get("date"),
            "sport": it.get("sport"),
            "agent_workout_id": it.get("agent_workout_id"),
            "garmin_workout_id": it.get("garmin_workout_id"),
            "scheduledWorkoutId": it.get("scheduledWorkoutId"),
            "replace_scheduled_id": it.get("replace_scheduled_id"),
            "reason": it.get("reason"),
        })
    return rows


def cmd_apply_window(args: Any) -> dict[str, Any]:
    """gcoach workout apply-window --plan <id> --start --end [--preview | --confirm <tok> [--echo <code>]].

    The rolling-window batch reconciler. Bare invocation = preview (never writes).
    """
    plan_id = getattr(args, "plan", None)
    start_arg = getattr(args, "start", None)
    end_arg = getattr(args, "end", None)
    if not plan_id:
        raise errors.BadInputError("apply-window requires --plan <plan_id>")
    if not start_arg or not end_arg:
        raise errors.BadInputError("apply-window requires --start and --end (YYYY-MM-DD)")

    account = args.account
    action = "apply_window"
    warnings: list[str] = []

    # --- rolling-window clamp: start = max(start, athlete_today). Never past. ---
    today, tz_warn = dates.resolve_date_with_warning("today")
    if tz_warn:
        warnings.append(tz_warn)
    req_start = dates.validate_date(start_arg)
    end = dates.validate_date(end_arg)
    start = max(req_start, today)
    if start != req_start:
        warnings.append(
            f"rolling window clamped: start {req_start} -> {start} (athlete today); "
            f"never acting on the past")
    if end < start:
        raise errors.BadInputError(
            f"window end {end} is before the clamped start {start}; nothing to do")

    # --- desired (plan, clamped window) + actual (live schedule) + provenance ---
    desired, dw = _desired_window(plan_id, start, end)
    warnings += dw

    client = _client(args)
    actual = _fetch_scheduled_window(client, start, end)
    provenance = _coach_provenance(account)

    rec = reconcile.reconcile_window(desired, actual, provenance)
    warnings += rec["warnings"]
    # Lookup for the executor: agent_workout_id -> the full desired record (with
    # the §7.5 spec/payload the reconciled item rows intentionally do not carry).
    desired_by_awid = {d["agent_workout_id"]: d for d in desired}

    # Every CREATE_AND_SCHEDULE / SCHEDULE / REPLACE writes a calendar entry on
    # the item's date; enforce the past-date sanity guard so a preview can never
    # mint a token for a strictly-past write. Real (non-[COACH-TEST]) plan
    # workouts are allowed (production); safety is the batch gate token +
    # consent + per-item audit + the preview showing the full item list.
    for it in rec["items"]:
        if it["action"] == reconcile.LEAVE:
            continue
        _guard_apply_date(it["date"], today)

    gate_payload = {
        "plan_id": plan_id,
        "start": start,
        "end": end,
        "batch_fingerprint": rec["fingerprint"],
    }
    destructive = rec["destructive"]
    consent = consent_cmd.load_consent()
    mode = gate.resolve_write_mode(
        getattr(args, "preview", False), getattr(args, "confirm", None))

    rows = _batch_preview_rows(rec)
    will_write = rec["counts"][reconcile.CREATE_AND_SCHEDULE] + \
        rec["counts"][reconcile.SCHEDULE] + rec["counts"][reconcile.REPLACE]

    if mode == "preview":
        decision = consent_cmd.effective_decision(consent, action)
        if decision["decision"] == "deny":
            raise gate.ConsentDeniedError(decision["reason"])
        minted = gate.mint_token(
            action, account, gate_payload,
            destructive=destructive, preview={"counts": rec["counts"], "rows": rows})
        data = {
            "mode": "preview",
            "action": action,
            "plan_id": plan_id,
            "window": {"start": start, "end": end},
            "destructive": destructive,
            "counts": rec["counts"],
            "items": rows,
            "will_write_count": will_write,
            "confirm_token": minted["token"],
            "expires_at": minted["expires_at"],
            "next": (
                "re-run with --confirm <token>"
                + (" --echo <code>" if destructive else "")
                + " to apply this batch (nothing has been written yet)"),
        }
        if destructive:
            data["echo_code"] = minted["echo_code"]
        return success_envelope(
            "workout apply-window", account, data,
            params={"plan": plan_id, "start": start, "end": end, "mode": "preview"},
            warnings=warnings, source="local")

    # --- confirm: verify+consume the ONE batch token (fp recomputed from the
    # CURRENT reconcile -> a stale token after plan/calendar drift is refused) ---
    token = getattr(args, "confirm")
    echo = getattr(args, "echo", None)
    gate.verify_and_consume(token, action, account, gate_payload, consent, echo=echo)

    return _execute_batch(args, client, account, plan_id, start, end, rec, consent,
                          token, warnings, desired_by_awid)


def _guard_apply_date(date: str, today: str) -> None:
    """Past-date sanity guard for every written item in the batch.

    Today and future are allowed (production); only a strictly-past date is
    refused (we never act on the past — the window start is also clamped to
    >= today by the caller).
    """
    if date < today:
        raise errors.BadInputError(
            f"refusing to apply on {date}: it is in the past (today={today}).")


def _execute_batch(
    args: Any, client: Any, account: str, plan_id: str, start: str, end: str,
    rec: dict[str, Any], consent: dict[str, Any], token: str, warnings: list[str],
    desired_by_awid: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Execute the reconciled batch item-by-item; stop+rollback on any failure.

    Each item audits the moment it completes (single-line event). On a failure we
    STOP immediately, mark the rest skipped, and build a rollback manifest of the
    exact reverse `gcoach` commands for the items already done, most-recent-first.
    """
    items = rec["items"]
    done: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: dict[str, Any] | None = None
    # Undo steps accumulated as we succeed; reversed at the end (most-recent-first).
    undo_steps: list[dict[str, Any]] = []

    for idx, it in enumerate(items):
        act = it["action"]
        if act == reconcile.LEAVE:
            done.append({"action": act, "name": it.get("name"), "date": it.get("date"),
                         "scheduledWorkoutId": it.get("scheduledWorkoutId"),
                         "result": "left"})
            continue
        try:
            src = desired_by_awid.get(it.get("agent_workout_id"), {})
            # The item appends its undo steps to the shared list AS each write
            # lands, so a mid-item failure (e.g. upload OK, schedule fails) still
            # records the orphan template's undo in the manifest.
            result = _apply_one_item(
                client, account, plan_id, it, token, consent, src, undo_steps)
            done.append(result)
        except Exception as exc:  # STOP the whole batch on the first failure.
            failed = {
                "action": act,
                "name": it.get("name"),
                "date": it.get("date"),
                "agent_workout_id": it.get("agent_workout_id"),
                "error": str(exc),
            }
            skipped = [
                {"action": r["action"], "name": r.get("name"), "date": r.get("date")}
                for r in items[idx + 1:] if r["action"] != reconcile.LEAVE
            ]
            break

    rollback_manifest = list(reversed(undo_steps)) if failed else []

    data = {
        "mode": "confirm",
        "plan_id": plan_id,
        "window": {"start": start, "end": end},
        "stopped_on_failure": failed is not None,
        "done": done,
        "failed": failed,
        "skipped": skipped,
        "rollback_manifest": rollback_manifest,
        "audited": True,
    }
    if failed:
        warnings.append(
            f"BATCH STOPPED on item {failed['name']!r} ({failed['action']} on "
            f"{failed['date']}): {failed['error']}. {len(rollback_manifest)} "
            f"completed write(s) — run the rollback_manifest commands "
            f"(most-recent-first) to undo. No further items were attempted.")
    return success_envelope(
        "workout apply-window", account, data,
        params={"plan": plan_id, "start": start, "end": end, "mode": "confirm"},
        warnings=warnings, partial=failed is not None)


def _apply_one_item(
    client: Any, account: str, plan_id: str, it: dict[str, Any], token: str,
    consent: dict[str, Any], src: dict[str, Any], undo: list[dict[str, Any]],
) -> dict[str, Any]:
    """Execute ONE reconciled item via the existing primitives' underlying actions.

    Appends the reverse command for EACH write to the shared `undo` list AS the
    write lands (a created template -> delete; a schedule -> unschedule), so a
    mid-item failure still records the orphan's undo for the rollback manifest.
    Returns the result row. Audits each underlying write as a single-line event
    the moment it completes. Raises on any underlying failure (caller STOPs).
    """
    act = it["action"]
    name = it.get("name")
    date = it.get("date")
    sport = reconcile.canon_sport(it.get("sport"))

    workout_id = it.get("garmin_workout_id") or src.get("garmin_workout_id")

    # 1) REPLACE: first unschedule the changed coach entry (destructive), audited.
    if act == reconcile.REPLACE:
        old_sid = it.get("replace_scheduled_id")
        client.unschedule_workout(old_sid)
        audit_cmd.append_event({
            "action": "unschedule_workout", "account": account, "plan_id": plan_id,
            "garmin_workout_id": it.get("replace_workout_id"),
            "garmin_scheduled_workout_id": old_sid, "date": date, "sport": sport,
            "name": it.get("replace_old_name"), "confirm_token": token,
            "consent_state": consent_cmd.effective_decision(consent, "apply_window")["decision"],
            "result": "unscheduled",
            "is_test_artifact": str(it.get("replace_old_name") or "").startswith(TEST_PREFIX),
            "undo": {"command": (f"gcoach workout schedule add --workout-id "
                                 f"{it.get('replace_workout_id')} --date {date} --preview"),
                     "reversible": True},
        })
        # Undo for THIS removal = re-schedule the old template on that date.
        undo.append({
            "step": "reschedule_replaced",
            "command": (f"gcoach workout schedule add --workout-id "
                        f"{it.get('replace_workout_id')} --date {date} --preview   "
                        f"# then --confirm <tok>"),
            "reversible": True,
        })

    # 2) Upload a fresh template when one is needed:
    #   - CREATE_AND_SCHEDULE: nothing exists yet.
    #   - REPLACE: the session CHANGED, so the old template is stale — always
    #     upload a new one reflecting the current name/spec (never reuse the
    #     stale workout_id), then schedule it.
    if act == reconcile.CREATE_AND_SCHEDULE or act == reconcile.REPLACE:
        payload, comp_warn = _payload_for_item(src, it)
        # Ensure the uploaded template carries the CURRENT desired name (the spec
        # may predate a name-only change; the reconciled item name is the truth).
        if isinstance(payload, dict) and name:
            payload = {**payload, "workoutName": name}
        resp = _upload(client, sport, name, payload)
        workout_id = _extract_workout_id(resp)
        audit_cmd.append_event({
            "action": "upload_workout", "account": account, "plan_id": plan_id,
            "agent_workout_id": it.get("agent_workout_id"),
            "garmin_workout_id": workout_id, "sport": sport, "name": name,
            "confirm_token": token,
            "consent_state": consent_cmd.effective_decision(consent, "apply_window")["decision"],
            "result": "ok" if workout_id is not None else "uploaded_no_id",
            "is_test_artifact": str(name or "").startswith(TEST_PREFIX),
            "undo": {"command": (f"gcoach workout delete --workout-id {workout_id} "
                                 f"--preview   # then --confirm <tok> --echo <code>"),
                     "reversible": False},
        })
        if workout_id is None:
            raise errors.GcoachError("upload returned no workoutId; cannot schedule")
        # Undo for the created template = delete it (terminal but removes the orphan).
        undo.append({
            "step": "delete_created_template",
            "command": (f"gcoach workout delete --workout-id {workout_id} --preview   "
                        f"# then --confirm <tok> --echo <code>"),
            "reversible": False,
        })
        _mark_draft_uploaded(
            {"agent_workout_id": it.get("agent_workout_id"), "plan_id": plan_id},
            {}, workout_id, plan_id)

    # 3) schedule the (existing or just-created) template on the item's date.
    if act in (reconcile.CREATE_AND_SCHEDULE, reconcile.SCHEDULE, reconcile.REPLACE):
        resp = client.schedule_workout(workout_id, date)
        scheduled_id = _extract_scheduled_id(resp)
        audit_cmd.append_event({
            "action": "schedule_workout", "account": account, "plan_id": plan_id,
            "agent_workout_id": it.get("agent_workout_id"),
            "garmin_workout_id": workout_id, "garmin_scheduled_workout_id": scheduled_id,
            "date": date, "sport": sport, "name": name, "confirm_token": token,
            "consent_state": consent_cmd.effective_decision(consent, "apply_window")["decision"],
            "result": "scheduled" if scheduled_id is not None else "scheduled_no_id",
            "is_test_artifact": str(name or "").startswith(TEST_PREFIX),
            "undo": {"command": (f"gcoach workout schedule remove --scheduled-id "
                                 f"{scheduled_id} --preview   # then --confirm <tok> --echo <code>"),
                     "reversible": True},
        })
        # Undo for the new schedule = unschedule it.
        undo.append({
            "step": "unschedule_created",
            "command": (f"gcoach workout schedule remove --scheduled-id {scheduled_id} "
                        f"--preview   # then --confirm <tok> --echo <code>"),
            "reversible": True,
        })
        _mark_draft_scheduled(workout_id, scheduled_id, date)
        return {"action": act, "name": name, "date": date, "sport": sport,
                "garmin_workout_id": workout_id, "scheduledWorkoutId": scheduled_id,
                "result": "applied"}

    # Should never reach here (LEAVE handled by caller).
    return {"action": act, "name": name, "date": date, "result": "noop"}


def _payload_for_item(src: dict[str, Any], it: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Resolve the Garmin payload for a CREATE item from its draft spec/payload.

    A §7.5 draft carries either a precompiled `payload` or its source `spec`; we
    prefer the stored payload, recompiling from the spec if only that is present.
    """
    if isinstance(src.get("payload"), dict) and src["payload"]:
        return src["payload"], []
    spec = src.get("spec")
    if isinstance(spec, dict) and spec:
        result, warns = compile_workout(spec)
        return result["payload"], warns
    raise errors.BadInputError(
        f"desired item {it.get('agent_workout_id')!r} has no payload/spec to upload; "
        f"build the draft (gcoach workout build --save) before apply-window")


# ------------------------------ registration ---------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []

    p = subparsers.add_parser(
        "workout",
        help="Workout compiler + library: build/validate (offline) + list/get/"
             "upload/delete (gated live writes, S13/S14 SP-C)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_build = sub.add_parser(
        "build",
        help="Compile an intent spec into a Garmin payload (offline; no network)",
        parents=parents)
    p_build.add_argument("--spec", required=True, help="intent spec JSON file path, or '-' for stdin")
    p_build.add_argument("--save", action="store_true",
                         help="persist a §7.5 workout draft under the plan (garmin ids null)")
    p_build.add_argument("--plan", default=None, help="plan id to file the draft under (with --save)")
    p_build.set_defaults(_handler=cmd_build)

    p_val = sub.add_parser(
        "validate",
        help="Build + pydantic + structural lint (offline; no network)",
        parents=parents)
    p_val.add_argument("--spec", required=True, help="intent spec JSON file path, or '-' for stdin")
    p_val.set_defaults(_handler=cmd_validate)

    # --- SP-C reads ---
    p_list = sub.add_parser(
        "list", help="List the account's workout templates (read)", parents=parents)
    p_list.add_argument("--prefix", default=None, help="only names starting with this prefix")
    p_list.add_argument("--mine", action="store_true",
                        help="(advisory) only this account's templates — the library "
                             "already scopes to the authenticated account")
    p_list.add_argument("--limit", type=int, default=0, help="cap total results (0 = all)")
    p_list.add_argument("--page-size", dest="page_size", type=int, default=100,
                        help="page size for get_workouts paging (default 100)")
    p_list.set_defaults(_handler=cmd_list)

    p_get = sub.add_parser(
        "get", help="Get one workout template by id (read)", parents=parents)
    p_get.add_argument("workout_id", help="numeric Garmin workout id")
    p_get.set_defaults(_handler=cmd_get)

    # --- SP-C writes (gated + audited) ---
    p_up = sub.add_parser(
        "upload",
        help="Upload a workout template (preview->confirm; gated+audited)",
        parents=parents)
    p_up.add_argument("--spec", required=True, help="intent spec JSON file path, or '-' for stdin")
    p_up.add_argument("--preview", action="store_true",
                      help="dry-run: show the summary + mint a confirm token (no write)")
    p_up.add_argument("--confirm", default=None, metavar="TOKEN",
                      help="confirm token minted by a matching --preview")
    p_up.add_argument("--allow-real", dest="allow_real", action="store_true",
                      help="(vestigial no-op; accepted for back-compat — no longer required)")
    p_up.set_defaults(_handler=cmd_upload)

    p_del = sub.add_parser(
        "delete",
        help="DELETE a workout template (destructive: preview->confirm+echo)",
        parents=parents)
    p_del.add_argument("--workout-id", dest="workout_id", required=True,
                       help="numeric Garmin workout id to delete")
    p_del.add_argument("--preview", action="store_true",
                       help="dry-run: resolve+show the workout + mint token+echo (no delete)")
    p_del.add_argument("--confirm", default=None, metavar="TOKEN",
                       help="confirm token minted by a matching --preview")
    p_del.add_argument("--echo", default=None, metavar="CODE",
                       help="the human-echo code shown in the destructive preview")
    p_del.add_argument("--allow-real", dest="allow_real", action="store_true",
                       help="(vestigial no-op; accepted for back-compat — no longer required)")
    p_del.set_defaults(_handler=cmd_delete)

    # --- SP-D calendar scheduling (read + gated/audited writes) ---
    p_sch = sub.add_parser(
        "schedule",
        help="Calendar scheduling: list (read) + add/remove (gated+audited writes)",
        parents=parents)
    ssub = p_sch.add_subparsers(dest="schedule_subcommand", metavar="<subcommand>")

    p_sl = ssub.add_parser(
        "list", help="List scheduled workouts in a date window (read; cross-month merged)",
        parents=parents)
    p_sl.add_argument("--start", required=True, help="window start YYYY-MM-DD (inclusive)")
    p_sl.add_argument("--end", required=True, help="window end YYYY-MM-DD (inclusive)")
    p_sl.set_defaults(_handler=cmd_schedule_list)

    p_sa = ssub.add_parser(
        "add",
        help="Schedule a template on a date (today or future; "
             "non-destructive: preview->confirm)",
        parents=parents)
    p_sa.add_argument("--workout-id", dest="workout_id", required=True,
                      help="numeric Garmin workout (template) id to schedule")
    p_sa.add_argument("--date", required=True, help="target date YYYY-MM-DD (today or future)")
    p_sa.add_argument("--preview", action="store_true",
                      help="dry-run: resolve+show the workout + mint a confirm token (no write)")
    p_sa.add_argument("--confirm", default=None, metavar="TOKEN",
                      help="confirm token minted by a matching --preview")
    p_sa.add_argument("--allow-real", dest="allow_real", action="store_true",
                      help="(vestigial no-op; accepted for back-compat — no longer required)")
    p_sa.set_defaults(_handler=cmd_schedule_add)

    p_sr = ssub.add_parser(
        "remove",
        help="Unschedule a coach-authored calendar entry by scheduledWorkoutId "
             "(DESTRUCTIVE: preview->confirm+echo)",
        parents=parents)
    p_sr.add_argument("--scheduled-id", dest="scheduled_id", required=True,
                      help="the CALENDAR-ENTRY id (scheduledWorkoutId), NOT the template workoutId")
    p_sr.add_argument("--preview", action="store_true",
                      help="dry-run: resolve+show the entry + run the guard + mint token+echo (no write)")
    p_sr.add_argument("--confirm", default=None, metavar="TOKEN",
                      help="confirm token minted by a matching --preview")
    p_sr.add_argument("--echo", default=None, metavar="CODE",
                      help="the human-echo code shown in the destructive preview")
    p_sr.set_defaults(_handler=cmd_schedule_remove)

    # --- SP-F batch reconciler (gated + per-item audited) ---
    p_aw = sub.add_parser(
        "apply-window",
        help="Rolling-window batch reconciler: diff plan vs calendar -> CREATE/"
             "SCHEDULE/LEAVE/REPLACE (one batch token; preview->confirm[+echo])",
        parents=parents)
    p_aw.add_argument("--plan", required=True, help="plan id to reconcile + apply")
    p_aw.add_argument("--start", required=True, help="window start YYYY-MM-DD (clamped to >= today)")
    p_aw.add_argument("--end", required=True, help="window end YYYY-MM-DD (inclusive)")
    p_aw.add_argument("--preview", action="store_true",
                      help="dry-run: show the per-item batch plan + mint ONE batch token (no write)")
    p_aw.add_argument("--confirm", default=None, metavar="TOKEN",
                      help="batch confirm token minted by a matching --preview")
    p_aw.add_argument("--echo", default=None, metavar="CODE",
                      help="the human-echo code (required when the batch is destructive)")
    p_aw.add_argument("--allow-real", dest="allow_real", action="store_true",
                      help="(vestigial no-op; accepted for back-compat — no longer required)")
    p_aw.set_defaults(_handler=cmd_apply_window)

    return {"workout": _dispatch}


# Write subcommands reserved for LATER sub-phases (kept here so the routing
# message is explicit and adding them later is a one-line change). list/get/
# upload/delete (SP-C) and schedule list/add/remove (SP-D) are now LIVE.
_DEFERRED_WRITE_SUBCOMMANDS = {
    "download": "SP-G",
}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is not None:
        return handler(args)
    sub = getattr(args, "subcommand", None)
    if sub == "schedule":
        raise errors.BadInputError(
            "workout schedule requires a subcommand: list | add | remove")
    if sub in _DEFERRED_WRITE_SUBCOMMANDS:
        raise errors.BadInputError(
            f"'workout {sub}' is a WRITE subcommand deferred to "
            f"{_DEFERRED_WRITE_SUBCOMMANDS[sub]}")
    raise errors.BadInputError(
        "workout requires a subcommand: build | validate | list | get | "
        "upload | delete | schedule | apply-window")

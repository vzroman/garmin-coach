"""S31 Raw Endpoint & GraphQL Extension — the last-resort catch-all CLI.

`gcoach raw` reaches Garmin endpoints the typed gcoach commands do NOT cover,
preserving the client's auth / retries / error-translation (every call goes
through the library primitives `connectapi` / `connectwebproxy` / `download` /
`query_garmin_graphql` / `request_reload`, all `@_handle_api_errors`-wrapped, and
runs under `sweep.fetch_under_contract` so a 429→exit4 / 401→exit3 aborts and an
ordinary failure degrades to `data:null` + a warning).

Confidence ladder (Phase 4 §A2-D3): every raw read emits `source:"raw"` and a
`confidence` that is NEVER higher than `"unvalidated"` at fetch time. A payload
that has passed `raw validate` against a vetted fixture-shape surfaces
`"validated"` (+`validated_against`) on RE-fetch; a promotion to a hand-written
typed command surfaces `"promoted"`.

Read/draft subcommands (live, safe — GET-locked / proxy-GET / query-only /
download / idempotent today-reload):
    raw get <path> [--params k=v ...] [--save]
    raw webproxy <path> [--save]
    raw download <path> --out <file>
    raw graphql (--query-file <p> | --query @<json>) [--var k=v ...] [--save]
    raw reload <date>
    raw validate --endpoint-id <id> (--payload-file <p> | --get <path>) --shape <id>
    raw proposals list | show <id>

Deferred write (designed, NON-EXECUTING — Phase 4 §A2-D5):
    raw propose-write --method <M> --path <p> [--body @<json>] --rollback-plan <t>
                      [--preview | --confirm <token>]
        refuses without --rollback-plan; consent raw_write=deny → refuse; the
        confirm branch is HARD-STUBBED to refuse (no network reachable past it).

PATH VALIDATION (§A2-D1): denylist + warn, NOT a strict allowlist. REJECT only
empty / `..`-traversal / an absolute URL whose host is not a Garmin host. WARN
(don't reject) on any unknown path-root. A known-good root only SUPPRESSES the
warning; it never gates access.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .. import client_factory, errors, gate, memstore, sweep
from ..jsonio import success_envelope
from . import consent as consent_cmd

RAW_DIR = "raw"
VALIDATIONS_DIR = "validations"
PROPOSALS_DIR = "proposals"

# Hosts a raw absolute URL may target (a Connect-relative path is the norm; an
# absolute URL is only allowed if it points at a Garmin host).
_GARMIN_HOST_SUFFIXES = ("garmin.com", "garmin.cn")

# Known-good Connect service path-roots. Presence here only SUPPRESSES the
# "undocumented path" warning — it NEVER gates access (D1).
KNOWN_PATH_ROOTS = (
    "/device-service", "/web-gateway", "/weight-service", "/usersummary-service",
    "/metrics-service", "/biometric-service", "/badge-service", "/wellness-service",
    "/goal-service", "/userstats-service", "/hrv-service", "/activitylist-service",
    "/activity-service", "/mobile-gateway", "/fitnessstats-service",
    "/fitnessage-service", "/download-service", "/upload-service", "/gear-service",
    "/workout-service", "/calendar-service", "/nutrition-service",
    "/trainingplan-service", "/userprofile-service", "/personalrecord-service",
    "/training-service", "/sleep-service",
)


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _validate_path(path: str) -> tuple[str, list[str]]:
    """Denylist + warn (D1). Returns (normalized_path, warnings).

    REJECT (BadInputError): empty, `..`/traversal, an absolute URL whose host is
    not a Garmin host. WARN (non-fatal) on an unknown path-root.
    """
    warnings: list[str] = []
    if not path or not str(path).strip():
        raise errors.BadInputError("raw path is required and must be non-empty")
    p = str(path).strip()
    # Absolute URL? only allow a Garmin host.
    if "://" in p:
        parsed = urlparse(p)
        host = (parsed.hostname or "").lower()
        if not any(host == s or host.endswith("." + s) for s in _GARMIN_HOST_SUFFIXES):
            raise errors.BadInputError(
                f"refusing a raw call to a non-Garmin host '{host}'; raw paths must "
                f"be Connect-relative or target a *.garmin.com host (SSRF guard)")
        # collapse to the path+query for the root-warning check below
        check = parsed.path or "/"
    else:
        check = p
    # Traversal guard (applies to relative AND absolute paths).
    if ".." in check.split("/"):
        raise errors.BadInputError(
            "refusing a raw path containing '..' (path traversal guard)")
    # Unknown-root → warn (do NOT reject).
    root_path = check if check.startswith("/") else "/" + check
    root = "/" + root_path.lstrip("/").split("/", 1)[0]
    if not any(root_path.startswith(r) for r in KNOWN_PATH_ROOTS):
        warnings.append(
            f"undocumented path-root '{root}'; payload unvalidated — treat with "
            f"low confidence until `raw validate` passes a vetted shape")
    return p, warnings


def _endpoint_id_for(kind: str, path_or_op: str) -> str:
    """Stable id for a raw call, used to key its validation record."""
    norm = re.sub(r"\s+", "", path_or_op or "")
    digest = hashlib.sha256(f"{kind}:{norm}".encode("utf-8")).hexdigest()[:12]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", (path_or_op or "")[:48]).strip("_")
    return f"{kind}-{safe}-{digest}" if safe else f"{kind}-{digest}"


def _validation_path(endpoint_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", endpoint_id)
    return memstore.memory_path(RAW_DIR, VALIDATIONS_DIR, f"{safe}.json")


def _load_validation(endpoint_id: str) -> dict[str, Any]:
    return memstore.read_existing(_validation_path(endpoint_id))


def _confidence_for(endpoint_id: str) -> tuple[str, str | None]:
    """Current confidence for an endpoint id from its validation record.

    NEVER higher than unvalidated unless a validation record promoted it. Returns
    (confidence, validated_against).
    """
    rec = _load_validation(endpoint_id)
    conf = rec.get("confidence")
    if conf in ("validated", "promoted"):
        return conf, rec.get("validated_against")
    return "unvalidated", None


def _raw_data(kind: str, path_or_op: str, payload: Any,
              extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assemble the canonical raw `data` block with the live confidence label."""
    endpoint_id = _endpoint_id_for(kind, path_or_op)
    confidence, validated_against = _confidence_for(endpoint_id)
    data = {
        "source_endpoint": path_or_op,
        "endpoint_kind": kind,
        "endpoint_id": endpoint_id,
        "confidence": confidence,
        "validated_against": validated_against,
        "payload": payload,
    }
    if extra:
        data.update(extra)
    return data


def _maybe_save(args: Any, kind: str, path_or_op: str, data: dict[str, Any]) -> str | None:
    """--save the raw read to memory/garmin/raw/reads/<endpoint_id>.json."""
    if not getattr(args, "save", False):
        return None
    endpoint_id = data["endpoint_id"]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", endpoint_id)
    path = memstore.memory_path(RAW_DIR, "reads", f"{safe}.json")
    obj = {
        **memstore.common_header(
            produced_by="garmin-raw-extension",
            confidence=data["confidence"],
            data_availability={"payload": "available" if data.get("payload") not in (None, {}, []) else "unavailable"},
        ),
        "raw_read": data,
    }
    memstore.merge_and_write(path, obj)
    return str(path)


# --------------------------- vetted shape specs -------------------------- #
# SP-2 confidence harness (Q4). A shape spec is a VETTED fixture-derived contract
# (NOT free-form LLM input): each `required` entry is a (key-path, type) and an
# optional bound. `raw validate` checks a fetched payload against the named shape;
# on PASS it records confidence=`validated` for the endpoint id. The laundering
# guard (§2 risk) requires a non-trivial spec: a shape with < MIN_REQUIRED_PATHS
# required key-paths is rejected so an empty/trivial shape can never launder
# confidence. These shapes are hand-authored from the SP-1 sanitized probes.

MIN_REQUIRED_PATHS = 2


def _t_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _t_str(v: Any) -> bool:
    return isinstance(v, str)


def _t_obj(v: Any) -> bool:
    return isinstance(v, dict)


_TYPE_CHECKS = {"number": _t_num, "string": _t_str, "object": _t_obj,
                "list": lambda v: isinstance(v, list), "bool": lambda v: isinstance(v, bool)}

# Each shape: {required: [(path, type, [min, max]?)], describe: str}. Paths use
# dotted notation; a leading list element is not addressed (callers validate the
# representative object).
SHAPE_SPECS: dict[str, dict[str, Any]] = {
    # The activity-summary shape (summaryDTO) used by the activity-details parser.
    "activity_summary_v1": {
        "describe": "Garmin activity summary (summaryDTO + activityTypeDTO).",
        "required": [
            ("activityId", "number"),
            ("summaryDTO.distance", "number", [0, 1_000_000]),
            ("summaryDTO.duration", "number", [0, 1_000_000]),
            ("summaryDTO.averageHR", "number", [20, 250]),
        ],
    },
    # The hydration allData shape (richer than the typed /hydration/daily).
    "hydration_alldata_v1": {
        "describe": "Garmin hydration allData (goal/intake/sweat-loss in mL).",
        "required": [
            ("calendarDate", "string"),
            ("goalInML", "number", [0, 20000]),
            ("valueInML", "number", [0, 20000]),
        ],
    },
    # The FIT/raw activity-export envelope (the SP-4 promoted endpoint).
    "activity_export_v1": {
        "describe": "Raw activity export envelope: a written file with size+sha256.",
        "required": [
            ("written", "bool"),
            ("bytes", "number", [1, 500_000_000]),
            ("sha256", "string"),
        ],
    },
    # A daily-readiness-style payload (for the readiness parser; fail-closed when
    # the account returns null, as this account does over REST/GraphQL).
    "training_readiness_v1": {
        "describe": "Garmin training-readiness record (score + level).",
        "required": [
            ("score", "number", [0, 100]),
            ("level", "string"),
        ],
    },
}


def _resolve_path(obj: Any, dotted: str) -> tuple[bool, Any]:
    """Resolve a dotted key-path in a nested dict. Returns (found, value)."""
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def check_shape(payload: Any, shape_id: str) -> dict[str, Any]:
    """PURE shape check of `payload` against a vetted SHAPE_SPECS entry.

    Returns {shape_id, ok, matched_paths, missing_paths, type_errors,
    bound_errors}. Raises BadInputError for an unknown / trivial (laundering)
    shape. A list payload is checked against its first object element.
    """
    spec = SHAPE_SPECS.get(shape_id)
    if spec is None:
        raise errors.BadInputError(
            f"unknown shape id '{shape_id}'; known: {sorted(SHAPE_SPECS)}")
    required = spec.get("required") or []
    # Laundering guard: a trivial/empty spec can never grant confidence.
    if len(required) < MIN_REQUIRED_PATHS:
        raise errors.BadInputError(
            f"shape '{shape_id}' is trivial (< {MIN_REQUIRED_PATHS} required "
            f"paths); refusing to validate against a laundering-prone shape")
    target = payload
    if isinstance(payload, list):
        target = next((x for x in payload if isinstance(x, dict)), None)
    matched: list[str] = []
    missing: list[str] = []
    type_errors: list[str] = []
    bound_errors: list[str] = []
    for entry in required:
        path, typ = entry[0], entry[1]
        bound = entry[2] if len(entry) > 2 else None
        found, val = _resolve_path(target, path)
        if not found:
            missing.append(path)
            continue
        checker = _TYPE_CHECKS.get(typ, lambda v: True)
        if not checker(val):
            type_errors.append(f"{path}: expected {typ}, got {type(val).__name__}")
            continue
        if bound and _t_num(val):
            lo, hi = bound
            if not (lo <= val <= hi):
                bound_errors.append(f"{path}={val} out of bounds [{lo},{hi}]")
                continue
        matched.append(path)
    ok = not missing and not type_errors and not bound_errors
    return {
        "shape_id": shape_id, "ok": ok,
        "matched_paths": matched, "missing_paths": missing,
        "type_errors": type_errors, "bound_errors": bound_errors,
        "required_count": len(required),
    }


def record_validation(endpoint_id: str, shape_id: str, result: dict[str, Any],
                      *, confidence: str = "validated",
                      promoted_command: str | None = None) -> Path:
    """Write/merge a validations/<endpoint-id>.json record (the promotion ladder)."""
    path = _validation_path(endpoint_id)
    obj = {
        **memstore.common_header(
            produced_by="garmin-raw-extension",
            confidence=confidence,
            data_availability={"validation": "available"},
        ),
        "endpoint_id": endpoint_id,
        "confidence": confidence,
        "validated_against": shape_id,
        "validation_result": result,
    }
    if promoted_command:
        obj["promoted_command"] = promoted_command
    memstore.merge_and_write(path, obj)
    return path


# ------------------------------ read handlers ---------------------------- #


def cmd_get(args: Any) -> dict[str, Any]:
    """raw get <path> [--params k=v ...] [--save] — GET-locked connectapi."""
    path, warnings = _validate_path(getattr(args, "path", None))
    params = _parse_kv(getattr(args, "params", None))
    client = _client(args)
    key = f"raw.get:{path}:{_canon(params)}"
    value, err = sweep.fetch_under_contract(
        args.account, key, (path, _canon(params)),
        lambda: client.connectapi(path, params=params or None), cdate=None)
    if err is not None:
        warnings.append(f"raw get failed for {path} ({err}); data unavailable")
        data = _raw_data("get", path, None)
        return success_envelope("raw get", args.account, data, params={"path": path},
                                warnings=warnings, source="raw", partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(f"raw get returned empty payload for {path}")
    data = _raw_data("get", path, value)
    saved = _maybe_save(args, "get", path, data)
    if saved:
        data["saved_path"] = saved
    return success_envelope("raw get", args.account, data, params={"path": path},
                            warnings=warnings, source="raw", partial=not present)


def cmd_webproxy(args: Any) -> dict[str, Any]:
    """raw webproxy <path> [--save] — GET-only connectwebproxy."""
    path, warnings = _validate_path(getattr(args, "path", None))
    client = _client(args)
    key = f"raw.webproxy:{path}"
    value, err = sweep.fetch_under_contract(
        args.account, key, (path,), lambda: client.connectwebproxy(path), cdate=None)
    if err is not None:
        warnings.append(f"raw webproxy failed for {path} ({err}); data unavailable")
        data = _raw_data("webproxy", path, None)
        return success_envelope("raw webproxy", args.account, data, params={"path": path},
                                warnings=warnings, source="raw", partial=True)
    present = value not in (None, {}, [])
    if not present:
        warnings.append(f"raw webproxy returned empty payload for {path}")
    data = _raw_data("webproxy", path, value)
    saved = _maybe_save(args, "webproxy", path, data)
    if saved:
        data["saved_path"] = saved
    return success_envelope("raw webproxy", args.account, data, params={"path": path},
                            warnings=warnings, source="raw", partial=not present)


def cmd_download(args: Any) -> dict[str, Any]:
    """raw download <path> --out <file> — bytes to --out; reports size+sha256.

    --out MUST be OUTSIDE memory/garmin (refuse writing into the memory tree) and
    must not traverse. The envelope NEVER includes the bytes, only size + sha256.
    """
    path, warnings = _validate_path(getattr(args, "path", None))
    out = getattr(args, "out", None)
    if not out:
        raise errors.BadInputError("raw download requires --out <file>")
    out_path = _validate_out(out)
    client = _client(args)
    key = f"raw.download:{path}"
    value, err = sweep.fetch_under_contract(
        args.account, key, (path,), lambda: client.download(path), cdate=None, use_cache=False)
    if err is not None:
        warnings.append(f"raw download failed for {path} ({err}); nothing written")
        data = _raw_data("download", path, None, extra={"written": False, "out": str(out_path)})
        return success_envelope("raw download", args.account, data, params={"path": path},
                                warnings=warnings, source="raw", partial=True)
    if value in (None, b"", ""):
        warnings.append(f"raw download returned no bytes for {path}; nothing written")
        data = _raw_data("download", path, None, extra={"written": False, "out": str(out_path)})
        return success_envelope("raw download", args.account, data, params={"path": path},
                                warnings=warnings, source="raw", partial=True)
    # Hard check: only real bytes get written. Never stringify a non-bytes value
    # and write that — that produced corrupted binary files while confidently
    # reporting a sha256. Fail closed instead.
    if not isinstance(value, (bytes, bytearray)):
        warnings.append(
            f"raw download for {path} returned non-bytes ({type(value).__name__}); nothing written")
        data = _raw_data("download", path, None, extra={"written": False, "out": str(out_path)})
        return success_envelope("raw download", args.account, data, params={"path": path},
                                warnings=warnings, source="raw", partial=True)
    raw_bytes = bytes(value)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw_bytes)
    sha = hashlib.sha256(raw_bytes).hexdigest()
    # payload is intentionally NOT the bytes — only the size + sha256.
    data = _raw_data("download", path, None, extra={
        "written": True, "out": str(out_path),
        "bytes": len(raw_bytes), "sha256": sha,
        "note": "binary export; size+sha256 only, content not surfaced in the envelope",
    })
    return success_envelope("raw download", args.account, data, params={"path": path, "out": str(out_path)},
                            warnings=warnings, source="raw", partial=False)


def cmd_graphql(args: Any) -> dict[str, Any]:
    """raw graphql (--query-file | --query @json) [--var k=v ...] — query-only.

    REJECTS any `mutation` operation (D2). Logs op name + var KEYS only (never
    values).
    """
    query_text, variables, op_name = _load_graphql(args)
    _reject_mutation(query_text)
    body: dict[str, Any] = {"query": query_text}
    if variables:
        body["variables"] = variables
    if op_name:
        body["operationName"] = op_name
    op_label = op_name or "unnamed"
    client = _client(args)
    key = f"raw.graphql:{op_label}:{hashlib.sha256(query_text.encode()).hexdigest()[:12]}"
    warnings: list[str] = []
    value, err = sweep.fetch_under_contract(
        args.account, key, (op_label,), lambda: client.query_garmin_graphql(body), cdate=None)
    extra = {"operationName": op_label, "variable_keys": sorted((variables or {}).keys())}
    if err is not None:
        warnings.append(f"raw graphql op '{op_label}' failed ({err}); data unavailable")
        data = _raw_data("graphql", op_label, None, extra=extra)
        return success_envelope("raw graphql", args.account, data,
                                params={"operationName": op_label}, warnings=warnings,
                                source="raw", partial=True)
    present = value not in (None, {}, [])
    # GraphQL errors come back inside the payload — surface them honestly.
    if isinstance(value, dict) and value.get("errors"):
        warnings.append("graphql response contains an 'errors' array; payload may be partial")
    if not present:
        warnings.append(f"raw graphql op '{op_label}' returned empty payload")
    data = _raw_data("graphql", op_label, value, extra=extra)
    saved = _maybe_save(args, "graphql", op_label, data)
    if saved:
        data["saved_path"] = saved
    return success_envelope("raw graphql", args.account, data,
                            params={"operationName": op_label}, warnings=warnings,
                            source="raw", partial=not present)


def cmd_reload(args: Any) -> dict[str, Any]:
    """raw reload <date> — idempotent server-side recompute of the user's day (D4).

    request_reload creates/modifies NO user data — Garmin recomputes the day's
    derived metrics. Best tested against TODAY (a practical no-op).
    """
    cdate = getattr(args, "date", None)
    if not cdate:
        raise errors.BadInputError("raw reload requires a <date> (YYYY-MM-DD)")
    client = _client(args)
    warnings: list[str] = [
        "reload is a server-side recompute (idempotent); it creates/modifies no "
        "user data — Garmin recomputes derived metrics for the day"]
    value, err = sweep.fetch_under_contract(
        args.account, f"raw.reload:{cdate}", (cdate,),
        lambda: client.request_reload(cdate), cdate=None)
    if err is not None:
        warnings.append(f"raw reload failed for {cdate} ({err})")
        data = _raw_data("reload", cdate, None)
        return success_envelope("raw reload", args.account, data, params={"date": cdate},
                                warnings=warnings, source="raw", partial=True)
    data = _raw_data("reload", cdate, value, extra={"recompute_requested": True})
    return success_envelope("raw reload", args.account, data, params={"date": cdate},
                            warnings=warnings, source="raw", partial=False)


# --------------------------- validate + proposals ------------------------ #


def cmd_validate(args: Any) -> dict[str, Any]:
    """raw validate --endpoint-id <id> (--payload-file <p> | --get <path>) --shape <id>.

    Offline shape check (PURE) against a vetted SHAPE_SPECS shape. On PASS, records
    confidence=`validated` for the endpoint id so a RE-fetch surfaces `validated`
    + `validated_against`. On FAIL, records nothing (the endpoint stays
    unvalidated) and returns the matched/missing/type/bound diagnostics. The
    laundering guard (trivial shape) is enforced in `check_shape`.
    """
    endpoint_id = getattr(args, "endpoint_id", None)
    shape_id = getattr(args, "shape", None)
    if not endpoint_id or not shape_id:
        raise errors.BadInputError("raw validate requires --endpoint-id and --shape")
    payload_file = getattr(args, "payload_file", None)
    get_path = getattr(args, "get", None)
    warnings: list[str] = []
    if payload_file and get_path:
        raise errors.BadInputError("pass either --payload-file or --get, not both")
    if payload_file:
        try:
            payload = json.loads(Path(payload_file).expanduser().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise errors.BadInputError(f"cannot read --payload-file: {exc}")
    elif get_path:
        path, pw = _validate_path(get_path)
        warnings.extend(pw)
        client = _client(args)
        payload, err = sweep.fetch_under_contract(
            args.account, f"raw.validate.get:{path}", (path,),
            lambda: client.connectapi(path), cdate=None)
        if err is not None:
            warnings.append(f"could not re-fetch {path} to validate ({err})")
            payload = None
    else:
        raise errors.BadInputError("raw validate requires --payload-file <p> or --get <path>")

    result = check_shape(payload, shape_id)
    recorded_path = None
    if result["ok"]:
        recorded_path = str(record_validation(endpoint_id, shape_id, result))
    else:
        warnings.append(
            "shape check FAILED — endpoint stays 'unvalidated'; the validator did "
            "NOT grant confidence (never state a confidence the validator didn't grant)")
    data = {
        "endpoint_id": endpoint_id,
        "shape_id": shape_id,
        "validated": result["ok"],
        "confidence": "validated" if result["ok"] else "unvalidated",
        "result": result,
        "recorded": recorded_path,
    }
    return success_envelope("raw validate", args.account, data,
                            params={"endpoint_id": endpoint_id, "shape": shape_id},
                            warnings=warnings, source="raw", partial=not result["ok"])


def _proposals_dir() -> Path:
    return memstore.memory_path(RAW_DIR, PROPOSALS_DIR)


def cmd_proposals(args: Any) -> dict[str, Any]:
    """raw proposals list | show <id> — read memory/garmin/raw/proposals/."""
    sub = getattr(args, "proposals_action", None)
    pdir = _proposals_dir()
    if sub == "list":
        items = []
        if pdir.exists():
            for f in sorted(pdir.glob("*.json")):
                rec = memstore.read_existing(f)
                items.append({
                    "id": f.stem,
                    "endpoint": rec.get("endpoint") or rec.get("source_endpoint"),
                    "proposed_command": rec.get("proposed_command"),
                    "status": rec.get("status", "documented"),
                })
        return success_envelope("raw proposals list", args.account,
                                {"proposals": items, "count": len(items)},
                                source="local")
    if sub == "show":
        pid = getattr(args, "id", None)
        if not pid:
            raise errors.BadInputError("raw proposals show requires an <id>")
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", pid)
        f = pdir / f"{safe}.json"
        rec = memstore.read_existing(f)
        if not rec:
            raise errors.NotFoundError(f"no proposal '{pid}' under {pdir}")
        return success_envelope("raw proposals show", args.account,
                                {"id": pid, "proposal": rec}, source="local")
    raise errors.BadInputError("raw proposals requires: list | show <id>")


def write_proposal(proposal_id: str, record: dict[str, Any]) -> Path:
    """Write a typed-wrapper proposal artifact (draft document only — Q5)."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", proposal_id)
    path = _proposals_dir() / f"{safe}.json"
    obj = {
        **memstore.common_header(
            produced_by="garmin-raw-extension",
            confidence=record.get("confidence", "unvalidated"),
            data_availability={"proposal": "available"},
        ),
        "proposal_id": proposal_id,
        **record,
    }
    memstore.merge_and_write(path, obj)
    return path


# --------------------- deferred write (NON-EXECUTING) -------------------- #
# Phase 4 §A2-D5: `raw propose-write` is the DESIGNED, gated, NON-EXECUTING
# approval surface for an arbitrary undocumented write. It NEVER networks:
#   - refuses without --rollback-plan;
#   - consent raw_write = deny → a deny beats any token → REFUSE on preview;
#   - the --confirm branch is HARD-STUBBED to refuse BEFORE any client is built
#     (no network is reachable past the stub — unit-tested).
# An arbitrary endpoint has no safe synthetic-marker convention and no known
# rollback surface, so executing one would break the engagement's safety
# invariant. This surface exists to satisfy S31's write-after-approval intent
# as a deliberate, documented deferral — not an omission.

_RAW_WRITE_DEFERRED_MSG = (
    "raw writes are DEFERRED in Phase 4: this surface is designed and gated but "
    "NOT executed. The confirm branch is hard-stubbed to refuse — no undocumented "
    "write is ever sent to Garmin. A documented endpoint write goes through its "
    "typed skill's gated preview→confirm flow (body-metrics / activity-steward / "
    "workout-builder), never through raw.")


def cmd_propose_write(args: Any) -> dict[str, Any]:
    """raw propose-write --method --path [--body @json] --rollback-plan [--preview|--confirm].

    NON-EXECUTING. preview: validates inputs, requires a rollback plan, hits
    consent raw_write=deny (refuse), and — if consent were ever relaxed — would
    mint a destructive proposal token + write a proposal artifact, then STOP.
    confirm: HARD-STUB refusal (no network reachable). Unit-tested.
    """
    method = (getattr(args, "method", None) or "").upper().strip()
    path = getattr(args, "path", None)
    rollback = getattr(args, "rollback_plan", None)
    if method not in ("POST", "PUT", "PATCH", "DELETE"):
        raise errors.BadInputError(
            "raw propose-write --method must be POST|PUT|PATCH|DELETE")
    # Path is validated with the same denylist guard (no traversal / non-Garmin).
    if not path:
        raise errors.BadInputError("raw propose-write requires --path")
    norm_path, path_warnings = _validate_path(path)
    if not rollback or not str(rollback).strip():
        raise errors.BadInputError(
            "raw propose-write REQUIRES an explicit --rollback-plan: an "
            "undocumented write has no known rollback surface, so a clear, "
            "user-authored rollback plan is mandatory before it can even be drafted")

    body_raw = getattr(args, "body", None)
    body_obj: Any = None
    if body_raw:
        s = str(body_raw)
        if s.startswith("@"):
            s = s[1:]
        try:
            body_obj = json.loads(s)
        except json.JSONDecodeError as exc:
            raise errors.BadInputError(f"--body must be JSON (or @json): {exc}")

    body_sha = hashlib.sha256(_canon(body_obj).encode("utf-8")).hexdigest()
    rollback_sha = hashlib.sha256(str(rollback).encode("utf-8")).hexdigest()
    gate_payload = {
        "method": method, "path": norm_path,
        "body_sha256": body_sha, "rollback_plan_sha256": rollback_sha,
    }

    mode = gate.resolve_write_mode(getattr(args, "preview", False), getattr(args, "confirm", None))

    if mode == "confirm":
        # HARD STUB: refuse BEFORE building any client / touching the network.
        raise gate.GateError(_RAW_WRITE_DEFERRED_MSG)

    # PREVIEW. Consent raw_write defaults to DENY → a deny beats any token.
    consent = consent_cmd.load_consent()
    decision = consent_cmd.effective_decision(consent, "raw_write")
    account = args.account
    warnings = list(path_warnings)
    warnings.append("DESIGN-ONLY: raw writes are non-executing in Phase 4 (confirm is hard-stubbed).")

    if decision["decision"] == "deny":
        # Write the proposal artifact (a draft document only) so the design is
        # captured, then REFUSE — never mint a usable confirm path.
        proposal_id = f"rawwrite-{method.lower()}-{_endpoint_id_for('write', norm_path)}"
        proposal = write_proposal(proposal_id, {
            "endpoint": norm_path, "method": method,
            "proposed_command": f"gcoach raw propose-write --method {method} --path {norm_path}",
            "rollback_plan": str(rollback),
            "body_sha256": body_sha, "rollback_plan_sha256": rollback_sha,
            "confidence": "unvalidated", "status": "proposed_deferred",
            "consent_decision": "deny",
            "note": _RAW_WRITE_DEFERRED_MSG,
        })
        data = {
            "mode": "preview", "action": "raw_write",
            "method": method, "path": norm_path,
            "consent": {"decision": "deny", "destructive": decision["destructive"]},
            "executable": False,
            "proposal_written": str(proposal),
            "next": ("REFUSED to mint a confirm path: consent raw_write=deny (a deny "
                     "beats any token). The proposal is drafted only. Raw writes are "
                     "deferred (designed, not executed) in Phase 4."),
        }
        return success_envelope("raw propose-write", account, data,
                                params={"method": method, "path": norm_path},
                                warnings=warnings, source="local", partial=True)

    # If consent were ever relaxed (it is NOT in Phase 4), we would mint a
    # destructive proposal token here. Even then the confirm branch above stays
    # hard-stubbed, so no write executes.
    minted = gate.mint_token("raw_write", account, gate_payload, destructive=True)
    data = {
        "mode": "preview", "action": "raw_write",
        "method": method, "path": norm_path,
        "consent": {"decision": decision["decision"], "destructive": True},
        "confirm_token": minted["token"], "echo_code": minted.get("echo_code"),
        "executable": False,
        "next": ("even with a token, --confirm is HARD-STUBBED to refuse in Phase 4 "
                 "(no network reachable past the stub)."),
    }
    return success_envelope("raw propose-write", account, data,
                            params={"method": method, "path": norm_path},
                            warnings=warnings, source="local", partial=True)


# ------------------------------ parsing utils ---------------------------- #


def _parse_kv(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in pairs or []:
        if "=" not in item:
            raise errors.BadInputError(f"--params/--var expects k=v; got '{item}'")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def _canon(obj: Any) -> str:
    return json.dumps(obj or {}, sort_keys=True, separators=(",", ":"))


def _validate_out(out: str) -> Path:
    """--out must be outside memory/garmin and must not traverse."""
    p = Path(out).expanduser()
    if ".." in Path(out).parts:
        raise errors.BadInputError("refusing --out with '..' (path traversal guard)")
    resolved = p.resolve()
    mem_root = memstore.memory_root().resolve()
    try:
        resolved.relative_to(mem_root)
        inside = True
    except ValueError:
        inside = False
    if inside:
        raise errors.BadInputError(
            f"refusing to write a raw download into the memory tree ({mem_root}); "
            f"choose an --out path OUTSIDE memory/garmin")
    return resolved


_MUTATION_RE = re.compile(r"(^|[}\s])mutation\b", re.IGNORECASE)


def _reject_mutation(query_text: str) -> None:
    """Refuse a GraphQL body that contains a `mutation` operation (D2)."""
    # Strip a leading shorthand `{ ... }` (anonymous query) — that's a query.
    text = query_text.strip()
    if _MUTATION_RE.search(text):
        raise errors.BadInputError(
            "raw graphql is READ-ONLY in Phase 4: a 'mutation' operation is "
            "refused. Only 'query' operations are permitted (D2 — guards against "
            "an undocumented write sneaking in via GraphQL).")


def _load_graphql(args: Any) -> tuple[str, dict[str, Any], str | None]:
    """Resolve the query text + variables + operationName from the flags."""
    qfile = getattr(args, "query_file", None)
    qinline = getattr(args, "query", None)
    if qfile and qinline:
        raise errors.BadInputError("pass either --query-file or --query, not both")
    if qfile:
        try:
            text = Path(qfile).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            raise errors.BadInputError(f"cannot read --query-file '{qfile}': {exc}")
    elif qinline:
        s = str(qinline)
        if s.startswith("@"):
            # @<json> → a JSON object {query, variables?, operationName?}
            try:
                obj = json.loads(s[1:])
            except json.JSONDecodeError as exc:
                raise errors.BadInputError(f"--query @json is not valid JSON: {exc}")
            if not isinstance(obj, dict) or "query" not in obj:
                raise errors.BadInputError("--query @json must be an object with a 'query' key")
            variables = obj.get("variables") or {}
            return str(obj["query"]), dict(variables), obj.get("operationName")
        text = s
    else:
        raise errors.BadInputError("raw graphql requires --query-file <p> or --query @<json>")
    variables = _parse_kv(getattr(args, "var", None))
    return text, variables, getattr(args, "operation_name", None)


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    p = subparsers.add_parser(
        "raw",
        help="Raw endpoint & GraphQL extension — uncovered reads/exports/reload (S31)",
        parents=parents)
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_get = sub.add_parser("get", help="connectapi GET <path> (GET-locked)", parents=parents)
    p_get.add_argument("path", help="Connect-relative path, e.g. /usersummary-service/...")
    p_get.add_argument("--params", action="append", default=None, metavar="k=v",
                       help="query params (repeatable)")
    p_get.add_argument("--save", action="store_true", help="persist the read to memory")
    p_get.set_defaults(_handler=cmd_get)

    p_wp = sub.add_parser("webproxy", help="connectwebproxy GET <path>", parents=parents)
    p_wp.add_argument("path", help="Connect-relative path")
    p_wp.add_argument("--save", action="store_true")
    p_wp.set_defaults(_handler=cmd_webproxy)

    p_dl = sub.add_parser("download", help="download <path> bytes to --out (size+sha256 only)", parents=parents)
    p_dl.add_argument("path", help="download-service path, e.g. /download-service/files/activity/<id>")
    p_dl.add_argument("--out", required=True, help="output file OUTSIDE memory/garmin")
    p_dl.set_defaults(_handler=cmd_download)

    p_gq = sub.add_parser("graphql", help="query_garmin_graphql (query-only; mutations refused)", parents=parents)
    p_gq.add_argument("--query-file", default=None, help="path to a GraphQL query file")
    p_gq.add_argument("--query", default=None, help="inline query, or @<json> body {query,variables,operationName}")
    p_gq.add_argument("--var", action="append", default=None, metavar="k=v", help="variable (repeatable)")
    p_gq.add_argument("--operation-name", default=None, help="operationName (optional)")
    p_gq.add_argument("--save", action="store_true")
    p_gq.set_defaults(_handler=cmd_graphql)

    p_rl = sub.add_parser("reload", help="request_reload <date> (idempotent recompute; no data write)", parents=parents)
    p_rl.add_argument("date", help="YYYY-MM-DD (best: today)")
    p_rl.set_defaults(_handler=cmd_reload)

    p_v = sub.add_parser("validate", help="offline shape check → records 'validated' (confidence ladder)", parents=parents)
    p_v.add_argument("--endpoint-id", required=True, help="endpoint id (from a raw read's data.endpoint_id)")
    p_v.add_argument("--payload-file", default=None, help="JSON payload to validate")
    p_v.add_argument("--get", default=None, help="re-fetch this path and validate the response")
    p_v.add_argument("--shape", required=True, help=f"vetted shape id: {sorted(SHAPE_SPECS)}")
    p_v.set_defaults(_handler=cmd_validate)

    p_pw = sub.add_parser("propose-write", help="DESIGN-ONLY deferred-write surface (non-executing; confirm hard-stubbed)", parents=parents)
    p_pw.add_argument("--method", required=True, help="POST | PUT | PATCH | DELETE")
    p_pw.add_argument("--path", required=True, help="Connect-relative write path")
    p_pw.add_argument("--body", default=None, help="request body JSON or @json")
    p_pw.add_argument("--rollback-plan", dest="rollback_plan", default=None, help="REQUIRED explicit rollback plan")
    p_pw.add_argument("--preview", action="store_true", help="preview the proposal (no write)")
    p_pw.add_argument("--confirm", default=None, help="(hard-stubbed: always refused in Phase 4)")
    p_pw.set_defaults(_handler=cmd_propose_write)

    p_pr = sub.add_parser("proposals", help="list/show typed-wrapper proposal artifacts", parents=parents)
    prsub = p_pr.add_subparsers(dest="proposals_action", metavar="<subcommand>")
    prsub.add_parser("list", help="list proposals", parents=parents).set_defaults(_handler=cmd_proposals)
    p_prs = prsub.add_parser("show", help="show one proposal", parents=parents)
    p_prs.add_argument("id", help="proposal id")
    p_prs.set_defaults(_handler=cmd_proposals)

    return {"raw": _dispatch}


def _dispatch(args: Any) -> dict[str, Any]:
    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "raw requires a subcommand: get | webproxy | download | graphql | reload")
    return handler(args)

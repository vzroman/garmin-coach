"""Memory-file helpers: common header, read-merge-write (no blind clobber).

Every memory file under memory/garmin/ carries the common header (data-model.md
§3): schema_version, produced_by, produced_at, confidence, data_availability.

`read_existing` returns {} for a missing/invalid file. `merge_and_write` reads
the existing file, deep-merges `data_availability` (preserving prior keys) and
overlays the new payload, then writes atomically. Skills must never clobber an
existing file's availability map — they merge it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import session
from .jsonio import utc_now_iso

SCHEMA_VERSION = 1


def memory_root() -> Path:
    root = os.getenv("GARMIN_COACH_MEMORY_ROOT", session.DEFAULT_MEMORY_ROOT)
    return Path(root)


def memory_path(*parts: str) -> Path:
    return memory_root().joinpath(*parts)


def read_existing(path: Path) -> dict[str, Any]:
    """Return the parsed JSON object at `path`, or {} if absent/unreadable."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            obj = json.load(fh)
        return obj if isinstance(obj, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def common_header(
    produced_by: str,
    confidence: str,
    data_availability: dict[str, str],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "produced_by": produced_by,
        "produced_at": utc_now_iso(),
        "confidence": confidence,
        "data_availability": data_availability,
    }


def merge_and_write(
    path: Path,
    new_obj: dict[str, Any],
) -> dict[str, Any]:
    """Read existing, merge data_availability, overlay new_obj, write atomically.

    - top-level keys: new_obj overlays existing (SHALLOW update).
    - data_availability: existing keys preserved, new keys overlaid (deep merge).
    Returns the merged object actually written.

    CALLER CONTRACT — write COMPLETE sub-objects: the top-level merge is SHALLOW
    (dict.update). The ONLY field that is deep-merged is `data_availability`.
    For every other top-level key (e.g. `athlete_profile`, `metrics`), new_obj's
    value REPLACES the existing value wholesale — it is NOT recursively merged.
    So a writer that supplies a partial sub-object (e.g. only
    `athlete_profile.timezone`) will silently DROP every sibling field that was
    in the file. Always pass the fully-assembled sub-object, not a fragment.
    """
    existing = read_existing(path)
    merged: dict[str, Any] = dict(existing)

    old_avail = existing.get("data_availability") or {}
    new_avail = new_obj.get("data_availability") or {}
    merged_avail = {**old_avail, **new_avail}

    merged.update(new_obj)
    if merged_avail:
        merged["data_availability"] = merged_avail

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return merged

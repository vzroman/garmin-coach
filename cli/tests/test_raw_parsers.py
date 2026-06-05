"""SP-4 confidence-tested parser tests — each parser FAILS CLOSED on shape drift
and NEVER fabricates a value. Validated against the SP-1 sanitized real fixtures.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import raw_parsers as P  # noqa: E402

FIX = json.loads((Path(__file__).resolve().parent / "fixtures" / "raw_probe_fixtures.json").read_text())


# ------------------------- activity details ------------------------------ #


def test_activity_details_parses_real_fixture():
    out = P.parse_activity_details(FIX["activity_summary"])
    assert out["confidence"] == "promoted"
    f = out["fields"]
    assert f["activity_id"] == 23135318062
    assert 7.5 < f["distance_km"] < 8.5      # ~8.06 km
    assert 40 < f["duration_min"] < 50       # ~46 min
    assert 100 < f["avg_hr"] < 200           # 148
    assert "avg_pace_s_per_km" in f


def test_activity_details_fail_closed_not_dict():
    out = P.parse_activity_details("nope")
    assert out["confidence"] == "unvalidated"
    assert out["fields"] is None
    assert out["warnings"]


def test_activity_details_fail_closed_missing_summary():
    out = P.parse_activity_details({"activityId": 1})
    assert out["fields"] is None


def test_activity_details_fail_closed_implausible_hr():
    bad = {"activityId": 1, "summaryDTO": {"distance": 1000.0, "duration": 300.0, "averageHR": 999.0}}
    out = P.parse_activity_details(bad)
    assert out["fields"] is None  # HR out of bounds → fail closed, NOT fabricated


def test_activity_details_fail_closed_zero_duration():
    bad = {"activityId": 1, "summaryDTO": {"distance": 1000.0, "duration": 0, "averageHR": 140.0}}
    out = P.parse_activity_details(bad)
    assert out["fields"] is None


# ------------------------- workout targets ------------------------------- #


def test_workout_targets_parses_steps():
    payload = {"workoutSegments": [{"workoutSteps": [
        {"stepOrder": 1, "stepType": {"stepTypeKey": "warmup"},
         "endCondition": {"conditionTypeKey": "time"},
         "targetType": {"workoutTargetTypeKey": "heart.rate.zone"}, "zoneNumber": 2},
        {"stepOrder": 2, "numberOfIterations": 4, "workoutSteps": [
            {"stepOrder": 3, "stepType": {"stepTypeKey": "interval"},
             "endCondition": {"conditionTypeKey": "distance"},
             "targetType": {"workoutTargetTypeKey": "speed.zone"},
             "targetValueOne": 3.4, "targetValueTwo": 3.6},
        ]},
    ]}]}
    out = P.parse_workout_targets(payload)
    assert out["confidence"] == "validated"
    assert out["fields"]["step_count"] == 2  # warmup + the recursed interval
    keys = {s["target_type"] for s in out["fields"]["steps"]}
    assert "heart.rate.zone" in keys and "speed.zone" in keys


def test_workout_targets_fail_closed_no_segments():
    out = P.parse_workout_targets({"workoutSegments": []})
    assert out["fields"] is None


def test_workout_targets_fail_closed_not_dict():
    out = P.parse_workout_targets([1, 2, 3])
    assert out["fields"] is None


def test_workout_targets_fail_closed_no_wellformed_steps():
    out = P.parse_workout_targets({"workoutSegments": [{"workoutSteps": ["junk", 5]}]})
    assert out["fields"] is None


# ----------------------------- readiness --------------------------------- #


def test_readiness_parses_object():
    out = P.parse_readiness({"score": 72, "level": "MODERATE", "feedbackShort": "ok"})
    assert out["confidence"] == "validated"
    assert out["fields"]["score"] == 72
    assert out["fields"]["level"] == "MODERATE"
    assert out["fields"]["feedback"] == "ok"


def test_readiness_parses_list_first_object():
    out = P.parse_readiness([{"score": 80, "level": "HIGH"}])
    assert out["fields"]["score"] == 80


def test_readiness_fail_closed_on_null():
    # this account returns null readiness over REST/GraphQL — must NOT fabricate.
    assert P.parse_readiness(None)["fields"] is None
    assert P.parse_readiness([])["fields"] is None
    assert P.parse_readiness({})["fields"] is None


def test_readiness_fail_closed_out_of_bounds():
    out = P.parse_readiness({"score": 250, "level": "HIGH"})
    assert out["fields"] is None


def test_readiness_fail_closed_missing_level():
    out = P.parse_readiness({"score": 50})
    assert out["fields"] is None


# ------------------------- promoted: export ------------------------------ #


def test_export_parses_written_envelope():
    env = {"written": True, "bytes": 94665, "format": "fit",
           "sha256": "a" * 64, "out": "/tmp/x.fit"}
    out = P.parse_activity_export(env)
    assert out["confidence"] == "promoted"
    assert out["fields"]["bytes"] == 94665
    assert out["fields"]["format"] == "fit"


def test_export_fail_closed_not_written():
    out = P.parse_activity_export({"written": False})
    assert out["fields"] is None


def test_export_fail_closed_bad_sha():
    out = P.parse_activity_export({"written": True, "bytes": 10, "sha256": "short"})
    assert out["fields"] is None


def test_export_fail_closed_zero_bytes():
    out = P.parse_activity_export({"written": True, "bytes": 0, "sha256": "a" * 64})
    assert out["fields"] is None

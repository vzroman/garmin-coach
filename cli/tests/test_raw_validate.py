"""SP-2 tests — the validation harness + confidence ladder + proposals.

Proves: shape pass/fail, the laundering guard (trivial/empty shape rejected),
the validations record, promotion surfaced on RE-fetch (a re-read shows
`validated` + `validated_against`), and proposals list/show.

NO Garmin: validation is offline over a supplied payload; the re-fetch test uses
a FakeClient. Memory root is tmp_path.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors  # noqa: E402
from garmin_coach_cli.commands import raw as R  # noqa: E402


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


def _args(**kw):
    base = dict(account="default", retries=2, save=False)
    base.update(kw)
    return SimpleNamespace(**base)


# Load the real sanitized fixture captured in SP-1.
FIXTURES = json.loads((Path(__file__).resolve().parent / "fixtures" / "raw_probe_fixtures.json").read_text())


# ------------------------------ check_shape ------------------------------ #


def test_check_shape_pass_on_real_activity_summary():
    res = R.check_shape(FIXTURES["activity_summary"], "activity_summary_v1")
    assert res["ok"] is True
    assert not res["missing_paths"]
    assert "summaryDTO.averageHR" in res["matched_paths"]


def test_check_shape_pass_on_real_hydration():
    res = R.check_shape(FIXTURES["hydration_allData"], "hydration_alldata_v1")
    assert res["ok"] is True


def test_check_shape_fail_missing_path():
    res = R.check_shape({"activityId": 1, "summaryDTO": {"distance": 100.0}}, "activity_summary_v1")
    assert res["ok"] is False
    assert "summaryDTO.duration" in res["missing_paths"]
    assert "summaryDTO.averageHR" in res["missing_paths"]


def test_check_shape_fail_type_error():
    bad = {"activityId": "not-a-number", "summaryDTO": {"distance": 1.0, "duration": 1.0, "averageHR": 100.0}}
    res = R.check_shape(bad, "activity_summary_v1")
    assert res["ok"] is False
    assert any("activityId" in t for t in res["type_errors"])


def test_check_shape_fail_bound_error():
    bad = {"activityId": 1, "summaryDTO": {"distance": 1.0, "duration": 1.0, "averageHR": 999.0}}
    res = R.check_shape(bad, "activity_summary_v1")
    assert res["ok"] is False
    assert any("averageHR" in b for b in res["bound_errors"])


def test_check_shape_unknown_shape_rejected():
    with pytest.raises(errors.BadInputError):
        R.check_shape({}, "no_such_shape")


def test_laundering_guard_trivial_shape_rejected(monkeypatch):
    # Inject a trivial 1-path shape → check_shape must refuse to validate it.
    monkeypatch.setitem(R.SHAPE_SPECS, "trivial_x", {"describe": "x", "required": [("a", "number")]})
    with pytest.raises(errors.BadInputError) as e:
        R.check_shape({"a": 1}, "trivial_x")
    assert "trivial" in str(e.value).lower() or "laundering" in str(e.value).lower()


# ------------------------------ cmd_validate ----------------------------- #


def test_validate_records_and_refetch_shows_validated(monkeypatch, tmp_path):
    # 1) validate the real activity summary against its shape via --payload-file.
    pf = tmp_path / "payload.json"
    pf.write_text(json.dumps(FIXTURES["activity_summary"]))
    eid = R._endpoint_id_for("get", "/activity-service/activity/23135318062")
    env = R.cmd_validate(_args(endpoint_id=eid, payload_file=str(pf), get=None, shape="activity_summary_v1"))
    assert env["data"]["validated"] is True
    assert env["data"]["confidence"] == "validated"
    assert env["data"]["recorded"]

    # 2) a RE-fetch of that exact endpoint id now surfaces validated + against.
    class FC:
        def connectapi(self, path, **kw):
            return FIXTURES["activity_summary"]
    monkeypatch.setattr(R, "_client", lambda args: FC())
    refetch = R.cmd_get(_args(path="/activity-service/activity/23135318062", params=None))
    assert refetch["data"]["confidence"] == "validated"
    assert refetch["data"]["validated_against"] == "activity_summary_v1"


def test_validate_fail_does_not_promote(tmp_path):
    pf = tmp_path / "bad.json"
    pf.write_text(json.dumps({"activityId": 1, "summaryDTO": {"distance": 1.0}}))
    eid = R._endpoint_id_for("get", "/activity-service/activity/x")
    env = R.cmd_validate(_args(endpoint_id=eid, payload_file=str(pf), get=None, shape="activity_summary_v1"))
    assert env["data"]["validated"] is False
    assert env["data"]["confidence"] == "unvalidated"
    assert env["data"]["recorded"] is None
    # the validation record was NOT written → endpoint stays unvalidated.
    conf, against = R._confidence_for(eid)
    assert conf == "unvalidated"


def test_validate_requires_endpoint_and_shape():
    with pytest.raises(errors.BadInputError):
        R.cmd_validate(_args(endpoint_id=None, payload_file=None, get=None, shape=None))


def test_validate_via_get_refetch(monkeypatch, tmp_path):
    class FC:
        def connectapi(self, path, **kw):
            return FIXTURES["hydration_allData"]
    monkeypatch.setattr(R, "_client", lambda args: FC())
    eid = R._endpoint_id_for("get", "/usersummary-service/usersummary/hydration/allData/2026-06-04")
    env = R.cmd_validate(_args(
        endpoint_id=eid, payload_file=None,
        get="/usersummary-service/usersummary/hydration/allData/2026-06-04",
        shape="hydration_alldata_v1"))
    assert env["data"]["validated"] is True


# ------------------------------- proposals ------------------------------- #


def test_proposals_list_empty():
    env = R.cmd_proposals(_args(proposals_action="list"))
    assert env["data"]["count"] == 0


def test_proposals_write_list_show():
    R.write_proposal("graphql-readiness", {
        "endpoint": "graphql:Readiness", "proposed_command": "gcoach readiness graphql",
        "raw_call": "raw graphql --query-file readiness.graphql",
        "validated_shape": "training_readiness_v1", "confidence": "unvalidated",
        "status": "documented",
        "note": "HRV/readiness null over REST on this account; documented, not promoted.",
    })
    lst = R.cmd_proposals(_args(proposals_action="list"))
    assert lst["data"]["count"] == 1
    assert lst["data"]["proposals"][0]["id"] == "graphql-readiness"
    show = R.cmd_proposals(_args(proposals_action="show", id="graphql-readiness"))
    assert show["data"]["proposal"]["proposed_command"] == "gcoach readiness graphql"


def test_proposals_show_missing_raises():
    with pytest.raises(errors.NotFoundError):
        R.cmd_proposals(_args(proposals_action="show", id="nope"))

"""SP-5 body-metrics unit tests — reads + gated writes with a FAKE client.

NO GARMIN. A FakeGarmin serves an in-memory weigh-in / body-comp / hydration
store so the gated add/delete loop runs end-to-end without any network. We
assert:
  - reads project weight to kg + honest availability + a stable fingerprint
  - a bare write defaults to PREVIEW and creates nothing
  - add_weigh_in: SYNTHETIC guard refuses a real-looking weight/near-date;
    preview->confirm mints a token, adds, captures the samplePk, audits it
  - add_weigh_in: confirm with a MUTATED weight is refused (fp mismatch)
  - delete_weigh_in: DESTRUCTIVE (echo required); PROVENANCE guard refuses any
    pk we did not add (incl. the real 87 kg pk); deletes only our synthetic pk
  - hydration add (incl. negative net-zero revert); body-comp probe
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from garmin_coach_cli import errors, gate  # noqa: E402
from garmin_coach_cli.commands import audit as audit_cmd  # noqa: E402
from garmin_coach_cli.commands import body  # noqa: E402

# The far-future synthetic test timestamp (mirrors the 2035 convention).
SYNTH_AT = "2035-01-15T08:00:00"
REAL_PK = "1780454881020"  # the REAL 87 kg sample (87000 g)


@pytest.fixture(autouse=True)
def _mem(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_COACH_MEMORY_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _consent_ask(monkeypatch):
    """Enable the body write actions (default consent is DENY). The gate still
    requires preview->confirm (+echo for delete); this just lifts the matrix
    deny so the gated flow itself can be exercised."""
    from garmin_coach_cli.commands import consent as consent_cmd
    base = consent_cmd.default_consent()
    for a in ("add_weigh_in", "delete_weigh_in", "add_hydration", "add_body_composition"):
        base["permissions"][a] = "ask"
    monkeypatch.setattr(body.consent_cmd, "load_consent", lambda: base)


class FakeGarmin:
    """In-memory weigh-in / body-comp / hydration store keyed by samplePk."""

    def __init__(self):
        # Pre-seed the REAL 87 kg sample (grams) so provenance/refusal can be tested.
        self.samples: dict[str, dict] = {
            REAL_PK: {"samplePk": int(REAL_PK), "calendarDate": "2026-06-03",
                      "weight": 87000.0, "sourceType": "MANUAL"},
        }
        self.hydration: dict[str, float] = {}
        self._next = 9000000000000
        self.calls: list[tuple] = []

    # -- reads --
    def get_weigh_ins(self, start, end):
        self.calls.append(("get_weigh_ins", start, end))
        days: dict[str, list] = {}
        for s in self.samples.values():
            if start <= s["calendarDate"] <= end:
                days.setdefault(s["calendarDate"], []).append(s)
        return {"dailyWeightSummaries": [
            {"summaryDate": d, "allWeightMetrics": ms, "latestWeight": ms[-1]}
            for d, ms in sorted(days.items())]}

    def get_daily_weigh_ins(self, cdate):
        self.calls.append(("get_daily_weigh_ins", cdate))
        return {"dateWeightList": [s for s in self.samples.values()
                                   if s["calendarDate"] == cdate]}

    def get_body_composition(self, start, end=None):
        end = end or start
        return {"dateWeightList": [s for s in self.samples.values()
                                   if start <= s["calendarDate"] <= end]}

    def get_hydration_data(self, cdate):
        v = self.hydration.get(cdate)
        return {"calendarDate": cdate, "valueInML": v, "goalInML": 2839.0}

    def get_nutrition_daily_food_log(self, cdate):
        return None

    def get_nutrition_daily_meals(self, cdate):
        return None

    def get_nutrition_daily_settings(self, cdate):
        return None

    def get_user_summary(self, cdate):
        return None

    # -- writes --
    def add_weigh_in(self, weight, unitKey="kg", timestamp=""):
        self.calls.append(("add_weigh_in", weight, timestamp))
        pk = str(self._next); self._next += 1
        cdate = (timestamp or "2035-01-15")[:10]
        self.samples[pk] = {"samplePk": int(pk), "calendarDate": cdate,
                            "weight": float(weight) * 1000.0, "sourceType": "MANUAL"}
        return {"samplePk": int(pk)}

    def add_body_composition(self, timestamp, weight, **kw):
        self.calls.append(("add_body_composition", weight, timestamp))
        pk = str(self._next); self._next += 1
        cdate = (timestamp or "2035-01-15")[:10]
        rec = {"samplePk": int(pk), "calendarDate": cdate,
               "weight": float(weight) * 1000.0, "sourceType": "MANUAL"}
        if kw.get("percent_fat") is not None:
            rec["bodyFat"] = kw["percent_fat"]
        self.samples[pk] = rec
        return {"samplePk": int(pk)}

    def delete_weigh_in(self, weight_pk, cdate):
        self.calls.append(("delete_weigh_in", weight_pk, cdate))
        self.samples.pop(str(weight_pk), None)
        return {"ok": True}

    def add_hydration_data(self, value_in_ml, timestamp=None, cdate=None):
        self.calls.append(("add_hydration_data", value_in_ml, cdate))
        cdate = cdate or "2026-06-03"
        self.hydration[cdate] = (self.hydration.get(cdate) or 0.0) + value_in_ml
        return {"valueInML": self.hydration[cdate]}


@pytest.fixture
def fake(monkeypatch):
    fg = FakeGarmin()
    monkeypatch.setattr(body, "_client", lambda args: fg)
    return fg


def _args(**kw):
    base = dict(account="default", retries=2, preview=False, confirm=None,
                echo=None, allow_real=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------- reads ----------------------------------- #


def test_weigh_ins_read_kg_and_fingerprint(fake):
    env = body.cmd_weigh_ins(_args(start="2026-01-01", end="2026-12-31"))
    d = env["data"]
    assert d["availability"] == "available"
    assert d["count"] == 1
    assert d["weigh_ins"][0]["weight_kg"] == 87.0  # grams -> kg
    assert d["fingerprint"] == [f"{REAL_PK}:87000.0"]
    assert d["trend"]["available"] is True


def test_hydration_read_unavailable_when_empty(fake):
    env = body.cmd_hydration(_args(date="2026-06-03"))
    assert env["data"]["availability"] == "unavailable"
    assert env["partial"] is True
    assert any("no hydration logged" in w for w in env["warnings"])


def test_nutrition_read_honest_empty(fake):
    env = body.cmd_nutrition(_args(date="2026-06-03"))
    assert all(v == "unavailable" for v in env["data"]["availability"].values())
    assert any("do NOT fabricate" in w for w in env["warnings"])


def test_summary_blocks_availability(fake):
    env = body.cmd_summary(_args(date="2026-06-03", weeks=52, save=False))
    a = env["data"]["availability"]
    assert a["weight"] == "available"
    assert a["hydration"] == "unavailable"
    assert a["nutrition"] == "unavailable"


# ----------------------------- weigh-in add ------------------------------ #


def test_add_bare_defaults_to_preview_no_write(fake):
    env = body.cmd_weigh_in_add(_args(weight=1.0, unit="kg", at=SYNTH_AT))
    assert env["data"]["mode"] == "preview"
    assert "confirm_token" in env["data"]
    assert not any(c[0] == "add_weigh_in" for c in fake.calls)


def test_add_real_weight_allowed_through_gate(fake):
    """PRODUCTION: a real weigh-in (e.g. 87 kg) is allowed. Preview mints a
    token (no write); confirm with the valid token writes it. No synthetic-only
    restriction remains."""
    prev = body.cmd_weigh_in_add(_args(weight=87.0, unit="kg", at="2026-06-03T08:00:00", preview=True))
    assert prev["data"]["mode"] == "preview"
    assert prev["data"]["summary"]["weight_kg"] == 87.0
    assert prev["data"]["summary"]["is_test_artifact"] is False
    assert not any(c[0] == "add_weigh_in" for c in fake.calls)  # preview wrote nothing
    token = prev["data"]["confirm_token"]
    out = body.cmd_weigh_in_add(_args(weight=87.0, unit="kg", at="2026-06-03T08:00:00", confirm=token))
    assert out["data"]["weight_kg"] == 87.0
    assert out["data"]["is_test_artifact"] is False
    assert any(c[0] == "add_weigh_in" for c in fake.calls)


def test_add_preview_then_confirm_captures_pk_and_audits(fake):
    prev = body.cmd_weigh_in_add(_args(weight=1.0, unit="kg", at=SYNTH_AT, preview=True))
    token = prev["data"]["confirm_token"]
    assert "echo_code" not in prev["data"]  # add is non-destructive
    out = body.cmd_weigh_in_add(_args(weight=1.0, unit="kg", at=SYNTH_AT, confirm=token))
    pk = out["data"]["samplePk"]
    assert pk is not None
    assert str(pk) in fake.samples
    events = audit_cmd.query_events(action="add_weigh_in")
    assert len(events) == 1
    assert str(events[0]["garmin_object_id"]) == str(pk)
    assert events[0]["is_test_artifact"] is True
    assert events[0]["undo"]["reversible"] is True
    assert "." not in (events[0]["confirm_token_ref"] or "")


def test_add_confirm_with_mutated_weight_refused(fake):
    prev = body.cmd_weigh_in_add(_args(weight=1.0, unit="kg", at=SYNTH_AT, preview=True))
    token = prev["data"]["confirm_token"]
    with pytest.raises(gate.GateError, match="does not match"):
        body.cmd_weigh_in_add(_args(weight=2.0, unit="kg", at=SYNTH_AT, confirm=token))
    assert not any(c[0] == "add_weigh_in" for c in fake.calls)


# --------------------------- weigh-in delete ----------------------------- #


def _add_synth(fake):
    """Add a synthetic weigh-in via the gated path; return (pk, cdate)."""
    prev = body.cmd_weigh_in_add(_args(weight=1.0, unit="kg", at=SYNTH_AT, preview=True))
    out = body.cmd_weigh_in_add(_args(weight=1.0, unit="kg", at=SYNTH_AT,
                                      confirm=prev["data"]["confirm_token"]))
    return str(out["data"]["samplePk"]), out["data"]["date"]


def test_delete_provenance_guard_refuses_real_pk(fake):
    # the REAL 87 kg pk was never added by us -> refused even at preview
    with pytest.raises(errors.BadInputError, match="NOT added by the coach"):
        body.cmd_weigh_in_delete(_args(sample_pk=REAL_PK, date="2026-06-03", preview=True))
    assert REAL_PK in fake.samples  # never touched


def test_delete_bare_preview_shows_object_and_echo(fake):
    pk, cdate = _add_synth(fake)
    env = body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate))  # bare
    assert env["data"]["mode"] == "preview"
    assert env["data"]["will_delete"]["weight_kg"] == 1.0
    assert "echo_code" in env["data"]
    assert pk in fake.samples  # nothing deleted


def test_delete_wrong_echo_refused(fake):
    pk, cdate = _add_synth(fake)
    prev = body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate, preview=True))
    with pytest.raises(gate.GateError, match="echo code"):
        body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate,
                                       confirm=prev["data"]["confirm_token"], echo="ZZZZ"))
    assert pk in fake.samples


def test_delete_confirm_deletes_synthetic_and_audits(fake):
    pk, cdate = _add_synth(fake)
    prev = body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate, preview=True))
    out = body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate,
                                         confirm=prev["data"]["confirm_token"],
                                         echo=prev["data"]["echo_code"]))
    assert out["data"]["reversible"] is False
    assert pk not in fake.samples
    assert REAL_PK in fake.samples  # real sample intact
    events = audit_cmd.query_events(action="delete_weigh_in")
    assert len(events) == 1 and events[0]["result"] == "deleted"


def test_delete_unknown_pk_refused(fake):
    with pytest.raises(errors.NotFoundError, match="not found"):
        body.cmd_weigh_in_delete(_args(sample_pk="123", date="2035-01-15", preview=True))


# ------------------------------ hydration -------------------------------- #


def test_hydration_add_preview_then_confirm_and_net_zero(fake):
    prev = body.cmd_hydration_add(_args(ml=500.0, date="2026-06-03", preview=True))
    body.cmd_hydration_add(_args(ml=500.0, date="2026-06-03", confirm=prev["data"]["confirm_token"]))
    assert fake.hydration["2026-06-03"] == 500.0
    # revert (net zero)
    prev2 = body.cmd_hydration_add(_args(ml=-500.0, date="2026-06-03", preview=True))
    body.cmd_hydration_add(_args(ml=-500.0, date="2026-06-03", confirm=prev2["data"]["confirm_token"]))
    assert fake.hydration["2026-06-03"] == 0.0
    assert len(audit_cmd.query_events(action="add_hydration")) == 2


def test_hydration_bare_is_preview(fake):
    env = body.cmd_hydration_add(_args(ml=500.0, date="2026-06-03"))
    assert env["data"]["mode"] == "preview"
    assert not any(c[0] == "add_hydration_data" for c in fake.calls)


# ------------------------------ body-comp -------------------------------- #


def test_body_comp_real_weight_allowed_through_gate(fake):
    """PRODUCTION: a real-weight body-composition entry is allowed through the
    gate (preview mints a token; no synthetic-only restriction remains)."""
    prev = body.cmd_body_comp_add(_args(weight=87.0, percent_fat=18.0,
                                        at="2026-06-03T08:00:00", preview=True,
                                        percent_hydration=None, muscle_mass=None, bone_mass=None))
    assert prev["data"]["mode"] == "preview"
    assert prev["data"]["summary"]["weight_kg"] == 87.0
    assert prev["data"]["summary"]["is_test_artifact"] is False


def test_body_comp_probe_add_then_cleanup(fake):
    prev = body.cmd_body_comp_add(_args(weight=1.0, percent_fat=18.0, at=SYNTH_AT, preview=True,
                                        percent_hydration=None, muscle_mass=None, bone_mass=None))
    out = body.cmd_body_comp_add(_args(weight=1.0, percent_fat=18.0, at=SYNTH_AT,
                                       confirm=prev["data"]["confirm_token"],
                                       percent_hydration=None, muscle_mass=None, bone_mass=None))
    pk, cdate = str(out["data"]["samplePk"]), out["data"]["date"]
    assert pk in fake.samples
    # probe is deletable (provenance: add_body_composition audit event)
    pv = body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate, preview=True))
    body.cmd_weigh_in_delete(_args(sample_pk=pk, date=cdate,
                                   confirm=pv["data"]["confirm_token"], echo=pv["data"]["echo_code"]))
    assert pk not in fake.samples
    assert REAL_PK in fake.samples


def test_body_comp_bare_is_preview(fake):
    env = body.cmd_body_comp_add(_args(weight=1.0, percent_fat=None, at=SYNTH_AT,
                                       percent_hydration=None, muscle_mass=None, bone_mass=None))
    assert env["data"]["mode"] == "preview"
    assert not any(c[0] == "add_body_composition" for c in fake.calls)

"""qa.brief (validate, store, load, defined_ids, receipts) and the QA ids that
make a failure defined in brief_gates.brief_defined_checks."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.factory.build import brief_gates
from app.factory.build.qa import brief as qa


def _brief(probes=("p1", "p2"), criteria=("g1",), level="pilot"):
    return {
        "schema": qa.SCHEMA,
        "level": level,
        "testing_list": [{"id": i, "capability_id": "cap_a", "kind": "http"} for i in probes],
        "grading_list": [{"id": i, "capability_id": "cap_a", "question": "q?"} for i in criteria],
    }


def test_validate_accepts_and_returns_the_brief():
    b = _brief(probes=("x",), criteria=())
    assert qa.validate(b) is b
    other = _brief(probes=("a", "b", "c"), criteria=("d", "e"), level="prototype")
    assert qa.validate(other) is other


@pytest.mark.parametrize(
    "mutate, why",
    [
        (lambda b: b.update(schema="v0"), "schema"),
        (lambda b: b.update(level=" "), "level"),
        (lambda b: b.update(testing_list=[]), "empty"),
        (lambda b: b.update(testing_list="x"), "must be a list"),
        (lambda b: b["testing_list"].append({"id": "P1", "capability_id": "c", "kind": "http"}), "duplicate"),
        (lambda b: b["testing_list"][0].pop("kind"), "no kind"),
        (lambda b: b["grading_list"][0].update(question=""), "no question"),
        (lambda b: b["grading_list"].append("nope"), "must be an object"),
    ],
)
def test_validate_refuses_bad_shape(mutate, why):
    b = _brief()
    mutate(b)
    with pytest.raises(qa.QABriefError, match=why):
        qa.validate(b)
    with pytest.raises(qa.QABriefError):
        qa.validate([])


def test_validate_probe_kinds_and_capabilities():
    b = _brief(probes=("a", "b", "c"), criteria=("d",))
    for kind in qa.PROBE_KINDS:
        b["testing_list"][0]["kind"] = kind.upper()
        qa.validate(b)
    for bad in ("shell", "httpx"):
        b["testing_list"][1]["kind"] = bad
        with pytest.raises(qa.QABriefError, match="not one of"):
            qa.validate(b)
    b["testing_list"][1]["kind"] = "reload"
    # no size cap on the lists (ruling 6.2): many probes are accepted
    many = _brief(probes=tuple(f"p{i}" for i in range(200)), criteria=("g",))
    assert qa.validate(many) is many
    qa.validate(b, capability_ids=["CAP_A", "cap_b"])
    with pytest.raises(qa.QABriefError, match="plan does not have"):
        qa.validate(b, capability_ids=["cap_z"])


def test_store_load_roundtrip_and_missing(tmp_path):
    assert qa.load(tmp_path / "none") is None
    path = qa.store(_brief(), tmp_path / "root")
    assert path.name == qa.BRIEF_FILE
    assert qa.load(tmp_path / "root") == _brief()
    with pytest.raises(qa.QABriefError):
        qa.store(_brief(probes=()), tmp_path / "root2")
    assert qa.load(tmp_path / "root2") is None


def test_load_refuses_a_broken_file(tmp_path):
    (tmp_path / qa.BRIEF_FILE).write_text("{not json", encoding="utf-8")
    with pytest.raises(qa.QABriefError, match="unreadable"):
        qa.load(tmp_path)
    (tmp_path / qa.BRIEF_FILE).write_text(json.dumps({"schema": "x"}), encoding="utf-8")
    with pytest.raises(qa.QABriefError):
        qa.load(tmp_path)


def test_qa_root_is_outside_the_workspace(tmp_path):
    ws = tmp_path / "builds" / "ws1"
    root = qa.qa_root(ws)
    assert root == tmp_path / "builds" / "ws1.grader"
    assert ws not in root.parents and root != ws


def test_defined_ids_normalised():
    assert qa.defined_ids(_brief(probes=("P1",), criteria=("G1",))) == frozenset({"p1", "g1"})
    assert qa.defined_ids(None) == frozenset()
    assert qa.defined_ids({}) == frozenset()


def test_receipts_roundtrip_and_verdict_refused(tmp_path):
    assert qa.read_receipts(tmp_path) is None
    qa.write_receipts(tmp_path, {"verdict": "PASS"}, {"verdict": "FAIL"})
    got = qa.read_receipts(tmp_path)
    assert got["tester"]["verdict"] == "PASS" and got["grader"]["verdict"] == "FAIL"
    assert got["schema"] == qa.RECEIPTS_SCHEMA
    with pytest.raises(qa.QABriefError):
        qa.write_receipts(tmp_path, {"verdict": "MAYBE"})
    qa.write_receipts(tmp_path, {"verdict": "ERROR"})
    assert qa.read_receipts(tmp_path)["grader"] == {}


def test_brief_defined_checks_includes_qa_ids():
    with_qa = brief_gates.brief_defined_checks({}, [], _brief(probes=("ProbeZ",), criteria=("crit9",)))
    without = brief_gates.brief_defined_checks({}, [], None)
    assert {"probez", "crit9"} <= with_qa
    assert "probez" not in without and "crit9" not in without
    verdict = SimpleNamespace(gate="g", payload={"check": "probez"}, findings=["f"], detail="")
    assert brief_gates.split_failures(verdict, with_qa).defined
    assert brief_gates.split_failures(verdict, without).invented


def test_reason_names_the_qa_brief():
    assert brief_gates.REASON_NOT_DEFINED == "not defined by the QA brief"

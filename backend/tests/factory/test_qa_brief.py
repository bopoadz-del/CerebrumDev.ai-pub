"""qa.brief (validate, store, load, defined_ids, receipts) and the QA ids that
make a failure defined in brief_gates.brief_defined_checks."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import app.factory.build.brief_gates as brief_gates
import app.factory.build.qa.brief as qa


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


@pytest.mark.parametrize("probes, criteria", [(("p1", "p2"), ("g1",)), (("only",), ())])
def test_store_load_roundtrip_and_missing(tmp_path, probes, criteria):
    assert qa.load(tmp_path / "none") is None
    brief = _brief(probes=probes, criteria=criteria)
    path = qa.store(brief, tmp_path / "root")
    assert path.name == qa.BRIEF_FILE
    assert qa.load(tmp_path / "root") == brief
    with pytest.raises(qa.QABriefError):
        qa.store(_brief(probes=(), criteria=criteria), tmp_path / "root2")
    assert qa.load(tmp_path / "root2") is None


def test_load_refuses_a_broken_file(tmp_path):
    (tmp_path / qa.BRIEF_FILE).write_text("{not json", encoding="utf-8")
    with pytest.raises(qa.QABriefError, match="unreadable"):
        qa.load(tmp_path)
    (tmp_path / qa.BRIEF_FILE).write_text(json.dumps({"schema": "x"}), encoding="utf-8")
    with pytest.raises(qa.QABriefError):
        qa.load(tmp_path)


@pytest.mark.parametrize(
    "broken, wrong_schema",
    [("{not json", {"schema": "qa_receipts.v0"}), ("", ["tester", "grader"])],
)
def test_read_receipts_refuses_a_broken_file(tmp_path, broken, wrong_schema):
    (tmp_path / qa.RECEIPTS_FILE).write_text(broken, encoding="utf-8")
    with pytest.raises(qa.QABriefError, match="unreadable"):
        qa.read_receipts(tmp_path)
    (tmp_path / qa.RECEIPTS_FILE).write_text(json.dumps(wrong_schema), encoding="utf-8")
    with pytest.raises(qa.QABriefError, match="schema must be"):
        qa.read_receipts(tmp_path)


@pytest.mark.parametrize("parts", [("builds", "ws1"), ("a", "b", "deep ws")])
def test_qa_root_is_outside_the_workspace(tmp_path, parts):
    ws = tmp_path.joinpath(*parts)
    root = qa.qa_root(ws)
    assert root == ws.parent / (ws.name + ".grader")
    assert ws not in root.parents and root != ws


@pytest.mark.parametrize(
    "brief, expected",
    [
        (_brief(probes=("P1",), criteria=("G1",)), {"p1", "g1"}),
        (_brief(probes=(" Probe-2 ", "x"), criteria=()), {"probe-2", "x"}),
        (None, set()),
        ({}, set()),
    ],
)
def test_defined_ids_normalised(brief, expected):
    assert qa.defined_ids(brief) == frozenset(expected)


@pytest.mark.parametrize("tester, grader", [("PASS", "FAIL"), ("ERROR", "PASS")])
def test_receipts_roundtrip_and_verdict_refused(tmp_path, tester, grader):
    assert qa.read_receipts(tmp_path) is None
    qa.write_receipts(tmp_path, {"verdict": tester}, {"verdict": grader})
    got = qa.read_receipts(tmp_path)
    assert got["tester"]["verdict"] == tester and got["grader"]["verdict"] == grader
    assert got["schema"] == qa.RECEIPTS_SCHEMA
    with pytest.raises(qa.QABriefError):
        qa.write_receipts(tmp_path, {"verdict": "MAYBE"})
    qa.write_receipts(tmp_path, {"verdict": tester})
    assert "grader" not in qa.read_receipts(tmp_path)


@pytest.mark.parametrize(
    "tester, grader, who",
    [
        ({}, {"verdict": "PASS"}, "tester"),
        ({"verdict": "FAIL"}, {}, "grader"),
        ({"reason": "no verdict"}, None, "tester"),
        ({"verdict": "PASS"}, {"verdict": None}, "grader"),
    ],
)
def test_receipts_refuse_an_empty_record(tmp_path, tester, grader, who):
    with pytest.raises(qa.QABriefError, match=f"^{who} verdict"):
        qa.write_receipts(tmp_path, tester, grader)
    assert qa.read_receipts(tmp_path) is None


def test_brief_defined_checks_includes_qa_ids():
    with_qa = brief_gates.brief_defined_checks({}, [], _brief(probes=("ProbeZ",), criteria=("crit9",)))
    without = brief_gates.brief_defined_checks({}, [], None)
    assert {"probez", "crit9"} <= with_qa
    assert "probez" not in without and "crit9" not in without
    verdict = SimpleNamespace(gate="g", payload={"check": "probez"}, findings=["f"], detail="")
    assert brief_gates.split_failures(verdict, with_qa).defined
    assert brief_gates.split_failures(verdict, without).invented


@pytest.mark.parametrize("check_id", ["probe_on_qa", "crit_qa_7"])
def test_reason_names_the_qa_brief(check_id):
    assert brief_gates.REASON_NOT_DEFINED == "not defined by the QA brief"
    verdict = SimpleNamespace(gate="g", payload={"check": check_id}, findings=["f"], detail="")
    split = brief_gates.split_failures(verdict, brief_gates.brief_defined_checks({}, [], None))
    assert split.invented_checks == [check_id]
    # a ledger entry with no reason of its own is read back with this reason
    event = SimpleNamespace(payload={"gate_advisory": [{"check": check_id, "findings": ["f"]}]})
    row = brief_gates.advisory_checks([event])[0]
    assert row["check"] == check_id and row["reason"] == "not defined by the QA brief"

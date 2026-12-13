"""qa_view: the chat's read-only views of the Tester's and the Grader's work.

Two builds with different rounds and results; each view gives that build's own
facts; a cross-account read, an unrecorded round and a replaced receipt are
refused by name; nothing is written; no Writer-side module imports qa_view.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.factory.flow import flow_run, qa_brief, qa_receipts, qa_view

BACKEND = Path(__file__).resolve().parents[3]
WRITER_SIDE = ("build_run", "brief_compiler", "build_referee", "build_facts", "work_plan", "build_selftest", "build_receipt")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tester(build_id, fp, met, n=1):
    results = [{"item_id": "p1", "ran": True, "observation": f"status 200 in round {n}" if met else f"status 500 in round {n}",
                "unmet": [] if met else ["status 500 is not 200"]}]
    return qa_receipts.TesterReceipt.model_validate(
        {"schema": qa_receipts.SCHEMA, "build_id": build_id, "fingerprint": fp,
         "status": "PASS" if met else "FAIL", "results": results})


def _grader(build_id, fp, met, level, n=1):
    verdict = {"item_id": "g1", "verdict": "met" if met else "not_met",
               "evidence": "route answers" if met else "", "why": f"seen in round {n}" if met else f"no route in round {n}"}
    return qa_receipts.GraderReceipt.model_validate(
        {"schema": qa_receipts.SCHEMA, "build_id": build_id, "fingerprint": fp, "level": level,
         "status": "PASS" if met else "FAIL", "verdicts": [verdict]})


def _build(tmp_path, name, build_id, level, rounds):
    """A product root and qa_root whose record holds one step-8 entry per item of ``rounds``
    (each a (met, status) pair); the receipts on disk are the last round's."""
    product, qa = tmp_path / name / "product", tmp_path / name / "qa"
    product.mkdir(parents=True)
    reply = qa_brief.QaReply.model_validate({
        "testing": [{"id": "p1", "covers": [{"capability_id": "c", "requirement": 0}],
                     "probe": {"kind": "http", "method": "GET", "path": f"/{name}"}, "expect": {"status": 200}}],
        "grading": [{"id": "g1", "covers": [{"capability_id": "c", "requirement": 0}],
                     "criterion": f"crit {name}", "evidence": "evid"}],
    })
    fp = qa_brief.fingerprint(reply.testing, reply.grading)
    brief = qa_brief.QaBrief(schema=qa_brief.QA_BRIEF_SCHEMA, build_id=build_id, level=level, seed="s",
                             approved_plan_sha256="h", fingerprint=fp, testing=reply.testing, grading=reply.grading)
    qa.mkdir()
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")
    one = [{"file": "x", "sha256": "0"}]
    steps = [{"step": 5, "status": "APPROVED", "files": one}, {"step": 6, "status": "WRITTEN", "files": one}]
    for i, (met, status) in enumerate(rounds):
        steps.append({"step": 7, "status": "BUILT", "files": one})
        qa_receipts.write_tester_receipt(qa, _tester(build_id, fp, met, i + 1))
        qa_receipts.write_grader_receipt(qa, _grader(build_id, fp, met, level, i + 1))
        qa_receipts.write_boot_receipt(qa, qa_receipts.BootReceipt(
            build_id=build_id, booted=True, start_argv=["run"], health="/health", output_tail=f"boot {i + 1}"))
        files = [{"file": n, "sha256": _sha(qa / n)} for n in (qa_receipts.TESTER_FILE, qa_receipts.GRADER_FILE)]
        steps.append({"step": 8, "status": status, "files": files})
    outcome = "held_qa" if rounds[-1][1] == "HOLD" else "running"
    flow_run.write_flow_run(product, flow_run.flow_run_record(build_id, outcome, steps))
    return product, qa


A, B = "a" * 32, "b" * 32


@pytest.fixture
def two(tmp_path):
    return {
        A: _build(tmp_path, "one", A, "prototype", [(True, "PASS")]),
        B: _build(tmp_path, "two", B, "pilot", [(False, "RETRY"), (False, "HOLD")]),
    }


@pytest.mark.parametrize("build_id,rounds,status,outcome,level", [
    (A, 1, "PASS", "PASS", "prototype"),
    (B, 2, "FAIL", "HOLD", "pilot"),
])
def test_each_build_gets_its_own_facts(two, build_id, rounds, status, outcome, level):
    product, qa = two[build_id]
    t = qa_view.tester_work([A, B], product, qa, build_id)
    g = qa_view.grader_work([A, B], product, qa, build_id)
    assert (t["build_id"], t["round"], t["rounds"], t["status"]) == (build_id, rounds, rounds, status)
    assert t["testing_list"][0]["probe"]["path"] == ("/one" if build_id == A else "/two")
    assert t["probes"][0]["unmet"] == ([] if status == "PASS" else ["status 500 is not 200"])
    assert t["boot"]["output_tail"] == f"boot {rounds}"
    assert (g["status"], g["round_outcome"], g["level"]) == (status, outcome, level)
    assert g["verdicts"][0]["why"] == (f"seen in round {rounds}" if status == "PASS" else f"no route in round {rounds}")
    assert g["grading_list"][0]["criterion"] == ("crit one" if build_id == A else "crit two")


@pytest.mark.parametrize("view", [qa_view.tester_work, qa_view.grader_work])
@pytest.mark.parametrize("owned,asked", [([A], B), ([B], A), ([], A)])
def test_another_accounts_build_is_refused(two, view, owned, asked):
    product, qa = two[asked]
    with pytest.raises(qa_view.NotYourBuild, match=f"build {asked} is not this account's"):
        view(owned, product, qa, asked)


@pytest.mark.parametrize("view", [qa_view.tester_work, qa_view.grader_work])
@pytest.mark.parametrize("round_,match", [(1, "round 1's .* is not the one the run recorded"),
                                          (3, "round 3 is not recorded"), (0, "round 0 is not recorded"),
                                          (True, "round True is not recorded")])
def test_a_round_not_held_as_recorded_is_refused(two, view, round_, match):
    product, qa = two[B]
    with pytest.raises(qa_view.RoundNotServed, match=match):
        view([B], product, qa, B, round=round_)


@pytest.mark.parametrize("name", [qa_receipts.TESTER_FILE, qa_receipts.GRADER_FILE])
def test_a_half_written_round_is_never_read(two, name):
    product, qa = two[A]
    receipt = json.loads((qa / name).read_text(encoding="utf-8"))
    receipt["reason"] = "a new round is being written"
    (qa / name).write_text(json.dumps(receipt), encoding="utf-8")
    view = qa_view.tester_work if name == qa_receipts.TESTER_FILE else qa_view.grader_work
    with pytest.raises(qa_view.RoundNotServed, match=f"round 1's {name}"):
        view([A], product, qa, A)


@pytest.mark.parametrize("build_id", [A, B])
def test_a_record_for_another_build_is_refused(two, build_id):
    other = B if build_id == A else A
    product, qa = two[build_id]
    with pytest.raises(flow_run.StepOutOfTurn, match=f"is for build {other}"):
        qa_view.tester_work([other], product, qa, other)


def test_the_boot_is_withheld_once_a_later_step7_began(tmp_path):
    product, qa = _build(tmp_path, "r", A, "prototype", [(False, "RETRY")])
    record = flow_run.load_flow_run(product)
    record["steps"].append({"step": 7, "status": "BUILT", "files": [{"file": "x", "sha256": "0"}]})
    flow_run.write_flow_run(product, record)
    assert qa_view.tester_work([A], product, qa, A)["boot"] is None


def test_the_views_write_nothing(two):
    def snapshot():
        return {p: p.read_bytes() for root in two.values() for d in root for p in sorted(d.rglob("*")) if p.is_file()}
    before = snapshot()
    for build_id, (product, qa) in two.items():
        qa_view.tester_work([A, B], product, qa, build_id)
        qa_view.grader_work([A, B], product, qa, build_id)
    assert snapshot() == before


def _loaded(modules):
    code = (
        "import importlib, sys\n"
        f"for m in {list(modules)!r}: importlib.import_module('app.factory.flow.' + m)\n"
        "print(sorted(k for k in sys.modules if k == 'app.factory.flow.qa_view'))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, check=True)
    return out.stdout.strip()


@pytest.mark.parametrize("modules,expected", [
    (WRITER_SIDE, "[]"),
    (("brief_compiler", "qa_view"), "['app.factory.flow.qa_view']"),
])
def test_no_writer_side_module_imports_qa_view(modules, expected):
    assert _loaded(modules) == expected

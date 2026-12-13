"""Chain: a product root with an approved plan, a run record and a sealed QA
brief -> ``build_round.run_step7_round`` -> the Writer's loop -> the receipt
-> the run's step-7 entry.

The run's build id and round come from the record. A retry's facts are the
last step-8 round's failed behaviour only (never its reasons, never list
text); every prompt passes the Blind Rule check before the Writer sees it.
Each refusal happens before any Writer call."""

from __future__ import annotations

import sys

import pytest

import app.factory.flow.build_loop as bl

import app.factory.flow.build_round as br
import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import RECEIPT_RELPATH
from app.factory.flow.plan_review import sha256_of
from app.factory.flow.qa_receipts import GraderReceipt, TesterReceipt
from app.factory.flow.qa_round import RoundOutcome
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_actions_chain import FakeAgent
from tests.factory.flow.test_build_loop_chain import FakeWriter

BUILD = "b" * 32
START = {"argv": ["run"], "port": 8000, "health": "/health"}
GREEN = [sys.executable, "-c", "print('ok')"]
ORDER_ONLY = "a line of the user's order that the brief never repeats"
CRITERION = "the sealed grading criterion text that only the Grader holds"


def _product(tmp_path, level, steps, paths=("svc/a.py",)):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    make_root(product, list(paths), level=level, write_files=False)
    order = architect_order.load_order(product)
    architect_order.write_order(
        product, order.model_copy(update={"unassigned_requirements": [ORDER_ONLY]})
    )
    plan_review.write_review(
        product,
        plan_review.PlanReview(
            build_id=BUILD,
            level=level,
            decision="approved",
            blocked_reason=None,
            approved_plan_sha256=plan_review.sha256_of(product / plan_review.PLAN_RELPATH),
            approved_order_sha256=plan_review.sha256_of(product / plan_review.ORDER_RELPATH),
            approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
            coder_trace="absent",
            rounds=[],
        ),
    )
    entries = [
        {"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]} for n, s in steps
    ]
    flow_run.write_flow_run(product, {"build_id": BUILD, "outcome": "running", "steps": entries})
    testing = [
        qa_brief.TestingItem(
            id="t1",
            covers=[{"level_item": 0}],
            probe={"kind": "http", "method": "GET", "path": "/svc_a"},
            expect={"status": 200},
        )
    ]
    grading = [
        qa_brief.GradingItem(
            id="g1", covers=[{"level_item": 0}], criterion=CRITERION, evidence="the product's files"
        )
    ]
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA,
        build_id=BUILD,
        level=level,
        seed="s",
        approved_plan_sha256="p",
        fingerprint=qa_brief.fingerprint(testing, grading),
        testing=testing,
        grading=grading,
    )
    qa.mkdir()
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")
    return product, qa


def _outcome(status, round_, feedback, reasons=()):
    tester = TesterReceipt(
        build_id=BUILD, fingerprint="f", status="FAIL", results=[], reason="a probe failed"
    )
    grader = GraderReceipt(
        build_id=BUILD,
        fingerprint="f",
        level="prototype",
        status="FAIL",
        verdicts=[],
        reason="an item not met",
    )
    return RoundOutcome(status, round_, tester, grader, list(feedback), list(reasons))


def _writer(paths):
    return FakeWriter(
        [
            {
                "actions": [
                    *({"action": "write", "path": p, "content": f"{p}\n"} for p in paths),
                    {"action": "close", "start": START},
                ]
            }
        ]
    )


def _round(product, qa, writer, retry, selftest=GREEN, max_turns=3):
    return br.run_step7_round(
        product,
        qa,
        writer=writer,
        subagent=FakeAgent([]),
        retry=retry,
        max_turns=max_turns,
        selftest_argv=selftest,
        timeout_s=30,
    )


FIRST = [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")]
AFTER_RETRY = FIRST + [(7, "BUILT"), (8, "RETRY")]


@pytest.mark.parametrize(
    "level,paths", [("prototype", ["svc/a.py"]), ("pilot", ["pkg/x.py", "pkg/y.py"])]
)
def test_the_first_round_runs_under_the_records_build_and_round_one_with_no_qa_facts(
    tmp_path, level, paths
):
    product, qa = _product(tmp_path, level, FIRST, paths)
    writer = _writer(paths)
    _record, receipt = _round(product, qa, writer, None)
    assert (receipt.build_id, receipt.round) == (BUILD, 1)
    assert (product / RECEIPT_RELPATH).is_file()
    lead = br.retry_facts.__defaults__[0].read_text(encoding="utf-8")
    assert BLIND_SENTENCE in writer.prompts()[0]
    assert "Step 8, round" not in writer.prompts()[0] and "Step 8, round" in lead


@pytest.mark.parametrize(
    "feedback",
    [[ORDER_ONLY], [ORDER_ONLY, "the product does not start with its declared start command"]],
)
def test_a_retry_gives_the_writer_the_failed_behaviour_only_and_runs_as_round_two(
    tmp_path, feedback
):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    secret = f"t1: expected status 200 at /svc_a; {CRITERION}"
    writer = _writer(["svc/a.py"])
    facts = br.retry_facts(flow_run.load_flow_run(product), _outcome("RETRY", 1, feedback))
    _record, receipt = _round(
        product, qa, writer, _outcome("RETRY", 1, feedback, reasons=[secret, "g1: why"])
    )
    assert (receipt.build_id, receipt.round) == (BUILD, 2)
    prompt = writer.prompts()[0]
    assert facts[0] == "Step 8, round 1: " + facts[0].split(": ", 1)[1] and facts[1:] == feedback
    assert all(line in prompt for line in facts)
    assert secret not in prompt and "g1: why" not in prompt and CRITERION not in prompt


@pytest.mark.parametrize("leak", [CRITERION, f"make this hold: {CRITERION}"])
def test_feedback_carrying_sealed_list_text_is_refused_before_any_writer_call(tmp_path, leak):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    writer = _writer(["svc/a.py"])
    with pytest.raises(flow_run.BlindRuleBroken):
        _round(product, qa, writer, _outcome("RETRY", 1, [leak]))
    assert writer.sent == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize(
    "steps,retry,match",
    [
        (FIRST, _outcome("RETRY", 1, [ORDER_ONLY]), "no step-8 round has run"),
        (FIRST + [(7, "BUILT"), (8, "RETRY")], None, "its outcome must be passed"),
        (AFTER_RETRY, _outcome("HOLD", 1, [ORDER_ONLY]), "only after a RETRY"),
        (FIRST + [(7, "BUILT"), (8, "PASS")], _outcome("RETRY", 1, [ORDER_ONLY]), "recorded PASS"),
        (AFTER_RETRY, _outcome("RETRY", 2, [ORDER_ONLY]), "round 2, the last round run is 1"),
        (AFTER_RETRY, _outcome("RETRY", 1, []), "no failed behaviour"),
    ],
)
def test_qa_feedback_that_is_not_the_last_rounds_retry_is_refused_before_any_writer_call(
    tmp_path, steps, retry, match
):
    product, qa = _product(tmp_path, "prototype", steps)
    writer = _writer(["svc/a.py"])
    with pytest.raises(br.RetryOutOfTurn, match=match):
        _round(product, qa, writer, retry)
    assert writer.sent == []


@pytest.mark.parametrize(
    "steps,outcome,error",
    [
        (AFTER_RETRY + [(7, "BUILT"), (8, "RETRY")], "running", flow_run.FlowRunInvalid),
        (AFTER_RETRY, "held_qa", flow_run.RunNotRunning),
    ],
)
def test_no_round_past_the_cap_or_after_the_run_ended(tmp_path, steps, outcome, error):
    product, qa = _product(tmp_path, "prototype", FIRST)
    entries = [
        {"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]} for n, s in steps
    ]
    flow_run.write_flow_run(product, {"build_id": BUILD, "outcome": outcome, "steps": entries})
    writer = _writer(["svc/a.py"])
    with pytest.raises(error):
        _round(product, qa, writer, _outcome("RETRY", 2, [ORDER_ONLY]))
    assert writer.sent == []


@pytest.mark.parametrize("inside", ["qa", "docs/qa"])
def test_a_qa_root_inside_the_product_is_refused_before_any_writer_call(tmp_path, inside):
    product, _qa = _product(tmp_path, "prototype", FIRST)
    writer = _writer(["svc/a.py"])
    with pytest.raises(qa_brief.QaRootInsideProduct):
        _round(product, product / inside, writer, None)
    assert writer.sent == []


@pytest.mark.parametrize("round_", [1, 2])
def test_the_lead_line_comes_from_the_json_hints(tmp_path, round_):
    hints = tmp_path / "hints.json"
    hints.write_text('{"lead": "round {round} lead"}', encoding="utf-8")
    steps = FIRST + [(7, "BUILT"), (8, "RETRY")] * round_
    record = {"steps": [{"step": n, "status": s} for n, s in steps]}
    assert br.retry_facts(record, _outcome("RETRY", round_, [ORDER_ONLY]), hints) == [
        f"round {round_} lead",
        ORDER_ONLY,
    ]


RED = [sys.executable, "-c", "raise SystemExit(3)"]


@pytest.mark.parametrize(
    "steps,retry,selftest,status",
    [
        (FIRST, None, GREEN, "BUILT"),
        (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]), RED, "NOT_BUILT"),
    ],
)
def test_the_round_is_recorded_as_the_runs_step_7_from_the_receipt_it_wrote(
    tmp_path, steps, retry, selftest, status
):
    product, qa = _product(tmp_path, "prototype", steps)
    record, receipt = _round(product, qa, _writer(["svc/a.py"]), retry, selftest)
    assert receipt.status == status
    assert record == flow_run.load_flow_run(product)
    assert len(record["steps"]) == len(steps) + 1 and record["outcome"] == "running"
    assert record["steps"][-1] == {
        "step": 7,
        "status": status,
        "files": [{"file": RECEIPT_RELPATH, "sha256": sha256_of(product / RECEIPT_RELPATH)}],
    }


@pytest.mark.parametrize("steps,max_turns", [(FIRST, 1), (AFTER_RETRY, 2)])
def test_a_round_the_writer_never_closes_records_no_step_7(tmp_path, steps, max_turns):
    product, qa = _product(tmp_path, "prototype", steps)
    retry = _outcome("RETRY", 1, [ORDER_ONLY]) if steps == AFTER_RETRY else None
    before = flow_run.load_flow_run(product)
    writer = FakeWriter(
        [{"actions": [{"action": "write", "path": "svc/a.py", "content": "x\n"}]}] * max_turns
    )
    with pytest.raises(bl.BuildNotClosed):
        _round(product, qa, writer, retry, max_turns=max_turns)
    assert flow_run.load_flow_run(product) == before
    assert not (product / RECEIPT_RELPATH).exists()


class _TesterRan(Exception):
    pass


@pytest.mark.parametrize("steps", [FIRST, AFTER_RETRY])
def test_the_tester_runs_only_after_the_round_recorded_step_7(tmp_path, monkeypatch, steps):
    """Spec C, sequential gates: the Tester cannot run before step 7 ends.
    ``flow_run.run_step8`` refuses, before the Tester is called, a record whose
    last step is not 7; once this round records step 7 the same call reaches
    the Tester."""
    product, qa = _product(tmp_path, "prototype", steps)
    retry = _outcome("RETRY", 1, [ORDER_ONLY]) if steps == AFTER_RETRY else None
    calls = []

    def tester(*args, **kwargs):
        calls.append(args)
        raise _TesterRan()

    monkeypatch.setattr(flow_run.qa_round, "run_qa_round", tester)
    step8 = dict(llm=object(), evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    before = flow_run.load_flow_run(product)
    with pytest.raises(flow_run.FlowRunInvalid, match="step 8 cannot follow step"):
        flow_run.run_step8(product, qa, **step8)
    assert calls == [] and flow_run.load_flow_run(product) == before

    _round(product, qa, _writer(["svc/a.py"]), retry)
    with pytest.raises(_TesterRan):
        flow_run.run_step8(product, qa, **step8)
    assert len(calls) == 1

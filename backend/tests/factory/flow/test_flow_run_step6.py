"""Chain test of the run through steps 5 and 6: the real step-5 input files in,
docs/PLAN_REVIEW.json, the sealed <qa_root>/QA_BRIEF.json and docs/FLOW_RUN.json
out, the brief read back through NQA's loader."""
from __future__ import annotations

import json

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order, levels

from .plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs

BAD = "this is not a QA reply"


def _approved(tmp_path, level="prototype"):
    product, qa = tmp_path / "product", tmp_path / "qa"
    write_inputs(product, level)
    flow_run.start_run(product)
    flow_run.record_planned(product)
    record = flow_run.run_step5(product, reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                                writer_revise=Reviser(product, [plan_text()]))
    assert record["outcome"] == "running"
    return product, qa, record


def _reply(product):
    """A grading-only QA reply built from the order on disk (code now writes the
    Testing List). A generated test shows a route works, not that a requirement
    is met, so the grading covers every target: each capability requirement,
    each unassigned line, each not-at-this-level item and each environment item
    the boot receipt does not prove."""
    order = architect_order.load_order(product)
    covers = [{"capability_id": c.id, "requirement": i} for c in order.capabilities for i in range(len(c.requirements))]
    covers += [{"unassigned": i} for i in range(len(order.unassigned_requirements))]
    covers += [{"level_item": n} for n in range(len(levels.not_at_this_level(order.level)))]
    covers += [{"environment": i["id"]} for i in levels.environment_items(order.level)
               if i.get("proof") != qa_brief.BOOT_RECEIPT_PROOF]
    grading = [{"id": f"g{n}", "covers": [k], "criterion": f"sealed criterion {n}",
                "evidence": f"sealed evidence {n}"} for n, k in enumerate(covers)]
    if not grading:
        grading = [{"id": "g0", "covers": [{"unassigned": 0}],
                    "criterion": "sealed criterion 0", "evidence": "sealed evidence 0"}]
    written = product / plan_review.PLAN_JSON_RELPATH  # not there before step 4
    first = json.loads(written.read_text(encoding="utf-8"))["routes"][0] if written.is_file() else {"method": "GET", "path": "/"}
    call = f"{first['method']} {first['path']}"
    story = {"id": "tried_twice", "covers": grading[0]["covers"],
             "steps": [{"name": "one", "call": call}, {"name": "two", "call": call, "outcome": "refused"}]}
    return {"grading": grading, "settings": [], "stories": [story], "safety": []}


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_step6_seals_the_brief_under_the_run_build_id(tmp_path, level):
    product, qa, after5 = _approved(tmp_path, level)
    # two refused replies first: only a run that passes reply_returns=2 reaches the brief
    record = flow_run.run_step6(product, qa, llm=Scripted([BAD, BAD, _reply(product)]))
    sealed = qa / qa_brief.QA_BRIEF_NAME
    assert record["build_id"] == after5["build_id"] and record["outcome"] == "running"
    assert record["steps"] == after5["steps"] + [{
        "step": 6, "status": "written", "files": [{"file": "QA_BRIEF.json", "sha256": plan_review.sha256_of(sealed)}]}]
    assert flow_run.load_flow_run(product) == record
    brief = qa_brief.load_qa_brief(qa)
    review = plan_review.require_approved(product)
    assert brief.build_id == record["build_id"] and brief.level == level
    assert brief.seed == qa_brief.qa_seed(record["build_id"], review.approved_plan_sha256)
    run_text = (product / flow_run.FLOW_RUN_RELPATH).read_text(encoding="utf-8")
    hidden = [brief.seed, str(qa)] + [g.criterion for g in brief.grading] + [g.evidence for g in brief.grading]
    assert [h for h in hidden if h in run_text] == []
    assert not (product / qa_brief.QA_BRIEF_NAME).exists()


@pytest.mark.parametrize("last", ["fail", "off_track"])
def test_step6_after_a_blocked_plan_is_refused_and_writes_nothing(tmp_path, last):
    product, qa = tmp_path / "product", tmp_path / "qa"
    write_inputs(product)
    flow_run.start_run(product)
    flow_run.record_planned(product)
    blocked = flow_run.run_step5(product, reviewer=Scripted([verdict("feedback"), verdict("feedback"), verdict(last)]),
                                 writer_revise=Reviser(product, [plan_text()] * 2))
    with pytest.raises(flow_run.FlowRunInvalid, match="the run is plan_blocked"):
        flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    assert flow_run.load_flow_run(product) == blocked
    assert not (qa / qa_brief.QA_BRIEF_NAME).exists()


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_step6_runs_once(tmp_path, level):
    product, qa, _ = _approved(tmp_path, level)
    first = flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    sealed = (qa / qa_brief.QA_BRIEF_NAME).read_bytes()
    with pytest.raises(flow_run.FlowRunInvalid, match="step 6 cannot follow step 6"):
        flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    assert flow_run.load_flow_run(product) == first
    assert (qa / qa_brief.QA_BRIEF_NAME).read_bytes() == sealed


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_step6_before_step5_is_refused(tmp_path, level):
    product, qa = tmp_path / "product", tmp_path / "qa"
    write_inputs(product, level)
    flow_run.start_run(product)
    started = flow_run.record_planned(product)
    with pytest.raises(flow_run.FlowRunInvalid, match="step 6 cannot follow step 4"):
        flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    assert flow_run.load_flow_run(product) == started


@pytest.mark.parametrize("llm,qa_inside,error", [
    (None, False, qa_brief.QaUnavailable),
    ("refuse", False, qa_brief.QaRefused),
    ("reply", True, qa_brief.QaRootInsideProduct),
])
def test_step6_writing_nothing_leaves_the_record_as_it_was(tmp_path, llm, qa_inside, error):
    product, qa, after5 = _approved(tmp_path)
    if qa_inside:
        qa = product / "qa"
    scripted = {None: None, "refuse": Scripted([BAD, BAD, BAD]), "reply": Scripted([_reply(product)])}[llm]
    with pytest.raises(error):
        flow_run.run_step6(product, qa, llm=scripted)
    assert flow_run.load_flow_run(product) == after5
    assert not (qa / qa_brief.QA_BRIEF_NAME).exists()


@pytest.mark.parametrize("sealed", [False, True])
def test_step5_after_an_approved_step5_is_refused_and_reviews_nothing(tmp_path, sealed):
    """Orders section 23, F-1: step 5 is refused after [5] approved and after
    [5, 6]; the reviewer is never asked and the approved plan stays."""
    product, qa, record = _approved(tmp_path)
    if sealed:
        record = flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    review = (product / plan_review.REVIEW_RELPATH).read_bytes()
    reviewer = Scripted([verdict("pass")])
    with pytest.raises(flow_run.FlowRunInvalid, match=f"step 5 cannot follow step {record['steps'][-1]['step']}"):
        flow_run.run_step5(product, reviewer=reviewer,
                           writer_revise=Reviser(product, [plan_text(extra_files=["app/more.py"])]))
    assert flow_run.load_flow_run(product) == record
    assert (product / plan_review.REVIEW_RELPATH).read_bytes() == review

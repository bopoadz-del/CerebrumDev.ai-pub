"""Chain test of the run's step-7 execution handoff: a product root laid down by
steps 2 to 4, an approved plan, a sealed QA_BRIEF.json beside it, and the
handoff out of ``flow_run.execution_handoff``, through ``flow_run.check_blind``.

The Writer may hold BUILD_BRIEF.md, BLOCKS_COLLECTED.json, its own WORK_PLAN.md
and the texts of ``qa_brief.coverage_targets``: a retry fact that quotes the
user's order or level text is not a leak. Text found only in the QA lists is."""
from __future__ import annotations

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order, brief_compiler, build_run, collector
from app.factory.flow.brief_compiler import BLIND_SENTENCE

from .build_root import make_root

ORDER_ONLY = "a line of the user's order that the brief never repeats"


def _product(tmp_path, level, ran):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    make_root(product, ["svc/a.py"], level=level)
    order = architect_order.load_order(product)
    order = order.model_copy(update={"unassigned_requirements": [ORDER_ONLY]})
    architect_order.write_order(product, order)
    brief_compiler.write_brief(product, order, collector.load_collection(product))
    plan_review.write_review(product, plan_review.PlanReview(
        build_id="b" * 32, level=level, decision="approved", blocked_reason=None,
        approved_plan_sha256=plan_review.sha256_of(product / plan_review.PLAN_RELPATH),
        approved_plan_json_sha256=plan_review.sha256_of(product / plan_review.PLAN_JSON_RELPATH),
        approved_order_sha256=plan_review.sha256_of(product / plan_review.ORDER_RELPATH),
        approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
        coder_trace="absent", rounds=[]))
    steps = [{"step": n, "status": "x", "files": [{"file": "f", "sha256": "0" * 64}]} for n in [2, 3, 4] + ran]
    flow_run.write_flow_run(product, {"build_id": "b" * 32, "outcome": "running", "steps": steps})
    return product, qa


def _seal(qa, level, criterion):
    testing = [qa_brief.TestingItem(id="t1", covers=[{"level_item": 0}],
                                    probe={"kind": "http", "method": "GET", "path": "/svc_a"},
                                    expect={"status": 200})]
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion=criterion,
                                    evidence="the product's files")]
    brief = qa_brief.QaBrief(schema=qa_brief.QA_BRIEF_SCHEMA, build_id="b" * 32, level=level,
                             seed="s", approved_plan_sha256="p",
                             fingerprint=qa_brief.fingerprint(testing, grading),
                             testing=testing, grading=grading)
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")


def _target_texts(product):
    order = architect_order.load_order(product)
    return [t.text for t in qa_brief.coverage_targets(order, order.level)]


@pytest.mark.parametrize("level,ran", [("prototype", [5, 6]), ("pilot", [5, 6, 7, 8])])
def test_retry_feedback_from_covered_order_text_passes(tmp_path, level, ran):
    product, qa = _product(tmp_path, level, ran)
    quoted = ORDER_ONLY
    _seal(qa, level, quoted)
    held_files = (product / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8") + \
        (product / "docs" / "WORK_PLAN.md").read_text(encoding="utf-8")
    assert quoted in held_files and quoted in _target_texts(product)
    prompt = flow_run.execution_handoff(product, qa, facts=[quoted])
    assert prompt == build_run.execution_handoff(product, facts=[quoted])
    assert BLIND_SENTENCE in prompt and quoted in prompt


@pytest.mark.parametrize("extra", [" on every screen", ", shown in red"])
def test_a_criterions_own_extra_words_are_a_leak(tmp_path, extra):
    product, qa = _product(tmp_path, "prototype", [5, 6])
    criterion = ORDER_ONLY + extra
    _seal(qa, "prototype", criterion)
    with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
        flow_run.execution_handoff(product, qa, facts=[criterion])


@pytest.mark.parametrize("ran", [[5], [5, 6, 7], [5, 6, 7, 8, 9]])
def test_execution_handoff_out_of_order_is_refused(tmp_path, ran):
    product, qa = _product(tmp_path, "prototype", ran)
    _seal(qa, "prototype", "a criterion")
    with pytest.raises(flow_run.FlowRunInvalid, match=f"step 7 cannot follow step {ran[-1]}"):
        flow_run.execution_handoff(product, qa, facts=[])


@pytest.mark.parametrize("outcome", ["plan_blocked", "held_qa"])
def test_execution_handoff_after_the_run_ended_is_refused(tmp_path, outcome):
    product, qa = _product(tmp_path, "prototype", [5, 6])
    _seal(qa, "prototype", "a criterion")
    record = flow_run.load_flow_run(product)
    flow_run.write_flow_run(product, dict(record, outcome=outcome))
    with pytest.raises(flow_run.FlowRunInvalid, match=f"the run is {outcome}: step 7 does not run"):
        flow_run.execution_handoff(product, qa, facts=[])


@pytest.mark.parametrize("facts", [[], ["a fact"]])
def test_execution_handoff_needs_the_approved_plan(tmp_path, facts):
    product, qa = _product(tmp_path, "prototype", [5, 6])
    _seal(qa, "prototype", "a criterion")
    (product / "docs" / "BUILD_BRIEF.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved):
        flow_run.execution_handoff(product, qa, facts=facts)


@pytest.mark.parametrize("ran", [[5, 6, 7, 8, 7, 8], [5, 6, 7, 8, 7, 8, 9]])
def test_execution_handoff_after_two_step8_rounds_is_refused(tmp_path, ran):
    """Orders section 24, #405 F2: no third step-7 round."""
    product, qa = _product(tmp_path, "prototype", ran[:-1] if ran[-1] == 9 else ran)
    _seal(qa, "prototype", "a criterion")
    if ran[-1] == 9:
        record = flow_run.load_flow_run(product)
        flow_run.write_flow_run(product, dict(record, steps=record["steps"] + [dict(record["steps"][-1], step=9)]))
    with pytest.raises(flow_run.FlowRunInvalid, match="step 7 cannot"):
        flow_run.execution_handoff(product, qa, facts=[])


# ---- seat calibration point 14: the approved plan reaches the Writer ----------------

@pytest.mark.parametrize("level,ran", [("prototype", [5, 6]), ("pilot", [5, 6, 7, 8])])
def test_the_execution_handoff_carries_the_approved_work_plan_and_stays_blind(tmp_path, level, ran):
    """The handoff holds the APPROVED plan, its approved sha and the rule, and
    check_blind still passes (WORK_PLAN.md is held text). A plan edited after
    approval gives no handoff at all."""
    product, qa = _product(tmp_path, level, ran)
    _seal(qa, level, "a criterion only the QA lists hold")
    prompt = flow_run.execution_handoff(product, qa, facts=[])
    plan = (product / plan_review.PLAN_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    sha = plan_review.load_review(product).approved_plan_sha256
    assert build_run.APPROVED_PLAN_HEADER in prompt and plan in prompt
    assert f"sha256 {sha}" in prompt and build_run.APPROVED_PLAN_RULE in prompt
    assert prompt.index(BLIND_SENTENCE) < prompt.index(build_run.APPROVED_PLAN_HEADER)
    (product / plan_review.PLAN_RELPATH).write_text(plan + "\n- `svc/extra.py`: late. Capability: cap-a\n", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved):
        flow_run.execution_handoff(product, qa, facts=[])

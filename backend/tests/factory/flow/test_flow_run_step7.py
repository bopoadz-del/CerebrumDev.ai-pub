"""Chain test of the run's step-7 prompts (orders section 23): a product root
laid down by steps 2 to 4, an approved plan, a sealed QA_BRIEF.json beside it,
and the Writer's prompt out of ``flow_run.step7_prompt`` /
``flow_run.writer_turn_prompt``, each through ``flow_run.check_blind``.

The Writer may hold BUILD_BRIEF.md, its own WORK_PLAN.md and the texts of
``qa_brief.coverage_targets``: a retry fact that quotes the user's order or
level text is not a leak. Text found only in the QA lists is."""
from __future__ import annotations

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order, build_run
from app.factory.flow.brief_compiler import BLIND_SENTENCE

from .build_root import make_root

ORDER_ONLY = "a line of the user's order that the brief never repeats"
PROMPTS = [flow_run.step7_prompt, flow_run.writer_turn_prompt]
BUILDERS = {flow_run.step7_prompt: build_run.run_build, flow_run.writer_turn_prompt: build_run.writer_prompt}


def _product(tmp_path, level, ran):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    make_root(product, ["svc/a.py"], level=level)
    order = architect_order.load_order(product)
    architect_order.write_order(product, order.model_copy(update={"unassigned_requirements": [ORDER_ONLY]}))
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


def _ran(prompt_of, ran):
    """A later Writer turn belongs to a step-7 round: the record shows step 7 last."""
    return ran + [7] if prompt_of is flow_run.writer_turn_prompt else ran


def _target_texts(product):
    order = architect_order.load_order(product)
    return [t.text for t in qa_brief.coverage_targets(order, order.level)]


@pytest.mark.parametrize("prompt_of", PROMPTS)
@pytest.mark.parametrize("level,ran", [("prototype", [5, 6]), ("pilot", [5, 6, 7, 8])])
def test_retry_feedback_from_covered_order_text_passes(tmp_path, prompt_of, level, ran):
    product, qa = _product(tmp_path, level, _ran(prompt_of, ran))
    quoted = ORDER_ONLY
    _seal(qa, level, quoted)
    held_files = (product / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8") + \
        (product / "docs" / "WORK_PLAN.md").read_text(encoding="utf-8")
    assert quoted not in held_files and quoted in _target_texts(product)
    prompt = prompt_of(product, qa, facts=[quoted])
    assert prompt == BUILDERS[prompt_of](product, facts=[quoted])
    assert BLIND_SENTENCE in prompt and quoted in prompt


@pytest.mark.parametrize("prompt_of", PROMPTS)
@pytest.mark.parametrize("extra", [" on every screen", ", shown in red"])
def test_a_criterions_own_extra_words_are_a_leak(tmp_path, prompt_of, extra):
    product, qa = _product(tmp_path, "prototype", _ran(prompt_of, [5, 6]))
    criterion = ORDER_ONLY + extra
    _seal(qa, "prototype", criterion)
    with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
        prompt_of(product, qa, facts=[criterion])


@pytest.mark.parametrize("ran", [[5], [5, 6, 7], [5, 6, 7, 8, 9]])
def test_step7_prompt_out_of_order_is_refused(tmp_path, ran):
    product, qa = _product(tmp_path, "prototype", ran)
    _seal(qa, "prototype", "a criterion")
    with pytest.raises(flow_run.FlowRunInvalid, match=f"step 7 cannot follow step {ran[-1]}"):
        flow_run.step7_prompt(product, qa, facts=[])


@pytest.mark.parametrize("outcome", ["plan_blocked", "held_qa"])
def test_step7_prompt_after_the_run_ended_is_refused(tmp_path, outcome):
    product, qa = _product(tmp_path, "prototype", [5, 6])
    _seal(qa, "prototype", "a criterion")
    record = flow_run.load_flow_run(product)
    flow_run.write_flow_run(product, dict(record, outcome=outcome))
    with pytest.raises(flow_run.FlowRunInvalid, match=f"the run is {outcome}: step 7 does not run"):
        flow_run.step7_prompt(product, qa, facts=[])


@pytest.mark.parametrize("facts", [[], ["a fact"]])
def test_step7_prompt_needs_the_approved_plan(tmp_path, facts):
    product, qa = _product(tmp_path, "prototype", [5, 6])
    _seal(qa, "prototype", "a criterion")
    (product / "docs" / "BUILD_BRIEF.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved):
        flow_run.step7_prompt(product, qa, facts=facts)


@pytest.mark.parametrize("ran", [[5, 6, 7, 8, 7, 8], [5, 6, 7, 8, 7, 8, 9]])
def test_step7_prompt_after_two_step8_rounds_is_refused(tmp_path, ran):
    """Orders section 24, #405 F2: no third step-7 round."""
    product, qa = _product(tmp_path, "prototype", ran[:-1] if ran[-1] == 9 else ran)
    _seal(qa, "prototype", "a criterion")
    if ran[-1] == 9:
        record = flow_run.load_flow_run(product)
        flow_run.write_flow_run(product, dict(record, steps=record["steps"] + [dict(record["steps"][-1], step=9)]))
    with pytest.raises(flow_run.FlowRunInvalid, match="step 7 cannot"):
        flow_run.step7_prompt(product, qa, facts=[])


@pytest.mark.parametrize("ran", [[5, 6, 7], [5, 6, 7, 8, 7]])
def test_writer_turn_prompt_needs_the_approved_plan(tmp_path, ran):
    """Orders section 24, #405 F1 (a): the review file removed."""
    product, qa = _product(tmp_path, "prototype", ran)
    _seal(qa, "prototype", "a criterion")
    (product / plan_review.REVIEW_RELPATH).unlink()
    with pytest.raises(plan_review.PlanNotApproved):
        flow_run.writer_turn_prompt(product, qa, facts=[])


@pytest.mark.parametrize("outcome", ["plan_blocked", "held_qa"])
def test_writer_turn_prompt_after_the_run_ended_is_refused(tmp_path, outcome):
    """Orders section 24, #405 F1 (b): the run outcome must be running."""
    product, qa = _product(tmp_path, "prototype", [5, 6, 7])
    _seal(qa, "prototype", "a criterion")
    record = flow_run.load_flow_run(product)
    flow_run.write_flow_run(product, dict(record, outcome=outcome))
    with pytest.raises(flow_run.RunNotRunning, match=f"the run is {outcome}: step 7 does not run"):
        flow_run.writer_turn_prompt(product, qa, facts=["a fact"])


@pytest.mark.parametrize("ran", [[5, 6], [5, 6, 7, 8]])
def test_writer_turn_prompt_when_the_last_step_is_not_7_is_refused(tmp_path, ran):
    """Orders section 24, #405 F1 (c): the last recorded step must be 7."""
    product, qa = _product(tmp_path, "prototype", ran)
    _seal(qa, "prototype", "a criterion")
    with pytest.raises(flow_run.StepNotCurrent, match=f"the last step of the run is {ran[-1]}, not 7"):
        flow_run.writer_turn_prompt(product, qa, facts=[])


# ---- seat calibration point 14: the approved plan reaches the Writer ----------------


@pytest.mark.parametrize("prompt_of", PROMPTS)
@pytest.mark.parametrize("level,ran", [("prototype", [5, 6]), ("pilot", [5, 6, 7, 8])])
def test_the_step7_prompt_carries_the_approved_work_plan_and_stays_blind(tmp_path, prompt_of, level, ran):
    """Right move: the prompt holds the APPROVED plan, its approved sha and the rule, and
    check_blind still passes (WORK_PLAN.md is held text). Wrong move: a plan edited after
    approval gives no prompt at all."""
    product, qa = _product(tmp_path, level, _ran(prompt_of, ran))
    _seal(qa, level, "a criterion only the QA lists hold")
    prompt = prompt_of(product, qa, facts=[])
    plan = (product / plan_review.PLAN_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    sha = plan_review.load_review(product).approved_plan_sha256
    assert build_run.APPROVED_PLAN_HEADER in prompt and plan in prompt
    assert f"sha256 {sha}" in prompt and build_run.APPROVED_PLAN_RULE in prompt
    assert prompt.index(BLIND_SENTENCE) < prompt.index(build_run.APPROVED_PLAN_HEADER)
    (product / plan_review.PLAN_RELPATH).write_text(plan + "\n- `svc/extra.py`: late. Capability: cap-a\n", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved):
        prompt_of(product, qa, facts=[])

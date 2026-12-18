"""Chain test of ``flow/prompt.py``: the plan prompt door and the shared prompt
text (the blind sentence, the two-fails alert).

The build prompt is the **execution handoff** built in
``build_run.execution_handoff`` (the stage-4 prompt + the approved plan block);
its tests live in test_build_run.py and test_flow_run_step7.py. The plan
prompts leave through ``flow_run.check_blind`` like every other Writer prompt:
what the prompt sends is allowed, list text found only in the sealed QA lists
refuses it."""
from __future__ import annotations

from pathlib import Path

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import level_checks
from app.factory.flow.prompt import (
    BLIND_SENTENCE,
    WriterPromptError,
    plan_pass_prompt,
    plan_revise_prompt,
    two_fails_alert,
)

from .build_root import make_root

BRIEF_A = "# BUILD BRIEF: product one\n\nBuild capability cap_a.\n"
BRIEF_B = "# BUILD BRIEF: product two\n\nBuild capability cap_b and cap_c.\n"
HIDDEN = "every listed record shows its owner"  # a criterion in no Writer input
PLAN_TEACHING = "You are the Writer. Write the work plan and nothing else."


def _product(tmp_path, level="prototype", ran=(2, 3, 4, 5, 6)):
    """A product root with an approved plan and a run record whose last step
    is ``ran[-1]``, beside an empty QA root."""
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    qa.mkdir()
    make_root(product, ["svc/a.py"], level=level)
    plan_review.write_review(product, plan_review.PlanReview(
        build_id="b" * 32, level=level, decision="approved", blocked_reason=None,
        approved_plan_sha256=plan_review.sha256_of(product / plan_review.PLAN_RELPATH),
        approved_plan_json_sha256=plan_review.sha256_of(product / plan_review.PLAN_JSON_RELPATH),
        approved_order_sha256=plan_review.sha256_of(product / plan_review.ORDER_RELPATH),
        approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
        coder_trace="absent", rounds=[]))
    steps = [{"step": n, "status": "x", "files": [{"file": "f", "sha256": "0" * 64}]} for n in ran]
    flow_run.write_flow_run(product, {"build_id": "b" * 32, "outcome": "running", "steps": steps})
    return product, qa


def _seal(qa, criterion):
    testing = [qa_brief.TestingItem(id="t1", covers=[{"level_item": 0}],
                                    probe={"kind": "http", "method": "GET", "path": "/svc_a"},
                                    expect={"status": 200})]
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion=criterion,
                                    evidence="the product's files")]
    brief = qa_brief.QaBrief(schema=qa_brief.QA_BRIEF_SCHEMA, build_id="b" * 32, level="prototype",
                             seed="s", approved_plan_sha256="p",
                             fingerprint=qa_brief.fingerprint(testing, grading),
                             testing=testing, grading=grading)
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")


def _requirements(level):
    facts = frozenset(level_checks.Fact)
    return {c.id: c.requirement for c in level_checks.checks_for(level, facts)}


@pytest.mark.parametrize("brief", [BRIEF_A, BRIEF_B])
def test_the_plan_pass_prompt_is_made_before_any_plan_or_list_exists(tmp_path, brief):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    qa.mkdir()
    prompt = plan_pass_prompt(brief, plan_teaching=PLAN_TEACHING, product_root=product, qa_root=qa)
    assert prompt == f"{PLAN_TEACHING}\n\n{BLIND_SENTENCE}\n\n{brief}"


@pytest.mark.parametrize("name, item", [("", "a.py"), ("  ", "a.py"), ("ui", ""), ("ui", "  ")])
def test_the_two_fails_alert_needs_a_name_and_a_work_item(name, item):
    with pytest.raises(WriterPromptError):
        two_fails_alert(name, item)


@pytest.mark.parametrize("brief", [BRIEF_A, BRIEF_B])
def test_the_plan_pass_prompt_leaves_through_check_blind(tmp_path, brief):
    product, qa = _product(tmp_path)
    _seal(qa, HIDDEN)
    prompt = plan_pass_prompt(brief, plan_teaching=PLAN_TEACHING, product_root=product, qa_root=qa)
    assert prompt.startswith(PLAN_TEACHING) and BLIND_SENTENCE in prompt and prompt.rstrip("\n").endswith(brief.rstrip("\n"))


@pytest.mark.parametrize("note", ["the plan names no route for cap_a", "cap_b maps to no file"])
def test_the_plan_revise_prompt_carries_the_feedback_and_stays_blind(tmp_path, note):
    product, qa = _product(tmp_path)
    _seal(qa, HIDDEN)
    prompt = plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=[note], product_root=product, qa_root=qa)
    assert f"- {note}" in prompt
    with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
        plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=[HIDDEN], product_root=product, qa_root=qa)


def test_the_plan_prompt_refuses_a_nontext_teaching(tmp_path):
    product, qa = _product(tmp_path)
    _seal(qa, HIDDEN)
    with pytest.raises(Exception, match="plan teaching"):
        plan_pass_prompt(BRIEF_A, plan_teaching="", product_root=product, qa_root=qa)


# NOTE: the old "a Writer that obeys the build prompt closes" case drove the
# retired JSON loop (build_loop.run_writer_loop). The worker-path analogue -- a
# completed CodeWhale pass plus a valid close declaration closes the build -- is
# proven in test_build_round_chain (the step-7 recording and run_step7_from_roles
# cases). This file keeps the live prompt.py coverage only.


# ---- the Factory's own text, pinned ----------------------------------------

EXPECTED = Path(__file__).parent / "expected_prompts"


def _built(kind, tmp_path, given):
    brief, teaching = given["{brief}"], given["{teaching}"]
    roots = {"product_root": tmp_path, "qa_root": tmp_path.parent}
    if kind == "plan_pass":
        return plan_pass_prompt(brief, plan_teaching=teaching, **roots)
    return plan_revise_prompt(brief, plan_teaching=teaching, feedback=[given["{fact}"]], **roots)


@pytest.mark.parametrize("tag", ["one", "two"])
@pytest.mark.parametrize("kind", ["plan_pass", "plan_revise"])
def test_the_factorys_own_text_of_each_prompt_is_pinned(tmp_path, kind, tag):
    given = {key: f"{key[1:-1]} {tag}" for key in ("{brief}", "{teaching}", "{agent}", "{fact}", "{check}")}
    product = tmp_path / "product"
    product.mkdir()
    expected = (EXPECTED / f"{kind}.txt").read_text(encoding="utf-8")
    for key, value in given.items():
        expected = expected.replace(key, value)
    assert _built(kind, product, given) == expected


@pytest.mark.parametrize("brief,why", [(None, "never as a path"), ("  \n", "never as a path")])
@pytest.mark.parametrize("door", [plan_pass_prompt, plan_revise_prompt])
def test_the_plan_door_refuses_a_brief_that_is_not_text(tmp_path, door, brief, why):
    extra = {"feedback": []} if door is plan_revise_prompt else {}
    with pytest.raises(WriterPromptError, match=why):
        door(brief, plan_teaching=PLAN_TEACHING, product_root=tmp_path, qa_root=tmp_path, **extra)


# ---- the Blind Rule holds what this prompt sends, no more and no less ------


@pytest.mark.parametrize("check_id", ["no_token_401", "missing_field_422"])
def test_a_requirement_this_prompt_does_not_send_is_refused_on_every_door(tmp_path, check_id):
    product, qa = _product(tmp_path, level="pilot")
    unsent = _requirements("pilot")[check_id]
    _seal(qa, unsent)
    with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
        plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=[unsent],
                           product_root=product, qa_root=qa)


@pytest.mark.parametrize("unsent", ["Never bind or probe the port", "how a pass runs".upper()])
def test_build_teaching_is_not_allowed_on_a_plan_prompt_that_does_not_send_it(tmp_path, unsent):
    product, qa = _product(tmp_path)
    _seal(qa, unsent)
    with pytest.raises(flow_run.BlindRuleBroken):
        plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=[unsent], product_root=product, qa_root=qa)


@pytest.mark.parametrize("criterion", [
    "only if the product has", "## Facts", "APPROVED WORK PLAN (build these files", "a change to a route is a change to the plan",
    "a server never returns", "one of its run steps is your declared test command",
])
def test_text_the_execution_handoff_sends_does_not_refuse_it(tmp_path, criterion):
    product, qa = _product(tmp_path, level="production")
    _seal(qa, criterion)
    assert criterion in flow_run.execution_handoff(product, qa, facts=["a probe failed"])


@pytest.mark.parametrize("criterion", ["Write the work plan and nothing", "(answer every line)"])
def test_text_the_plan_revise_prompt_sends_does_not_refuse_it(tmp_path, criterion):
    product, qa = _product(tmp_path)
    _seal(qa, criterion)
    assert criterion in plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=["no route"],
                                           product_root=product, qa_root=qa)

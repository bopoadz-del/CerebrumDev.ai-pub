"""Chain test of ``flow/prompt.py`` (spec W1): the one door every prompt the
Writer receives is built in.

The build prompt carries the teaching the spec names (rules 1 and 2, how a
pass runs, the process rules, how a helper is briefed, the progress log) and
the level checks' requirement text only through the clearly named
``level_checks`` parameter. The plan prompts leave through
``flow_run.check_blind`` like every other Writer prompt: list text found only
in the sealed QA lists refuses the prompt."""
from __future__ import annotations

import json

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import build_run, level_checks
from app.factory.flow.prompt import (
    BLIND_SENTENCE,
    HELPER_BRIEFING,
    LEVEL_CHECKS_HEADER,
    PASS_RULES,
    PROCESS_RULES,
    PROGRESS_LOG,
    WRITER_TEACHING,
    WriterPromptError,
    compile_writer_prompt,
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


@pytest.mark.parametrize("brief", [BRIEF_A, BRIEF_B])
def test_the_build_prompt_carries_the_teaching_the_spec_names(brief):
    prompt = compile_writer_prompt(brief, system_alerts=[], facts=[])
    for section in (WRITER_TEACHING, PASS_RULES, PROCESS_RULES, HELPER_BRIEFING, PROGRESS_LOG, BLIND_SENTENCE):
        assert section in prompt
    assert prompt.rstrip("\n").endswith(brief.rstrip("\n"))


@pytest.mark.parametrize("checks", [["sign-in refuses a bad token"], ["bad input is refused", "two customers are kept apart"]])
def test_level_checks_reach_the_prompt_only_through_the_parameter(checks):
    prompt = compile_writer_prompt(BRIEF_A, system_alerts=[], facts=[], level_checks=checks)
    assert LEVEL_CHECKS_HEADER in prompt
    for text in checks:
        assert f"- {text}" in prompt
    assert LEVEL_CHECKS_HEADER not in compile_writer_prompt(BRIEF_A, system_alerts=[], facts=[])


def _requirements(level):
    facts = frozenset(level_checks.Fact)
    return {c.id: c.requirement for c in level_checks.checks_for(level, facts)}


@pytest.mark.parametrize("level,carried,absent", [
    ("prototype", ["ui_served_200", "ci_present_and_full_suite"], ["no_token_401", "postgres_boot_200"]),
    ("pilot", ["ui_served_200", "postgres_boot_200"], ["cross_tenant_404", "audit_clean"]),
])
def test_step7_prompt_carries_the_level_checks_of_its_level(tmp_path, level, carried, absent):
    product, qa = _product(tmp_path, level=level)
    _seal(qa, HIDDEN)
    prompt = flow_run.step7_prompt(product, qa, facts=[])
    every = _requirements("production")
    assert LEVEL_CHECKS_HEADER in prompt
    for check_id in carried:
        assert f"- {every[check_id]}\n" in prompt
    for check_id in absent:
        assert every[check_id] not in prompt


@pytest.mark.parametrize("check_id,condition", [
    ("rag_roundtrip_hit", "documents"),
    ("bench_p95", "stated size"),
])
def test_a_check_the_plan_cannot_decide_names_its_condition(tmp_path, check_id, condition):
    product, _ = _product(tmp_path, level="production")
    plan_file = product / "docs" / "WORK_PLAN.json"
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    plan["routes"] = [{"method": "GET", "path": "/a", "file": "svc/a.py", "purpose": "x"}]
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    lines = build_run.level_check_lines(product, "production")
    every = _requirements("production")
    assert f"{every[check_id]} (only if the product has: {condition})" in lines
    assert every["audit_clean"] in lines  # decided by the plan: no condition
    assert every["enum_422"] not in lines  # the plan has no request field


@pytest.mark.parametrize("criterion", ["one of its run steps is your declared test command", "a server never returns"])
def test_the_factorys_own_text_is_not_a_leak(tmp_path, criterion):
    product, qa = _product(tmp_path)
    _seal(qa, criterion)
    assert criterion in flow_run.step7_prompt(product, qa, facts=[])


@pytest.mark.parametrize("brief", [BRIEF_A, BRIEF_B])
def test_the_plan_pass_prompt_is_made_before_any_plan_or_list_exists(tmp_path, brief):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    qa.mkdir()
    prompt = plan_pass_prompt(brief, plan_teaching=PLAN_TEACHING, product_root=product, qa_root=qa)
    assert prompt == f"{PLAN_TEACHING}\n\n{BLIND_SENTENCE}\n\n{brief}"


@pytest.mark.parametrize("name", ["", "   "])
def test_an_alert_with_no_sub_agent_is_refused(name):
    with pytest.raises(WriterPromptError, match="sub-agent's name"):
        two_fails_alert(name)


@pytest.mark.parametrize("facts,why", [("one fact", "list of text lines"), (["a", 3], "must be text")])
def test_lines_that_are_not_a_list_of_text_are_refused(facts, why):
    with pytest.raises(WriterPromptError, match=why):
        compile_writer_prompt(BRIEF_A, system_alerts=[], facts=facts)


@pytest.mark.parametrize("brief,why", [(None, "never as a path"), ("  \n", "is empty")])
def test_a_brief_that_is_not_text_is_refused(brief, why):
    with pytest.raises(WriterPromptError, match=why):
        compile_writer_prompt(brief, system_alerts=[], facts=[])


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

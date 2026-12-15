"""Chain test of ``flow/prompt.py`` (spec W1): the one door every prompt the
Writer receives is built in.

The build prompt carries the teaching the spec names (rules 1 and 2, how a
pass runs, the process rules, how a helper is briefed) and the level checks'
requirement text only through the clearly named ``level_checks`` parameter.
The Factory's own text of each prompt kind is pinned against a stored copy in
``expected_prompts/``. A Writer that obeys the build prompt closes the real
``build_loop.run_writer_loop``. The plan prompts leave through
``flow_run.check_blind`` like every other Writer prompt: what the prompt sends
is allowed, list text found only in the sealed QA lists refuses it."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import factory_stamp
from app.factory.flow import build_loop, build_run, level_checks
from app.factory.flow.prompt import (
    BLIND_SENTENCE,
    HELPER_BRIEFING,
    LEVEL_CHECKS_HEADER,
    PASS_RULES,
    PROCESS_RULES,
    WRITER_TEACHING,
    WriterPromptError,
    compile_writer_prompt,
    plan_pass_prompt,
    plan_revise_prompt,
    two_fails_alert,
)

from .build_root import make_root
from .test_build_run import _approve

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


@pytest.mark.parametrize("brief", [BRIEF_A, BRIEF_B])
def test_the_build_prompt_carries_the_teaching_the_spec_names(brief):
    prompt = compile_writer_prompt(brief, system_alerts=[], facts=[])
    for section in (WRITER_TEACHING, PASS_RULES, PROCESS_RULES, HELPER_BRIEFING, BLIND_SENTENCE):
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


# ---- a Writer that obeys the build prompt closes ---------------------------

# a concrete file path (a templated one, "<name>/...", is not a path)
_PATH = re.compile(r"(?<![\w<>/.$-])(?:[\w.-]+/)+[\w-]+\.\w+")


@pytest.mark.parametrize("level,manifest", [
    ("prototype", ["svc/a.py"]),
    ("pilot", ["pkg/x.py", "Dockerfile", ".github/workflows/ci.yml", "ops/deploy.sh", "ops/app.env"]),
])
def test_a_writer_that_obeys_every_instruction_closes_the_build(tmp_path, level, manifest):
    """The fake writes the approved files and every file the prompt's own
    text (all of it before the build brief) names, then closes."""
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    qa.mkdir()
    make_root(product, manifest, level=level, write_files=False)
    _approve(product)
    _seal(qa, HIDDEN)
    brief_title = (product / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8").splitlines()[0]

    def writer(messages):
        ordered = _PATH.findall(messages[0]["content"].split(brief_title)[0])
        writes = [{"action": "write", "path": p, "content": "x = 1\n"} for p in [*manifest, *ordered]]
        close = {"action": "close", "start": {"argv": ["run"], "port": 8000, "health": "/health"},
                 "environment": [{"id": i, "paths": [p]} for i, p in
                                 [("deploy_scripts", "ops/deploy.sh"), ("env_settings", "ops/app.env")]
                                 if p in manifest]}
        return {"actions": [*writes, close]}

    receipt = build_loop.run_writer_loop(
        product, writer=writer, subagent=lambda messages: {"actions": []}, facts=[], max_turns=3,
        build_id="b" * 32, round=1, selftest_argv=[sys.executable, "-c", "print('ok')"], timeout_s=30,
        check_prompt=lambda prompt: flow_run.check_blind(prompt, qa, product))
    assert receipt.status == "BUILT"


# ---- the Factory's own text, pinned ----------------------------------------

EXPECTED = Path(__file__).parent / "expected_prompts"


def _built(kind, tmp_path, given):
    brief, teaching = given["{brief}"], given["{teaching}"]
    roots = {"product_root": tmp_path, "qa_root": tmp_path.parent}
    if kind == "build":
        factory_stamp.stamp(tmp_path, "pilot")
        return compile_writer_prompt(brief, system_alerts=[two_fails_alert(given["{agent}"])],
                                     facts=[given["{fact}"]], level_checks=[given["{check}"]],
                                     factory_files=factory_stamp.writer_lines(tmp_path))
    if kind == "plan_pass":
        return plan_pass_prompt(brief, plan_teaching=teaching, **roots)
    return plan_revise_prompt(brief, plan_teaching=teaching, feedback=[given["{fact}"]], **roots)


@pytest.mark.parametrize("tag", ["one", "two"])
@pytest.mark.parametrize("kind", ["build", "plan_pass", "plan_revise"])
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
    assert unsent not in flow_run.step7_prompt(product, qa, facts=[])
    compiler = flow_run.blind_compiler(compile_writer_prompt, qa, product)
    doors = [
        lambda: flow_run.step7_prompt(product, qa, facts=[unsent]),
        lambda: compiler(BRIEF_A, system_alerts=[], facts=[unsent]),
        lambda: plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=[unsent],
                                   product_root=product, qa_root=qa),
    ]
    record = flow_run.load_flow_run(product)
    record["steps"].append({**record["steps"][-1], "step": 7})
    flow_run.write_flow_run(product, record)
    doors[0] = lambda: flow_run.writer_turn_prompt(product, qa, facts=[unsent])
    for door in doors:
        with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
            door()


@pytest.mark.parametrize("fact", ["a probe failed", "another probe failed"])
def test_step7_refuses_an_unsent_requirement_given_as_a_fact(tmp_path, fact):
    product, qa = _product(tmp_path, level="pilot")
    unsent = _requirements("pilot")["no_token_401"]
    _seal(qa, unsent)
    with pytest.raises(flow_run.BlindRuleBroken):
        flow_run.step7_prompt(product, qa, facts=[fact, unsent])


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
def test_text_the_build_prompt_sends_does_not_refuse_it(tmp_path, criterion):
    product, qa = _product(tmp_path, level="production")
    _seal(qa, criterion)
    assert criterion in flow_run.step7_prompt(product, qa, facts=["a probe failed"])


@pytest.mark.parametrize("agent", ["blue", "green"])
def test_the_two_fails_alert_does_not_refuse_the_prompt(tmp_path, agent):
    product, qa = _product(tmp_path)
    _seal(qa, "Do not delegate again")
    compiler = flow_run.blind_compiler(compile_writer_prompt, qa, product)
    assert agent in compiler(BRIEF_A, system_alerts=[two_fails_alert(agent)], facts=[])


@pytest.mark.parametrize("criterion", ["Write the work plan and nothing", "(answer every line)"])
def test_text_the_plan_revise_prompt_sends_does_not_refuse_it(tmp_path, criterion):
    product, qa = _product(tmp_path)
    _seal(qa, criterion)
    assert criterion in plan_revise_prompt(BRIEF_A, plan_teaching=PLAN_TEACHING, feedback=["no route"],
                                           product_root=product, qa_root=qa)

"""The check of a change of teaching: every seat's teaching, as it stands in its file, is
in what that seat's model is really told, with no switch of the Factory set.

A teaching is words, so no function changes with it and no test of a function sees it
go. This file is what sees it: each test builds the message the flow itself builds, by
the flow's own function, and reads the teaching back out of it whole. A teaching that
is cut, left out of its message or put behind a switch fails here. No model is called.
"""

from __future__ import annotations

import datetime
import json
import os

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.build_round as build_round
import app.factory.flow.build_run as build_run
import app.factory.flow.chat as chat
import app.factory.flow.inspection as inspection
import app.factory.flow.level_checks as level_checks
import app.factory.flow.levels as levels
import app.factory.flow.page_walk as page_walk
import app.factory.flow.plan_audit as plan_audit
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.rules as rules
import app.factory.flow.work_plan as wp
from app.factory.flow.architect_order import DOCUMENT_KINDS, load_order
from tests.factory.flow import test_seat_calibration_0to4 as seats
from tests.factory.flow.audited_products import BUILD, NAMES, Architect, product_with_a_plan
from tests.factory.flow.small_products import BOTH
from tests.factory.flow.test_architect_draft import BRIEFS, _brief
from tests.factory.flow.test_build_round_chain import FIRST, Passes, _product, _round, _said, _writer
from tests.factory.flow.test_inspection import _subject

LEVELS = levels.level_ids()
TAUGHT = [level_id for level_id in LEVELS if levels.asking_for(level_id) is not None]
NOW = datetime.datetime(2026, 1, 5, 9, 0, tzinfo=datetime.timezone.utc)


@pytest.fixture(autouse=True)
def no_switch_is_set(monkeypatch):
    """What a server with no setting of its own tells its models."""
    for name in [name for name in os.environ if name.startswith("FACTORY_")]:
        monkeypatch.delenv(name)


def _whole(text):
    return " ".join(text.split())


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_chat_is_told_its_teaching_and_the_golden_rules(level_id):
    system = chat.chat_messages(seats._session(level_id, "a tool to log visits"), "go on")[0]["content"]
    assert chat._TEACHING in system and all(rule in system for rule in levels.golden_rules())
    assert all(question["text"] in system for question in levels.questions_for(level_id))


@pytest.mark.parametrize("level_id", TAUGHT or LEVELS[-1:])
def test_a_level_that_is_taught_how_to_ask_is_told_every_step_and_every_talk(level_id):
    asking = levels.asking_for(level_id)
    assert asking is not None and len(asking["steps"]) > 1 and len(asking["examples"]) > 1
    system = chat.chat_messages(seats._session(level_id, "we hire out machines"), "go on")[0]["content"]
    assert asking["idea"] in system and all(step in system for step in asking["steps"])
    assert all(said in system for example in asking["examples"] for _who, said in example["talk"])


@pytest.mark.parametrize("level_id,lines", list(zip(LEVELS, [*BRIEFS, BRIEFS[0]])))
def test_the_architect_who_drafts_is_told_his_teaching(level_id, lines):
    system = architect_draft.draft_messages(_brief(lines), level_id, ["- blk_a: for: x"])[0]["content"]
    assert system.startswith(architect_draft._TEACHING) and all(rule in system for rule in levels.golden_rules())
    given = {**_brief(lines), "documents": "a price\na rule"}
    system = architect_draft.draft_messages(given, level_id, [])[0]["content"]
    assert architect_draft._KINDS_TOLD in system and all(kind in architect_draft._KINDS_TOLD for kind in DOCUMENT_KINDS)


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_writer_who_plans_is_told_his_rules_and_the_level(level_id):
    system = wp.plan_messages(*seats._source(), seats.ORDER, seats.COLLECTION, level_id)[0]["content"]
    assert system.startswith(rules.RULES_BLOCK) and rules.PLAN_RULES in rules.RULES_BLOCK
    assert all(part in system for part in (rules.PASS_RULES, rules.PROCESS_RULES, rules.HELPER_BRIEFING, rules.BLIND_SENTENCE))
    assert "\n".join(wp.level_kernel_lines(level_id)) in system and "\n".join(wp.readiness_item_lines(level_id)) in system


@pytest.mark.parametrize("round_no,trace", [(1, "coder_trace: absent"), (2, "coder_trace: present")])
def test_the_architect_who_reviews_the_plan_is_told_his_teaching_and_given_the_brief(round_no, trace):
    brief = seats._source()[0]
    system, user = (m["content"] for m in plan_review.review_messages(seats.ORDER, round_no, "the plan", brief, None, trace))
    assert system == plan_review._TEACHING and brief in user and "the plan" in user


@pytest.mark.parametrize("level_id,paths", [("prototype", ["svc/a.py"]), ("pilot", ["pkg/x.py", "pkg/y.py"])])
def test_the_writer_who_builds_is_told_his_rules_the_level_and_the_sheet(tmp_path, level_id, paths):
    product, _qa = _product(tmp_path, level_id, FIRST, paths=paths)
    told = build_run.execution_handoff(product, facts=[])
    assert rules.BUILD_RULES_BLOCK in told and rules.PLAN_RULES not in told
    assert all(part in rules.BUILD_RULES_BLOCK for part in (rules.WRITER_TEACHING, rules.BUILD_PASS_RULES, rules.OWN_TESTS_RULES))
    lines = build_run.level_check_lines(product, load_order(product).level)
    assert lines and all(_whole(line) in _whole(told) for line in lines)
    assert "READINESS ITEMS (" not in told  # the plan's form, which the close declaration does not have
    assert build_run.sheet_section(product) in told and (product / build_run.PLAN_RELPATH).read_text(encoding="utf-8").strip() in told


@pytest.mark.parametrize("route", ["GET /", "GET /desk"])
def test_the_writer_of_a_product_with_a_page_is_told_how_to_walk_it_and_what_his_walk_met(tmp_path, monkeypatch, route):
    """Both passes are real ones of a round: the first holds how the walk is written, in
    the inspector's own steps, and the look after it holds its lead."""
    product, qa = _product(tmp_path, "prototype", FIRST)
    monkeypatch.setattr(page_walk, "page_route", lambda root: route)
    writer = Passes(_writer(["svc/a.py"], declaration=_said([])), _writer(["svc/a.py"], declaration=_said([])))
    _round(product, qa, writer, None)
    first, look = writer.prompts
    how, steps = page_walk.instructions(product)
    assert how in first and steps in first and f"({route} is the page the plan names)" in how
    assert all(step["what"] in first for step in inspection.teaching()["steps"]) and inspection.teaching()["values"] in first
    assert build_round.WALK_LEAD in look and build_round.SHEET_LEAD in look and how in look and build_round.WALK_LEAD not in first


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_the_architect_who_writes_the_grading_list_is_told_his_teaching(level_id):
    order = seats.ORDER.model_copy(update={"level": level_id})
    system = qa_brief.qa_messages(order, "the plan", level_id, "seed", qa_brief.coverage_targets(order, level_id))[0]["content"]
    assert system.startswith(qa_brief._TEACHING) and levels.specs_text(level_id) in system
    assert all(rule in system for rule in levels.golden_rules())


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_inspector_is_told_every_line_of_his_teaching_and_every_step(small):
    said = inspection.teaching()
    system = inspection.opening(_subject(small), NOW)[0]["content"]
    for part in ("teaching", "the_list", "a_fault"):
        assert said[part] and all(line in system for line in said[part])
    assert said["answer"] in system and all(step["what"].split("{{")[0] in system for step in said["steps"])
    assert all(talk["title"] in system for talk in said["worked"])


@pytest.mark.parametrize("level_id", LEVELS)
def test_every_rule_of_a_level_that_code_does_not_measure_is_given_to_the_writer(level_id):
    """A rule with no runner is kept by teaching alone: it must reach the Writer in words."""
    held = frozenset(level_checks.Fact)
    lines = [text for _id, text in level_checks.requirement_lines(level_id, held, frozenset())]
    data = json.loads(level_checks.CHECKS_PATH.read_text(encoding="utf-8"))
    order = LEVELS.index(level_id)
    taught = [c for c in data["checks"] if c["runner"] is None and LEVELS.index(c["level"]) <= order]
    assert taught and all(any(_whole(c["requirement"]) in _whole(line) for line in lines) for c in taught)


@pytest.mark.parametrize("name", NAMES)
def test_the_architect_who_audits_the_technical_part_is_told_his_teaching(tmp_path, name):
    architect = Architect()
    plan_audit.audit_plan(product_with_a_plan(tmp_path / "product", name), BUILD, llm=architect, limit_s=30)
    assert architect.asked and all(messages[0]["content"] == plan_audit._TEACHING for messages in architect.asked)
    assert all(field in plan_audit._TEACHING for fields in plan_audit.FIELDS.values() for field in fields)

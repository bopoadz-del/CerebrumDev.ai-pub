"""Chain test of the Blind Rule at the join (orders section 20): the real step-5
input files and the real compiler in, a sealed QA_BRIEF.json beside them, the
Writer's prompt out of ``flow_run.blind_compiler``.

What the Writer already holds (BUILD_BRIEF.md and its own WORK_PLAN.md) is not
a leak; list text found nowhere in those inputs is."""
from __future__ import annotations

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow.brief_compiler import BLIND_SENTENCE, compile_writer_prompt

from .plan_review_fixtures import BRIEF, Reviser, Scripted, plan_text, verdict, write_inputs

PLANNED_ONLY = "/cap_b"  # a route the Writer planned in WORK_PLAN.md; not in BUILD_BRIEF.md
HIDDEN = "every listed record shows its owner"  # a criterion in no Writer input


def _approved_product(tmp_path):
    product, qa = tmp_path / "product", tmp_path / "qa"
    write_inputs(product)
    flow_run.start_run(product)
    flow_run.record_planned(product)
    record = flow_run.run_step5(product, reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                                writer_revise=Reviser(product, [plan_text()]))
    assert record["outcome"] == "running"
    return product, qa, record["build_id"]


def _seal(qa, build_id, path, criterion):
    testing = [qa_brief.TestingItem(id="t1", covers=[{"unassigned": 0}],
                                    probe={"kind": "http", "method": "GET", "path": path},
                                    expect={"status": 200})]
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion=criterion,
                                    evidence="the listing screen")]
    brief = qa_brief.QaBrief(schema=qa_brief.QA_BRIEF_SCHEMA, build_id=build_id, level="prototype",
                             seed="s", approved_plan_sha256="p",
                             fingerprint=qa_brief.fingerprint(testing, grading),
                             testing=testing, grading=grading)
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")


@pytest.mark.parametrize("planned", [PLANNED_ONLY, "/cap_a"])
def test_a_route_the_writer_planned_is_not_a_leak(tmp_path, planned):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, planned, HIDDEN)
    assert planned in (product / "docs" / "WORK_PLAN.md").read_text(encoding="utf-8")
    assert planned not in BRIEF
    compile_blind = flow_run.blind_compiler(compile_writer_prompt, qa, product)
    fact = f"GET {planned} did not answer"
    prompt = compile_blind(BRIEF, system_alerts=[], facts=[fact])
    assert prompt == compile_writer_prompt(BRIEF, system_alerts=[], facts=[fact])
    assert BLIND_SENTENCE in prompt and planned in prompt


def test_a_criterion_in_no_writer_input_is_a_leak_and_the_prompt_is_refused(tmp_path):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, PLANNED_ONLY, HIDDEN)
    compile_blind = flow_run.blind_compiler(compile_writer_prompt, qa, product)
    with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
        compile_blind(BRIEF, system_alerts=[], facts=[HIDDEN])


def test_a_probe_path_the_writer_never_planned_is_a_leak(tmp_path):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, "/never_planned", HIDDEN)
    compile_blind = flow_run.blind_compiler(compile_writer_prompt, qa, product)
    with pytest.raises(flow_run.BlindRuleBroken, match="t1: path appears in the Writer prompt"):
        compile_blind(BRIEF, system_alerts=[], facts=["GET /never_planned did not answer"])


def test_a_prompt_without_the_blind_sentence_is_refused(tmp_path):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, PLANNED_ONLY, HIDDEN)

    def sentence_dropped(brief, *, system_alerts, facts):
        return compile_writer_prompt(brief, system_alerts=system_alerts, facts=facts).replace(BLIND_SENTENCE, "")

    compile_blind = flow_run.blind_compiler(sentence_dropped, qa, product)
    with pytest.raises(flow_run.BlindRuleBroken, match="the blind sentence is missing"):
        compile_blind(BRIEF, system_alerts=[], facts=[])


def test_a_qa_root_inside_the_product_is_refused_before_any_prompt(tmp_path):
    product, _qa, _build_id = _approved_product(tmp_path)
    with pytest.raises(qa_brief.QaRootInsideProduct):
        flow_run.blind_compiler(compile_writer_prompt, product / "qa", product)

"""Chain test of the Blind Rule at the step-7 execution handoff.

What the Writer already holds (BUILD_BRIEF.md, BLOCKS_COLLECTED.json, its own
WORK_PLAN.md and the level kernel the stage-4 prompt sends) is not a leak; list
text found nowhere in those inputs is."""
from __future__ import annotations

import json

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order, brief_compiler, build_run, collector
from app.factory.flow.architect_order import OrderBlock, Usage
from app.factory.flow.brief_compiler import BLIND_SENTENCE

from .plan_review_fixtures import BRIEF, Reviser, Scripted, plan_text, verdict, write_inputs

PLANNED_ONLY = "/cap_b"  # a route the Writer planned in WORK_PLAN.md; not in BUILD_BRIEF.md
HIDDEN = "every listed record shows its owner"  # a criterion in no Writer input


def _approved_product(tmp_path):
    product, qa = tmp_path / "product", tmp_path / "qa"
    write_inputs(product)
    order = architect_order.load_order(product)
    caps = [c.model_copy(update={"blocks": [*c.blocks, OrderBlock(block_id="new_piece", usage=Usage.partial)]})
            if c.id == "cap_a" else c for c in order.capabilities]
    order = order.model_copy(update={"capabilities": caps})
    architect_order.write_order(product, order)
    collection = collector.Collection(
        uses=collector.block_uses(order),
        pulled={"blk_one": {"path": "vendor/blocks/blk_one", "sha256": "0" * 64, "block": {"id": "blk_one"}}},
        from_scratch=["new_piece"],
    )
    (product / collector.COLLECTION_RELPATH).write_text(
        json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    brief_compiler.write_brief(product, order, collection)
    flow_run.start_run(product)
    flow_run.record_planned(product)
    record = flow_run.run_step5(product, reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                                writer_revise=Reviser(product, [plan_text()]))
    assert record["outcome"] == "running"
    # the run record now stands after step 6 (the QA brief was written by the caller)
    record["steps"].append({**record["steps"][-1], "step": 6})
    flow_run.write_flow_run(product, record)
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
    fact = f"GET {planned} did not answer"
    prompt = flow_run.execution_handoff(product, qa, facts=[fact])
    assert prompt == build_run.execution_handoff(product, facts=[fact])
    assert BLIND_SENTENCE in prompt and planned in prompt


def test_a_criterion_in_no_writer_input_is_a_leak_and_the_prompt_is_refused(tmp_path):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, PLANNED_ONLY, HIDDEN)
    with pytest.raises(flow_run.BlindRuleBroken, match="g1: criterion appears in the Writer prompt"):
        flow_run.execution_handoff(product, qa, facts=[HIDDEN])


def test_a_probe_path_the_writer_never_planned_is_a_leak(tmp_path):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, "/never_planned", HIDDEN)
    with pytest.raises(flow_run.BlindRuleBroken, match="t1: path appears in the Writer prompt"):
        flow_run.execution_handoff(product, qa, facts=["GET /never_planned did not answer"])


def test_a_prompt_without_the_blind_sentence_is_refused(tmp_path):
    product, qa, build_id = _approved_product(tmp_path)
    _seal(qa, build_id, PLANNED_ONLY, HIDDEN)
    dropped = build_run.execution_handoff(product, facts=[]).replace(BLIND_SENTENCE, "")
    with pytest.raises(flow_run.BlindRuleBroken, match="the blind sentence is missing"):
        flow_run.check_blind(dropped, qa, product)


def test_a_qa_root_inside_the_product_is_refused_before_any_prompt(tmp_path):
    product, _qa, _build_id = _approved_product(tmp_path)
    with pytest.raises(qa_brief.QaRootInsideProduct):
        flow_run.execution_handoff(product, product / "qa", facts=[])

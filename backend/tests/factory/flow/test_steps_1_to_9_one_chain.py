"""One chain: a brief through step 7, each step reading what the one before it
wrote, with a fake CodeWhale at step 7 (no network, no CLI).

Steps 2-4 are the Architect order, the compiled brief and the Writer's plan the
planner laid down; step 5 reviews that plan and approves it; step 6 seals the QA
brief against the approved plan; step 7 runs the moved CodeWhale Writer behind
the approved plan (``plan_review.require_approved``) and closes the build from
the Writer's close declaration.

The join at each step is the real one: step 5 reads ``docs/WORK_PLAN(.json)``,
step 6 reads the approved plan, step 7's prompt is built from the brief, the
approved plan and the sealed QA brief (through ``flow_run.check_blind``), and
the receipt is closed from the declaration the pass wrote. ``docs/FLOW_RUN.json``
is the spine: its steps go 2, 3, 4, 5, 6, 7 in order, each naming its own
artifact with its sha256.

Steps 8 and 9 boot and probe a real product (the Tester + Grader against the
step-7 build, then the Store gate); their joins to step 7 -- step 8 reads the
build receipt, step 9 reads the step-8 PASS -- are proven in
``test_flow_run_step8_9``, and the whole 5->9 loop in ``test_run_flow_chain``.
This file proves the brief -> 1 -> 7 chain the moved Writer now sits in."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.factory.flow import brief_compiler, collector
from app.factory.flow import architect_order, build_round, close_declaration, flow_run, plan_review, qa_brief
from app.factory.flow.architect_order import OrderBlock, Usage
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import RECEIPT_RELPATH
from app.factory.flow.codewhale_worker import WorkerReceipt

from .plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs
from .test_flow_run_step6 import _reply
from tests.factory.flow.build_root import whole_sheet

GREEN = [sys.executable, "-c", "print('ok')"]
START = {"argv": ["run"], "port": 8000, "health": "/health"}


def _fake_codewhale(seen, ids):
    """A ``run_worker_job`` double: writes the plan's product files (one per
    capability id) and the close declaration the adapter reads, records the
    prompt it was handed, returns a completed receipt."""

    def worker(prompt, checkout_dir, *, tenant_store=None, timeout_s=None, product_id="",
               progress=None, **_ignored):
        seen["prompt"] = prompt
        root = Path(checkout_dir)
        (root / "app").mkdir(parents=True, exist_ok=True)
        for cap in ids:
            (root / "app" / f"{cap}.py").write_text("# built by the Writer\n", encoding="utf-8")
        declaration = {"start": START, "environment": [], "test_command": GREEN, close_declaration.SHEET: whole_sheet(root)}
        path = root / close_declaration.CLOSE_DECLARATION_RELPATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(declaration), encoding="utf-8")
        return WorkerReceipt(status="completed", termination_reason=None, provider="fake", model="fake")

    return worker


def _real_source(product, ids):
    """The order, collection and brief step 3 leaves: the brief is the compiled
    single source, so the step-7 handoff (stage-4 prompt + approval) is valid."""
    order = architect_order.load_order(product)
    caps = [c.model_copy(update={"blocks": [*c.blocks, OrderBlock(block_id="new_piece", usage=Usage.partial)]})
            if c.id == ids[0] else c for c in order.capabilities]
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


@pytest.mark.parametrize("ids", [("cap_a", "cap_b"), ("cap_a",)])
def test_a_brief_runs_steps_1_to_7_as_one_chain_each_reading_the_prior(tmp_path, monkeypatch, ids):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()

    # Steps 2-4: the Architect order, the compiled brief, the Writer's plan.
    write_inputs(product, "prototype", ids=ids)
    _real_source(product, ids)
    assert (product / "docs" / "ARCHITECT_ORDER.json").is_file()
    assert (product / "docs" / "BUILD_BRIEF.md").is_file()
    assert (product / "docs" / "WORK_PLAN.md").is_file()
    flow_run.start_run(product)
    record = flow_run.record_planned(product)
    assert [e["step"] for e in record["steps"]] == [2, 3, 4]

    # Step 5: review the plan on disk and approve it.
    record = flow_run.run_step5(
        product,
        reviewer=Scripted([verdict("feedback"), verdict("pass")]),
        writer_revise=Reviser(product, [plan_text(ids)]),
    )
    assert record["outcome"] == "running" and record["steps"][-1]["step"] == 5
    plan_review.require_approved(product)
    assert (product / "docs" / "PLAN_REVIEW.json").is_file()

    # Step 6: seal the QA brief against the approved plan.
    record = flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    assert record["steps"][-1]["step"] == 6
    assert (qa / qa_brief.QA_BRIEF_NAME).is_file()
    brief = qa_brief.load_qa_brief(qa)
    assert brief.build_id == record["build_id"]

    # Step 7: the moved CodeWhale Writer behind the approved plan, closed from
    # its declaration. The prompt is built from the brief + the approved plan +
    # the sealed QA brief (through check_blind), so the Writer sees the Blind Rule.
    seen = {}
    monkeypatch.setattr(build_round, "run_worker_job_with_stall_retry", _fake_codewhale(seen, ids))
    record, receipt = build_round.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
    assert receipt.status == "BUILT"
    assert BLIND_SENTENCE in seen["prompt"]
    assert (product / RECEIPT_RELPATH).is_file()

    # The spine: the run record names 2..7 in order, step 7 its own receipt.
    assert [e["step"] for e in record["steps"]] == [2, 3, 4, 5, 6, 7]
    assert record["steps"][-1]["files"][0]["file"] == RECEIPT_RELPATH
    assert record["steps"][-1]["files"][0]["sha256"] == plan_review.sha256_of(product / RECEIPT_RELPATH)
    assert record == flow_run.load_flow_run(product)
    # The receipt is this run's build, round one.
    assert (receipt.build_id, receipt.round) == (record["build_id"], 1)
    # Step 7 read the Architect order step 2 wrote (same build through the chain).
    assert architect_order.load_order(product).level == "prototype"

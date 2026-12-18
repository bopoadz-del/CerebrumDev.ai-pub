"""The missing link (#433 grade, fault 1): the step-7 adapter's OWN receipt
carried through a real step 8 and a real step 9.

``test_flow_run_step8_9`` proves step 8 and step 9 on a hand-made ``BuildReceipt``;
``test_steps_1_to_9_one_chain`` proves the brief -> 1 -> 7 chain but stops at
step 7. Neither carries the receipt that ``build_round.run_step7_round`` (the
moved CodeWhale Writer, closed from its ``CLOSE_DECLARATION`` through
``build_run.close_build``) actually wrote into a real ``flow_run.run_step8``
(boot + probe, real ``RoundOutcome``) and, on PASS, ``flow_run.run_step9`` (the
Store gate). This file does: step 7 -> step 8 -> step 9, one chain, on the
adapter's own receipt, with no stub and no hand-made receipt.

Parametrized over two genuinely distinct prototype inputs (different capability,
fetched block, scratch block and product files); both are BUILT at step 7, PASS
at step 8 and STORE_GREEN at step 9.
"""
from __future__ import annotations

import json
import sys

import pytest

from app.factory.flow import brief_compiler, build_round, flow_run, plan_review, qa_brief
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.build_receipt import RECEIPT_RELPATH
from app.factory.flow.collector import collect
from app.factory.flow.work_plan import (
    BlockPlan,
    CapabilityPlan,
    Decision,
    PlannedFile,
    WorkPlan,
    scratch_manifest_path,
    write_plan,
)
from app.factory.flow.qa_receipts import PLAIN_PROCESS, load_boot_receipt
from tests.factory.flow.test_build_round_chain import FakeCodeWhale
from tests.factory.flow.test_flow_run_step8_9 import SERVER, _met, _port
from tests.factory.flow.test_store_gate_chain import _scratch, _store

BUILD = "b" * 32
GREEN = [sys.executable, "-c", "print('ok')"]
#: Steps 2..6 as the spine leaves them before step 7 runs.
BEFORE_7 = [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")]

# Two genuinely distinct prototype inputs. Each names its own capability, the
# store block it pulls whole, the scratch block it builds, and its product file.
CASES = [
    {"cap": "cap_api", "req": "serve the health endpoint", "fetched": "blk_a",
     "scratch": "made_api", "svc": "svc/api.py"},
    {"cap": "cap_report", "req": "render the weekly report", "fetched": "blk_b",
     "scratch": "made_report", "svc": "pkg/report.py"},
]


def _order(case):
    return ArchitectOrder(
        level="prototype",
        product_name="unit",
        capabilities=[OrderCapability(
            id=case["cap"], description="d", origin="user", requirements=[case["req"]],
            blocks=[OrderBlock(block_id=case["fetched"], usage="whole"),
                    OrderBlock(block_id=case["scratch"], usage="whole")],
        )],
    )


def _plan(product, order, case):
    """Step 4's plan: the capability built in its product file, the scratch
    block built new (its block.json in the manifest), the fetched block used
    whole. ``server.py`` and the ``Dockerfile`` the Writer produces at step 7
    are not plan files -- the plan is the shape step 4 left."""
    scratch_rel = scratch_manifest_path(case["scratch"])
    plan = WorkPlan(
        files=[PlannedFile(path=case["svc"], purpose="x"), PlannedFile(path=scratch_rel, purpose="x")],
        capabilities=[CapabilityPlan(capability_id=case["cap"], files=[case["svc"]], approach="build it")],
        blocks=[BlockPlan(block_id=case["fetched"], decision=Decision.use_whole, how="use it"),
                BlockPlan(block_id=case["scratch"], decision=Decision.build_new, how="build it")],
    )
    write_plan(product, plan, order)


def _approved(product, level="prototype"):
    plan_review.write_review(product, plan_review.PlanReview(
        build_id=BUILD, level=level, decision="approved", blocked_reason=None,
        approved_plan_sha256=plan_review.sha256_of(product / plan_review.PLAN_RELPATH),
        approved_plan_json_sha256=plan_review.sha256_of(product / plan_review.PLAN_JSON_RELPATH),
        approved_order_sha256=plan_review.sha256_of(product / plan_review.ORDER_RELPATH),
        approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
        coder_trace="absent", rounds=[],
    ))


def _qa_brief(qa, level="prototype"):
    """A sealed QA brief step 8 runs: one http probe at /health (the product
    serves it) and one grading item the Grader meets."""
    testing = [qa_brief.TestingItem(
        id="t1", covers=[{"level_item": 0}],
        probe={"kind": "http", "method": "GET", "path": "/health"}, expect={"status": 200})]
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion="c", evidence="e")]
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA, build_id=BUILD, level=level, seed="s", approved_plan_sha256="p",
        fingerprint=qa_brief.fingerprint(testing, grading), testing=testing, grading=grading)
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")


def _world(tmp_path, case):
    """A prototype product with an approved plan, a run at step 6, a sealed QA
    brief, a real Store and a vendored fetched block -- everything steps 2..6
    leave, ready for the step-7 adapter to run and boot into steps 8 and 9."""
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    store = _store(tmp_path, [case["fetched"], "blk_other"])
    order = _order(case)
    write_order(product, order)
    collection = collect(order, store, product)
    brief_compiler.write_brief(product, order, collection)
    _scratch(product, case["scratch"])
    _plan(product, order, case)
    _approved(product)
    flow_run.write_flow_run(product, {
        "build_id": BUILD, "outcome": "running",
        "steps": [{"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]}
                  for n, s in BEFORE_7]})
    _qa_brief(qa)
    return product, qa, store


def _writer(case, port):
    """The adapter's Writer double: it writes the real product (a bootable
    server, its Dockerfile whose CMD is the start command, the capability file)
    and the close declaration whose start boots that server on ``port``."""
    argv = [sys.executable, "server.py", str(port)]
    writes = {
        "server.py": SERVER,
        case["svc"]: "# built by the Writer\n",
        "Dockerfile": "FROM scratch\nCMD " + json.dumps(argv) + "\n",
    }
    declaration = {"start": {"argv": argv, "port": port, "health": "/health"},
                   "environment": [], "test_command": GREEN}
    return FakeCodeWhale(writes, declaration=declaration, test_command=GREEN)


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_the_adapters_own_receipt_is_carried_through_real_step_8_and_step_9(tmp_path, case):
    product, qa, store = _world(tmp_path, case)
    port = _port()

    # Step 7: the adapter runs the Writer and closes the build from the Writer's
    # own declaration -- a real BUILD_RECEIPT.json, not a hand-made one.
    record, receipt = build_round.run_step7_round(
        product, qa, writer_job=_writer(case, port), retry=None, timeout_s=30)
    assert receipt.status == "BUILT" and (receipt.build_id, receipt.round) == (BUILD, 1)
    assert record["steps"][-1]["step"] == 7
    assert record["steps"][-1]["files"][0]["file"] == RECEIPT_RELPATH

    # Step 8: the Tester boots THAT product on the declared start command and
    # probes /health; the Grader meets its one item. A real PASS round.
    record, outcome = flow_run.run_step8(
        product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    assert outcome.status == "PASS"
    assert record["steps"][-1]["step"] == 8 and record["outcome"] == "running"
    # The product really booted on the adapter's declared start command (no stub):
    # the boot receipt is written, booted, as a plain process, with that start argv.
    boot = load_boot_receipt(qa)
    assert boot.booted is True and boot.host == PLAIN_PROCESS
    assert boot.start_argv == [sys.executable, "server.py", str(port)]

    # Step 9: the Store gate on the adapter's own build, after the step-8 PASS.
    record, result = flow_run.run_step9(product, qa, store)
    assert result.status == "STORE_GREEN"
    assert record["steps"][-1]["step"] == 9 and record["outcome"] == "store_green"
    assert [e["step"] for e in record["steps"]] == [2, 3, 4, 5, 6, 7, 8, 9]

"""A pulled pack takes a block decision like a pulled block, at steps 4 and 5
alike (Advisor order, 19 Dec 2026).

Before the fix, step 5 owed the pack a decision (it reads the brief's Block
manifest, which lists the pack) but step 4 refused one: the pack id was neither
``pulled`` nor ``from_scratch``, so ``blocks`` was told it was unknown -- a
deadlock no plan could pass. The pack is now one of the ids a block line is
accepted for: use it whole, use part of it, or leave it out; never build it
new, never edit its source, and its files are never listed in the plan. The
Writer is shown its line in the brief.

Each value case runs on two different packs (CI-M-b). No rule may know the
pack's name: the pack ids here are arbitrary.
"""

from __future__ import annotations

import hashlib
import json

import pytest

import app.factory.flow.collector as collector
import app.factory.flow.plan_review as plan_review
import app.factory.flow.work_plan as work_plan
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability
from app.factory.flow.brief_compiler import compile_brief, pack_line
from app.factory.flow.store import MANIFEST, PACK_MANIFEST, PACKS, REGISTRY
from app.factory.flow.work_plan import (
    BlockPlan,
    CapabilityPlan,
    Decision,
    PlannedFile,
    PromptSourceError,
    WorkPlan,
    check_plan,
    plan_messages,
    render_plan,
)
from tests.factory.flow.store_certificates import certify

APP = "app.py"


def _store(root, blocks):
    for bid, body in blocks.items():
        folder = root / REGISTRY / bid
        folder.mkdir(parents=True)
        digests = {MANIFEST: "0" * 64, "block.py": hashlib.sha256(body.encode("utf-8")).hexdigest()}
        (folder / MANIFEST).write_text(json.dumps({"id": bid, "description": f"does {bid}", "digests": digests}),
                                       encoding="utf-8")
        certify(folder)
        (folder / "block.py").write_text(body, encoding="utf-8")
    return root


def _packs(root, packs):
    for pid, files in packs.items():
        folder = root / PACKS / pid
        folder.mkdir(parents=True)
        (folder / PACK_MANIFEST).write_text(json.dumps({"id": pid, "name": f"the {pid}", "description": f"a {pid}"}),
                                            encoding="utf-8")
        for name, body in files.items():
            (folder / name).write_text(body, encoding="utf-8")
    return root


def _order(block_id, pack_id):
    """One capability that suggests one Store block and one Store pack, both
    whole, plus the user's own words so the brief carries them."""
    return ArchitectOrder(level="prototype", product_name="Neutral", capabilities=[
        OrderCapability(id="c1", description="d", requirements=["the user asked for this plainly"], origin="user",
                        blocks=[OrderBlock(block_id=block_id, usage="whole", suggestion="use the block"),
                                OrderBlock(block_id=pack_id, usage="whole", suggestion="use the pack")])])


def _collected(tmp_path, block_id, pack_id):
    """Step 3 for real: a Store with the block and the pack, then the Collector,
    which vendors both and writes BLOCKS_COLLECTED.json. Returns everything the
    later steps read."""
    store = _store(tmp_path / "store", {block_id: f"V = '{block_id}'\n"})
    _packs(store, {pack_id: {"run.py": "import missing_lib\n", "page.html": f"<html>{pack_id}</html>\n"}})
    ws = tmp_path / "ws"
    order = _order(block_id, pack_id)
    collection = collector.collect(order, store, ws)
    blocks_collected = (ws / collector.COLLECTION_RELPATH).read_text(encoding="utf-8")
    return order, collection, ws, blocks_collected


def _plan(block_id, pack_id, *, pack_decision=Decision.use_whole, files=(APP,), blocks=None):
    """A plan that maps the one capability and decides the block and the pack.
    ``blocks`` overrides the block list for the refusal cases."""
    decided = blocks if blocks is not None else [
        BlockPlan(block_id=block_id, decision=Decision.use_whole, how="use it"),
        BlockPlan(block_id=pack_id, decision=pack_decision, how="use it"),
    ]
    return WorkPlan(
        files=[PlannedFile(path=p, purpose="x") for p in files],
        capabilities=[CapabilityPlan(capability_id="c1", files=[APP], approach="build it")],
        blocks=decided,
    )


PAIRS = [("alpha", "console_floor"), ("beta", "side_rail")]


# ---- the chain: step 3 -> step 4 -> step 5, no deadlock -------------------


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_the_brief_shows_the_writer_the_pulled_packs_line(tmp_path, block_id, pack_id):
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    brief = compile_brief(order, collection)
    line = pack_line(pack_id, collection.packs[pack_id])
    assert line in brief
    assert f"{pack_id} (pack)" in line
    assert "imports from outside its folder (not pulled): missing_lib" in line


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_accepts_a_pack_decided_like_a_block(tmp_path, block_id, pack_id):
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    # The deadlock case: the pack is decided use_whole alongside the block.
    # check_plan must pass -- the pack is no longer an unknown block.
    check_plan(_plan(block_id, pack_id), order, collection)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_prompt_is_built_with_the_pack_in_its_single_source(tmp_path, block_id, pack_id):
    order, collection, _ws, blocks_collected = _collected(tmp_path, block_id, pack_id)
    brief = compile_brief(order, collection)
    messages = plan_messages(brief, blocks_collected, order, collection, order.level)
    user = messages[-1]["content"]
    assert pack_line(pack_id, collection.packs[pack_id]) in user


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step5_owes_the_pack_a_decision_the_plan_meets(tmp_path, block_id, pack_id):
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    brief = compile_brief(order, collection)
    plan_md = render_plan(_plan(block_id, pack_id), order)
    manifest = plan_review.read_brief_manifest(brief)
    facts = plan_review.plan_facts(plan_review.read_work_plan(plan_md), manifest, order)
    assert pack_id in manifest.blocks  # the pack is owed, like a block
    assert facts.blocks_unplanned == []  # and the plan's decision satisfies it
    assert pack_id not in facts.blocks_unknown


# ---- refusals: a pack is not a build-new block, not a source to edit ------


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_refuses_a_pack_decided_build_new(tmp_path, block_id, pack_id):
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    plan = _plan(block_id, pack_id, pack_decision=Decision.build_new,
                 files=(APP, work_plan.scratch_manifest_path(pack_id)))
    with pytest.raises(work_plan.PlanError) as err:
        check_plan(plan, order, collection)
    assert f"block {pack_id!r} was pulled from the Store" in str(err.value)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_refuses_a_file_inside_the_packs_folder(tmp_path, block_id, pack_id):
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    inside = f"{collector.PACKS_VENDOR_RELPATH.as_posix()}/{pack_id}/page.html"
    plan = _plan(block_id, pack_id, files=(APP, inside))
    with pytest.raises(work_plan.PlanError) as err:
        check_plan(plan, order, collection)
    assert inside in str(err.value)
    assert "a block's source is never edited" in str(err.value)


@pytest.mark.parametrize("stray", ["ghost_block", "not_a_thing"])
def test_step4_refuses_a_block_line_for_an_id_that_is_neither(tmp_path, stray):
    block_id, pack_id = PAIRS[0]
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    plan = _plan(block_id, pack_id, blocks=[
        BlockPlan(block_id=block_id, decision=Decision.use_whole, how="use it"),
        BlockPlan(block_id=pack_id, decision=Decision.use_whole, how="use it"),
        BlockPlan(block_id=stray, decision=Decision.use_whole, how="use it"),
    ])
    with pytest.raises(work_plan.PlanError) as err:
        check_plan(plan, order, collection)
    assert stray in str(err.value)
    assert "neither pulled nor listed to build" in str(err.value)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_refuses_a_plan_that_leaves_the_pack_undecided(tmp_path, block_id, pack_id):
    order, collection, _ws, _bc = _collected(tmp_path, block_id, pack_id)
    plan = _plan(block_id, pack_id, blocks=[
        BlockPlan(block_id=block_id, decision=Decision.use_whole, how="use it"),
    ])
    with pytest.raises(work_plan.PlanError) as err:
        check_plan(plan, order, collection)
    assert f"these blocks have no decision: {pack_id}" in str(err.value)


# ---- the single-source gate counts the pack too ---------------------------


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_prompt_refuses_a_blocks_collected_missing_the_pack(tmp_path, block_id, pack_id):
    order, collection, _ws, blocks_collected = _collected(tmp_path, block_id, pack_id)
    brief = compile_brief(order, collection)
    data = json.loads(blocks_collected)
    data["packs"] = {}  # drop the pack from BLOCKS_COLLECTED.json
    with pytest.raises(PromptSourceError) as err:
        plan_messages(brief, json.dumps(data), order, collection, order.level)
    assert "packs do not match the collection" in str(err.value)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_prompt_refuses_a_brief_without_the_packs_line(tmp_path, block_id, pack_id):
    order, collection, _ws, blocks_collected = _collected(tmp_path, block_id, pack_id)
    brief = compile_brief(order, collection)
    line = pack_line(pack_id, collection.packs[pack_id])
    assert line in brief
    with pytest.raises(PromptSourceError) as err:
        plan_messages(brief.replace(line, ""), blocks_collected, order, collection, order.level)
    assert f"lacks the Store blocks pulled line for the pack {pack_id}" in str(err.value)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_step4_prompt_refuses_a_blocks_collected_with_no_packs_or_a_packs_list(tmp_path, block_id, pack_id):
    order, collection, _ws, blocks_collected = _collected(tmp_path, block_id, pack_id)
    brief = compile_brief(order, collection)
    data = json.loads(blocks_collected)
    without = {k: v for k, v in data.items() if k != "packs"}
    with pytest.raises(PromptSourceError) as err:
        plan_messages(brief, json.dumps(without), order, collection, order.level)
    assert 'has no "packs" object' in str(err.value)
    as_list = dict(data, packs=sorted(data["packs"]))
    with pytest.raises(PromptSourceError) as err:
        plan_messages(brief, json.dumps(as_list), order, collection, order.level)
    assert '"packs" is not an object' in str(err.value)

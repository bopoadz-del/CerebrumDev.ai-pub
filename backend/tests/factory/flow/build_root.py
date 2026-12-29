"""Test helper: lay down a product root the way steps 2 to 4 leave it, with
the real writers on master: ARCHITECT_ORDER.json by ``write_order``,
BLOCKS_COLLECTED.json in the Collector's form (``Collection.as_json``),
BUILD_BRIEF.md by ``brief_compiler.write_brief``, and WORK_PLAN.json / .md by
step 4's ``work_plan.write_plan`` (the plan passes step 4's ``check_plan``)."""

from __future__ import annotations

import json
from pathlib import Path

from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, Usage, write_order
from app.factory.flow.brief_compiler import write_brief
from app.factory.flow.build_run import sheet_rows
from app.factory.flow.collector import COLLECTION_RELPATH, Collection, block_uses
from app.factory.flow.work_plan import (
    BlockPlan,
    CapabilityPlan,
    Decision,
    PlannedFile,
    PlannedRecord,
    PlannedState,
    WorkPlan,
    check_plan,
    scratch_manifest_path,
    write_plan,
)

PULLED = "blk-pulled"


def whole_sheet(root: Path) -> list[dict]:
    """The build's sheet with every row answered, so a build that closes is not looked at again."""
    return [{"row": row, "cannot": "a stand-in has no tests"} for row, _ in sheet_rows(root)]


def second_time(record: str = "it", **changes) -> dict:
    """The answers of one record's ``rules``, as a plan gives them."""
    return {
        "can_there_be_two": f"two of {record} for the same thing are one: the second is refused",
        "two_at_once": "the first is kept and the other is told so; the store itself refuses the second",
        "refused_then_raised_again": "it may be raised again and nothing of the first try counts",
        "must_never_happen": [f"{record} is never counted twice"],
        **changes,
    }


def make_root(root: Path, paths: list[str], *, level: str = "prototype", scratch: list[str] | None = None,
              write_files: bool = True, approach: str = "build it", records: list | None = None) -> Path:
    """``paths`` are the product files capability ``cap-a`` is built in.
    ``scratch`` names blocks ``cap-a`` uses that the Store did not supply; the
    plan builds each one new, so its ``scratch_blocks/<id>/block.json`` is in
    the file manifest. ``cap-a`` also uses one pulled block, whole."""
    scratch = list(scratch or [])
    blocks = [OrderBlock(block_id=b, usage=Usage.whole) for b in [PULLED, *scratch]]
    cap = OrderCapability(id="cap-a", description="a capability", origin="user",
                          requirements=["do a thing"], blocks=blocks)
    order = ArchitectOrder(level=level, product_name="p", capabilities=[cap], records=list(records or []))
    write_order(root, order)
    collection = Collection(uses=block_uses(order),
                            pulled={PULLED: {"path": f"vendor/blocks/{PULLED}", "sha256": "0" * 64,
                                             "block": {"description": "a pulled block"}}},
                            from_scratch=scratch)
    (root / COLLECTION_RELPATH).write_text(json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8")
    write_brief(root, order, collection)
    manifest = [*paths, *(scratch_manifest_path(b) for b in scratch)]
    plan = WorkPlan(
        files=[PlannedFile(path=p, purpose="x") for p in manifest],
        capabilities=[CapabilityPlan(capability_id="cap-a", files=list(paths), approach=approach)],
        blocks=[BlockPlan(block_id=PULLED, decision=Decision.use_whole, how="use it"),
                *(BlockPlan(block_id=b, decision=Decision.build_new, how="build it") for b in scratch)],
        records=[PlannedRecord(record=rule.record, states=[PlannedState(name="kept", end=True)], rules=second_time(rule.record)) for rule in order.records],
    )
    check_plan(plan, order, collection)
    write_plan(root, plan, order)
    if write_files:
        for rel in manifest:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x = 1\n", encoding="utf-8")
    return root

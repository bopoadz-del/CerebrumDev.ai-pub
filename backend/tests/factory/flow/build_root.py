"""Test helper: lay down a product root the way steps 2 to 4 leave it, with
the real writers on master: ARCHITECT_ORDER.json by ``write_order``,
BLOCKS_COLLECTED.json in the Collector's form (``Collection.as_json``),
BUILD_BRIEF.md by ``brief_compiler.write_brief``, and the step 4 work plan
(WORK_PLAN.json ``files[].path``, WORK_PLAN.md)."""

from __future__ import annotations

import json
from pathlib import Path

from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, Usage, write_order
from app.factory.flow.brief_compiler import write_brief
from app.factory.flow.collector import COLLECTION_RELPATH, Collection, block_uses

PULLED = "blk-pulled"


def make_root(root: Path, paths: list[str], *, level: str = "prototype", scratch: list[str] | None = None,
              write_files: bool = True, plan_text: str = "# plan\n") -> Path:
    """``scratch`` names blocks capability ``cap-a`` uses whole that the Store
    did not supply. ``cap-a`` always also uses one pulled block, so with no
    ``scratch`` nothing is built from scratch."""
    scratch = list(scratch or [])
    blocks = [OrderBlock(block_id=b, usage=Usage.whole) for b in [PULLED, *scratch]]
    cap = OrderCapability(id="cap-a", description="a capability", origin="user",
                          requirements=["do a thing"], blocks=blocks)
    order = ArchitectOrder(level=level, product_name="p", capabilities=[cap])
    write_order(root, order)
    collection = Collection(uses=block_uses(order), pulled={PULLED: {"path": f"vendor/blocks/{PULLED}", "sha256": "0" * 64,
                                             "block": {"description": "a pulled block"}}},
                            from_scratch=scratch)
    (root / COLLECTION_RELPATH).write_text(json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8")
    write_brief(root, order, collection)
    docs = root / "docs"
    plan = {"files": [{"path": p, "purpose": "x"} for p in paths]}
    (docs / "WORK_PLAN.json").write_text(json.dumps(plan), encoding="utf-8")
    (docs / "WORK_PLAN.md").write_text(plan_text, encoding="utf-8")
    if write_files:
        for rel in paths:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x = 1\n", encoding="utf-8")
    return root

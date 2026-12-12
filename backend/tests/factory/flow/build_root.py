"""Test helper: lay down a product root the way steps 2 to 4 leave it
(ARCHITECT_ORDER.json via write_order, BUILD_BRIEF.md, WORK_PLAN.json and .md)."""

from __future__ import annotations

import json
from pathlib import Path

from app.factory.flow.architect_order import ArchitectOrder, OrderCapability, write_order


def make_root(root: Path, paths: list[str], *, level: str = "prototype", scratch: list[str] | None = None,
              write_files: bool = True, plan_text: str = "# plan\n") -> Path:
    cap = OrderCapability(id="cap-a", description="a capability", origin="user", requirements=["do a thing"])
    write_order(root, ArchitectOrder(level=level, product_name="p", capabilities=[cap]))
    docs = root / "docs"
    scratch_lines = [f"- Scratch: {n}. Capability: cap-a. Reason: none exists." for n in (scratch or [])]
    brief = ["# Build brief", "", "## Build from Scratch", *(scratch_lines or ["- (none)"]), "",
             "## Block manifest", "- (none)", ""]
    (docs / "BUILD_BRIEF.md").write_text("\n".join(brief), encoding="utf-8")
    plan = {"files": [{"path": p, "purpose": "x"} for p in paths]}
    (docs / "WORK_PLAN.json").write_text(json.dumps(plan), encoding="utf-8")
    (docs / "WORK_PLAN.md").write_text(plan_text, encoding="utf-8")
    if write_files:
        for rel in paths:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x = 1\n", encoding="utf-8")
    return root

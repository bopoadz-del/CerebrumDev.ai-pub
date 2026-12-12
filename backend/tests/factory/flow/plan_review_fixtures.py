"""Shared input files for the step-5 tests: neutral ids and user lines, the real
file forms (docs/ARCHITECT_ORDER.json, docs/BUILD_BRIEF.md, docs/WORK_PLAN.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, Origin, Usage, write_order

USER_LINES = {"cap_a": "the first thing the user wrote", "cap_b": "the second thing the user wrote"}


def write_inputs(root: Path, level: str = "prototype", plan: str | None = None, ids=("cap_a", "cap_b")) -> None:
    order = ArchitectOrder(
        level=level,
        product_name="neutral product",
        capabilities=[
            OrderCapability(
                id=i,
                description=f"capability {i}",
                requirements=[USER_LINES.get(i, f"line for {i}")],
                origin=Origin.user,
                blocks=[OrderBlock(block_id="blk_one", usage=Usage.whole)] if i == ids[0] else [],
            )
            for i in ids
        ],
        unassigned_requirements=["a line nobody carried"],
    )
    write_order(root, order)
    (root / "docs" / "BUILD_BRIEF.md").write_text(BRIEF, encoding="utf-8")
    (root / "docs" / "WORK_PLAN.md").write_text(plan if plan is not None else plan_text(ids), encoding="utf-8")


BRIEF = """# BUILD BRIEF: neutral product

## Capabilities
### cap_a: capability cap_a

## Build from Scratch
Scratch: new_piece. Capability: cap_a. Reason: the Store holds no such block.

## Block manifest
Block: blk_one. Usage: whole. Suggestion: use it as it is
"""


def plan_text(ids=("cap_a", "cap_b"), extra_files=(), usage="whole", adapter="app/adapter.py", drop=None) -> str:
    out = ["# WORK PLAN", "", "## File manifest"]
    out += [f"- `app/{i}.py`: serves {i}. Capability: {i}" for i in ids]
    out += [f"- `{p}`: extra file. Capability: {ids[0]}" for p in extra_files]
    out += ["", "## Route map"]
    out += [f"- `GET /{i}` -> `app/{i}.py`: lists {i}. Capability: {i}" for i in ids]
    out += ["", "## Capability mapping"]
    out += [f"- {i}: delivers {i}. Files: `app/{i}.py`. Routes: `GET /{i}`" for i in ids]
    out += ["", "## Block execution"]
    out += [f"- Block: blk_one. Usage: {usage}. Plan: wrap it. Adapter: `{adapter}`"]
    out += [f"- Scratch: new_piece. Capability: {ids[0]}. Plan: build it"]
    text = "\n".join(out) + "\n"
    if drop:
        text = "\n".join(line for line in text.splitlines() if not line.startswith(f"## {drop}")) + "\n"
    return text


def verdict(decision: str, **fields: Any) -> str:
    body: Dict[str, Any] = {"decision": decision, "findings": []}
    if decision == "feedback":
        body["feedback_to_writer"] = "fix the capability mapping"
    if decision in ("fail", "off_track"):
        body["restart_suggestion"] = "start again with a smaller scope"
    body.update(fields)
    return json.dumps(body)


class Scripted:
    """A reviewer that replays replies and records every prompt it was sent."""

    def __init__(self, replies: List[str]) -> None:
        self.replies = list(replies)
        self.prompts: List[List[Dict[str, str]]] = []

    def __call__(self, messages):
        self.prompts.append(messages)
        return self.replies[len(self.prompts) - 1]


class Reviser:
    """A Writer revise entry that rewrites WORK_PLAN.md with the next text."""

    def __init__(self, root: Path, texts: List[str]) -> None:
        self.root, self.texts, self.feedback = root, list(texts), []

    def __call__(self, feedback: str) -> None:
        self.feedback.append(feedback)
        (self.root / "docs" / "WORK_PLAN.md").write_text(self.texts[len(self.feedback) - 1], encoding="utf-8")

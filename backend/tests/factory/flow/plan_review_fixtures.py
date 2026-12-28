"""Shared input files for the step-5 tests: neutral ids and user lines, the real
file forms (docs/ARCHITECT_ORDER.json, docs/BUILD_BRIEF.md, docs/WORK_PLAN.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from app.factory.flow import level_checks, plan_review, qa_brief, work_plan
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
    write_json_plan(root, level)


def json_plan(text: str, level: str, leave_out=()) -> Dict[str, Any]:
    """The JSON plan step 4 writes beside WORK_PLAN.md: the same files and
    routes as *text*, and every readiness item the level's checks need mapped
    to a file or route of the plan itself, except the items in *leave_out*."""
    read = plan_review.read_work_plan(text)
    method_path = [route.key.split(" ", 1) for route in read.routes]
    raw: Dict[str, Any] = {
        "files": [{"path": f.path, "purpose": f.purpose} for f in read.files],
        "routes": [
            {"method": method, "path": path, "file": route.file, "purpose": route.purpose}
            for (method, path), route in zip(method_path, read.routes)
        ],
        "capabilities": [
            {"capability_id": m.id, "files": m.files, "routes": m.routes, "approach": m.approach} for m in read.mapping
        ],
        "blocks": [],
    }
    plan = work_plan.parse_plan(raw)
    facts = level_checks.facts_of(plan, level_checks.ProductIntake(has_documents=False, stated_size=None), {})
    provides = {"file": plan.files[0].path if plan.files else None}
    if plan.routes:
        provides.update({"route": plan.routes[0].key(), "routes": [plan.routes[0].key()]})
    raw["readiness"] = {
        item: provides[declared.kind]
        for item, declared in level_checks.plan_items(level, facts)
        if item not in leave_out and provides.get(declared.kind) is not None
    }
    # The QA generator's facts, required for a route-ful plan (owner's 6:43 PM
    # ruling). The fixture routes take no request or reply fields, so only the
    # data-folder setting and app entry are needed.
    if raw["routes"]:
        raw["data_dir_setting"] = "DATA_DIR"
        raw["app_entry"] = "app.main:app"
    return raw


def write_json_plan(root: Path, level: str | None = None, leave_out=()) -> None:
    """Write docs/WORK_PLAN.json from the WORK_PLAN.md on disk, as step 4 writes
    the two from one plan. A WORK_PLAN.md that cannot be read leaves no JSON plan."""
    if level is None:
        level = json.loads((root / "docs" / "ARCHITECT_ORDER.json").read_text(encoding="utf-8"))["level"]
    target = root / work_plan.PLAN_JSON_RELPATH
    try:
        raw = json_plan((root / "docs" / "WORK_PLAN.md").read_text(encoding="utf-8"), level, leave_out)
    except plan_review.PlanMalformed:
        target.unlink(missing_ok=True)
        return
    target.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")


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
    """A reviewer that replays replies and records every prompt it was sent. Asked to
    read its grading list against the plan, it finds nothing to put right."""

    def __init__(self, replies: List[str]) -> None:
        self.replies = list(replies)
        self.prompts: List[List[Dict[str, str]]] = []

    def __call__(self, messages):
        if messages and messages[-1]["content"] == qa_brief._READING:
            return {"corrections": []}
        self.prompts.append(messages)
        return self.replies[len(self.prompts) - 1]


class Reviser:
    """A Writer revise entry that rewrites the plan with the next text: the
    WORK_PLAN.md and, as step 4 does, the JSON plan beside it. *leave_out*
    names readiness items the revised plan provides nothing for."""

    def __init__(self, root: Path, texts: List[str], leave_out=()) -> None:
        self.root, self.texts, self.feedback, self.leave_out = root, list(texts), [], tuple(leave_out)

    def __call__(self, feedback: str) -> None:
        self.feedback.append(feedback)
        (self.root / "docs" / "WORK_PLAN.md").write_text(self.texts[len(self.feedback) - 1], encoding="utf-8")
        write_json_plan(self.root, leave_out=self.leave_out)

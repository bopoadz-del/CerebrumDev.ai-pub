"""Two unlike products that really run, each with an approved plan in its folder: building
sites whose first person needs a setup code, and a shelf of papers whose reader needs an
opening word. Their plans, as approved, forgot that field."""

from __future__ import annotations

import json
from pathlib import Path

from app.factory.flow import architect_order, brief_compiler, flow_run, plan_review, work_plan
from app.factory.flow.collector import COLLECTION_RELPATH, Collection
from tests.factory.flow.test_qa_gen import PRODUCTS, _by_key, _order
from tests.factory.flow.test_the_first_administrator_proves_it import CODE, PROOFS

BUILD = "b" * 32
NAMES = list(PROOFS)
UP_TO_5 = [(2, "written"), (3, "written"), (4, "written"), (5, "approved")]


def product_with_a_plan(root: Path, name: str, steps=UP_TO_5) -> Path:
    """The product's folder as step 5 leaves it."""
    product = PRODUCTS[name]
    order = _order(name, product.caps).model_copy(update={"level": product.level})
    nothing = Collection(uses=[], pulled={}, from_scratch=[])
    (root / "docs").mkdir(parents=True)
    architect_order.write_order(root, order)
    (root / COLLECTION_RELPATH).write_text(json.dumps(nothing.as_json()), encoding="utf-8")
    brief_compiler.write_brief(root, order, nothing)
    work_plan.write_plan(root, product.plan(), order)
    hashes = {f"approved_{what}_sha256": plan_review.sha256_of(root / rel) for what, rel in (
        ("plan", plan_review.PLAN_RELPATH), ("plan_json", plan_review.PLAN_JSON_RELPATH),
        ("order", plan_review.ORDER_RELPATH), ("brief", plan_review.BRIEF_RELPATH))}
    plan_review.write_review(root, plan_review.PlanReview(
        build_id=BUILD, level=order.level, decision="approved", coder_trace="absent", rounds=[], **hashes))
    flow_run.write_flow_run(root, {"build_id": BUILD, "outcome": "running", "steps": [
        {"step": step, "status": status, "files": [{"file": "f", "sha256": "0" * 64}]} for step, status in steps]})
    return root


def the_forgotten_field(name: str) -> dict:
    """The correction that puts the forgotten field into its route."""
    key, _setting, field, _file, _edits = PROOFS[name]
    route = _by_key(PRODUCTS[name].plan(), key)
    return {"part": "route", "name": key, "weight": 1, "why": f"nothing says who may be the first: {key} asks for a code", "set": {
        "request": [*route.request, field], "required": [*route.required, field],
        "request_types": {**route.request_types, field: "text"}, "sample": {**route.sample, field: CODE}}}


def code_of(name: str, corrected: bool) -> dict:
    """The product's files, as the approved plan has them or as the correction asks."""
    _key, _setting, _field, file, edits = PROOFS[name]
    planned = {file.path: "# nothing to say here\n" for file in PRODUCTS[name].plan().files}
    files = {**planned, **PRODUCTS[name].files}
    for old, new in edits if corrected else []:
        files[file] = files[file].replace(old, new)
    return files


class Architect:
    """The Architect's model in the audit: he goes through every item he is given, and
    corrects what ``says`` holds for one of them."""

    def __init__(self, *corrections: dict, faults=(), skips=(), before=None):
        self.corrections, self.faults, self.skips, self.before, self.asked = list(corrections), list(faults), set(skips), before, []

    @staticmethod
    def items(messages) -> list:
        told = messages[1]["content"].partition("YOUR PART.")[2].splitlines()[1:]
        return [line[2:].partition(": ")[2] for line in told if line.startswith("- ")]

    def __call__(self, messages):
        items = self.items(messages)
        self.asked.append(messages)
        if self.before:
            self.before(items, messages)
        mine = [c for c in self.corrections if c["name"] in items]
        return {"looked_at": [i for i in items if i not in self.skips], "corrections": mine, "faults": self.faults if "plan" in items else []}

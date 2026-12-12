"""Step 4, the Writer's work plan: no production code yet.

The Writer LLM reads ``docs/BUILD_BRIEF.md`` and the full specs of the blocks
the Collector pulled (from the Store's own ``block.json``), and returns a JSON
plan: a file manifest, a route map, a capability mapping and the block
execution. The Writer decides what to use and how; the blocks reach it as
suggestions only. Code checks the plan against the order and the collection;
a plan that fails a check goes back to the Writer with the reason, at most
``MAX_RETRIES`` times, then ``PlanRefused``. The plan is written to
``docs/WORK_PLAN.json`` and rendered to ``docs/WORK_PLAN.md``.
"""

from __future__ import annotations

import json
from collections import Counter
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, List

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow.architect_draft import MAX_RETRIES, LlmCall, Messages
from app.factory.flow.architect_order import ArchitectOrder
from app.factory.flow.collector import Collection

PLAN_JSON_RELPATH = Path("docs") / "WORK_PLAN.json"
PLAN_RELPATH = Path("docs") / "WORK_PLAN.md"

_TEACHING = """You are the Writer of a software Factory. Before any code is \
written you plan the build. Write no production code in the plan.

Your own rules:
1. No hardwiring, no stubs, no placeholders. Every file you plan does its job \
for real. If a piece depends on something that is not there yet, say so in \
its purpose; never plan an empty piece.
2. The blocks in the brief are suggestions. You decide, per block, whether \
you use it whole, use part of it, or do not use it. A block on the Build from \
Scratch list does not exist yet: you build it new or leave it out.

Return ONLY a JSON object with this shape:
{
  "files": [{"path": "<relative path>", "purpose": "<what the file does>"}],
  "routes": [{"method": "GET | POST | PUT | PATCH | DELETE", "path": "/...",
              "purpose": "<what it serves>"}],
  "capabilities": [{"capability_id": "<an id from the brief>",
                    "files": ["<paths from files>"],
                    "routes": ["<METHOD /path from routes>"],
                    "approach": "<how the files and routes deliver it>"}],
  "blocks": [{"block_id": "<a pulled or Build from Scratch block>",
              "decision": "use_whole | use_part | not_used | build_new",
              "how": "<how it is called or built, or why it is not used>"}]
}
Map every capability in the brief exactly once. Give every pulled block and \
every Build from Scratch block exactly one decision.
"""


class Decision(str, Enum):
    use_whole = "use_whole"
    use_part = "use_part"
    not_used = "not_used"
    build_new = "build_new"


class Method(str, Enum):
    get = "GET"
    post = "POST"
    put = "PUT"
    patch = "PATCH"
    delete = "DELETE"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlannedFile(_Strict):
    path: str = Field(min_length=1)
    purpose: str = Field(min_length=1)


class PlannedRoute(_Strict):
    method: Method
    path: str = Field(pattern=r"^/")
    purpose: str = Field(min_length=1)

    def key(self) -> str:
        return f"{self.method.value} {self.path}"


class CapabilityPlan(_Strict):
    capability_id: str = Field(min_length=1)
    files: List[str] = Field(default_factory=list)
    routes: List[str] = Field(default_factory=list)
    approach: str = Field(min_length=1)


class BlockPlan(_Strict):
    block_id: str = Field(min_length=1)
    decision: Decision
    how: str = Field(min_length=1)


class WorkPlan(_Strict):
    files: List[PlannedFile]
    routes: List[PlannedRoute] = Field(default_factory=list)
    capabilities: List[CapabilityPlan]
    blocks: List[BlockPlan] = Field(default_factory=list)


class PlanError(ValueError):
    """The plan fails a check; ``str(err)`` is the reason the Writer is told."""


class PlanRefused(PlanError):
    def __init__(self, attempts: int, last: PlanError) -> None:
        self.attempts = attempts
        self.last = last
        super().__init__(f"the Writer's plan failed its checks {attempts} times; last reason: {last}")


class WriterUnavailable(RuntimeError):
    """No Writer LLM is configured; nothing was planned."""


class WriterProviderFailure(RuntimeError):
    """The Writer's provider sent a reply with no JSON object."""


class BriefMissing(RuntimeError):
    """Step 3 has not written the build brief; the Writer cannot plan."""


def parse_plan(raw: Any) -> WorkPlan:
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise PlanError(f"the plan is not valid JSON: {exc}") from exc
    try:
        return WorkPlan.model_validate(raw)
    except ValidationError as exc:
        where = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'plan'}: {e['msg']}" for e in exc.errors())
        raise PlanError(f"the plan does not match the plan shape: {where}") from exc


def _duplicates(values: List[str]) -> List[str]:
    return sorted(v for v, n in Counter(values).items() if n > 1)


def _check_files(plan: WorkPlan) -> None:
    paths = [f.path for f in plan.files]
    twice = _duplicates(paths)
    if twice:
        raise PlanError(f"these files are planned more than once: {', '.join(twice)}")
    outside = [p for p in paths if PurePosixPath(p).is_absolute() or ".." in PurePosixPath(p).parts]
    if outside:
        raise PlanError(f"these paths leave the product folder: {', '.join(outside)}")


def _check_capabilities(plan: WorkPlan, order: ArchitectOrder) -> None:
    wanted = [c.id for c in order.capabilities]
    mapped = [c.capability_id for c in plan.capabilities]
    unknown = sorted(set(mapped) - set(wanted))
    if unknown:
        raise PlanError(f"these capabilities are not in the brief: {', '.join(unknown)}")
    missing = [c for c in wanted if c not in mapped]
    if missing:
        raise PlanError(f"these capabilities are not mapped: {', '.join(missing)}")
    twice = _duplicates(mapped)
    if twice:
        raise PlanError(f"these capabilities are mapped more than once: {', '.join(twice)}")
    files = {f.path for f in plan.files}
    routes = {r.key() for r in plan.routes}
    for cap in plan.capabilities:
        stray = [p for p in cap.files if p not in files] + [r for r in cap.routes if r not in routes]
        if stray:
            raise PlanError(
                f"capability {cap.capability_id!r} names what the file manifest and route map "
                f"do not hold: {', '.join(stray)}"
            )


def _check_blocks(plan: WorkPlan, collection: Collection) -> None:
    pulled, scratch = set(collection.pulled), set(collection.from_scratch)
    decided = [b.block_id for b in plan.blocks]
    unknown = sorted(set(decided) - pulled - scratch)
    if unknown:
        raise PlanError(f"these blocks were neither pulled nor listed to build: {', '.join(unknown)}")
    missing = sorted((pulled | scratch) - set(decided))
    if missing:
        raise PlanError(f"these blocks have no decision: {', '.join(missing)}")
    twice = _duplicates(decided)
    if twice:
        raise PlanError(f"these blocks have more than one decision: {', '.join(twice)}")
    for block in plan.blocks:
        if block.block_id in scratch and block.decision in (Decision.use_whole, Decision.use_part):
            raise PlanError(f"block {block.block_id!r} is on the Build from Scratch list: build it new or leave it out")
        if block.block_id in pulled and block.decision is Decision.build_new:
            raise PlanError(f"block {block.block_id!r} was pulled from the Store: use it, use part of it, or leave it out")


def check_plan(plan: WorkPlan, order: ArchitectOrder, collection: Collection) -> None:
    _check_files(plan)
    _check_capabilities(plan, order)
    _check_blocks(plan, collection)


def plan_messages(brief: str, collection: Collection) -> Messages:
    """The Writer's kernel: its teaching and the pulled blocks' own specs from
    the Store (system), then the build brief (user)."""
    specs = "\n".join(
        f"{bid}:\n{json.dumps(entry['block'], indent=2, sort_keys=True)}"
        for bid, entry in sorted(collection.pulled.items())
    ) or "(no block was pulled from the Store)"
    system = _TEACHING + f"\nBLOCK SPECS (from the Store):\n{specs}\n"
    return [{"role": "system", "content": system}, {"role": "user", "content": brief}]


def draft_plan(brief: str, order: ArchitectOrder, collection: Collection, llm: LlmCall | None) -> WorkPlan:
    if llm is None:
        raise WriterUnavailable("no Writer LLM is configured; nothing was planned")
    messages = plan_messages(brief, collection)
    failed = 0
    while True:
        raw = llm(messages)
        try:
            plan = parse_plan(raw)
            check_plan(plan, order, collection)
        except PlanError as err:
            failed += 1
            if failed > MAX_RETRIES:
                raise PlanRefused(failed, err) from err
            reply = raw if isinstance(raw, str) else json.dumps(raw)
            messages = messages + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": f"Your plan was returned: {err}. Send the whole plan again, corrected."},
            ]
            continue
        return plan


def render_plan(plan: WorkPlan) -> str:
    def rows(items: List[str]) -> List[str]:
        return items or ["- (none)"]

    lines = ["# WORK PLAN", "", "## File manifest"]
    lines += rows([f"- `{f.path}`: {f.purpose}" for f in plan.files])
    lines += ["", "## Route map"]
    lines += rows([f"- `{r.key()}`: {r.purpose}" for r in plan.routes])
    lines += ["", "## Capability mapping"]
    for cap in plan.capabilities:
        lines.append(f"### {cap.capability_id}")
        lines.append(f"Files: {', '.join(cap.files) or '(none)'}")
        lines.append(f"Routes: {', '.join(cap.routes) or '(none)'}")
        lines.append(cap.approach)
        lines.append("")
    lines += ["## Block execution"]
    lines += rows([f"- {b.block_id}: {b.decision.value}. {b.how}" for b in plan.blocks])
    return "\n".join(lines) + "\n"


def write_plan(workspace: Path, plan: WorkPlan) -> Path:
    root = Path(workspace)
    (root / PLAN_JSON_RELPATH).parent.mkdir(parents=True, exist_ok=True)
    (root / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (root / PLAN_RELPATH).write_text(render_plan(plan), encoding="utf-8")
    return root / PLAN_RELPATH

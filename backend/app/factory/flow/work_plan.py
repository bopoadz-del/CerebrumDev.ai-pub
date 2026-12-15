"""Step 4, the Writer's work plan: no production code yet.

The Writer LLM reads ``docs/BUILD_BRIEF.md`` and the full specs of the blocks
the Collector pulled (from the Store's own ``block.json``), and returns a JSON
plan: a file manifest, a route map, a capability mapping and the block
execution. The Writer decides what to use and how; the blocks reach it as
suggestions only. Code checks the plan against the order and the collection;
a plan that fails a check goes back to the Writer with the reason, and a reply
that cannot be read (no JSON object, or cut at the length limit) is asked for
again. The two share one limit of ``MAX_RETRIES`` re-asks; then the run stops
with ``PlanRefused``, or the reply's own ``NoJsonObject``. The plan is written to
``docs/WORK_PLAN.json`` and rendered to ``docs/WORK_PLAN.md``.
"""

from __future__ import annotations

import json
from collections import Counter
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from app.factory.flow.architect_draft import MAX_RETRIES, LlmCall, Messages
from app.factory.flow.architect_order import ArchitectOrder, Usage, load_order
from app.factory.flow.brief_compiler import BRIEF_RELPATH, level_kernel_lines
from app.factory.flow.collector import VENDOR_RELPATH, Collection, block_uses, load_collection
from app.factory.flow.llm import NoJsonObject
from app.factory.flow.paths import inside_root

PLAN_JSON_RELPATH = Path("docs") / "WORK_PLAN.json"
PLAN_RELPATH = Path("docs") / "WORK_PLAN.md"
SCRATCH_DIR = "scratch_blocks"

_TEACHING = """You are the Writer of a software Factory. Before any code is \
written you plan the build. Write no production code in the plan.

Your own rules:
1. No hardwiring, no stubs, no placeholders. Every file you plan does its job \
for real. If a piece depends on something that is not there yet, say so in \
its purpose; never plan an empty piece.
2. The blocks in the brief are suggestions. You decide, per block, whether \
you use it whole, use part of it, or do not use it. A block on the Build from \
Scratch list named by a block id does not exist yet: you build it new or \
leave it out. A Build from Scratch line named by a capability is not a block: \
it is ordinary product code mapped under that capability, with no block \
decision and no block.json. A block the brief marks "Usage: none" was not \
pulled: give it no line in "blocks".

Return ONLY a JSON object with this shape:
{
  "files": [{"path": "<relative path>", "purpose": "<what the file does>"}],
  "routes": [{"method": "GET | POST | PUT | PATCH | DELETE", "path": "/...",
              "file": "<the path from files that serves it>",
              "purpose": "<what it serves>",
              "request": ["<each field name the route takes>"],
              "reply": ["<each field name the route answers with>"],
              "required": ["<each request field the route refuses the call without>"],
              "fixed_set": {"<a request field>": ["<each value it accepts>"]}}],
  "capabilities": [{"capability_id": "<an id from the brief>",
                    "files": ["<paths from files>"],
                    "routes": ["<METHOD /path from routes>"],
                    "approach": "<how the files and routes deliver it>"}],
  "blocks": [{"block_id": "<a pulled or Build from Scratch block>",
              "decision": "use_whole | use_part | not_used | build_new",
              "how": "<how it is called or built, or why it is not used>",
              "adapter": "<path from files that adapts a used block> | null"}],
  "readiness": {"<an item from READINESS ITEMS>": "<the path from files, or the METHOD /path from routes, that provides it>"}
}
A block you build new ships scratch_blocks/<block id>/block.json in the Store's \
block.json form (inputs, outputs, reads, writes, never, acceptance); list it \
in "files". Plan no other file under scratch_blocks/.
A used block stays as the Store gave it, in its own folder; any adapter lives \
outside that folder. Only a block you use whole or in part may name an adapter.
Map every capability in the brief exactly once. Give every pulled block and \
every Build from Scratch block (a line named by a block id) exactly one \
decision.
For each route, give its request fields and its reply fields by name: the \
probes and the code are both written to the names the plan gives. In \
"required" name the request fields the route refuses the call without; in \
"fixed_set" give, for each request field that takes a closed set of values, \
the exact values it accepts. Every name in "required" or "fixed_set" must be \
one of that route's "request" fields; leave a route's mark empty when it has \
none.
The input checks read these marks: the missing-field check leaves out each \
"required" field one at a time and the route must refuse the call; the \
fixed-set check sends each "fixed_set" field a value outside its set and the \
route must refuse that too. A route that marks neither is not input-checked, \
so mark every field the route truly refuses the call without, and every field \
that takes only a closed set of values.
Plan the files the brief's Environment readiness list needs: the product \
ships with all of it. In "readiness" give, for each item under READINESS \
ITEMS that your product has, what in your own plan provides it: for a file \
item a path from "files", for a route item a METHOD /path from "routes", for \
a routes item a list of them. An item with nothing planned for it, or one \
that points at a file or route your plan does not have, blocks the plan at \
review. Leave out an item your product does not have.

HOW THIS PLAN PASS RUNS. You write only the plan now; no production code is \
written in this pass. The plan is reviewed before any code. Round 1 of the \
review always returns feedback; you send the whole plan again, revised, once; \
round 2 either approves it or blocks the build. No code is written until the \
plan is approved. Plan every piece to do its real job: no placeholder, no \
stub, no "later", and no rule keyed on one name, one product or one project.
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
    file: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    request: List[str] = Field(default_factory=list)
    reply: List[str] = Field(default_factory=list)
    # Two marks, each naming request fields: ``required`` are the request
    # fields the route refuses the call without; ``fixed_set`` maps a request
    # field to the closed set of values it accepts. A field may be in both.
    # Every name in either mark is one of ``request``; ``check_plan`` refuses
    # a plan that marks a field the route does not take.
    required: List[str] = Field(default_factory=list)
    fixed_set: Dict[str, List[str]] = Field(default_factory=dict)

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
    adapter: Optional[str] = None


class WorkPlan(_Strict):
    files: List[PlannedFile]
    routes: List[PlannedRoute] = Field(default_factory=list)
    capabilities: List[CapabilityPlan]
    blocks: List[BlockPlan] = Field(default_factory=list)
    # Each close-declaration item the plan provides, mapped to what provides
    # it: a path from ``files``, a route key from ``routes``, or a list of
    # route keys (which kind each item takes is the level kernel's own data).
    # The plan gate (step 5) refuses a plan when a level check that applies
    # needs a file or route item this map does not provide.
    readiness: Dict[str, Union[str, List[str]]] = Field(default_factory=dict)

    _reasks: Tuple[Tuple[int, str], ...] = PrivateAttr(default=())

    @property
    def reasks(self) -> Tuple[Tuple[int, str], ...]:
        """The re-asks it took to get this plan: (number, what was wrong)."""
        return self._reasks


# Told of each re-ask: which one it is and what was wrong with the last reply.
OnReask = Callable[[int, str], None]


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


def _check_files(plan: WorkPlan) -> Iterator[str]:
    paths = [f.path for f in plan.files]
    twice = _duplicates(paths)
    if twice:
        yield f"these files are planned more than once: {', '.join(twice)}"
    outside = [p for p in paths if not inside_root(p)]
    if outside:
        yield f"these paths leave the product folder: {', '.join(outside)}"


def _check_capabilities(plan: WorkPlan, order: ArchitectOrder) -> Iterator[str]:
    wanted = [c.id for c in order.capabilities]
    mapped = [c.capability_id for c in plan.capabilities]
    unknown = sorted(set(mapped) - set(wanted))
    if unknown:
        yield f"these capabilities are not in the brief: {', '.join(unknown)}"
    missing = [c for c in wanted if c not in mapped]
    if missing:
        yield f"these capabilities are not mapped: {', '.join(missing)}"
    twice = _duplicates(mapped)
    if twice:
        yield f"these capabilities are mapped more than once: {', '.join(twice)}"
    files = {f.path for f in plan.files}
    routes = {r.key() for r in plan.routes}
    unserved = [f"{r.key()} -> {r.file}" for r in plan.routes if r.file not in files]
    if unserved:
        yield f"these routes are served by a file the manifest does not hold: {', '.join(unserved)}"
    twice = _duplicates([r.key() for r in plan.routes])
    if twice:
        yield f"these routes are planned more than once: {', '.join(twice)}"
    for cap in plan.capabilities:
        stray = [p for p in cap.files if p not in files] + [r for r in cap.routes if r not in routes]
        if stray:
            yield (
                f"capability {cap.capability_id!r} names what the file manifest and route map "
                f"do not hold: {', '.join(stray)}"
            )


def _listed(ids: set) -> str:
    return ", ".join(sorted(ids)) or "none"


def unknown_blocks_reason(unknown: List[str], order: ArchitectOrder, collection: Collection) -> str:
    """The return for block lines on ids that are neither pulled nor listed to
    build: what each id is, read from the order (a capability's own Scratch
    line, or a block the brief marks none), and the ids a block line is
    accepted for."""
    pulled, scratch = set(collection.pulled), set(collection.from_scratch)
    capabilities = {c.id for c in order.capabilities}
    marked_none = {u.block_id for u in block_uses(order) if u.usage is Usage.none}
    by_capability = [i for i in unknown if i in capabilities]
    by_none = [i for i in unknown if i in marked_none and i not in capabilities]
    parts = [f"these blocks were neither pulled nor listed to build: {', '.join(unknown)}"]
    if by_capability:
        parts.append(
            f"{', '.join(by_capability)}: a Build from Scratch line named by a capability is product code "
            f'under that capability, not a block; plan its files and routes there and give it no line in "blocks"'
        )
    if by_none:
        parts.append(
            f'{", ".join(by_none)}: the brief marks it "Usage: none", so it was not pulled; '
            f'give it no line in "blocks"'
        )
    parts.append(
        f'"blocks" takes a line only for a pulled block ({_listed(pulled)}) or a Build from Scratch '
        f"line named by a block id ({_listed(scratch)})"
    )
    return ". ".join(parts)


def _check_blocks(plan: WorkPlan, collection: Collection, order: ArchitectOrder) -> Iterator[str]:
    pulled, scratch = set(collection.pulled), set(collection.from_scratch)
    decided = [b.block_id for b in plan.blocks]
    unknown = sorted(set(decided) - pulled - scratch)
    if unknown:
        yield unknown_blocks_reason(unknown, order, collection)
    missing = sorted((pulled | scratch) - set(decided))
    if missing:
        yield f"these blocks have no decision: {', '.join(missing)}"
    twice = _duplicates(decided)
    if twice:
        yield f"these blocks have more than one decision: {', '.join(twice)}"
    for block in plan.blocks:
        if block.block_id in scratch and block.decision in (Decision.use_whole, Decision.use_part):
            yield f"block {block.block_id!r} is on the Build from Scratch list: build it new or leave it out"
        if block.block_id in pulled and block.decision is Decision.build_new:
            yield f"block {block.block_id!r} was pulled from the Store: use it, use part of it, or leave it out"
        yield from _check_adapter(plan, block)
        yield from _check_scratch_manifest(plan, block)
    yield from _check_no_invented_scratch(plan)


def scratch_manifest_path(block_id: str) -> str:
    return f"{SCRATCH_DIR}/{block_id}/block.json"


def _check_scratch_manifest(plan: WorkPlan, block: BlockPlan) -> Iterator[str]:
    if block.decision is not Decision.build_new:
        return
    wanted = scratch_manifest_path(block.block_id)
    if wanted not in {f.path for f in plan.files}:
        yield f"block {block.block_id!r} is built new but the file manifest does not list {wanted}"


def _scratch_owner(path: str) -> Optional[str]:
    """The block folder a path sits in under scratch_blocks/, "" for a path
    directly under it, or None when the path is not under scratch_blocks/."""
    parts = PurePosixPath(path.replace("\\", "/")).parts
    if not parts or parts[0] != SCRATCH_DIR:
        return None
    return parts[1] if len(parts) > 2 else ""


def _check_no_invented_scratch(plan: WorkPlan) -> Iterator[str]:
    """Only a block the plan builds new owns a folder under scratch_blocks/.
    A capability with no block is product code, so a block file for anything
    else is an invented block."""
    built = {b.block_id for b in plan.blocks if b.decision is Decision.build_new}
    invented = [f.path for f in plan.files if _scratch_owner(f.path) not in (None, *built)]
    if invented:
        yield f"these files sit under {SCRATCH_DIR}/ but no block is built new there: {', '.join(invented)}"


def _check_adapter(plan: WorkPlan, block: BlockPlan) -> Iterator[str]:
    if block.adapter is None:
        return
    if block.decision not in (Decision.use_whole, Decision.use_part):
        yield f"block {block.block_id!r} names an adapter but is not used"
    if block.adapter not in {f.path for f in plan.files}:
        yield f"block {block.block_id!r} names adapter {block.adapter} that the file manifest does not hold"
    folder = (VENDOR_RELPATH / block.block_id).as_posix()
    if block.adapter == folder or block.adapter.startswith(folder + "/"):
        yield f"block {block.block_id!r}'s adapter sits inside its block folder {folder}: put it outside"


def _check_routes(plan: WorkPlan) -> Iterator[str]:
    """Each route's two marks name only fields the route takes, with no empty
    fixed set and no repeat."""
    for route in plan.routes:
        fields = set(route.request)
        unknown = [name for name in route.required if name not in fields]
        if unknown:
            yield (
                f"route {route.key()!r} marks required field(s) the route does not take: "
                f"{', '.join(unknown)} (its request fields are {', '.join(route.request) or 'none'})"
            )
        twice = _duplicates(route.required)
        if twice:
            yield f"route {route.key()!r} marks a required field more than once: {', '.join(twice)}"
        for name, values in route.fixed_set.items():
            if name not in fields:
                yield (
                    f"route {route.key()!r} gives a fixed set for {name!r}, which the route does not take "
                    f"(its request fields are {', '.join(route.request) or 'none'})"
                )
            if not values:
                yield f"route {route.key()!r} gives an empty fixed set for {name!r}: list the values it accepts"
            repeated = _duplicates(values)
            if repeated:
                yield f"route {route.key()!r} repeats a value in the fixed set for {name!r}: {', '.join(repeated)}"


def readiness_faults(plan: WorkPlan) -> Iterator[str]:
    """Each readiness item is one the level kernel knows as a file or a route,
    and what it is mapped to is in this plan's own files or routes. Which
    items a level needs is the plan gate's count at step 5."""
    from app.factory.flow import level_checks  # level_checks reads this module's plan model

    declares = level_checks.load_declares()
    paths = {f.path for f in plan.files}
    keys = {r.key() for r in plan.routes}
    for item, provider in plan.readiness.items():
        declared = declares.get(item)
        if declared is None:
            yield f"readiness names {item!r}, which is not an item of the close declaration"
        elif declared.kind == "value":
            yield f"readiness names {item!r}, which is a value given when the product is closed: leave it out"
        elif declared.kind == "routes":
            if not isinstance(provider, list):
                yield f"readiness gives {item!r} one route: it takes a list of METHOD /path from routes"
            else:
                absent = [key for key in provider if key not in keys]
                if absent:
                    yield f"readiness gives {item!r} route(s) that are not in routes: {', '.join(absent)}"
        elif isinstance(provider, list):
            yield f"readiness gives {item!r} a list: it takes one {declared.kind}"
        elif declared.kind == "file" and provider not in paths:
            yield f"readiness gives {item!r} the file {provider!r}, which is not in files"
        elif declared.kind == "route" and provider not in keys:
            yield f"readiness gives {item!r} the route {provider!r}, which is not in routes"


def readiness_item_lines(level_id: str) -> List[str]:
    """The items a plan at *level_id* may have to provide, from the level
    kernel: each by its name, what kind of thing provides it and what it is.
    Nothing about the product is known yet, so every check of the level and
    the levels below it is read."""
    from app.factory.flow import level_checks  # level_checks reads this module's plan model

    lines = ["READINESS ITEMS (name each one your product has in \"readiness\", with what provides it):"]
    for name, declared in level_checks.plan_items(level_id, frozenset(level_checks.Fact)):
        lines.append(f"- {name} ({declared.kind}): {declared.what}")
    return lines


def numbered(faults: List[str]) -> str:
    """Every fault in one return: ``1) ... 2) ...``."""
    return " ".join(f"{n}) {fault}" for n, fault in enumerate(faults, 1))


def check_plan(plan: WorkPlan, order: ArchitectOrder, collection: Collection) -> None:
    """Run every check; the plan comes back once with every fault found, numbered."""
    faults = [
        *_check_files(plan),
        *_check_routes(plan),
        *readiness_faults(plan),
        *_check_capabilities(plan, order),
        *_check_blocks(plan, collection, order),
    ]
    if faults:
        raise PlanError(numbered(faults))


def plan_messages(brief: str, collection: Collection, level_id: str) -> Messages:
    """The Writer's kernel: its teaching, what the product must meet at
    *level_id* and every level below it (the level kernel, so the plan is
    drawn knowing it) and the pulled blocks' own specs from the Store
    (system), then the build brief (user)."""
    specs = "\n".join(
        f"{bid}:\n{json.dumps(entry['block'], indent=2, sort_keys=True)}"
        for bid, entry in sorted(collection.pulled.items())
    ) or "(no block was pulled from the Store)"
    kernel = "\n".join(level_kernel_lines(level_id))
    items = "\n".join(readiness_item_lines(level_id))
    system = _TEACHING + f"\n{kernel}\n\n{items}\n\nBLOCK SPECS (from the Store):\n{specs}\n"
    return [{"role": "system", "content": system}, {"role": "user", "content": brief}]


def draft_plan(
    brief: str,
    order: ArchitectOrder,
    collection: Collection,
    llm: LlmCall | None,
    on_reask: Optional[OnReask] = None,
) -> WorkPlan:
    if llm is None:
        raise WriterUnavailable("no Writer LLM is configured; nothing was planned")
    return _kept_plan_loop(plan_messages(brief, collection, order.level), order, collection, llm, on_reask)


def _kept_plan_loop(
    messages: Messages,
    order: ArchitectOrder,
    collection: Collection,
    llm: LlmCall,
    on_reask: Optional[OnReask],
) -> WorkPlan:
    """``_plan_loop`` with every re-ask kept here: on the plan it returns
    (``plan.reasks``) or on the error it raises (``err.reasks``). ``on_reask``
    is also told of each one as it happens."""
    asked: List[Tuple[int, str]] = []

    def keep(number: int, reason: str) -> None:
        asked.append((number, reason))
        if on_reask is not None:
            on_reask(number, reason)

    try:
        plan = _plan_loop(messages, order, collection, llm, keep)
    except Exception as err:
        setattr(err, "reasks", tuple(asked))
        raise
    plan._reasks = tuple(asked)
    return plan


def _plan_loop(
    messages: Messages,
    order: ArchitectOrder,
    collection: Collection,
    llm: LlmCall,
    on_reask: OnReask,
) -> WorkPlan:
    failed = 0
    while True:
        try:
            raw = llm(messages)
            plan = parse_plan(raw)
            check_plan(plan, order, collection)
        except NoJsonObject as err:
            failed += 1
            if failed > MAX_RETRIES:
                raise
            on_reask(failed, str(err))
            ask = f"Your reply could not be read: {err}. Send the whole plan again as one JSON object."
            messages = messages + [{"role": "user", "content": ask}]
            continue
        except PlanError as err:
            failed += 1
            if failed > MAX_RETRIES:
                raise PlanRefused(failed, err) from err
            on_reask(failed, str(err))
            reply = raw if isinstance(raw, str) else json.dumps(raw)
            messages = messages + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": f"Your plan was returned: {err}. Send the whole plan again, corrected."},
            ]
            continue
        return plan


_USAGE = {Decision.use_whole: "whole", Decision.use_part: "partial", Decision.not_used: "none"}


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _ticked(items: List[str]) -> str:
    return ", ".join(f"`{item}`" for item in items) or "none"


def _fields(route: PlannedRoute) -> str:
    """The route's request and reply field names as the plan gives them, then
    its two marks; a side or mark the plan names none for is left off the line."""
    named = [("Request fields", route.request), ("Reply fields", route.reply)]
    out = "".join(f" {label}: {', '.join(_one_line(n) for n in names)}." for label, names in named if names)
    if route.required:
        out += f" Required: {', '.join(_one_line(n) for n in route.required)}."
    for name, values in route.fixed_set.items():
        out += f" Fixed set {_one_line(name)}: {', '.join(_one_line(v) for v in values)}."
    return out


def render_plan(plan: WorkPlan, order: ArchitectOrder) -> str:
    """WORK_PLAN.md in the form step 5 reads: one line per file, route,
    capability and block, each naming the capability ids it serves."""
    by_file: Dict[str, List[str]] = {}
    by_route: Dict[str, List[str]] = {}
    for cap in plan.capabilities:
        for path in cap.files:
            by_file.setdefault(path, []).append(cap.capability_id)
        for key in cap.routes:
            by_route.setdefault(key, []).append(cap.capability_id)
    asked_by: Dict[str, List[str]] = {}
    for ocap in order.capabilities:
        for block in ocap.blocks:
            asked_by.setdefault(block.block_id, []).append(ocap.id)

    def rows(items: List[str]) -> List[str]:
        return items or ["- (none)"]

    def caps(ids: List[str]) -> str:
        return ", ".join(ids) or "none"

    lines = ["# WORK PLAN", "", "## File manifest"]
    lines += rows([
        f"- `{f.path}`: {_one_line(f.purpose)}. Capability: {caps(by_file.get(f.path, []))}" for f in plan.files
    ])
    lines += ["", "## Route map"]
    lines += rows([
        f"- `{r.key()}` -> `{r.file}`: {_one_line(r.purpose)}.{_fields(r)} Capability: {caps(by_route.get(r.key(), []))}"
        for r in plan.routes
    ])
    lines += ["", "## Capability mapping"]
    lines += rows([
        f"- {c.capability_id}: {_one_line(c.approach)}. Files: {_ticked(c.files)}. Routes: {_ticked(c.routes)}"
        for c in plan.capabilities
    ])
    lines += ["", "## Block execution"]
    blocks = []
    for b in plan.blocks:
        if b.decision is Decision.build_new:
            blocks.append(
                f"- Scratch: {b.block_id}. Capability: {caps(asked_by.get(b.block_id, []))}. Plan: {_one_line(b.how)}"
            )
        else:
            adapter = f"`{b.adapter}`" if b.adapter else "none"
            blocks.append(
                f"- Block: {b.block_id}. Usage: {_USAGE[b.decision]}. Plan: {_one_line(b.how)}. Adapter: {adapter}"
            )
    lines += rows(blocks)
    lines += ["", "## Readiness"]
    lines += rows([
        f"- `{_one_line(item)}`: " + ", ".join(f"`{_one_line(p)}`" for p in (provider if isinstance(provider, list) else [provider]))
        for item, provider in plan.readiness.items()
    ])
    return "\n".join(lines) + "\n"


def write_plan(workspace: Path, plan: WorkPlan, order: ArchitectOrder) -> Path:
    root = Path(workspace)
    (root / PLAN_JSON_RELPATH).parent.mkdir(parents=True, exist_ok=True)
    (root / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (root / PLAN_RELPATH).write_text(render_plan(plan, order), encoding="utf-8")
    return root / PLAN_RELPATH


# ---- revise: the Writer redoes its plan after a plan-review round ----------


class PlanMissing(RuntimeError):
    """Step 4 has not written a plan; there is nothing to revise."""


class FeedbackEmpty(ValueError):
    """The review feedback is empty; nothing to revise against."""


def revise_plan(
    workspace: Path,
    feedback: str,
    llm: LlmCall | None,
    on_reask: Optional[OnReask] = None,
) -> WorkPlan:
    """Send the Writer its last plan and the reviewer's feedback; the revised
    plan passes the same checks (at most ``MAX_RETRIES`` returns) and replaces
    ``docs/WORK_PLAN.json`` and ``docs/WORK_PLAN.md``. Nothing is written when
    the revision is refused."""
    if not isinstance(feedback, str) or not feedback.strip():
        raise FeedbackEmpty("the plan review sent no feedback; nothing was revised")
    if llm is None:
        raise WriterUnavailable("no Writer LLM is configured; nothing was revised")
    root = Path(workspace)
    brief_file = root / BRIEF_RELPATH
    if not brief_file.is_file():
        raise BriefMissing(f"step 3 has not written {BRIEF_RELPATH}; the Writer cannot revise")
    plan_file = root / PLAN_JSON_RELPATH
    if not plan_file.is_file():
        raise PlanMissing(f"step 4 has not written {PLAN_JSON_RELPATH}; there is no plan to revise")
    previous = parse_plan(plan_file.read_text(encoding="utf-8"))
    order, collection = load_order(root), load_collection(root)
    messages = plan_messages(brief_file.read_text(encoding="utf-8"), collection, order.level) + [
        {"role": "assistant", "content": previous.model_dump_json()},
        {
            "role": "user",
            "content": f"A plan review returned your plan with this feedback: {feedback.strip()}\n"
            "Send the whole plan again, revised.",
        },
    ]
    plan = _kept_plan_loop(messages, order, collection, llm, on_reask)
    write_plan(root, plan, order)
    return plan

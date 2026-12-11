"""Step 4, the Writer's work plan: ``docs/WORK_PLAN.md`` read into a typed record.

The plan is the Writer's own: it decides what to build, which fetched block
it uses and how. This module never judges a plan. It reads the four sections
the locked spec names (file manifest, route map, capability mapping, block
execution) and checks facts the review and the gate rely on:

* every section is there; the file manifest and the capability mapping are
  not empty;
* every capability of this build is mapped, and nothing outside the build is;
* every file a capability maps to is in the file manifest;
* every block the manifest fetched has a row saying how it is used
  (``whole | partial | none``), and no row names a block that was not fetched;
* no planned file sits inside a fetched block's folder (3a.5 and 6.11: a
  fetched block is never modified; ``partial`` means wrapping it in the
  Writer's own code) and no path leaves the product's root.

What the plan means, and whether it solves what the user asked, is the
Architect LLM's review (``plan_review``), never this code's.

Row forms, one per bullet line under each ``## <section>`` heading:

* ``## File manifest``      ``- <relative path>: <purpose>``
* ``## Route map``          ``- <route>: <capability_id>``
* ``## Capability mapping`` ``- <capability_id>: <path>, <path>, ...``
* ``## Block execution``    ``- <block_id>: <whole|partial|none>. <how>``
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Sequence, Tuple

from app.factory.build.build_manifest import BuildManifest

WORK_PLAN_RELPATH = Path("docs") / "WORK_PLAN.md"

SECTION_FILES = "File manifest"
SECTION_ROUTES = "Route map"
SECTION_CAPABILITIES = "Capability mapping"
SECTION_BLOCKS = "Block execution"
SECTIONS = (SECTION_FILES, SECTION_ROUTES, SECTION_CAPABILITIES, SECTION_BLOCKS)

USAGES = ("whole", "partial", "none")

#: Where a fetched block's bytes live in the product (6.11); never planned into.
VENDOR_BLOCKS = PurePosixPath("vendor") / "blocks"

_HEADING = re.compile(r"^##\s+(?P<title>.+?)\s*$")
_BULLET = re.compile(r"^\s*[-*]\s+(?P<body>.+?)\s*$")


class WorkPlanError(ValueError):
    """A work plan that cannot be reviewed; the message names the fault."""


@dataclass(frozen=True)
class PlannedFile:
    path: str
    purpose: str


@dataclass(frozen=True)
class Route:
    route: str
    capability_id: str


@dataclass(frozen=True)
class CapabilityMapping:
    capability_id: str
    files: Tuple[str, ...]


@dataclass(frozen=True)
class BlockExecution:
    block_id: str
    usage: str
    how: str


@dataclass(frozen=True)
class WorkPlan:
    files: Tuple[PlannedFile, ...]
    routes: Tuple[Route, ...]
    capabilities: Tuple[CapabilityMapping, ...]
    blocks: Tuple[BlockExecution, ...]


def _sections(text: str) -> Dict[str, List[Tuple[int, str]]]:
    found: Dict[str, List[Tuple[int, str]]] = {}
    current: str | None = None
    for lineno, line in enumerate(text.splitlines(), start=1):
        heading = _HEADING.match(line)
        if heading:
            title = heading.group("title")
            matched = next((s for s in SECTIONS if s.lower() == title.lower()), None)
            if matched is not None and matched in found:
                raise WorkPlanError(f"line {lineno}: section '## {matched}' appears twice")
            current = matched
            if matched is not None:
                found[matched] = []
            continue
        bullet = _BULLET.match(line)
        if current is not None and bullet:
            found[current].append((lineno, bullet.group("body")))
    missing = [s for s in SECTIONS if s not in found]
    if missing:
        raise WorkPlanError("missing section(s): " + ", ".join(f"'## {s}'" for s in missing))
    return found


def _split(body: str, lineno: int, form: str) -> Tuple[str, str]:
    head, sep, tail = body.partition(":")
    head, tail = head.strip().strip("`"), tail.strip()
    if not sep or not head or not tail:
        raise WorkPlanError(f"line {lineno}: expected '{form}', got {body!r}")
    return head, tail


def _safe_path(raw: str, lineno: int) -> str:
    path = PurePosixPath(raw.strip().strip("`").replace("\\", "/"))
    if not str(path) or path.is_absolute() or ".." in path.parts or str(path) == ".":
        raise WorkPlanError(f"line {lineno}: {raw!r} is not a path inside the product")
    if path.parts[: len(VENDOR_BLOCKS.parts)] == VENDOR_BLOCKS.parts:
        raise WorkPlanError(
            f"line {lineno}: {raw!r} is inside a fetched block's folder; "
            "a fetched block is never modified (wrap it in your own code)"
        )
    return str(path)


def parse_work_plan(text: str) -> WorkPlan:
    """Read WORK_PLAN.md into its four sections; refuse a plan that is not whole."""
    if not isinstance(text, str) or not text.strip():
        raise WorkPlanError("the work plan is empty")
    sections = _sections(text)

    files: List[PlannedFile] = []
    seen_files: set[str] = set()
    for lineno, body in sections[SECTION_FILES]:
        raw_path, purpose = _split(body, lineno, "<path>: <purpose>")
        path = _safe_path(raw_path, lineno)
        if path in seen_files:
            raise WorkPlanError(f"line {lineno}: file {path!r} is listed twice")
        seen_files.add(path)
        files.append(PlannedFile(path, purpose))

    routes = [
        Route(*_split(body, lineno, "<route>: <capability_id>"))
        for lineno, body in sections[SECTION_ROUTES]
    ]

    capabilities: List[CapabilityMapping] = []
    seen_caps: set[str] = set()
    for lineno, body in sections[SECTION_CAPABILITIES]:
        cap_id, tail = _split(body, lineno, "<capability_id>: <path>, <path>")
        if cap_id in seen_caps:
            raise WorkPlanError(f"line {lineno}: capability {cap_id!r} is mapped twice")
        seen_caps.add(cap_id)
        mapped = tuple(_safe_path(p, lineno) for p in tail.split(",") if p.strip())
        if not mapped:
            raise WorkPlanError(f"line {lineno}: capability {cap_id!r} maps to no file")
        capabilities.append(CapabilityMapping(cap_id, mapped))

    blocks: List[BlockExecution] = []
    seen_blocks: set[str] = set()
    for lineno, body in sections[SECTION_BLOCKS]:
        block_id, tail = _split(body, lineno, "<block_id>: <whole|partial|none>. <how>")
        usage, _, how = tail.partition(".")
        usage = usage.strip().lower()
        if usage not in USAGES:
            raise WorkPlanError(
                f"line {lineno}: block {block_id!r} usage {usage!r} is not one of {', '.join(USAGES)}"
            )
        if block_id in seen_blocks:
            raise WorkPlanError(f"line {lineno}: block {block_id!r} has two rows")
        seen_blocks.add(block_id)
        blocks.append(BlockExecution(block_id, usage, how.strip()))

    if not files:
        raise WorkPlanError(f"'## {SECTION_FILES}' lists no file")
    if not capabilities:
        raise WorkPlanError(f"'## {SECTION_CAPABILITIES}' maps no capability")
    return WorkPlan(tuple(files), tuple(routes), tuple(capabilities), tuple(blocks))


def capability_ids_of(manifest: BuildManifest) -> Tuple[str, ...]:
    """Every capability this build carries, fetched or built from scratch, in manifest order."""
    ids: List[str] = []
    for cap_id in [row.capability_id for row in manifest.fetched] + [
        row.capability_id for row in manifest.build_from_scratch
    ]:
        if cap_id and cap_id not in ids:
            ids.append(cap_id)
    return tuple(ids)


def check_against_manifest(plan: WorkPlan, manifest: BuildManifest) -> None:
    """Facts a plan must agree with before review: coverage of the build, nothing outside it."""
    build_caps = capability_ids_of(manifest)
    planned_caps = [c.capability_id for c in plan.capabilities]
    faults: List[str] = []
    unmapped = [c for c in build_caps if c not in planned_caps]
    if unmapped:
        faults.append("capabilities not mapped: " + ", ".join(unmapped))
    foreign = [c for c in planned_caps if c not in build_caps]
    if foreign:
        faults.append("capabilities not in this build: " + ", ".join(foreign))
    listed = {f.path for f in plan.files}
    for mapping in plan.capabilities:
        absent = [p for p in mapping.files if p not in listed]
        if absent:
            faults.append(
                f"capability {mapping.capability_id!r} maps to files not in the file manifest: "
                + ", ".join(absent)
            )
    unrouted = sorted({r.capability_id for r in plan.routes} - set(build_caps))
    if unrouted:
        faults.append("routes name capabilities not in this build: " + ", ".join(unrouted))
    fetched = _unique(row.block_id for row in manifest.fetched)
    executed = [b.block_id for b in plan.blocks]
    silent = [b for b in fetched if b not in executed]
    if silent:
        faults.append("fetched blocks with no execution row: " + ", ".join(silent))
    unknown = [b for b in executed if b not in fetched]
    if unknown:
        faults.append("execution rows for blocks not fetched: " + ", ".join(unknown))
    if faults:
        raise WorkPlanError("; ".join(faults))


def _unique(values: Iterable[str]) -> Sequence[str]:
    out: List[str] = []
    for value in values:
        if value not in out:
            out.append(value)
    return out


def load_work_plan(root: Path, manifest: BuildManifest) -> WorkPlan:
    """Read ``docs/WORK_PLAN.md`` under ``root`` and check it against the build's manifest."""
    path = Path(root) / WORK_PLAN_RELPATH
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise WorkPlanError(f"no work plan at {WORK_PLAN_RELPATH.as_posix()}") from exc
    plan = parse_work_plan(text)
    check_against_manifest(plan, manifest)
    return plan

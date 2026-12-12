"""Step 7 facts, derived from the real files at the product root.

Nothing here is declared by a caller. The level comes from
``docs/ARCHITECT_ORDER.json`` (``architect_order.load_order``), the hashes are
of the bytes of ``docs/WORK_PLAN.md`` and ``docs/BUILD_BRIEF.md``, the
manifest is the ``files`` list of ``docs/WORK_PLAN.json`` (the file manifest of
the work plan), and a file is missing when it is not a file on disk. Every
piece built from scratch must ship ``scratch_blocks/<name>/block.json``; it
counts as missing when that file is not on disk, whether or not the plan
listed it. The scratch names come from typed files, never from the brief's
prose: each block a capability uses (whole or partial) that the Collector put
on ``from_scratch`` in ``docs/BLOCKS_COLLECTED.json``, and each capability
of ``docs/ARCHITECT_ORDER.json`` that uses no block at all (named by its id).
That is the rule the brief compiler writes its Build from Scratch list by.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.factory.flow.architect_order import ArchitectOrder, Usage, load_order

PLAN_MD_RELPATH = "docs/WORK_PLAN.md"
PLAN_JSON_RELPATH = "docs/WORK_PLAN.json"
BRIEF_RELPATH = "docs/BUILD_BRIEF.md"
COLLECTED_RELPATH = "docs/BLOCKS_COLLECTED.json"
SCRATCH_DIR = "scratch_blocks"
SCRATCH_FILE = "block.json"


class FactsError(ValueError):
    """A file the facts come from is missing or unreadable."""


class RootFacts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    level: str
    work_plan_sha256: str
    build_brief_sha256: str
    manifest: list[str]
    files_written: list[str]
    manifest_missing: list[str]


def _read(root: Path, rel: str) -> bytes:
    path = root / rel
    if not path.is_file():
        raise FactsError(f"{rel} is not in the product root {root}")
    return path.read_bytes()


def manifest_paths(plan_json: bytes) -> list[str]:
    """The ``files`` paths of a work plan, in plan order, as given."""
    try:
        plan: Any = json.loads(plan_json.decode("utf-8"))
        files = plan["files"]
        paths = [item["path"] for item in files]
    except (ValueError, KeyError, TypeError) as exc:
        raise FactsError(f"{PLAN_JSON_RELPATH} has no usable files list: {exc}") from exc
    if not all(isinstance(p, str) and p for p in paths):
        raise FactsError(f"{PLAN_JSON_RELPATH} holds a file with no path")
    return paths


def scratch_names(order: ArchitectOrder, collected_json: bytes) -> list[str]:
    """The pieces built from scratch, in order: a used block the Store did not
    supply (by block id), or a capability that uses no block (by its id)."""
    try:
        collected: Any = json.loads(collected_json.decode("utf-8"))
        from_scratch = collected["from_scratch"]
    except (ValueError, KeyError, TypeError) as exc:
        raise FactsError(f"{COLLECTED_RELPATH} has no usable from_scratch list: {exc}") from exc
    if not isinstance(from_scratch, list) or not all(isinstance(b, str) and b for b in from_scratch):
        raise FactsError(f"{COLLECTED_RELPATH} from_scratch is not a list of block ids")
    names: list[str] = []
    for cap in order.capabilities:
        used = [b.block_id for b in cap.blocks if b.usage is not Usage.none]
        wanted = [b for b in used if b in from_scratch] if used else [cap.id]
        names.extend(n for n in wanted if n not in names)
    return names


def inside_root(rel: str) -> bool:
    """True when ``rel`` is a relative path that stays inside the product
    root: no drive, no root, no parent step (on either path flavour)."""
    win = PureWindowsPath(rel)
    posix = PurePosixPath(rel.replace("\\", "/"))
    return not (win.drive or win.root or posix.is_absolute() or ".." in posix.parts)


def _on_disk(root: Path, rel: str) -> bool:
    if not inside_root(rel):
        return False
    return (root / Path(*PurePosixPath(rel.replace("\\", "/")).parts)).is_file()


def derive_facts(root: Path | str) -> RootFacts:
    root = Path(root)
    order = load_order(root)
    plan_md = _read(root, PLAN_MD_RELPATH)
    brief = _read(root, BRIEF_RELPATH)
    manifest = manifest_paths(_read(root, PLAN_JSON_RELPATH))
    required = list(manifest)
    for name in scratch_names(order, _read(root, COLLECTED_RELPATH)):
        rel = f"{SCRATCH_DIR}/{name}/{SCRATCH_FILE}"
        if rel not in required:
            required.append(rel)
    written = [p for p in required if _on_disk(root, p)]
    missing = [p for p in required if p not in written]
    return RootFacts(
        level=order.level,
        work_plan_sha256=hashlib.sha256(plan_md).hexdigest(),
        build_brief_sha256=hashlib.sha256(brief).hexdigest(),
        manifest=manifest,
        files_written=written,
        manifest_missing=missing,
    )

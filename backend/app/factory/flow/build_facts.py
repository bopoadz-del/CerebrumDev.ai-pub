"""Step 7 facts, derived from the real files at the product root.

Nothing here is declared by a caller. The level comes from
``docs/ARCHITECT_ORDER.json`` (``architect_order.load_order``), the hashes are
of the bytes of ``docs/WORK_PLAN.md`` and ``docs/BUILD_BRIEF.md``, and the
manifest is the file manifest of the approved work plan,
``docs/WORK_PLAN.json``, read by step 4's own reader (``work_plan.parse_plan``).
A file is missing when it is not a file on disk. Every block the plan decides
to build new must ship ``scratch_blocks/<block id>/block.json``
(``work_plan.scratch_manifest_path``, the path step 4 already made the plan
list); it counts as missing when that file is not on disk.
"""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath, PureWindowsPath

from pydantic import BaseModel, ConfigDict

from app.factory.flow.architect_order import load_order
from app.factory.flow.work_plan import Decision, PlanError, parse_plan, scratch_manifest_path

PLAN_MD_RELPATH = "docs/WORK_PLAN.md"
PLAN_JSON_RELPATH = "docs/WORK_PLAN.json"
BRIEF_RELPATH = "docs/BUILD_BRIEF.md"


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


def plan_files(plan_json: bytes) -> tuple[list[str], list[str]]:
    """The approved plan's file manifest, in plan order, and the
    ``block.json`` path of every block it builds new."""
    try:
        plan = parse_plan(plan_json)
    except PlanError as exc:
        raise FactsError(f"{PLAN_JSON_RELPATH} is not a work plan: {exc}") from exc
    scratch = [scratch_manifest_path(b.block_id) for b in plan.blocks if b.decision is Decision.build_new]
    return [f.path for f in plan.files], scratch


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
    level = load_order(root).level
    plan_md = _read(root, PLAN_MD_RELPATH)
    brief = _read(root, BRIEF_RELPATH)
    manifest, scratch = plan_files(_read(root, PLAN_JSON_RELPATH))
    required = manifest + [rel for rel in scratch if rel not in manifest]
    written = [p for p in required if _on_disk(root, p)]
    missing = [p for p in required if p not in written]
    return RootFacts(
        level=level,
        work_plan_sha256=hashlib.sha256(plan_md).hexdigest(),
        build_brief_sha256=hashlib.sha256(brief).hexdigest(),
        manifest=manifest,
        files_written=written,
        manifest_missing=missing,
    )

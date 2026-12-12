"""Step 7 facts, derived from the real files at the product root.

Nothing here is declared by a caller. The level comes from
``docs/ARCHITECT_ORDER.json`` (``architect_order.load_order``), the hashes are
of the bytes of ``docs/WORK_PLAN.md`` and ``docs/BUILD_BRIEF.md``, the
manifest is the ``files`` list of ``docs/WORK_PLAN.json`` (the file manifest of
the work plan), and a file is missing when it is not a file on disk. A scratch
block named in the brief's ``## Build from Scratch`` list must ship
``scratch_blocks/<name>/block.json``; it counts as missing when that file is
not on disk, whether or not the plan listed it.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.factory.flow.architect_order import load_order

PLAN_MD_RELPATH = "docs/WORK_PLAN.md"
PLAN_JSON_RELPATH = "docs/WORK_PLAN.json"
BRIEF_RELPATH = "docs/BUILD_BRIEF.md"
SCRATCH_DIR = "scratch_blocks"
SCRATCH_FILE = "block.json"

_SCRATCH_LINE = re.compile(r"^\s*(?:[-*]\s*)?Scratch:\s*(?P<name>.+?)\.\s+Capability:")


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


def scratch_names(brief_md: str) -> list[str]:
    """Names on the ``## Build from Scratch`` list of the build brief."""
    names: list[str] = []
    inside = False
    for line in brief_md.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## build from scratch"
            continue
        match = _SCRATCH_LINE.match(line) if inside else None
        if match:
            names.append(match.group("name"))
    return names


def _on_disk(root: Path, rel: str) -> bool:
    posix = PurePosixPath(rel.replace("\\", "/"))
    if posix.is_absolute() or ".." in posix.parts or re.match(r"^[A-Za-z]:", rel):
        return False
    return (root / Path(*posix.parts)).is_file()


def derive_facts(root: Path | str) -> RootFacts:
    root = Path(root)
    level = load_order(root).level
    plan_md = _read(root, PLAN_MD_RELPATH)
    brief = _read(root, BRIEF_RELPATH)
    manifest = manifest_paths(_read(root, PLAN_JSON_RELPATH))
    required = list(manifest)
    for name in scratch_names(brief.decode("utf-8")):
        rel = f"{SCRATCH_DIR}/{name}/{SCRATCH_FILE}"
        if rel not in required:
            required.append(rel)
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

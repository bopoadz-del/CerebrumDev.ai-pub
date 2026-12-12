"""Step 3, the Collector and the Cloner (merged): check every block the
Architect suggested against the Store and pull the ones it has.

A suggested block the Store has is copied whole into
``<workspace>/vendor/blocks/<id>/`` with the hash of its files, so the Store
gate can later prove it was not changed. A suggested block the Store does not
have goes on the "Build from Scratch" list; nothing halts. A block marked
``none`` is listed in the manifest and never pulled. At this stage every
Store block counts as accepted.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from app.factory.flow.architect_order import ArchitectOrder, Usage
from app.factory.flow.store import read_blocks

VENDOR_RELPATH = Path("vendor") / "blocks"
COLLECTION_RELPATH = Path("docs") / "BLOCKS_COLLECTED.json"
NO_SUGGESTION = "(none given)"


class CollectError(RuntimeError):
    """A Store block could not be copied into the workspace."""


@dataclass(frozen=True)
class BlockUse:
    capability_id: str
    block_id: str
    usage: Usage
    suggestion: str

    def manifest_line(self) -> str:
        suggestion = " ".join(self.suggestion.split()) or NO_SUGGESTION
        return f"Block: {self.block_id}. Usage: {self.usage.value}. Suggestion: {suggestion}"


@dataclass
class Collection:
    uses: List[BlockUse]
    pulled: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    from_scratch: List[str] = field(default_factory=list)

    def manifest_lines(self) -> List[str]:
        """One line per suggestion, in the order's order; a line said twice is
        kept once."""
        return list(dict.fromkeys(use.manifest_line() for use in self.uses))

    def as_json(self) -> Dict[str, Any]:
        return {
            "pulled": self.pulled,
            "from_scratch": self.from_scratch,
            "manifest": self.manifest_lines(),
        }


def block_uses(order: ArchitectOrder) -> List[BlockUse]:
    return [
        BlockUse(cap.id, block.block_id, block.usage, block.suggestion)
        for cap in order.capabilities
        for block in cap.blocks
    ]


def tree_sha256(folder: Path) -> str:
    """One hash over every file's relative path and bytes, in path order."""
    digest = hashlib.sha256()
    for path in sorted(p for p in Path(folder).rglob("*") if p.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def _pull(block_id: str, source: Path, workspace: Path) -> Path:
    dest = Path(workspace) / VENDOR_RELPATH / block_id
    if dest.exists():
        shutil.rmtree(dest)
    try:
        shutil.copytree(source, dest)
    except OSError as exc:
        raise CollectError(f"block {block_id} could not be copied from the Store: {exc}") from exc
    return dest


def collect(order: ArchitectOrder, store_root: Path, workspace: Path) -> Collection:
    """Pull every block suggested ``whole`` or ``partial`` that the Store has;
    list the rest as Build from Scratch. Writes ``COLLECTION_RELPATH``."""
    store = read_blocks(Path(store_root))
    collection = Collection(uses=block_uses(order))
    for use in collection.uses:
        if use.usage is Usage.none or use.block_id in collection.pulled:
            continue
        if use.block_id not in store:
            if use.block_id not in collection.from_scratch:
                collection.from_scratch.append(use.block_id)
            continue
        source, manifest = store[use.block_id]
        dest = _pull(use.block_id, source, workspace)
        collection.pulled[use.block_id] = {
            "path": (VENDOR_RELPATH / use.block_id).as_posix(),
            "sha256": tree_sha256(dest),
            "block": manifest,
        }
    path = Path(workspace) / COLLECTION_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return collection


def load_collection(workspace: Path) -> Collection:
    """The collection as step 3 wrote it. A missing or unreadable file means
    step 3 has not finished: ``CollectError``."""
    path = Path(workspace) / COLLECTION_RELPATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CollectError(f"step 3's collection at {COLLECTION_RELPATH} cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise CollectError(f"step 3's collection at {COLLECTION_RELPATH} is not a JSON object")
    return Collection(
        uses=[],
        pulled=dict(data.get("pulled") or {}),
        from_scratch=list(data.get("from_scratch") or []),
    )

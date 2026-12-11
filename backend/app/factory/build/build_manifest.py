"""Build manifest (contract 3, ``build_manifest.v1``): the Store facts for one order.

Step 3 of the locked flow. The Architect's order (contract 2,
``architect_order.v1``) suggests blocks per capability with a usage of
``whole``, ``partial`` or ``none``. This module checks each suggested id
against the Store's own records (``block_registry/<id>/`` at the pinned blocks
root, no network) and writes down what it found:

* a block the Store has goes to ``fetched`` with the Architect's usage and
  suggestion, the sha256 ``content_hash`` of the Store's committed block tree
  (the same hash ``blocks_lock`` pins) and ``note`` when the block has no
  handler source (``block.py``). It is never refused: at this stage every
  Store block counts as accepted.
* a block the Store does not have moves to ``build_from_scratch`` with
  ``reason: missing_in_store``. No halt.
* a capability the Architect gave no block to use (no block, or every block
  ``none``) goes to ``build_from_scratch`` with ``reason: architect``.

Code here records facts only. It never decides how a block is used: the
usage and the suggestion are the Architect's words, copied; the Writer
decides what to use and how.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from app.factory.blocks_lock import _block_dir_in_store, block_content_hash

SCHEMA = "build_manifest.v1"
MANIFEST_RELPATH = Path("docs") / "BUILD_MANIFEST.json"
USAGES = ("whole", "partial", "none")
REASONS = ("architect", "missing_in_store")
NO_HANDLER_NOTE = "no handler source"


class ManifestError(ValueError):
    """The order or a stored manifest is not in the contract's shape."""


@dataclass(frozen=True)
class FetchedBlock:
    block_id: str
    usage: str
    suggestion: str
    capability_id: str
    content_hash: str
    note: str = ""

    def line(self) -> str:
        text = f"Block: {self.block_id}. Usage: {self.usage}. Suggestion: {self.suggestion}"
        return f"{text}. Note: {self.note}" if self.note else text


@dataclass(frozen=True)
class ScratchItem:
    capability_id: str
    reason: str
    block_id: str = ""

    def line(self) -> str:
        return f"Build from scratch: {self.capability_id}. Reason: {self.reason}."


@dataclass(frozen=True)
class BuildManifest:
    fetched: tuple[FetchedBlock, ...]
    build_from_scratch: tuple[ScratchItem, ...]

    def lines(self) -> list[str]:
        return [row.line() for row in self.fetched] + [
            row.line() for row in self.build_from_scratch
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "fetched": [asdict(row) for row in self.fetched],
            "build_from_scratch": [asdict(row) for row in self.build_from_scratch],
        }


def _as_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if not isinstance(value, Mapping):
        raise ManifestError(f"{where} is not an object: {type(value).__name__}")
    return value


def _text(raw: Mapping[str, Any], key: str, where: str, *, required: bool = True) -> str:
    value = raw.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ManifestError(f"{where}.{key} is not text: {type(value).__name__}")
    if required and not value.strip():
        raise ManifestError(f"{where}.{key} is blank")
    return value


def _list(raw: Mapping[str, Any], key: str, where: str) -> list[Any]:
    value = raw.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ManifestError(f"{where}.{key} is not a list: {type(value).__name__}")
    return value


def compose_manifest(order: Any, blocks_root: Path) -> BuildManifest:
    """Check each block the order suggests against the Store at ``blocks_root``."""
    root = Path(blocks_root)
    if not (root / "block_registry").is_dir():
        raise ManifestError(f"no Store block_registry under {root}")
    data = _as_mapping(order, "order")
    capabilities = _list(data, "capabilities", "order")
    if not capabilities:
        raise ManifestError("order.capabilities is empty")
    fetched: list[FetchedBlock] = []
    scratch: list[ScratchItem] = []
    hashes: dict[str, str] = {}
    seen_caps: set[str] = set()
    for ci, cap_raw in enumerate(capabilities):
        cap = _as_mapping(cap_raw, f"order.capabilities[{ci}]")
        cap_id = _text(cap, "id", f"order.capabilities[{ci}]").strip()
        if cap_id in seen_caps:
            raise ManifestError(f"order.capabilities[{ci}].id repeats {cap_id!r}")
        seen_caps.add(cap_id)
        used = False
        for bi, block_raw in enumerate(_list(cap, "blocks", f"capability {cap_id}")):
            where = f"capability {cap_id} blocks[{bi}]"
            block = _as_mapping(block_raw, where)
            block_id = _text(block, "block_id", where).strip()
            usage = _text(block, "usage", where).strip()
            if usage not in USAGES:
                raise ManifestError(f"{where}.usage is {usage!r}, not one of {USAGES}")
            suggestion = _text(block, "suggestion", where, required=False).strip()
            block_dir = _block_dir_in_store(root, block_id)
            if block_dir is None:
                scratch.append(ScratchItem(cap_id, "missing_in_store", block_id))
                used = True
                continue
            if block_id not in hashes:
                hashes[block_id] = block_content_hash(block_dir)
            note = "" if (block_dir / "block.py").is_file() else NO_HANDLER_NOTE
            fetched.append(
                FetchedBlock(block_id, usage, suggestion, cap_id, hashes[block_id], note)
            )
            used = used or usage != "none"
        if not used:
            scratch.append(ScratchItem(cap_id, "architect"))
    return BuildManifest(tuple(fetched), tuple(scratch))


def _row(raw: Any, fields: Iterable[str], optional: Iterable[str], where: str) -> dict[str, str]:
    row = _as_mapping(raw, where)
    unknown = set(row) - set(fields) - set(optional)
    if unknown:
        raise ManifestError(f"{where} has unknown fields {sorted(unknown)}")
    out = {key: _text(row, key, where) for key in fields}
    out.update({key: _text(row, key, where, required=False) for key in optional})
    return out


def manifest_from_dict(raw: Any) -> BuildManifest:
    data = _as_mapping(raw, "manifest")
    if data.get("schema") != SCHEMA:
        raise ManifestError(f"manifest.schema is {data.get('schema')!r}, not {SCHEMA!r}")
    fetched = []
    for i, item in enumerate(_list(data, "fetched", "manifest")):
        row = _row(
            item,
            ("block_id", "usage", "capability_id", "content_hash"),
            ("suggestion", "note"),
            f"manifest.fetched[{i}]",
        )
        if row["usage"] not in USAGES:
            raise ManifestError(f"manifest.fetched[{i}].usage is {row['usage']!r}")
        fetched.append(FetchedBlock(**row))
    scratch = []
    for i, item in enumerate(_list(data, "build_from_scratch", "manifest")):
        row = _row(item, ("capability_id", "reason"), ("block_id",), f"manifest.build_from_scratch[{i}]")
        if row["reason"] not in REASONS:
            raise ManifestError(f"manifest.build_from_scratch[{i}].reason is {row['reason']!r}")
        if row["reason"] == "missing_in_store" and not row["block_id"].strip():
            raise ManifestError(f"manifest.build_from_scratch[{i}] missing_in_store names no block_id")
        scratch.append(ScratchItem(**row))
    return BuildManifest(tuple(fetched), tuple(scratch))


def write_manifest(root: Path, manifest: BuildManifest) -> Path:
    path = Path(root) / MANIFEST_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def load_manifest(root: Path) -> Optional[BuildManifest]:
    """The manifest stored under ``root``; None when no manifest was written."""
    path = Path(root) / MANIFEST_RELPATH
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ManifestError(f"{MANIFEST_RELPATH.as_posix()} is not JSON: {exc}") from exc
    return manifest_from_dict(raw)

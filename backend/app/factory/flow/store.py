"""The Store as the Architect reads it: one index line per block, from each
block's own ``block.json`` under ``<store_root>/block_registry/``.

Copied from the old catalogue (``store_catalog.catalogue_entry`` and
``index_line``) and stripped: no Factory shelf, no dual registration, no kit
lines. A ``block.json`` that cannot be read is a typed error, never skipped,
so the Architect is never shown a Store with a block silently missing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

REGISTRY = "block_registry"
MANIFEST = "block.json"
#: Field names shown on one index line, so the line stays one line.
INDEX_FIELDS = 12
NOT_DECLARED = "(not declared)"


class StoreReadError(RuntimeError):
    """The Store, or one block's manifest in it, cannot be read."""


def _words(value: Any) -> str:
    return " ".join(str(value or "").split())


def field_names(fields: Any) -> List[str]:
    """The declared names of a manifest's input or output fields, in order:
    a list of ``{name: ...}`` objects, or an object keyed by field name."""
    if isinstance(fields, dict):
        named: List[Any] = list(fields)
    elif isinstance(fields, list):
        named = [f.get("name") if isinstance(f, dict) else None for f in fields]
    else:
        named = []
    return [str(n).strip() for n in named if isinstance(n, str) and n.strip()]


def _names_line(names: List[str]) -> str:
    if not names:
        return "(none declared)"
    more = len(names) - INDEX_FIELDS
    return ", ".join(names[:INDEX_FIELDS]) + (f" (+{more} more)" if more > 0 else "")


def index_line(block_id: str, manifest: Dict[str, Any]) -> str:
    """The block as the one line the Architect reads: what it is for, when to
    use it and when not, its input and output names. A blank field reads
    "(not declared)", never a guess."""
    purpose = _words(manifest.get("description"))
    return (
        f"- {block_id}: for: {purpose or NOT_DECLARED}"
        f" | use when: {_words(manifest.get('when_to_use')) or NOT_DECLARED}"
        f" | not when: {_words(manifest.get('when_not')) or NOT_DECLARED}"
        f" | inputs: {_names_line(field_names(manifest.get('inputs')))}"
        f" | outputs: {_names_line(field_names(manifest.get('outputs')))}"
    )


def read_manifests(store_root: Path) -> Dict[str, Dict[str, Any]]:
    """block id -> its ``block.json``, as the Store holds it."""
    return {bid: manifest for bid, (_, manifest) in read_blocks(store_root).items()}


def read_blocks(store_root: Path) -> Dict[str, Tuple[Path, Dict[str, Any]]]:
    """block id -> (its folder in the Store, its ``block.json``)."""
    registry = Path(store_root) / REGISTRY
    if not registry.is_dir():
        raise StoreReadError(f"the Store at {store_root} has no {REGISTRY}/ folder")
    out: Dict[str, Tuple[Path, Dict[str, Any]]] = {}
    for path in sorted(registry.glob(f"*/{MANIFEST}")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StoreReadError(f"{path.parent.name}/{MANIFEST} cannot be read: {exc}") from exc
        if not isinstance(data, dict):
            raise StoreReadError(f"{path.parent.name}/{MANIFEST} is not a JSON object")
        out[str(data.get("id") or path.parent.name)] = (path.parent, data)
    return out


def block_lines(store_root: Path) -> List[str]:
    """Every Store block as its index line, ordered by block id."""
    manifests = read_manifests(store_root)
    return [index_line(bid, manifests[bid]) for bid in sorted(manifests)]

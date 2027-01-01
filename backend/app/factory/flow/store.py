"""The Store as the Architect reads it: one index line per block, from each
block's own ``block.json`` under ``<store_root>/block_registry/``, and one
index line per pack, from each pack's own ``manifest.json`` under
``<store_root>/block_store/packs/``. A pack is marked ``(pack)`` on its line
so it is never taken for a block.

Copied from the old catalogue (``store_catalog.catalogue_entry`` and
``index_line``) and stripped: no Factory shelf, no dual registration, no kit
lines. A ``block.json`` or pack ``manifest.json`` that cannot be read is a
typed error, never skipped, so the Architect is never shown a Store with an
artifact silently missing. A Store in which a pack id equals a block id is
refused with the id named, so nothing that reads the Store ever has to
choose between the two. A Store without a packs folder simply has no packs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from app.factory.flow.levels import level_ids

REGISTRY = "block_registry"
MANIFEST = "block.json"
PACKS = "block_store/packs"
PACK_MANIFEST = "manifest.json"
#: Field names shown on one index line, so the line stays one line.
INDEX_FIELDS = 12
NOT_DECLARED = "(not declared)"
#: The file in a block's folder in which the Store says how it tested the block.
CERTIFICATE = "certificate.json"
#: The verdicts with which the Store passed a block; every other verdict did not pass it.
PASSED_VERDICTS = ("pass", "pass_with_limits")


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


def read_certificate(folder: Path) -> Optional[Dict[str, Any]]:
    """The ``certificate.json`` in a block's folder, or None where there is none or it is
    no JSON object: then the Store has said nothing of how it tested the block."""
    try:
        data = json.loads((Path(folder) / CERTIFICATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def certified(certificate: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """What a certificate says of its block: its verdict, its level and its limits; None
    where there is no certificate."""
    if certificate is None:
        return None
    limits = certificate.get("limits")
    return {"verdict": _words(certificate.get("verdict")), "level": _words(certificate.get("level")),
            "limits": [_words(limits)] if isinstance(limits, str) and limits.strip() else _plain_names(limits)}


def _certificate_line(said: Optional[Mapping[str, Any]]) -> str:
    if said is None:
        return f"certificate: none (no {CERTIFICATE})"
    limits = "; ".join(said["limits"]) or "none stated"
    return f"certificate: {said['verdict'] or NOT_DECLARED} at the {said['level'] or NOT_DECLARED} level; limits: {limits}"


def not_taken(manifest: Mapping[str, Any], certificate: Optional[Mapping[str, Any]], level_id: str) -> str:
    """Why the Factory does not take a Store block for an order of ``level_id``, or "" when
    it takes it: the Store must have passed it, its card must not keep it from the Factory,
    and its certificate must be for that level or one above it (``levels.level_ids``)."""
    said = certified(certificate)
    if said is None:
        return f"it has no {CERTIFICATE}: the Store has not said it passed it"
    if said["verdict"] not in PASSED_VERDICTS:
        return f"its certificate's verdict is {said['verdict'] or NOT_DECLARED}, not {' or '.join(PASSED_VERDICTS)}"
    attach = manifest.get("factory_attach")
    if isinstance(attach, dict) and attach.get("cleared") is False:
        return f"its card says it is not cleared for the Factory: {_words(attach.get('reason')) or NOT_DECLARED}"
    order = level_ids()
    if said["level"] not in order:
        return f"its certificate names no level of the Factory ({said['level'] or NOT_DECLARED}), so it is not known to be for {level_id}"
    if order.index(said["level"]) < order.index(level_id):
        return f"its certificate is for the {said['level']} level, below this order's {level_id}"
    return ""


def index_line(block_id: str, manifest: Dict[str, Any], certificate: Optional[Mapping[str, Any]]) -> str:
    """The block as the one line the Architect reads: what it is for, when to
    use it and when not, its input and output names, and what its certificate
    says (verdict, level, limits). A blank field reads "(not declared)", never a guess."""
    purpose = _words(manifest.get("description"))
    return (
        f"- {block_id}: for: {purpose or NOT_DECLARED}"
        f" | use when: {_words(manifest.get('when_to_use')) or NOT_DECLARED}"
        f" | not when: {_words(manifest.get('when_not')) or NOT_DECLARED}"
        f" | inputs: {_names_line(field_names(manifest.get('inputs')))}"
        f" | outputs: {_names_line(field_names(manifest.get('outputs')))}"
        f" | {_certificate_line(certified(certificate))}"
    )


def read_manifests(store_root: Path) -> Dict[str, Dict[str, Any]]:
    """block id -> its ``block.json``, as the Store holds it."""
    return {bid: manifest for bid, (_, manifest) in read_blocks(store_root).items()}


#: The ``capability_class`` a block that holds a conversation with a person declares.
CONVERSATION = "conversation"


def capability_class(manifest: Any) -> str:
    """What kind of capability a ``block.json`` says its block is, or "". What
    treats one kind of block differently reads this, never the block's id."""
    value = manifest.get("capability_class") if isinstance(manifest, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _plain_names(values: Any) -> List[str]:
    """The stripped strings of a plain list, in order; anything that is not
    a list of strings gives the names it has, never a guess."""
    if not isinstance(values, list):
        return []
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def pack_index_line(pack_id: str, manifest: Dict[str, Any]) -> str:
    """The pack as the one line the Architect reads, marked ``(pack)`` so it
    is never taken for a block: what it is called, what it is for and its
    tags. A blank field reads "(not declared)", never a guess."""
    return (
        f"- {pack_id} (pack): {_words(manifest.get('name')) or NOT_DECLARED}"
        f" | for: {_words(manifest.get('description')) or NOT_DECLARED}"
        f" | tags: {_names_line(_plain_names(manifest.get('tags')))}"
    )


def read_packs(store_root: Path) -> Dict[str, Tuple[Path, Dict[str, Any]]]:
    """pack id -> (its folder in the Store, its ``manifest.json``). A Store
    without a packs folder simply has no packs; a manifest that cannot be
    read is a typed error, never skipped."""
    out: Dict[str, Tuple[Path, Dict[str, Any]]] = {}
    for path in sorted((Path(store_root) / PACKS).glob(f"*/{PACK_MANIFEST}")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StoreReadError(f"{path.parent.name}/{PACK_MANIFEST} cannot be read: {exc}") from exc
        if not isinstance(data, dict):
            raise StoreReadError(f"{path.parent.name}/{PACK_MANIFEST} is not a JSON object")
        out[str(data.get("id") or path.parent.name)] = (path.parent, data)
    return out


def refuse_shared_ids(blocks: Dict[str, Any], packs: Dict[str, Any]) -> None:
    """A Store in which a pack id equals a block id is refused, with the id
    named: nothing that reads the Store then has to choose between the two."""
    shared = sorted(set(blocks) & set(packs))
    if shared:
        raise StoreReadError(f"the Store holds {', '.join(shared)} as both a block and a pack")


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


def _needs(manifest: Dict[str, Any]) -> str:
    """The blocks a block says it cannot work without, or nothing."""
    names = _plain_names(manifest.get("requires"))
    return f" | requires: {_names_line(names)}" if names else ""


def block_lines(store_root: Path) -> List[str]:
    """Every Store block as its index line and the blocks it requires, ordered
    by block id, then every pack as its index line, ordered by pack id."""
    blocks = read_blocks(store_root)
    packs = read_packs(store_root)
    refuse_shared_ids(blocks, packs)
    return [index_line(bid, manifest, read_certificate(folder)) + _needs(manifest) for bid, (folder, manifest) in sorted(blocks.items())] + [
        pack_index_line(pid, packs[pid][1]) for pid in sorted(packs)
    ]

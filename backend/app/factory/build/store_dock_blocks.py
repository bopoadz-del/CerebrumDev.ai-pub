"""Store dock, check 2 (fetched half): every fetched block ships unmodified.

Locked spec D.2 and constraint 3a.5: a fetched block, ``usage: partial``
included, stays byte-identical to the Store version. The proof is two links,
each a hash computed now from bytes on disk, never read from the product:

(a) Store to clone: the manifest row's ``content_hash`` (contract 3) must
    still be ``block_content_hash`` of the block at the pinned Store root.
(b) clone to ship: the product's copy ``vendor/blocks/<block_id>/`` must
    hash (every file on disk, added files included) to the hash CLONER
    recorded in the Factory-held proofs when it vendored the block.

A recorded override is NOT accepted here: a fetched block whose bytes
changed is a new block and belongs on the build-from-scratch list.

Check 2, build-from-scratch half (ruling 6.8 Q5): every build-from-scratch
capability ships as ``blocks/<capability_id>/`` in the Store's block form.
The form is the Store's own: its block-standards audit is loaded from the
pinned Store root and run on the shipped folder; its errors are the reasons.
No key list is copied into the Factory.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

from app.factory.blocks_lock import _block_dir_in_store, block_content_hash
from app.factory.build.store_override import VENDOR_BLOCKS, tree_hash

#: Where a build-from-scratch capability ships its block (ruling 6.8 Q5).
BUILT_BLOCKS = "blocks"
#: The Store's own block-form audit, relative to the pinned Store root.
STORE_FORM_AUDIT = ("scripts", "audit_block_standards.py")


@dataclass(frozen=True)
class FetchedRow:
    """The two fields of a ``build_manifest.v1`` fetched row this check reads."""

    block_id: str
    content_hash: str


@dataclass(frozen=True)
class FetchedCertificate:
    ok: bool
    unmodified: Tuple[str, ...]
    reasons: Tuple[str, ...]


def certify_fetched(
    product_root: Path,
    blocks_root: Path,
    rows: Iterable[FetchedRow],
    cloned: Optional[Mapping[str, str]],
) -> FetchedCertificate:
    """Check every fetched row through both links; each failure names its block.

    ``cloned`` is the Factory-held record of the vendored hashes
    (``store_override.vendored_record``); ``None`` means CLONER left no proof,
    which fails every row.
    """
    unmodified = []
    reasons = []
    for row in rows:
        why = _refusal(Path(product_root), Path(blocks_root), row, cloned)
        if why is None:
            unmodified.append(row.block_id)
        else:
            reasons.append(f"{row.block_id}: {why}")
    return FetchedCertificate(ok=not reasons, unmodified=tuple(unmodified), reasons=tuple(reasons))


def _refusal(
    product_root: Path,
    blocks_root: Path,
    row: FetchedRow,
    cloned: Optional[Mapping[str, str]],
) -> Optional[str]:
    store_dir = _block_dir_in_store(blocks_root, row.block_id)
    if store_dir is None:
        return "the pinned Store has no such block"
    if block_content_hash(store_dir) != row.content_hash:
        return "the manifest's content_hash is not the pinned Store copy"
    recorded = (cloned or {}).get(row.block_id)
    if not recorded:
        return "the Factory holds no record of vendoring it"
    shipped = product_root.joinpath(*VENDOR_BLOCKS, row.block_id)
    if not shipped.is_dir():
        return f"the shipped copy {'/'.join(VENDOR_BLOCKS + (row.block_id,))} is missing"
    if tree_hash(shipped) != recorded:
        return "the shipped files differ from the copy cloned from the Store"
    return None


@dataclass(frozen=True)
class BuiltCertificate:
    ok: bool
    conforming: Tuple[str, ...]
    reasons: Tuple[str, ...]


def store_form_audit(blocks_root: Path) -> Optional[Callable[[Path], Dict[str, Any]]]:
    """The pinned Store's ``audit_block``, loaded by path; None if it has none."""
    path = Path(blocks_root).joinpath(*STORE_FORM_AUDIT)
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("store_block_form_audit", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    audit = getattr(module, "audit_block", None)
    return audit if callable(audit) else None


def certify_built(
    product_root: Path,
    blocks_root: Path,
    capability_ids: Iterable[str],
) -> BuiltCertificate:
    """Run the Store's block-form audit on each ``blocks/<capability_id>/``.

    The Store's errors fail the capability, each reason names it; the Store's
    warnings are its own advisory notes and do not. No audit at the pinned
    root fails every capability: an unchecked form is not a pass.
    """
    ids = tuple(capability_ids)
    audit = store_form_audit(Path(blocks_root))
    if audit is None:
        where = "/".join(STORE_FORM_AUDIT)
        return BuiltCertificate(
            ok=not ids,
            conforming=(),
            reasons=tuple(f"{cid}: the pinned Store has no block-form audit ({where})" for cid in ids),
        )
    conforming = []
    reasons = []
    for cid in ids:
        folder = Path(product_root) / BUILT_BLOCKS / cid
        if not (folder / "block.json").is_file():
            reasons.append(f"{cid}: ships no {BUILT_BLOCKS}/{cid}/block.json")
            continue
        errors = list(audit(folder).get("errors") or [])
        if errors:
            reasons.extend(f"{cid}: {err}" for err in errors)
        else:
            conforming.append(cid)
    return BuiltCertificate(ok=not reasons, conforming=tuple(conforming), reasons=tuple(reasons))

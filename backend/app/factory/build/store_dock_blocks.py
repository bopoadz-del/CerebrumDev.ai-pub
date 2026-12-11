"""Store dock, check 2 (fetched half): every fetched block ships unmodified.

Locked spec D.2, constraint 3a.5 and the owner's ruling 6.11: a fetched
block, ``usage: partial`` included, is STRICTLY byte-identical to the Store
version. One strict comparison: the product's copy ``vendor/blocks/<block_id>/``
and the block's folder at the pinned Store root must give the same
``strict_block_hash`` (raw bytes, every file on disk, an added file or a
changed line ending included). The manifest row's ``content_hash`` (contract
3) is also checked against ``block_content_hash`` of that Store folder, so
neither the manifest's link nor the shipped copy's is taken on trust.

Nobody's change to a fetched block's folder is accepted, the Factory's
included: the Factory's own changes live outside it, in an adapter layer.
A fetched block whose bytes changed is a new block and belongs on the
build-from-scratch list.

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
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from app.factory.blocks_lock import _block_dir_in_store, block_content_hash
from app.factory.build.block_strict_hash import BlockStrictHashError, strict_block_hash
from app.factory.build.store_override import VENDOR_BLOCKS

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
    #: ``(block_id, pristine content_hash)`` for every block shipped unmodified.
    pristine: Tuple[Tuple[str, str], ...]


def certify_fetched(
    product_root: Path,
    blocks_root: Path,
    rows: Iterable[FetchedRow],
) -> FetchedCertificate:
    """Compare every fetched block's shipped folder with the Store's hash.

    Each failure names its block and its reason; any difference fails.
    """
    unmodified = []
    pristine = []
    reasons = []
    for row in rows:
        why = _refusal(Path(product_root), Path(blocks_root), row)
        if why is None:
            unmodified.append(row.block_id)
            pristine.append((row.block_id, row.content_hash))
        else:
            reasons.append(f"{row.block_id}: {why}")
    return FetchedCertificate(
        ok=not reasons,
        unmodified=tuple(unmodified),
        reasons=tuple(reasons),
        pristine=tuple(pristine),
    )


def _refusal(product_root: Path, blocks_root: Path, row: FetchedRow) -> Optional[str]:
    store_dir = _block_dir_in_store(blocks_root, row.block_id)
    if store_dir is None:
        return "the pinned Store has no such block"
    if block_content_hash(store_dir) != row.content_hash:
        return "the manifest's content_hash is not the pinned Store copy"
    shipped = product_root.joinpath(*VENDOR_BLOCKS, row.block_id)
    if not shipped.is_dir():
        return f"the shipped copy {'/'.join(VENDOR_BLOCKS + (row.block_id,))} is missing"
    try:
        identical = strict_block_hash(shipped) == strict_block_hash(store_dir)
    except BlockStrictHashError as exc:
        return f"strict hash failed: {exc.reason}"
    if not identical:
        return "the shipped files are not byte-identical to the pinned Store copy"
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


def _audit_errors(audit: Callable[[Path], Dict[str, Any]], folder: Path) -> list:
    """The Store audit's errors for ``folder``; an audit that raises is one error."""
    try:
        return list(audit(folder).get("errors") or [])
    except Exception as exc:  # the Store's code: any raise is this block's failing reason
        return [_audit_failure(exc)]


def _audit_failure(exc: Exception) -> str:
    return f"audit failed: {type(exc).__name__}: {exc}"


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
    try:
        audit = store_form_audit(Path(blocks_root))
    except Exception as exc:  # the Store's module failed to load: every capability fails with it
        failed = _audit_failure(exc)
        return BuiltCertificate(ok=not ids, conforming=(), reasons=tuple(f"{cid}: {failed}" for cid in ids))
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
        errors = _audit_errors(audit, folder)
        if errors:
            reasons.extend(f"{cid}: {err}" for err in errors)
        else:
            conforming.append(cid)
    return BuiltCertificate(ok=not reasons, conforming=tuple(conforming), reasons=tuple(reasons))

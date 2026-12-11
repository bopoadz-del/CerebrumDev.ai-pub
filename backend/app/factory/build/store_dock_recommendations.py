"""Store dock, check 3: ``STORE_RECOMMENDATIONS.json``.

Locked spec D.3 and ruling 6.2 (contract 6): the new blocks this build made
are offered to the Store. Only the manifest's build-from-scratch rows are
offered (a fetched block is already the Store's). The file is written only
when the checks before it passed, and every offered block carries the build's
QA receipts for the Store Manager: both verdicts and the hash of the receipts
file they were read from. A block is offered with the hash of the folder it
ships, so the Store Manager can tell the offered bytes from any later copy.

This check never blocks the build: a folder that cannot be hashed or a file
that cannot be written is returned as a note naming the block or file and the
error, and nothing is raised.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.factory.build.store_dock_blocks import BUILT_BLOCKS
from app.factory.build.store_dock_receipts import ReceiptsCertificate
from app.factory.build.store_override import tree_hash

RECOMMENDATIONS_FILE = "STORE_RECOMMENDATIONS.json"
SCHEMA = "store_recommendations.v1"


@dataclass(frozen=True)
class Recommendations:
    #: The file written, or None when nothing was written.
    written: Optional[Path]
    #: The ``capability_id`` of every block offered.
    offered: Tuple[str, ...]
    #: Why nothing was written, or what was left out; empty when all went in.
    notes: Tuple[str, ...]


def write_recommendations(
    out_dir: Path,
    product_root: Path,
    scratch_rows: Iterable[Any],
    receipts: ReceiptsCertificate,
    receipts_file: Path,
    *,
    checks_passed: bool,
) -> Recommendations:
    """Offer each build-from-scratch block to the Store, with its receipts.

    ``scratch_rows`` are ``build_manifest.v1`` build-from-scratch rows (each
    has ``capability_id``, ``reason`` and ``block_id``). ``checks_passed`` is
    the verdict of the dock's checks run before this one.
    """
    if not (checks_passed and receipts.ok):
        return Recommendations(None, (), ("not written: the build did not pass the checks before it",))
    try:
        receipts_sha = hashlib.sha256(Path(receipts_file).read_bytes()).hexdigest()
    except OSError as exc:
        return Recommendations(None, (), (f"not written: the QA receipts could not be read: {exc}",))
    carried = {holder: verdict for holder, verdict in receipts.verdicts}
    carried["receipts_sha256"] = receipts_sha
    blocks: List[Dict[str, Any]] = []
    offered: List[str] = []
    notes = []
    for row in scratch_rows:
        cid = str(row.capability_id)
        folder = Path(product_root) / BUILT_BLOCKS / cid
        if not folder.is_dir():
            notes.append(f"{cid}: left out, the build ships no {BUILT_BLOCKS}/{cid}/")
            continue
        try:
            content_hash = tree_hash(folder)
        except OSError as exc:
            return Recommendations(
                None, (), (f"not written: {cid}: {BUILT_BLOCKS}/{cid}/ could not be hashed: {exc}",)
            )
        blocks.append(
            {
                "capability_id": cid,
                "reason": str(row.reason),
                "store_block_id": str(getattr(row, "block_id", "") or ""),
                "folder": f"{BUILT_BLOCKS}/{cid}",
                "content_hash": content_hash,
                "receipts": dict(carried),
            }
        )
        offered.append(cid)
    body = {"schema": SCHEMA, "blocks": blocks}
    path = Path(out_dir) / RECOMMENDATIONS_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        return Recommendations(None, (), (f"not written: {RECOMMENDATIONS_FILE} could not be saved: {exc}",))
    return Recommendations(path, tuple(offered), tuple(notes))

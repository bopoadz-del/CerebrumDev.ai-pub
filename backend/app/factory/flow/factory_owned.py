"""The Factory-owned files of a product, and whether a pass touched one
(spec W5 point 2).

The Factory owns what it stamps and what it pulls: ``factory_stamped/``, the
pulled Store blocks and the pulled packs. ``owned_record`` takes the record
right after stamping and pulling; ``owned_changes`` compares the product with
it after a pass and names every file created, modified or deleted there. The
record is returned to the caller and is not written into the product, so a
pass cannot rewrite what it is compared with. Nothing is restored or repaired
here: the change is refused and named.

Python's own byte-code cache is not counted: running a test writes it.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Dict, List

from app.factory.flow.collector import PACKS_VENDOR_RELPATH, VENDOR_RELPATH
from app.factory.flow.factory_stamp import STAMPED_RELPATH

OWNED_RELPATHS = (STAMPED_RELPATH, VENDOR_RELPATH, PACKS_VENDOR_RELPATH)
CACHE_DIR = "__pycache__"


def _mark(path: Path) -> str:
    if path.is_symlink():
        return f"link:{os.readlink(path)}"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned_record(workspace: Path) -> Dict[str, str]:
    """``{relative path: hash}`` of every file under the Factory-owned folders;
    a link is recorded as a link, never followed."""
    root = Path(workspace)
    record: Dict[str, str] = {}
    for rel in OWNED_RELPATHS:
        top = root / rel
        if top.is_symlink() or top.is_file():
            record[rel.as_posix()] = _mark(top)
            continue
        for folder, dirs, files in os.walk(top):
            links = [name for name in dirs if (Path(folder) / name).is_symlink()]
            for name in [*links, *files]:
                path = Path(folder) / name
                if Path(folder).name == CACHE_DIR and path.suffix == ".pyc":
                    continue
                record[path.relative_to(root).as_posix()] = _mark(path)
    return record


def owned_changes(workspace: Path, record: Dict[str, str]) -> List[str]:
    """One refusal line for each Factory-owned file that no longer matches
    *record*, naming the path; empty when none was touched."""
    now = owned_record(workspace)
    lines: List[str] = []
    for rel in sorted(set(record) | set(now)):
        if record.get(rel) == now.get(rel):
            continue
        how = "created" if rel not in record else "deleted" if rel not in now else "modified"
        lines.append(f"{rel} was {how}: it is Factory-owned, leave it as the Factory made it")
    return lines

"""The Factory-owned files of a product, and whether a pass touched one
(spec W5 point 2).

The Factory owns what it stamps and what it pulls: ``factory_stamped/``, the
pulled Store blocks, the pulled packs and the Store files the blocks run on.
``owned_record`` takes the record before the Writer's first turn and
``owned_copy`` keeps what each file held; ``refuse_changes`` compares the product
with the record after a pass, names every file created, modified or deleted there
and takes the change back: a created file is removed with the
folders it leaves empty, any other is written as it was. Left in place, the
change would be part of the next round's record and pass as the Factory's own.
Record and copy stay with the caller and are not written into the product, so a
pass cannot rewrite what it is compared with.

Python's own byte-code cache is not counted: running a test writes it. Nor is a
file beside the Store files the blocks run on: a block may write one when it runs.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Dict, List, Tuple, Union

from app.factory.flow.collector import PACKS_VENDOR_RELPATH, VENDOR_RELPATH, CollectError, load_collection
from app.factory.flow.factory_stamp import STAMPED_RELPATH, STORE_RELPATH

OWNED_RELPATHS = (STAMPED_RELPATH, VENDOR_RELPATH, PACKS_VENDOR_RELPATH, STORE_RELPATH)
_BESIDE = STORE_RELPATH.as_posix() + "/"
CACHE_DIR = "__pycache__"


def _mark(path: Path) -> str:
    if path.is_symlink():
        return f"link:{os.readlink(path)}"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned_record(workspace: Path) -> Dict[str, str]:
    """``{relative path: hash}`` of every file the Factory owns: those under its
    folders, and of the Store files the blocks run on the ones step 3 copied."""
    try:
        copied = load_collection(workspace).store_files
    except CollectError:
        copied = {}
    return {rel: mark for rel, mark in _marks(workspace).items()
            if not rel.startswith(_BESIDE) or rel.removeprefix(_BESIDE) in copied}


def _marks(workspace: Path) -> Dict[str, str]:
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


def owned_copy(workspace: Path, record: Dict[str, str]) -> Dict[str, Union[bytes, str]]:
    """What each recorded entry holds: a file's bytes, a link's target."""
    root = Path(workspace)
    return {
        rel: os.readlink(root / rel) if (root / rel).is_symlink() else (root / rel).read_bytes()
        for rel in record
    }


def _changed(workspace: Path, record: Dict[str, str]) -> List[Tuple[str, str]]:
    now = _marks(workspace)
    changed: List[Tuple[str, str]] = []
    for rel in sorted(set(record) | set(now)):
        if record.get(rel) == now.get(rel):
            continue
        if rel.startswith(_BESIDE) and rel not in record and not any(kept.startswith(rel + "/") for kept in record):
            continue  # beside the Store's files, and not where a folder of theirs was
        how = "created" if rel not in record else "deleted" if rel not in now else "modified"
        changed.append((rel, how))
    return changed


def _line(rel: str, how: str) -> str:
    return f"{rel} was {how}: it is Factory-owned, leave it as the Factory made it"


def owned_changes(workspace: Path, record: Dict[str, str]) -> List[str]:
    """One refusal line for each Factory-owned file that no longer matches
    *record*, naming the path; empty when none was touched."""
    return [_line(rel, how) for rel, how in _changed(workspace, record)]


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _remove_emptied(workspace: Path, path: Path) -> None:
    """The folders that held nothing but *path*, up to the Factory-owned one, which stays."""
    tops = [workspace / rel for rel in OWNED_RELPATHS]
    for folder in path.parents:
        if not any(top in folder.parents for top in tops) or any(folder.iterdir()):
            return
        folder.rmdir()


def refuse_changes(workspace: Path, record: Dict[str, str], copy: Dict[str, Union[bytes, str]]) -> List[str]:
    """``owned_changes``, with each named change taken back from the product."""
    root = Path(workspace)
    changed = _changed(root, record)
    for rel, how in changed:  # created first: one may stand where a folder was
        if how == "created":
            _remove(root / rel)
            _remove_emptied(root, root / rel)
    for rel, how in changed:
        if how == "created":
            continue
        path = root / rel
        _remove(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        held = copy[rel]
        if isinstance(held, str):
            path.symlink_to(held)
        else:
            path.write_bytes(held)
    return [f"{_line(rel, how)} (the change was taken back)" for rel, how in changed]

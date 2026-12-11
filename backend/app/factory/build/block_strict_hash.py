"""The strict hash of a block folder: raw bytes, every file on disk.

Owner's ruling (12 Dec): a fetched Store block is STRICTLY byte-identical to
the Store. ``strict_block_hash`` is that one comparison's number. Unlike
``store_override.tree_hash`` and ``blocks_lock.block_content_hash`` it does
not turn CRLF into LF and does not limit itself to git-tracked files: a
changed line ending or an added file changes the hash.

For each regular file, in sorted order of its relative POSIX path, the
stream carries the path, a NUL, the byte length in decimal, a NUL, then the
raw bytes. A path holds no NUL and the length says where the bytes end, so
two different trees never give the same stream. Only interpreter cache
folders named ``__pycache__`` are left out.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import List, Tuple

#: Interpreter cache folders, the only thing the strict hash leaves out.
CACHE_DIR = "__pycache__"


class BlockStrictHashError(Exception):
    """The folder cannot be hashed strictly; ``reason`` names the path."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _regular_files(root: Path) -> List[Tuple[str, Path]]:
    found: List[Tuple[str, Path]] = []
    pending = [root]
    while pending:
        current = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if entry.name != CACHE_DIR:
                        pending.append(path)
                elif entry.is_file(follow_symlinks=False):
                    found.append((path.relative_to(root).as_posix(), path))
                else:
                    raise BlockStrictHashError(
                        f"{path.relative_to(root).as_posix()} under {root} is neither a regular file nor a directory"
                    )
    return sorted(found, key=lambda item: item[0])


def strict_block_hash(folder: Path) -> str:
    """sha256 over every regular file under ``folder``, raw bytes, path and length framed."""
    root = Path(folder)
    if root.is_symlink() or not root.is_dir():
        raise BlockStrictHashError(f"{root} is not a directory on disk")
    digest = hashlib.sha256()
    for rel, path in _regular_files(root):
        data = path.read_bytes()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\0")
        digest.update(data)
    return "sha256:" + digest.hexdigest()

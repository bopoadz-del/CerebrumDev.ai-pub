"""Shared ground for running a built product in step 8: a fresh copy of the
product root for one round, the minimal environment plus the sealed start
settings, the Dockerfile fact, and the check that step 7 has ended.

These were the product-run helpers of the old probe Tester; they are not the
probe language and are kept here for the code-generated Tester (``qa_tester``),
which copies the product to clean ground and runs the generated pytest module
against it in-process.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, Optional, Protocol, Sequence, Tuple

from app.factory.flow.build_selftest import minimal_env, packages_dir
from app.factory.flow.codewhale_worker import WORKER_CLI_HOME_DIR
from app.factory.flow.own_files import is_factory_record


class BuildNotEnded(RuntimeError):
    """Step 7 has not ended for the round being tested."""


class _Start(Protocol):
    argv: Sequence[str]
    port: int
    health: str


class BuiltProduct(Protocol):
    build_id: str
    round: int
    status: str
    start: Optional[_Start]


def require_build_ended(build: BuiltProduct, round_: int) -> _Start:
    """The build's ``start`` when step 7 ended for ``round_``; else refuse."""
    if build.status != "BUILT":
        raise BuildNotEnded(f"the build is {build.status}, not BUILT")
    if build.round != round_:
        raise BuildNotEnded(f"the build is round {build.round}; round {round_} is being tested")
    if build.start is None:
        raise BuildNotEnded("the build declares no start")
    return build.start


def dockerfile_sha256(product_root: Path) -> Optional[str]:
    path = Path(product_root) / "Dockerfile"
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


ROUND_SKIP_DIRS = frozenset({
    WORKER_CLI_HOME_DIR, ".codewhale", ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})


def _root_forms(product_root: Path) -> List[str]:
    """The product root as it may be written in a value: as given and resolved,
    longest first so the longer form is replaced before a shorter one."""
    given = str(Path(product_root))
    resolved = str(Path(product_root).resolve())
    return sorted({given, resolved}, key=len, reverse=True)


def repoint_setting(product_root: Path, ground: Path, value: str, holder: Optional[Path] = None) -> str:
    """``value`` as the product run from ``ground`` must see it. Only where a
    path lands is read, never the setting's name or wording.

    - Every place the product root's path stands in the value, followed by a
      separator or the end of the value (a path, a ``sqlite:///`` address, a
      ``key=path`` pair), becomes the same place inside ``ground``.
    - An absolute path outside the root that does not exist when the round
      starts would be made by the product in round 1 and found again in round
      2: it becomes the same path under ``holder``'s ``outside`` folder (made
      as deep as the original's deepest existing folder), which goes with the
      round. An outside path that exists is left as it is, and so is one
      with no existing folder below the filesystem root (a URL prefix such
      as a route is no place the product stores data).
    - A relative path already resolves against the working folder, which is
      ``ground``; any other value is left as it is."""
    moved = value
    for form in _root_forms(product_root):
        moved = re.sub(re.escape(form) + r"(?=[/\\]|$)", lambda _m: str(ground), moved)
    if moved != value or holder is None:
        return moved
    path = Path(value)
    if not path.is_absolute() or path.exists():
        return value
    existing = next(parent for parent in path.parents if parent.exists())
    if existing == Path(path.anchor):
        # Nothing of it exists below the filesystem root: no path the product
        # could make there (a URL prefix, a route), so it is no stored data.
        return value
    relocated = Path(holder) / "outside" / path.relative_to(path.anchor)
    (Path(holder) / "outside" / existing.relative_to(existing.anchor)).mkdir(parents=True, exist_ok=True)
    return str(relocated) + (os.sep if value.endswith(("/", os.sep)) else "")


def _round_ignore(root: Path, folder: str, names: List[str]) -> List[str]:
    """For ``copytree``: the coder's folders (``ROUND_SKIP_DIRS``), the Factory's own
    papers of the build, which no user of the product gets, and every
    entry that is not a regular file, a folder or a link (a socket, a pipe, a
    device), which no copy can take."""
    skipped = []
    for name in names:
        if is_factory_record((Path(folder) / name).relative_to(root)):
            skipped.append(name)
            continue
        mode = os.lstat(os.path.join(folder, name)).st_mode
        if name in ROUND_SKIP_DIRS or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            skipped.append(name)
    return skipped


def _retarget_links(root: Path, ground: Path) -> None:
    """A link copied as it was still points where it pointed. One whose target
    lands inside the product root would write through to the root, so it is
    pointed at the same place inside ``ground``; a link that is relative or
    lands outside the root is kept as it is."""
    for folder, dirs, files in os.walk(ground):
        for name in [*dirs, *files]:
            link = Path(folder) / name
            if not link.is_symlink():
                continue
            target = Path(os.readlink(link))
            if not target.is_absolute():
                continue
            try:
                inside = target.resolve().relative_to(root)
            except ValueError:
                continue
            link.unlink()
            link.symlink_to(ground / inside, target_is_directory=(ground / inside).is_dir())


@contextmanager
def round_ground(
    product_root: Path, settings: Optional[Mapping[str, str]]
) -> Iterator[Tuple[Path, Dict[str, str]]]:
    """A fresh copy of the product root, outside it, for one Tester round, and
    the start settings re-pointed for that copy (``repoint_setting``).

    The product runs in the copy, so what it writes while the Tester runs it
    (stored data, uploads, a database) never reaches the next round, the
    Grader's evidence or the package; the copy is removed when the round ends,
    however it ends, and the product root is left as it was found. The copy
    leaves out the coder's own folders (``ROUND_SKIP_DIRS``), the Factory's papers
    of the build (``is_factory_record``) and what is not a file, folder or link; a link into the root points into the copy. The
    packages the Factory installed beside the root
    (``build_selftest.packages_dir``) are copied beside the copy, so the product
    imports them as it does from the root and its imports never write into the
    original; the copy goes with the round."""
    root = Path(product_root).resolve()
    holder = Path(tempfile.mkdtemp(prefix="tester_round_"))
    try:
        ground = holder / root.name
        shutil.copytree(root, ground, symlinks=True, ignore=partial(_round_ignore, root))
        _retarget_links(root, ground)
        if packages_dir(root).is_dir():
            shutil.copytree(packages_dir(root), packages_dir(ground), symlinks=True)
        yield ground, {name: repoint_setting(root, ground, value, holder) for name, value in (settings or {}).items()}
    finally:
        shutil.rmtree(holder)


def start_env(root: Path, settings: Optional[Mapping[str, str]]) -> Dict[str, str]:
    """``minimal_env`` plus the QA brief's start settings, and nothing else."""
    return {**minimal_env(Path(root)), **dict(settings or {})}

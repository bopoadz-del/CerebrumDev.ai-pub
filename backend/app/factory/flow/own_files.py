"""Whether what stands in a product folder is the product's own.

A link, and a file that has a second name, may hold what lies outside the
product: the sealed QA lists, a file of the server. Nothing of that kind is
packed or saved, so a product that needs one would be handed over without it.
Step 7 therefore does not close such a build: the Writer is told which file it
is and writes the file itself.

The Factory's own papers of a build stand in the product's folder too. Which they are is
said here once (``is_factory_record``): the zip, the saved branch, the Grader's reading, the
Tester's copy and the product that is used in a browser all leave them out by it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable, Iterable, List


RECORDS_DIR = "docs"
STOPS_DIR = "flow_stops"
#: The Factory's own records in ``docs/``: none is the product's, also when a plan lists one.
FACTORY_RECORDS = frozenset({
    "architect_note.md", "architect_order.json", "block_certificate.json", "blocks_collected.json", "build_brief.md", "build_ledger.json",
    "build_receipt.json", "chat_brief.json", "close_declaration.json", "coder_brief.md", "coder_control.json", "flow_error.json",
    "flow_ledger.jsonl", "flow_run.json", "flow_stop.json", "plan_review.json", "plan_review_rounds.json", "saved.json", "store_gate.json",
    "store_recommendations.json", "work_plan.json", "work_plan.md", "writer_argv.json", "writer_progress.jsonl", "writer_prompt.txt",
})


def is_factory_record(relative: Path) -> bool:
    """The Factory's own paper of the build: the plan, the brief, the reviews. What a plan
    says is no proof of the product."""
    parts = relative.parts
    return parts[0] == RECORDS_DIR and (
        (len(parts) == 2 and relative.name.lower() in FACTORY_RECORDS) or (len(parts) > 2 and parts[1] == STOPS_DIR)
    )


def is_its_own(root: Path, rel: Path) -> bool:
    """The path lies in ``root`` by itself: neither it nor a folder above it is a
    link, and a file has no second name. ``root`` is a resolved path."""
    path = root / rel
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or path.resolve() != path:
        return False
    return not path.is_file() or path.stat().st_nlink == 1


def not_its_own(product_root: Path, skipped: Iterable[str]) -> List[str]:
    """Every link and every file with a second name in the product, in path
    order; ``skipped``: the folders of tools, which are no part of it."""
    root, away, found = Path(product_root).resolve(), frozenset(skipped), []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in away]
        for name in (*dirs, *files):
            rel = (Path(folder) / name).relative_to(root)
            if not is_its_own(root, rel):
                found.append(rel.as_posix())
    return sorted(found)


def copy_own_files(src: Path, dest: Path, goes: Callable[[Path], bool]) -> List[str]:
    """Copy into ``dest`` every file of ``src`` that is its own and that ``goes`` lets through
    (asked for a folder too: one it refuses is not looked into). Returns what was left out
    because it is not the folder's own."""
    root, left = Path(src).resolve(), []
    for folder, dirs, files in os.walk(root):
        here = Path(folder).relative_to(root)
        dirs[:] = sorted(name for name in dirs if goes(here / name))
        for name in [*dirs, *sorted(files)]:
            rel = here / name
            path = root / rel
            if not goes(rel):
                continue
            if not is_its_own(root, rel):
                left.append(rel.as_posix())
            elif path.is_file():
                out = Path(dest) / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, out)
    return left


def holds_packages(folder: Path) -> bool:
    """A folder that a tool installed packages into, whatever the coder called it: a Python
    environment, or the target of an install. It is told by what the tool writes there."""
    return (folder / "pyvenv.cfg").is_file() or any(folder.glob("*.dist-info"))


def make_way(path: Path) -> None:
    """Take away a link or a folder that stands where the Factory writes a file of
    its own; what a link points at is not touched."""
    if path.is_symlink():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def replace_text(path: Path, text: str) -> None:
    """Write one of the Factory's papers so that a reader meanwhile finds the whole old
    file or the whole new one."""
    make_way(path)
    beside = path.with_name(path.name + ".part")
    beside.write_bytes(text.encode("utf-8"))
    beside.replace(path)

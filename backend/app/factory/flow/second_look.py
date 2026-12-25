"""The product as a step-7 pass closed it, kept while the Writer looks at it once more.

The Writer gets one more pass on a build that closed, to write the tests his sheet
lacks (``build_round``). That pass may break what worked, so the files are copied
first, into the QA root, where no Writer reaches them. ``put_back`` makes the product
what it was: what the pass wrote is taken away, what it changed or deleted is written
again. A server that stops in the middle leaves the copy (``kept``), and the next run
of step 7 puts it back and goes on from there.

The files are the product's own and the two papers the close left, the build receipt
and the close declaration. The Factory's other papers (the run record, the ledger,
the owner's stop) go on as they are, and the folders of tools are nobody's product.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import List

from app.factory.flow import own_files
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.close_declaration import CLOSE_DECLARATION_RELPATH
from app.factory.flow.grader import WORKSPACE_DIRS, is_factory_record, product_tree

FOLDER = "second_look"
FILES = "files"
#: Written last: a copy without it was cut short and is no copy.
MARK = "closed.json"
_PAPERS = frozenset({Path(RECEIPT_RELPATH), CLOSE_DECLARATION_RELPATH})


def _files(root: Path) -> List[Path]:
    return [rel for rel in product_tree(root, set(WORKSPACE_DIRS)) if rel in _PAPERS or not is_factory_record(rel)]


def keep(root: Path, qa_root: Path, receipt: BuildReceipt) -> None:
    """Copy the product as this receipt closed it."""
    drop(qa_root)
    folder = Path(qa_root) / FOLDER
    for rel in _files(root):
        (folder / FILES / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(root) / rel, folder / FILES / rel)
    (folder / MARK).write_text(json.dumps({"build_id": receipt.build_id, "round": receipt.round}), encoding="utf-8")


def kept(qa_root: Path, build_id: str, round_: int) -> bool:
    """Whether a whole copy of this build's round waits to be put back."""
    try:
        said = json.loads((Path(qa_root) / FOLDER / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return said == {"build_id": build_id, "round": round_}


def put_back(root: Path, qa_root: Path) -> None:
    """Make the product what it was when it was kept. The copy stays until ``drop``."""
    root, copy = Path(root), Path(qa_root) / FOLDER / FILES
    for name in own_files.not_its_own(root, WORKSPACE_DIRS):  # a link is taken away, never written through
        (root / name).unlink(missing_ok=True)
    had = {path.relative_to(copy) for path in copy.rglob("*") if path.is_file()}
    for rel in _files(root):
        if rel not in had:
            (root / rel).unlink()
    for rel in sorted(had):
        for folder in reversed(rel.parents):
            if (root / folder).is_file():
                (root / folder).unlink()
        own_files.make_way(root / rel)
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(copy / rel, root / rel)


def drop(qa_root: Path) -> None:
    shutil.rmtree(Path(qa_root) / FOLDER, ignore_errors=True)

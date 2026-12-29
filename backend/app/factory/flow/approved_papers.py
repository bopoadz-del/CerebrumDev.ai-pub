"""The papers a build was approved on stay as they were approved while the Writer works.

The plan, the order, the brief, the review and the list of the Store's parts stand in the
product's folder, where the Writer and every tool it runs can reach them: a formatter over the
whole folder is enough to change one. ``plan_review.require_approved`` then finds a paper that
is not the approved one, and the build ended there. A copy is kept beside the sealed lists,
where no Writer reaches it, and after each pass a paper that differs is written again from it.

What the Factory changes on purpose (``plan_audit.put_in_force``) goes into the copy with it.
That may happen while a pass runs, on another thread, so both hold ``PAPERS_LOCK``.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Dict, List, Optional

from app.factory.flow import own_files, plan_review
from app.factory.flow.collector import COLLECTION_RELPATH

RECORD = "approved_papers.json"
PAPERS = (
    plan_review.PLAN_RELPATH, plan_review.PLAN_JSON_RELPATH, Path(plan_review.ORDER_RELPATH).as_posix(),
    Path(plan_review.BRIEF_RELPATH).as_posix(), plan_review.REVIEW_RELPATH, COLLECTION_RELPATH.as_posix(),
)
PAPERS_LOCK = threading.RLock()


def _kept(qa_root: Path, build_id: str) -> Optional[Dict[str, str]]:
    """This build's papers; None when none are kept: those of another build are none."""
    try:
        kept = json.loads((Path(qa_root) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ours = isinstance(kept, dict) and kept.get("build_id") == build_id and isinstance(kept.get("papers"), dict)
    return kept["papers"] if ours else None


def _keep(root: Path, qa_root: Path, build_id: str) -> None:
    papers = {rel: (Path(root) / rel).read_bytes().decode("utf-8") for rel in PAPERS if (Path(root) / rel).is_file()}
    Path(qa_root).mkdir(parents=True, exist_ok=True)
    own_files.replace_text(Path(qa_root) / RECORD, json.dumps({"build_id": build_id, "papers": papers}) + "\n")


def stand(root: Path, qa_root: Path, build_id: str) -> None:
    """Before a round: the papers stand as they were kept; a build that has none kept yet
    keeps those it has, once they are the approved ones."""
    with PAPERS_LOCK:
        if _kept(qa_root, build_id) is None:
            plan_review.require_approved(root)
            _keep(root, qa_root, build_id)
        else:
            put_back(root, qa_root, build_id)


def put_back(root: Path, qa_root: Path, build_id: str) -> List[str]:
    """Write again every paper that is not as it was kept, and name it."""
    with PAPERS_LOCK:
        changed: List[str] = []
        for rel, text in (_kept(qa_root, build_id) or {}).items():
            path = Path(root) / rel
            if path.parent.is_symlink() or path.parent.is_file():  # before any is read: a link holds what lies elsewhere
                path.parent.unlink()
            if path.is_file() and not path.is_symlink() and path.read_bytes() == text.encode("utf-8"):
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            own_files.replace_text(path, text)
            changed.append(rel)
        return changed


def renew(root: Path, qa_root: Path, build_id: str) -> None:
    """The Factory itself changed a paper: the copy is of what stands now."""
    with PAPERS_LOCK:
        if _kept(qa_root, build_id) is not None:
            _keep(root, qa_root, build_id)

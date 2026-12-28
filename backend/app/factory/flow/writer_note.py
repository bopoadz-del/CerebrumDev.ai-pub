"""The one note the Writer gets while he builds: ``docs/ARCHITECT_NOTE.md``.

A Writer's pass has no way to receive a message, so what is said to him after it started
stands in one file in his folder, and he looks. Each part is headed with who wrote it. The
Factory writes the file and records its hash beside a copy in the QA root, where no Writer
reaches; his close declaration names the hash of the note as he read it. A note that has
changed since, by whoever's hand, is a note he has not read.

The path has one home, here: the first message, the delivery and the close check read it.
The file is one of the Factory's papers (``own_files``), so it goes nowhere with the product.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from app.factory.flow import own_files
from app.factory.flow.close_declaration import CLOSE_DECLARATION_RELPATH, NOTE

NOTE_RELPATH = Path(own_files.RECORDS_DIR) / "ARCHITECT_NOTE.md"
#: In the QA root: the parts of the note, and the copy of the file as it was delivered.
RECORD = "writer_note.json"
TITLE = "# NOTE TO THE WRITER"


def _record(qa_root: Path, build_id: str) -> Dict[str, Any]:
    """What was delivered to this build's Writer; empty when nothing was."""
    try:
        record = json.loads((Path(qa_root) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) and record.get("build_id") == build_id else {}


def _text(parts: Sequence[Dict[str, str]]) -> str:
    return "\n\n".join([TITLE, *(f"## {part['heading']}\n\n{part['text']}" for part in parts)]) + "\n"


def _hash(path: Path) -> Optional[str]:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else None


def _write(root: Path, text: str) -> None:
    path = Path(root) / NOTE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    own_files.make_way(path)
    path.write_bytes(text.encode("utf-8"))


def deliver(root: Path, qa_root: Path, build_id: str, *, by: str, heading: str, lines: Sequence[str]) -> None:
    """Put one part into the note, and record the note as it now stands. ``by`` names the
    part: the same one again takes the place of what it said before. The caller has made
    sure that no line holds a text of the sealed lists."""
    text = "\n".join(line.rstrip() for line in lines).strip()
    parts: List[Dict[str, str]] = [part for part in _record(qa_root, build_id).get("parts", []) if part["by"] != by]
    parts.append({"by": by, "heading": heading, "text": text})
    whole = _text(parts)
    record = {"build_id": build_id, "sha256": hashlib.sha256(whole.encode("utf-8")).hexdigest(), "parts": parts}
    Path(qa_root).mkdir(parents=True, exist_ok=True)
    kept = Path(qa_root) / RECORD
    beside = kept.with_suffix(".part")
    beside.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    beside.replace(kept)
    _write(root, whole)


def has(qa_root: Path, build_id: str, by: str) -> bool:
    return any(part["by"] == by for part in _record(qa_root, build_id).get("parts", []))


def given(qa_root: Path, build_id: str) -> str:
    """Everything this build's Writer has been told in the note, which he therefore holds."""
    parts = _record(qa_root, build_id).get("parts", [])
    return _text(parts) if parts else ""


def stand(root: Path, qa_root: Path, build_id: str) -> None:
    """Before a round: the note of this build is in the Writer's folder as it was delivered,
    and one of another build is not."""
    text = given(qa_root, build_id)
    if text:
        _write(root, text)
    else:
        own_files.make_way(Path(root) / NOTE_RELPATH)
        (Path(root) / NOTE_RELPATH).unlink(missing_ok=True)


def unread(root: Path, qa_root: Path, build_id: str) -> Optional[str]:
    """Why the close declaration does not show that the Writer read the note in force, as a
    fact for him; None when it does, or when there is no note. A file that is not the one
    that was delivered is written again."""
    record = _record(qa_root, build_id)
    if not record:
        return None
    name = NOTE_RELPATH.as_posix()
    if _hash(Path(root) / NOTE_RELPATH) != record["sha256"]:
        _write(root, _text(record["parts"]))
        return (
            f"the note at {name} was not the one the Factory wrote, and stands there again as it was written: read it again, "
            f'and name its sha256 as "{NOTE}" in the close declaration'
        )
    try:
        said = json.loads((Path(root) / CLOSE_DECLARATION_RELPATH).read_text(encoding="utf-8")).get(NOTE)
    except (OSError, ValueError, AttributeError):
        said = None
    if isinstance(said, str) and said.strip().lower() == record["sha256"]:
        return None
    what = "the note has changed since you read it" if said else "it does not say that you read the note"
    return (
        f"the close declaration is of another note than the one in force, or of none ({what}): read {name}, build what it "
        f'corrects, and name the sha256 of the file as you read it as "{NOTE}"'
    )


def instructions(qa_root: Path, build_id: str) -> List[str]:
    """What a pass of the Writer is told of a note that is there when it starts."""
    if not _record(qa_root, build_id):
        return []
    name = NOTE_RELPATH.as_posix()
    return [
        f"A note to you stands at {name}, each part headed with who wrote it. Read it before you start and once more before you "
        "close: it may have changed since an earlier pass read it. What it corrects in the technical part of the plan wins over "
        "the plan. Nobody waits for an answer to it. A helper sees none of your messages: hand on to each what the note corrects "
        "in its files. Never change the note.",
        close_instruction(),
    ]


def coming() -> List[str]:
    """What the first message says when the audit goes on while he builds."""
    name = NOTE_RELPATH.as_posix()
    return [
        "The Architect goes through the technical part of the plan now, line by line, while you build: the fields and types, the "
        f"samples, what each route does and what is called before it, what each file is for. One note with his corrections will come "
        f"while you work. No message can reach you, so you have to look: it will be the file {name}, and the plan's own files in "
        f"{own_files.RECORDS_DIR}/ are then the corrected ones.",
        "Start now, with what is least likely to change, and do not wait for it. Look for the file after each part you finish, and "
        "always once more before you close. What it corrects wins over the technical part of the plan you were given, also in what you "
        "have already built and tested.",
        "A helper sees none of your messages: hand on to each helper you started what the note corrects in its files.",
        "The note needs no answer. That takes nothing else away: the further look at rows of the sheet with no test and the walk "
        "through the pages after you close stay as they are. Never change the note.",
        close_instruction(),
    ]


def close_instruction() -> str:
    return (
        f'In the close declaration say that you read the note: "{NOTE}": "<the sha256 of {NOTE_RELPATH.as_posix()} as you read it, '
        'worked out from the file>".'
    )

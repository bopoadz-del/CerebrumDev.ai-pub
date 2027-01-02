"""Step 8's Grader: the LLM judges the Grading List and the level; code checks.

The model leads: it reads the product's own files and says, per Grading List
item, ``met`` or ``not_met`` with a quoted excerpt as evidence, and names any
breach of the build's level. Code produces the facts and checks the reply:

* the product's files are read by :func:`collect_evidence` (a fact, no judgment);
* every Grading List item gets exactly one verdict, and no other id appears;
* a ``met`` verdict's evidence, and a level breach's, must be an excerpt of at
  least ``MIN_QUOTE`` characters that is really in the product file it names
  (whitespace aside), so a verdict cannot cite what is not there; a breach that
  says "none" is none;
* a reply that fails a check goes back to the model with the reason, at most
  ``reply_returns`` times; then :class:`GraderRefused`. No receipt is written
  for a refused reply: our own failure is never a PASS and never a FAIL.

A breach of the level fails the Grader even when the list did not name it;
a finding that breaks nothing, or that no item asks for, is a note (``advisory``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from app.factory.flow import levels
from app.factory.flow.build_facts import PLAN_JSON_RELPATH, FactsError, plan_files
from app.factory.flow.qa_brief import GradingItem, cover_key
from app.factory.flow.qa_receipts import GraderReceipt, ItemVerdict, write_grader_receipt
from app.factory.flow.collector import (
    PACKS_VENDOR_RELPATH,
    VENDOR_RELPATH,
    CollectError,
    Collection,
    load_collection,
)
from app.factory.flow.factory_stamp import STORE_RELPATH
from app.factory.flow.own_files import holds_packages, is_factory_record
from app.factory.flow.qa_ground import BuiltProduct, require_build_ended

Messages = List[Dict[str, str]]
LlmCall = Callable[[Messages], Any]


class GradingListMalformed(ValueError):
    """The Grading List has no item."""


class GraderRefused(RuntimeError):
    """The model's reply failed a check after the allowed returns."""


#: Folder names under a product root that are never the product: the coder
#: CLI's own home and state, VCS internals, installed packages, bytecode and
#: the caches and environments tools build beside the source. A test holds
#: this set equal to the Writer worker's own lists (``codewhale_worker``), less
#: ``vendor`` (a pulled block is part of the product the Grader reads), plus
#: the CLI's state folder ``.codewhale``; each name is tested as skipped.
WORKSPACE_DIRS = frozenset({
    ".codewhale-home", ".codewhale", ".git", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv",
})


COPIES_ENTRY = "vendor (files copied from the Store)"
NOT_SHOWN_ENTRY = "(files of the product that are not shown)"
MOST_NAMED = 200


def _collected(root: Path) -> Collection:
    try:
        return load_collection(root)
    except CollectError:
        return Collection(uses=[])


def _copies(collected: Collection) -> Dict[Path, str]:
    """The folders of the blocks and packs the Collector says it copied, each with the
    name of the card that says what the copy is. They are the folders the Store gate
    compares; any other folder beside them is somebody's own work and is shown whole."""
    return {
        **{VENDOR_RELPATH / block_id: "block.json" for block_id in collected.pulled},
        **{PACKS_VENDOR_RELPATH / pack_id: "manifest.json" for pack_id in collected.packs},
    }


def _hidden(relative: Path, copies: Mapping[Path, str]) -> bool:
    """Whether the file belongs to a copy and is not its card."""
    for folder, card in copies.items():
        depth = len(folder.parts)
        if relative.parts[:depth] == folder.parts:
            return relative.parts[depth:] != (card,)
    return False


def _planned(root: Path) -> Set[str]:
    """The files the approved plan names; none when there is no plan to read."""
    try:
        return set(plan_files((root / PLAN_JSON_RELPATH).read_bytes())[0])
    except (OSError, FactsError):
        return set()


def product_tree(root: Path, skipped: Set[str]) -> List[Path]:
    """Every file under *root*, as a path under it, in path order. A folder that is not
    the product is not entered: the coder's own, and one a tool installed packages into."""
    found: List[Path] = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in skipped and not holds_packages(Path(folder) / name)]
        found += [(Path(folder) / name).relative_to(root) for name in files]
    return sorted(found)


def collect_evidence(
    product_root: Path, *, max_bytes: int, skip_dirs: Sequence[str] = tuple(sorted(WORKSPACE_DIRS))
) -> Dict[str, str]:
    """What the Grader reads of the product, as ``{relative path: text}``: the files the
    approved plan names first, then what else the Writer built, then the cards of what was
    copied, the small ones before the large, until ``max_bytes`` is full.

    A product is never refused for its size. What found no room is named with its size
    (``NOT_SHOWN_ENTRY``), and the Grader is told that it is there: three finished products
    were not graded because something beside them had filled the limit, each time something
    else (the coder's home, the copied blocks, the Factory's papers).

    No evidence are the folders of tools (``product_tree``), the Factory's own papers
    (``is_factory_record``) and a file that is not UTF-8 text. The blocks and packs the
    Collector copied (``_copies``) are the Store gate's to compare: of each copy the card
    is shown and the other files are named. The Store files the blocks run on are counted;
    what stands beside them is named, and shown when it is code."""
    root = Path(product_root)
    collected, planned = _collected(root), _planned(root)
    copies, named, beside = _copies(collected), [], []
    waiting: List[Tuple[int, int, str, str]] = []
    for relative in product_tree(root, set(skip_dirs)):
        rel = relative.as_posix()
        if is_factory_record(relative):
            continue
        if collected.store_files and relative.is_relative_to(STORE_RELPATH):
            copied = relative.relative_to(STORE_RELPATH).as_posix() in collected.store_files
            if not copied:
                beside.append(rel)
            if copied or relative.suffix != ".py":
                continue
        if _hidden(relative, copies):
            named.append(rel)
            continue
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        card = any(relative.is_relative_to(folder) for folder in copies)
        waiting.append((0 if rel in planned else 2 if card else 1, len(text.encode("utf-8")), rel, text))
    shown: Dict[str, str] = {}
    left_out: List[str] = []
    room = max_bytes
    for _, size, rel, text in sorted(waiting):
        if size <= room:
            shown[rel] = text
            room -= size
        else:
            left_out.append(f"{rel} ({size} bytes)")
    files = dict(sorted(shown.items()))
    if collected.store_files:
        named.append(f"{STORE_RELPATH.as_posix()}/: {len(collected.store_files)} files the blocks run on")
    if named:
        files[COPIES_ENTRY] = (
            "These files are the Store's, copied as they are. The Store gate compares each with the Store; "
            "only the card of each copy is shown here.\n" + "\n".join(named)
        )
        if beside:
            files[COPIES_ENTRY] += "\nNot the Store's, put there since: " + ", ".join(beside[:20])
    if left_out:
        files[NOT_SHOWN_ENTRY] = (
            "These files are in the product and found no room here. Do not judge what only they could show: an item that "
            "turns on one of them is no \"not_met\" for that; say in advisory which file was not read.\n"
            + "\n".join(left_out[:MOST_NAMED])
            + (f"\nand {len(left_out) - MOST_NAMED} more" if len(left_out) > MOST_NAMED else "")
        )
    return files


def _item_ids(items: Sequence[GradingItem]) -> List[str]:
    """The ids, in order. Step 6's ``QaReply`` already refuses a missing or repeated
    id or an empty criterion; an empty list is refused here, because a PASS on no
    item is no pass."""
    if not items:
        raise GradingListMalformed("the Grading List has no item")
    return [item.id for item in items]


def _squash(text: str) -> str:
    return " ".join(text.split())


#: How long a quote is, whitespace folded, before it is evidence: a brace or a word stands in any file.
MIN_QUOTE = 20
#: What a level breach says when there is none.
NO_BREACH = ("", "none")


def _quote_fault(whose: str, entry: Mapping[str, Any], files: Mapping[str, str]) -> str:
    """Why ``entry``'s evidence is not a quote of the product file it names in "file"; "" when it is."""
    quote, name = _squash(str(entry.get("evidence", ""))), str(entry.get("file", ""))
    if len(quote) < MIN_QUOTE:
        return f"the evidence for {whose} is {len(quote)} characters; copy at least {MIN_QUOTE} from one file"
    if name not in files or name in (COPIES_ENTRY, NOT_SHOWN_ENTRY):
        return f"the evidence for {whose} names no product file in \"file\"; name the one it is copied from"
    if quote not in _squash(files[name]):
        return f"the evidence for {whose} is not an excerpt of {name}; copy it character for character (case counts) from that file"
    return ""


#: The keys of a level breach in its form.
BREACH_FORM = frozenset(("what", "evidence", "file"))


def _holds(value: Any) -> bool:
    """Whether a value of an entry says anything: a text that is not blank, or anything else that is not empty."""
    return bool(value.strip()) if isinstance(value, str) else value not in (None, [], {})


def _says_none(entry: Any) -> bool:
    """Whether an entry of level_breaches says that there is none: the word for it, or nothing at
    all. An object says so only where it holds no key but the form's own three, its "what" is that
    word or holds nothing, and it carries no quote and no file. One that says anything, in a value
    or in a key of its own, says something, whatever its "what"."""
    if isinstance(entry, dict):
        if set(entry) - BREACH_FORM:
            return False
        what = entry.get("what")
        nothing = _squash(what).strip(".").lower() in NO_BREACH if isinstance(what, str) else not _holds(what)
        return nothing and not _holds(entry.get("evidence")) and not _holds(entry.get("file"))
    return isinstance(entry, str) and _squash(entry).strip(".").lower() in NO_BREACH


def _in_words(entry: Any) -> bool:
    """Whether a level breach is in its form: an object whose "what" says it in words. The word
    for none is no breach in words: with a quote or a file beside it, it is written again."""
    return (isinstance(entry, dict) and isinstance(entry.get("what"), str)
            and _squash(entry["what"]).strip(".").lower() not in NO_BREACH)


def _breach(entry: Any) -> str:
    """What a level breach says, whitespace folded; "" where it says there is none. One that is
    not in its form is told as it was written: it is a breach until it is written again, never nothing."""
    if _says_none(entry):
        return ""
    if _in_words(entry):
        return _squash(entry["what"])
    return _squash(entry) if isinstance(entry, str) else _squash(json.dumps(entry, ensure_ascii=False, default=str))


def grading_messages(
    level_id: str,
    items: Sequence[GradingItem],
    files: Mapping[str, str],
    given: Mapping[str, str] = MappingProxyType({}),
    last: Optional[GraderReceipt] = None,
) -> Messages:
    """``given``: by its key, what a target says where an item cannot be judged without it.
    ``last``: what this seat said of the build in the round before, on the same list."""
    def shown(item: GradingItem) -> str:
        texts = [given[key] for key in map(cover_key, item.covers) if key in given]
        return "".join("\n  " + text.replace("\n", "\n  ") for text in texts)

    listing = "\n".join(f"- {item.id}: {item.criterion} (check: {item.evidence}){shown(item)}" for item in items)
    product = "\n".join(f"=== {path} ===\n{text}" for path, text in files.items())
    system = (
        "You are the Grader of a built product. Judge each Grading List item's criterion "
        "from the product's files only; the check after it is the stated way to check it. Reply with one JSON object: "
        '{"verdicts": [{"item_id", "verdict": "met" | "not_met", "evidence", "file", "why"}], '
        '"level_breaches": [{"what", "evidence", "file"}], "advisory": [{"item_id", "note", "still_right"}]}. '
        f"Give exactly one verdict per item. For \"met\", evidence is a verbatim excerpt of at least {MIN_QUOTE} characters "
        "copied from the product file named in \"file\", as the \"=== path ===\" line names it. "
        "For a criterion about an absence (something the product must not have), "
        "quote the file that would hold it if it were there, and say in \"why\" what you searched. "
        "For a file that is not there, name it in \"why\"; the \"=== path ===\" lines are the frame "
        "around each file, not product text. "
        "List in level_breaches anything the product has that "
        f"the level does not allow, each with a verbatim excerpt of at least {MIN_QUOTE} characters from the file that holds it; "
        "where there is none, the list is empty.\n"
        "How to judge. One \"not_met\" holds the whole build and sends it back, so ask of each item: is the feature "
        "there, in real code, and does it work? Read the whole path of it, the page and the server together: a rule "
        "that the server keeps is kept, whatever the page still offers, and one that only the page keeps is not. \"not_met\" is for a feature that is not there, is a stub, "
        "gives a wrong result, or lets a person do or see what the criterion forbids; \"why\" then says what that "
        "person loses, gets wrong or gets away with. If the feature works and you can name no such harm, the item is "
        "\"met\". Hold a build for how a thing is offered only when a person cannot do the main work with it, and code "
        "measured why.\n"
        "A note in advisory is one of two things and nothing else. Either no item asks for what you found: then item_id "
        "is \"\". Or an item asks for it and nothing is broken: a word, a label or a look is wrong while every step works "
        "and every result is right, such as the wrong currency's name beside a right figure: then item_id is that item, "
        "and still_right says what a person does with it and gets right all the same. What an item asks for and the "
        "product does not do, or does wrong, is \"not_met\" in the round you first see it, however small and however rare, "
        "and never a note: when you cannot write still_right truthfully, that is what you have found."
    )
    user = (
        f"Level specs:\n{levels.specs_text(level_id)}\n\n"
        "Not at this level:\n"
        + "\n".join(f"- {entry}" for entry in levels.not_at_this_level(level_id))
        + f"\n\nGrading List:\n{listing}{_last_round(last)}\n\nProduct files:\n{product}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _last_round(last: Optional[GraderReceipt]) -> str:
    """What the seat said in the round before; nothing in the first round."""
    if last is None:
        return ""
    told = [f"- {v.item_id}: {v.verdict}. {' '.join(v.why.split())}" for v in last.verdicts]
    told += [f"- the level does not allow: {breach}" for breach in last.level_breaches]
    told += [f"- note: {' '.join(note.split())}" for note in last.advisory]
    return (
        "\n\nWhat you said of this build in the round before. The Writer was told what was not met and your notes, and "
        "has worked on the product since. Judge the files as they are now. Where an item was met and is \"not_met\" now, "
        "say in \"why\" what changed in the code, or that it was so before and you had not seen it:\n" + "\n".join(told)
    )


def _note_faults(notes: Any, ids: List[str]) -> List[str]:
    """What is wrong with the notes. A note on an item of the list says what is right in
    spite of it; without that it is an item that failed, and its place is a verdict."""
    if not (isinstance(notes, list) and all(isinstance(entry, dict) for entry in notes)):
        return ["advisory must be a list of objects with item_id, note and still_right"]
    faults: List[str] = []
    for n, entry in enumerate(notes, 1):
        item = entry.get("item_id", "")
        if not str(entry.get("note") or "").strip():
            faults.append(f"advisory entry {n} has no note")
        if item and item not in ids:
            faults.append(f"advisory entry {n} names {item!r}, which is no item of the Grading List; use \"\" when no item asks for it")
        elif item and not str(entry.get("still_right") or "").strip():
            faults.append(
                f"advisory entry {n} is on {item} and does not say in still_right what a person gets right all the same; "
                "if the item asks for it and the product does not do it, the verdict is \"not_met\" and there is no note"
            )
    return faults


def _check_reply(raw: Any, ids: List[str], files: Mapping[str, str]) -> str:
    """The reason the reply is returned, or an empty string when it passes.

    Every fault found is named in the one return, numbered ``1) ... 2) ...``; a
    reply that is not in the shape is returned on that alone."""
    if not isinstance(raw, dict):
        return "the reply is not one JSON object"
    verdicts_raw = raw.get("verdicts")
    if not isinstance(verdicts_raw, list) or not all(isinstance(v, dict) for v in verdicts_raw):
        return "verdicts must be a list of objects"
    faults: List[str] = []
    seen = [v.get("item_id") for v in verdicts_raw]
    missing = [i for i in ids if i not in seen]
    extra = [i for i in seen if i not in ids]
    repeated = sorted({i for i in seen if seen.count(i) > 1 and i in ids})
    if missing or extra or repeated:
        faults.append(
            f"every Grading List item needs exactly one verdict; missing {missing}, "
            f"unknown {extra}, repeated {repeated}"
        )
    for v in verdicts_raw:
        if v.get("verdict") not in ("met", "not_met"):
            faults.append(f"the verdict for {v.get('item_id')} must be \"met\" or \"not_met\"")
        if v.get("verdict") == "met":
            faults.append(_quote_fault(str(v.get("item_id")), v, files))
    breaches = raw.get("level_breaches", [])
    if not isinstance(breaches, list):
        faults.append("level_breaches must be a list")
        breaches = []
    for entry in breaches:
        whose = f"the level breach {_breach(entry)!r}"
        if _says_none(entry):
            continue
        faults.append(_quote_fault(whose, entry, files) if _in_words(entry) else f'{whose} is not {{"what", "evidence", "file"}} with "what" in words')
    faults = [fault for fault in faults if fault]
    faults += _note_faults(raw.get("advisory", []), ids)
    return " ".join(f"{n}) {fault}" for n, fault in enumerate(faults, 1))


def run_grading(
    build: BuiltProduct,
    round_: int,
    qa_root: Path,
    items: Sequence[GradingItem],
    files: Mapping[str, str],
    *,
    fingerprint: str,
    level_id: str,
    llm: LlmCall,
    reply_returns: int,
    given: Mapping[str, str] = MappingProxyType({}),
    last: Optional[GraderReceipt] = None,
) -> GraderReceipt:
    """Ask the model, check the reply, write and return ``GRADER_RECEIPT.json``."""
    require_build_ended(build, round_)
    ids = _item_ids(items)
    messages = grading_messages(level_id, items, files, given, last)
    returned = 0
    while True:
        raw = llm(messages)
        problem = _check_reply(raw, ids, files)
        if not problem:
            break
        returned += 1
        if returned > reply_returns:
            raise GraderRefused(problem)
        reply = raw if isinstance(raw, str) else json.dumps(raw, default=str)
        messages = messages + [
            {"role": "assistant", "content": reply},
            {"role": "user", "content": f"Your reply was returned: {problem}. Send the whole reply again, corrected."},
        ]
    verdicts = [
        ItemVerdict(
            item_id=v["item_id"],
            verdict=v["verdict"],
            evidence=str(v.get("evidence", "")),
            why=str(v.get("why", "")),
        )
        for v in raw["verdicts"]
    ]
    breaches = [said for said in map(_breach, raw.get("level_breaches", [])) if said]
    clean = all(v.verdict == "met" for v in verdicts) and not breaches
    receipt = GraderReceipt(
        build_id=build.build_id,
        fingerprint=fingerprint,
        level=level_id,
        status="PASS" if clean else "FAIL",
        verdicts=verdicts,
        level_breaches=breaches,
        advisory=[str(entry["note"]) for entry in raw.get("advisory", [])],
        advisory_items=[str(entry.get("item_id") or "") for entry in raw.get("advisory", [])],
        reason="" if clean else "; ".join(
            [v.item_id for v in verdicts if v.verdict != "met"] + breaches
        ),
    )
    write_grader_receipt(qa_root, receipt)
    return receipt

"""Step 8's Grader: the LLM judges the Grading List and the level; code checks.

The model leads: it reads the product's own files and says, per Grading List
item, ``met`` or ``not_met`` with a quoted excerpt as evidence, and names any
breach of the build's level. Code produces the facts and checks the reply:

* the product's files are read by :func:`collect_evidence` (a fact, no judgment);
* every Grading List item gets exactly one verdict, and no other id appears;
* a ``met`` verdict's evidence must be an excerpt that is really in a product
  file (whitespace aside), so a verdict cannot cite what is not there;
* a reply that fails a check goes back to the model with the reason, at most
  ``reply_returns`` times; then :class:`GraderRefused`. No receipt is written
  for a refused reply: our own failure is never a PASS and never a FAIL.

A breach of the level fails the Grader even when the list did not name it;
other findings off the list are recorded as advisory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Sequence

from app.factory.flow import levels
from app.factory.flow.qa_brief import GradingItem
from app.factory.flow.qa_receipts import GraderReceipt, ItemVerdict, write_grader_receipt
from app.factory.flow.collector import (
    PACKS_VENDOR_RELPATH,
    VENDOR_RELPATH,
    CollectError,
    Collection,
    load_collection,
)
from app.factory.flow.factory_stamp import STORE_RELPATH
from app.factory.flow.qa_ground import BuiltProduct, require_build_ended

Messages = List[Dict[str, str]]
LlmCall = Callable[[Messages], Any]


class GradingListMalformed(ValueError):
    """The Grading List has no item."""


class EvidenceTooLarge(RuntimeError):
    """The product's files do not fit the budget; nothing was cut and nothing was graded."""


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


RECORDS_DIR = "docs"
STOPS_DIR = "flow_stops"
#: The Factory's own records in ``docs/``: none is the product's, also when a plan lists one.
FACTORY_RECORDS = frozenset({
    "architect_order.json", "block_certificate.json", "blocks_collected.json", "build_brief.md", "build_ledger.json",
    "build_receipt.json", "chat_brief.json", "close_declaration.json", "coder_brief.md", "coder_control.json", "flow_error.json",
    "flow_ledger.jsonl", "flow_run.json", "flow_stop.json", "plan_review.json", "saved.json", "store_gate.json",
    "store_recommendations.json", "work_plan.json", "work_plan.md", "writer_argv.json", "writer_progress.jsonl", "writer_prompt.txt",
})


def _factory_record(relative: Path) -> bool:
    """The Factory's own paper of the build: the plan, the brief, the reviews. What a plan
    says is no proof of the product, and with three of them a finished product passed the limit."""
    parts = relative.parts
    return parts[0] == RECORDS_DIR and (
        (len(parts) == 2 and relative.name.lower() in FACTORY_RECORDS) or (len(parts) > 2 and parts[1] == STOPS_DIR)
    )


COPIES_ENTRY = "vendor (files copied from the Store)"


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


def collect_evidence(
    product_root: Path, *, max_bytes: int, skip_dirs: Sequence[str] = tuple(sorted(WORKSPACE_DIRS))
) -> Dict[str, str]:
    """Every readable text file under ``product_root`` as ``{relative path: text}``,
    less the folders that are not the product (``WORKSPACE_DIRS`` by default:
    the coder's 14 MB home sat in the root and no product was ever graded).

    The blocks and packs the Collector copied from the Store (``_copies``) are not
    the Writer's work and the Store gate compares them with the Store byte for byte:
    of each copy the card is shown and the other files are named. Shown whole, the
    blocks alone passed the limit and a finished product was not graded. The Store
    files the blocks run on are counted; what stands beside them is named, and shown
    when it is code.

    The Factory's own papers in ``docs/`` are no evidence (``_factory_record``).

    A file that is not UTF-8 text is left out. If the text together passes
    ``max_bytes`` the call refuses rather than cut: a Grader that saw half the
    product would be guessing."""
    root = Path(product_root)
    skipped = set(skip_dirs)
    files: Dict[str, str] = {}
    collected = _collected(root)
    copies, named, beside = _copies(collected), [], []
    total = 0
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root)
        if skipped.intersection(relative.parts[:-1]):
            continue
        if _factory_record(relative):
            continue
        if collected.store_files and relative.is_relative_to(STORE_RELPATH):
            copied = relative.relative_to(STORE_RELPATH).as_posix() in collected.store_files
            if not copied:
                beside.append(relative.as_posix())
            if copied or relative.suffix != ".py":
                continue
        if _hidden(relative, copies):
            named.append(relative.as_posix())
            total += len(named[-1].encode("utf-8")) + 1
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        total += len(text.encode("utf-8"))
        if total > max_bytes:
            raise EvidenceTooLarge(f"the product's files pass {max_bytes} bytes; nothing was graded")
        files[relative.as_posix()] = text
    if collected.store_files:
        named.append(f"{STORE_RELPATH.as_posix()}/: {len(collected.store_files)} files the blocks run on")
    if named:
        files[COPIES_ENTRY] = (
            "These files are the Store's, copied as they are. The Store gate compares each with the Store; "
            "only the card of each copy is shown here.\n" + "\n".join(named)
        )
        if beside:
            files[COPIES_ENTRY] += "\nNot the Store's, put there since: " + ", ".join(beside[:20])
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


def grading_messages(level_id: str, items: Sequence[GradingItem], files: Mapping[str, str]) -> Messages:
    listing = "\n".join(f"- {item.id}: {item.criterion} (check: {item.evidence})" for item in items)
    product = "\n".join(f"=== {path} ===\n{text}" for path, text in files.items())
    system = (
        "You are the Grader of a built product. Judge each Grading List item's criterion "
        "from the product's files only; the check after it is the stated way to check it. Reply with one JSON object: "
        '{"verdicts": [{"item_id", "verdict": "met" | "not_met", "evidence", "why"}], '
        '"level_breaches": [...], "advisory": [...]}. '
        "Give exactly one verdict per item. For \"met\", evidence is a verbatim excerpt "
        "copied from a product file. For a criterion about an absence (something the product must not have), "
        "quote the file that would hold it if it were there, and say in \"why\" what you searched. "
        "For a file that is not there, name it in \"why\"; the \"=== path ===\" lines are the frame "
        "around each file, not product text. "
        "List in level_breaches anything the product has that "
        "the level does not allow; list other findings that no item names in advisory.\n"
        "How to judge. One \"not_met\" holds the whole build and sends it back, so ask of each item: is the feature "
        "there, in real code, and does it work? Read the whole path of it, the page and the server together: a rule "
        "that the server keeps is kept, whatever the page still offers, and one that only the page keeps is not. \"not_met\" is for a feature that is not there, is a stub, "
        "gives a wrong result, or lets a person do or see what the criterion forbids; \"why\" then says what that "
        "person loses, gets wrong or gets away with. If the feature works and you can name no such harm, the item is "
        "\"met\", also when its words ask for a little more than the product shows: write what could be better in "
        "advisory, where the user reads it as something to fix later. Never lower an item that fails to an advisory, "
        "and never hold a build for how a thing looks, is worded or is offered while the product does it right."
    )
    user = (
        f"Level specs:\n{levels.specs_text(level_id)}\n\n"
        "Not at this level:\n"
        + "\n".join(f"- {entry}" for entry in levels.not_at_this_level(level_id))
        + f"\n\nGrading List:\n{listing}\n\nProduct files:\n{product}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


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
    # The list of copied files names them; it is no text of the product, so no proof.
    corpus = [_squash(text) for path, text in files.items() if path != COPIES_ENTRY]
    for v in verdicts_raw:
        if v.get("verdict") not in ("met", "not_met"):
            faults.append(f"the verdict for {v.get('item_id')} must be \"met\" or \"not_met\"")
        if v.get("verdict") == "met":
            quote = _squash(str(v.get("evidence", "")))
            if not quote or not any(quote in text for text in corpus):
                faults.append(
                    f"the evidence for {v.get('item_id')} is not an excerpt of any product file; "
                    "copy it character for character (case counts) from one file"
                )
    for key in ("level_breaches", "advisory"):
        value = raw.get(key, [])
        if not (isinstance(value, list) and all(isinstance(entry, str) for entry in value)):
            faults.append(f"{key} must be a list of strings")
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
) -> GraderReceipt:
    """Ask the model, check the reply, write and return ``GRADER_RECEIPT.json``."""
    require_build_ended(build, round_)
    ids = _item_ids(items)
    messages = grading_messages(level_id, items, files)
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
    breaches = list(raw.get("level_breaches", []))
    clean = all(v.verdict == "met" for v in verdicts) and not breaches
    receipt = GraderReceipt(
        build_id=build.build_id,
        fingerprint=fingerprint,
        level=level_id,
        status="PASS" if clean else "FAIL",
        verdicts=verdicts,
        level_breaches=breaches,
        advisory=list(raw.get("advisory", [])),
        reason="" if clean else "; ".join(
            [v.item_id for v in verdicts if v.verdict != "met"] + breaches
        ),
    )
    write_grader_receipt(qa_root, receipt)
    return receipt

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
from app.factory.flow.qa_receipts import GraderReceipt, ItemVerdict, write_grader_receipt
from app.factory.flow.tester import BuiltProduct, require_build_ended

Messages = List[Dict[str, str]]
LlmCall = Callable[[Messages], Any]


class GradingListMalformed(ValueError):
    """The Grading List has no item, an item without an id or text, or a repeated id."""


class EvidenceTooLarge(RuntimeError):
    """The product's files do not fit the budget; nothing was cut and nothing was graded."""


class GraderRefused(RuntimeError):
    """The model's reply failed a check after the allowed returns."""


def collect_evidence(product_root: Path, *, max_bytes: int, skip_dirs: Sequence[str] = ()) -> Dict[str, str]:
    """Every readable text file under ``product_root`` as ``{relative path: text}``.

    A file that is not UTF-8 text is left out. If the text together passes
    ``max_bytes`` the call refuses rather than cut: a Grader that saw half the
    product would be guessing."""
    root = Path(product_root)
    skipped = set(skip_dirs)
    files: Dict[str, str] = {}
    total = 0
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root)
        if skipped.intersection(relative.parts[:-1]):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        total += len(text.encode("utf-8"))
        if total > max_bytes:
            raise EvidenceTooLarge(f"the product's files pass {max_bytes} bytes; nothing was graded")
        files[relative.as_posix()] = text
    return files


def _item_ids(items: Sequence[Mapping[str, Any]]) -> List[str]:
    if not items:
        raise GradingListMalformed("the Grading List has no item")
    ids: List[str] = []
    for item in items:
        item_id, text = item.get("id"), item.get("text")
        if not (isinstance(item_id, str) and item_id and isinstance(text, str) and text.strip()):
            raise GradingListMalformed(f"a grading item has no id or text: {dict(item)!r}")
        if item_id in ids:
            raise GradingListMalformed(f"two grading items share the id {item_id!r}")
        ids.append(item_id)
    return ids


def _squash(text: str) -> str:
    return " ".join(text.split())


def grading_messages(level_id: str, items: Sequence[Mapping[str, Any]], files: Mapping[str, str]) -> Messages:
    listing = "\n".join(f"- {item['id']}: {item['text']}" for item in items)
    product = "\n".join(f"=== {path} ===\n{text}" for path, text in files.items())
    system = (
        "You are the Grader of a built product. Judge each Grading List item from the "
        "product's files only. Reply with one JSON object: "
        '{"verdicts": [{"item_id", "verdict": "met" | "not_met", "evidence", "why"}], '
        '"level_breaches": [...], "advisory": [...]}. '
        "Give exactly one verdict per item. For \"met\", evidence is a verbatim excerpt "
        "copied from a product file. List in level_breaches anything the product has that "
        "the level does not allow; list other findings that no item names in advisory."
    )
    user = (
        f"Level specs:\n{levels.specs_text(level_id)}\n\n"
        "Not at this level:\n"
        + "\n".join(f"- {entry}" for entry in levels.not_at_this_level(level_id))
        + f"\n\nGrading List:\n{listing}\n\nProduct files:\n{product}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _check_reply(raw: Any, ids: List[str], files: Mapping[str, str]) -> str:
    """The reason the reply is returned, or an empty string when it passes."""
    if not isinstance(raw, dict):
        return "the reply is not one JSON object"
    verdicts_raw = raw.get("verdicts")
    if not isinstance(verdicts_raw, list) or not all(isinstance(v, dict) for v in verdicts_raw):
        return "verdicts must be a list of objects"
    seen = [v.get("item_id") for v in verdicts_raw]
    missing = [i for i in ids if i not in seen]
    extra = [i for i in seen if i not in ids]
    repeated = sorted({i for i in seen if seen.count(i) > 1 and i in ids})
    if missing or extra or repeated:
        return (
            f"every Grading List item needs exactly one verdict; missing {missing}, "
            f"unknown {extra}, repeated {repeated}"
        )
    corpus = [_squash(text) for text in files.values()]
    for v in verdicts_raw:
        if v.get("verdict") not in ("met", "not_met"):
            return f"the verdict for {v.get('item_id')} must be \"met\" or \"not_met\""
        if v.get("verdict") == "met":
            quote = _squash(str(v.get("evidence", "")))
            if not quote or not any(quote in text for text in corpus):
                return f"the evidence for {v.get('item_id')} is not an excerpt of any product file"
    for key in ("level_breaches", "advisory"):
        value = raw.get(key, [])
        if not (isinstance(value, list) and all(isinstance(entry, str) for entry in value)):
            return f"{key} must be a list of strings"
    return ""


def run_grading(
    build: BuiltProduct,
    round_: int,
    qa_root: Path,
    items: Sequence[Mapping[str, Any]],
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

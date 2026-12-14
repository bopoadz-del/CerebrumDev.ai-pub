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

The Grader's model is the independent grader setting, ``CEREBRUM_GRADER_LLM_*``,
read by the one reader in ``app.core.grader_independence`` (:func:`grader_call`).
An unset setting is refused by name; a setting that is the Writer's model, or
its model family, is refused by name: the Writer's model never grades its own
product.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlparse

from app.core import grader_independence as independent
from app.core.model_ladder import ModelUnavailable, Rung
from app.factory.flow import levels, roles
from app.factory.flow.llm import JsonCall, Post
from app.factory.flow.qa_brief import GradingItem
from app.factory.flow.qa_receipts import GraderReceipt, ItemVerdict, write_grader_receipt
from app.factory.flow.tester import BuiltProduct, require_build_ended

Messages = List[Dict[str, str]]
LlmCall = Callable[[Messages], Any]


class GradingListMalformed(ValueError):
    """The Grading List has no item."""


class EvidenceTooLarge(RuntimeError):
    """The product's files do not fit the budget; nothing was cut and nothing was graded."""


class GraderRefused(RuntimeError):
    """The model's reply failed a check after the allowed returns."""


class GraderNotConfigured(RuntimeError):
    """The independent grader setting is not all set; ``str(err)`` names the
    missing setting keys, never a value."""


class GraderNotIndependent(RuntimeError):
    """The grader setting names the Writer's model; ``str(err)`` names both settings."""


GRADER_SETTINGS = (
    independent.GRADER_LLM_KEY_ENV,
    independent.GRADER_LLM_BASE_URL_ENV,
    independent.GRADER_LLM_MODEL_ENV,
)


def _identity(base_url: str, model: str, version: str = "") -> str:
    host = urlparse(base_url).hostname or ""
    return independent._norm_identity(independent._provider_token(host), model, version)


class GraderCall(JsonCall):
    """``JsonCall`` with one rung, the grader setting's own, on the
    chat-completions wire the setting has always been called on."""

    def _rungs(self) -> List[Rung]:
        cfg = self.config
        return [
            Rung(
                provider=independent._provider_token(urlparse(cfg["base_url"]).hostname or ""),
                base_url=str(cfg["base_url"]),
                api_key=str(cfg["api_key"]),
                model=str(cfg["model"]),
            )
        ]

    def __call__(self, messages: Messages) -> Dict[str, Any]:
        try:
            return super().__call__(messages)
        except ModelUnavailable as exc:
            raise ModelUnavailable(exc.kind, f"grader ({independent.GRADER_LLM_MODEL_ENV}): {exc}", exc.attempts) from exc


def grader_call(
    *,
    env: Optional[Mapping[str, str]] = None,
    post: Optional[Post] = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> GraderCall:
    """The Grader's model call from ``CEREBRUM_GRADER_LLM_*``, refused by name
    before any call when the setting is not all set or is the Writer's model."""
    source = os.environ if env is None else env
    cfg = independent.grader_llm_config(source)
    if cfg is None:
        missing = [key for key in GRADER_SETTINGS if not str(source.get(key, "")).strip()]
        raise GraderNotConfigured(
            f"no grader configured: {', '.join(missing)} not set; "
            "the Writer's model may not grade its own product"
        )
    writer = roles.role_config("writer", source)
    refusal = independent.independence_refusal(_identity(writer["base_url"], writer["model"]), cfg)
    if refusal:
        raise GraderNotIndependent(
            f"{independent.GRADER_LLM_MODEL_ENV} may not be the Writer's model "
            f"({roles.setting_key('writer', 'MODEL')}): {refusal}"
        )
    return GraderCall(config=cfg, post=post, should_stop=should_stop)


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
    corpus = [_squash(text) for text in files.values()]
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

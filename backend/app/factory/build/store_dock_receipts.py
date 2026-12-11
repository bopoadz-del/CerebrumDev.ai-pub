"""Store dock, check 1: the Tester's and the Grader's PASS receipts are there.

Locked spec D.1 and contract 5 (``qa_receipts.v1``, read with FQA's
``read_receipts`` from the grader vault): shipping needs a Tester PASS on the
Testing List AND a Grader PASS on the Grading List. A missing receipt file, a
missing or empty record, or any verdict other than PASS fails the check, and
each failure is returned with its own reason (ruling 6.7: an empty or missing
receipt is a FAIL). An ``ERROR`` verdict is the Factory's fault (contract 5):
it is not charged to the product, but it is not a PASS, so nothing ships.

This module judges nothing about behaviour; it reads two recorded verdicts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Tuple

from app.factory.build.qa.brief import RECEIPTS_FILE, QABriefError, read_receipts

#: Who must have passed, and the name the reason prints for each.
RECEIPT_HOLDERS = (("tester", "Tester"), ("grader", "Grader"))
PASS = "PASS"


@dataclass(frozen=True)
class ReceiptsCertificate:
    ok: bool
    #: ``(holder, verdict)`` as recorded; an absent record reads ``""``.
    verdicts: Tuple[Tuple[str, str], ...]
    reasons: Tuple[str, ...]


def certify_receipts(qa_root: Path) -> ReceiptsCertificate:
    """Read ``QA_RECEIPTS.json`` under ``qa_root`` and check both PASSes."""
    try:
        data = read_receipts(Path(qa_root))
    except QABriefError as exc:
        return ReceiptsCertificate(False, (), (f"the QA receipts could not be read: {exc}",))
    if data is None:
        return ReceiptsCertificate(False, (), (f"no QA receipts: {RECEIPTS_FILE} was never written",))
    verdicts = []
    reasons = []
    for key, name in RECEIPT_HOLDERS:
        verdict = _verdict(data.get(key))
        verdicts.append((key, verdict))
        why = _refusal(name, verdict)
        if why is not None:
            reasons.append(why)
    return ReceiptsCertificate(not reasons, tuple(verdicts), tuple(reasons))


def _verdict(record: Any) -> str:
    if not isinstance(record, Mapping):
        return ""
    return str(record.get("verdict") or "").strip()


def _refusal(name: str, verdict: str) -> str | None:
    if verdict == PASS:
        return None
    if not verdict:
        return f"no {name} receipt: the {name} recorded no verdict"
    if verdict == "ERROR":
        return f"the {name} run ended in a Factory error (ERROR), so the product was not judged"
    return f"the {name} verdict is {verdict}, not PASS"

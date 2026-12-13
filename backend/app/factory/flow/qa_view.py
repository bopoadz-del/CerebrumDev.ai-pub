"""Read-only views of the Tester's and the Grader's work, for the chat (the Architect role).

This module is the ONLY reader of ``qa_root`` on the chat side. Nothing it
returns reaches the Writer: no Writer-side module imports it (pinned by
``test_qa_view_chain``), and the Writer's only door stays ``brief_compiler``.

A round is served only once the run record holds it: a step-8 entry in
``docs/FLOW_RUN.json`` names the Tester and Grader receipts with their
sha256, written after both receipts. A receipt whose bytes do not match its
round's recorded sha256 (a later round replaced it, or a round is being
written) is refused by name; a half-written round is never read.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from app.factory.flow import flow_run, qa_brief, qa_receipts

STEP = 8


class NotYourBuild(PermissionError):
    """The build is not in the asking account's own builds."""


class RoundNotServed(LookupError):
    """The asked round is not recorded, or its receipts are no longer the recorded ones."""


def require_owner(owned_build_ids: Iterable[str], build_id: str) -> None:
    """The build must be one of the asking account's own; a build id alone proves nothing."""
    if build_id not in set(owned_build_ids):
        raise NotYourBuild(f"build {build_id} is not this account's")


def _rounds(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [entry for entry in record["steps"] if entry["step"] == STEP]


def _pick(record: Dict[str, Any], round_: Optional[int]) -> int:
    rounds = _rounds(record)
    if not rounds:
        raise RoundNotServed("no step-8 round is recorded for this build yet")
    if round_ is None:
        return len(rounds)
    if isinstance(round_, bool) or not isinstance(round_, int) or not 1 <= round_ <= len(rounds):
        raise RoundNotServed(f"round {round_!r} is not recorded; the build has rounds 1 to {len(rounds)}")
    return round_


def _recorded_bytes(qa_root: Path, entry: Dict[str, Any], name: str, round_: int) -> bytes:
    sha = {f["file"]: f["sha256"] for f in entry["files"]}.get(name)
    path = Path(qa_root) / name
    data = path.read_bytes() if sha and path.is_file() else b""
    if not sha or hashlib.sha256(data).hexdigest() != sha:
        raise RoundNotServed(f"round {round_}'s {name} is not the one the run recorded; it is not served")
    return data


def _load(product_root: Path, build_id: str) -> Dict[str, Any]:
    record = flow_run.load_flow_run(product_root)
    flow_run._same_build(record, build_id, "the asked build")
    return record


def _brief(qa_root: Path, build_id: str) -> qa_brief.QaBrief:
    brief = qa_brief.load_qa_brief(qa_root)
    if brief.build_id != build_id:
        raise RoundNotServed(f"the QA brief is for build {brief.build_id}, not {build_id}")
    return brief


def _boot_of(record: Dict[str, Any], round_: int, qa_root: Path, build_id: str) -> Optional[Dict[str, Any]]:
    """The boot receipt belongs to the last recorded round only while no later step 7 began."""
    entries = record["steps"]
    last8 = max(i for i, e in enumerate(entries) if e["step"] == STEP)
    later = [e["step"] for e in entries[last8 + 1 :]]
    if round_ != len(_rounds(record)) or STEP - 1 in later:
        return None
    boot = qa_receipts.load_boot_receipt(qa_root)
    return boot.model_dump() if boot.build_id == build_id else None


def tester_work(
    owned_build_ids: Iterable[str], product_root: Path, qa_root: Path, build_id: str, round: Optional[int] = None
) -> Dict[str, Any]:
    """The Testing List, each probe's result, and the boot receipt, for one recorded round."""
    require_owner(owned_build_ids, build_id)
    record = _load(product_root, build_id)
    n = _pick(record, round)
    entry = _rounds(record)[n - 1]
    data = _recorded_bytes(qa_root, entry, qa_receipts.TESTER_FILE, n)
    receipt = qa_receipts.TesterReceipt.model_validate_json(data)
    brief = _brief(qa_root, build_id)
    return {
        "build_id": build_id,
        "round": n,
        "rounds": len(_rounds(record)),
        "testing_list": [item.model_dump(mode="json") for item in brief.testing],
        "status": receipt.status,
        "reason": receipt.reason,
        "probes": [r.model_dump() for r in receipt.results],
        "boot": _boot_of(record, n, qa_root, build_id),
    }


def grader_work(
    owned_build_ids: Iterable[str], product_root: Path, qa_root: Path, build_id: str, round: Optional[int] = None
) -> Dict[str, Any]:
    """The Grading List, the Grader's verdict per item, the level judgment and the round outcome."""
    require_owner(owned_build_ids, build_id)
    record = _load(product_root, build_id)
    n = _pick(record, round)
    entry = _rounds(record)[n - 1]
    data = _recorded_bytes(qa_root, entry, qa_receipts.GRADER_FILE, n)
    receipt = qa_receipts.GraderReceipt.model_validate_json(data)
    brief = _brief(qa_root, build_id)
    return {
        "build_id": build_id,
        "round": n,
        "rounds": len(_rounds(record)),
        "grading_list": [item.model_dump(mode="json") for item in brief.grading],
        "status": receipt.status,
        "verdicts": [v.model_dump() for v in receipt.verdicts],
        "level": receipt.level,
        "level_breaches": list(receipt.level_breaches),
        "advisory": list(receipt.advisory),
        "reason": receipt.reason,
        "round_outcome": entry["status"],
    }

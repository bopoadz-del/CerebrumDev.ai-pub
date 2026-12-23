"""Step 8's records: the boot, Tester and Grader receipts, in ``qa_root``.

``qa_root`` lies outside the product root (the Blind Rule), so the Writer
cannot read these. The store gate reads the two verdict receipts only through
:func:`load_receipts`. A receipt cannot say PASS unless its own contents
back it: the model refuses an inconsistent record when it is written and when
it is read, so a hand-edited ``PASS`` over a failed probe is refused.

There is no code-version field: a receipt names the build (``build_id``) and
the QA brief (``fingerprint``) it was made for, nothing else.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SCHEMA = "qa_receipt.v1"
BOOT_FILE = "BOOT_RECEIPT.json"
TESTER_FILE = "TESTER_RECEIPT.json"
GRADER_FILE = "GRADER_RECEIPT.json"


class ReceiptMissing(RuntimeError):
    """A receipt the store gate needs is not in ``qa_root``."""


class ReceiptMalformed(RuntimeError):
    """A receipt is not JSON, or does not hold together."""


class _Form(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ProbeResult(_Form):
    """What happened to one probe of the Testing List."""

    item_id: str = Field(min_length=1)
    ran: bool
    observation: str
    unmet: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _not_run_is_unmet(self) -> "ProbeResult":
        if not self.ran and not self.unmet:
            raise ValueError(f"probe {self.item_id} did not run and gives no reason")
        return self


class TesterReceipt(_Form):
    """``results`` are the tests of the product's functions, and they alone
    decide the status. ``notes`` are the stories that did not hold (owner, 24
    Dec: a build is held for its code and its features only): each is something
    to fix later and holds nothing."""

    schema_: Literal["qa_receipt.v1"] = Field(SCHEMA, alias="schema")
    role: Literal["tester"] = "tester"
    build_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    status: Literal["PASS", "FAIL"]
    results: List[ProbeResult]
    notes: List[ProbeResult] = Field(default_factory=list)
    reason: str = ""

    @model_validator(mode="after")
    def _status_follows_results(self) -> "TesterReceipt":
        clean = bool(self.results) and all(r.ran and not r.unmet for r in self.results)
        if self.status == "PASS" and not clean:
            raise ValueError("PASS needs every probe run and met, and at least one probe")
        if self.status == "FAIL" and clean:
            raise ValueError("FAIL with every probe run and met")
        if self.status == "FAIL" and not (self.reason or any(r.unmet for r in self.results)):
            raise ValueError("FAIL gives no reason")
        return self


class ItemVerdict(_Form):
    """The Grader's judgment of one Grading List item."""

    item_id: str = Field(min_length=1)
    verdict: Literal["met", "not_met"]
    evidence: str = ""
    why: str = ""

    @model_validator(mode="after")
    def _met_cites_evidence(self) -> "ItemVerdict":
        if self.verdict == "met" and not self.evidence.strip():
            raise ValueError(f"item {self.item_id} is met with no cited evidence")
        return self


class GraderReceipt(_Form):
    schema_: Literal["qa_receipt.v1"] = Field(SCHEMA, alias="schema")
    role: Literal["grader"] = "grader"
    build_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    level: str = Field(min_length=1)
    status: Literal["PASS", "FAIL"]
    verdicts: List[ItemVerdict]
    level_breaches: List[str] = Field(default_factory=list)
    advisory: List[str] = Field(default_factory=list)
    reason: str = ""

    @model_validator(mode="after")
    def _status_follows_verdicts(self) -> "GraderReceipt":
        clean = (
            bool(self.verdicts)
            and all(v.verdict == "met" for v in self.verdicts)
            and not self.level_breaches
        )
        if self.status == "PASS" and not clean:
            raise ValueError("PASS needs every item met, no level breach, and at least one item")
        if self.status == "FAIL" and clean:
            raise ValueError("FAIL with every item met and no level breach")
        if self.status == "FAIL" and not (
            self.reason or self.level_breaches or any(v.verdict == "not_met" for v in self.verdicts)
        ):
            raise ValueError("FAIL gives no reason")
        return self


PLAIN_PROCESS = "plain process"
"""``BootReceipt.host`` when the product was started as a plain process (no host given)."""


class BootReceipt(_Form):
    """The fact of whether the Writer's declared start command booted the
    product. ``dockerfile_sha256`` is ``None`` when the product has no
    Dockerfile; the store gate judges that, this record only states it.
    ``host`` names what booted it: ``PLAIN_PROCESS`` when step 8 was given no
    host, otherwise the host's own class name (``DockerHost``)."""

    build_id: str = Field(min_length=1)
    booted: bool
    host: str = Field(min_length=1)
    start_argv: List[str]
    dockerfile_sha256: Optional[str] = None
    health: str
    output_tail: str


def _write(qa_root: Path, name: str, receipt: _Form) -> Path:
    root = Path(qa_root)
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    staging = root / (name + ".part")
    staging.write_text(
        json.dumps(receipt.model_dump(by_alias=True), indent=2, sort_keys=True), encoding="utf-8"
    )
    os.replace(staging, target)
    return target


def write_boot_receipt(qa_root: Path, receipt: BootReceipt) -> Path:
    return _write(qa_root, BOOT_FILE, receipt)


def write_tester_receipt(qa_root: Path, receipt: TesterReceipt) -> Path:
    return _write(qa_root, TESTER_FILE, receipt)


def write_grader_receipt(qa_root: Path, receipt: GraderReceipt) -> Path:
    return _write(qa_root, GRADER_FILE, receipt)


def _read(qa_root: Path, name: str, form: Any) -> Any:
    path = Path(qa_root) / name
    if not path.is_file():
        raise ReceiptMissing(f"{name} is not in the QA root")
    try:
        return form.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ReceiptMalformed(f"{name} cannot be read: {exc}") from exc


def load_boot_receipt(qa_root: Path) -> BootReceipt:
    return _read(qa_root, BOOT_FILE, BootReceipt)


def load_receipts(qa_root: Path) -> Tuple[TesterReceipt, GraderReceipt]:
    """The Tester and Grader receipts, the only door the store gate uses.

    Both must be present and must agree on ``build_id`` and ``fingerprint``:
    a Tester PASS for one build beside a Grader PASS for another is not a pair.
    """
    tester = _read(qa_root, TESTER_FILE, TesterReceipt)
    grader = _read(qa_root, GRADER_FILE, GraderReceipt)
    if (tester.build_id, tester.fingerprint) != (grader.build_id, grader.fingerprint):
        raise ReceiptMalformed(
            "the Tester and Grader receipts are not for the same build and QA brief"
        )
    return tester, grader

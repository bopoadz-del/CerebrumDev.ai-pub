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
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SCHEMA = "qa_receipt.v1"
BOOT_FILE = "BOOT_RECEIPT.json"
TESTER_FILE = "TESTER_RECEIPT.json"
GRADER_FILE = "GRADER_RECEIPT.json"
INSPECTION_FILE = "INSPECTION_RECEIPT.json"
SECOND_INSPECTION_FILE = "SECOND_INSPECTION_RECEIPT.json"
#: The receipts of a round's inspections, the first inspector's first.
INSPECTION_FILES = (INSPECTION_FILE, SECOND_INSPECTION_FILE)
#: How the keys of the level's own items begin: one of these may be left untried, and is then named to the user.
LEVEL_KEY = "level:"
#: How the keys of an answer or a rule of the plan begin that no story showed.
PLAN_KEY = "plan:"
#: Tried where they can be; where they cannot, they hold no round and are told.
NOT_OWED = (LEVEL_KEY, PLAN_KEY)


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
    #: What a test that did not pass had called, in order: the route, what was sent, the answer.
    calls: List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _not_run_is_unmet(self) -> "ProbeResult":
        if not self.ran and not self.unmet:
            raise ValueError(f"probe {self.item_id} did not run and gives no reason")
        return self


class JudgedFault(_Form):
    """A story that did not hold, or a page finding, and whose fault the Architect says it is."""

    kind: Literal["story", "page"]
    key: str = Field(min_length=1)
    name: str
    said: str
    whose: Literal["product", "plan", "story", "factory"]
    #: Where the rule stands that the product breaks. "none": nobody wrote one, and the plan is silent.
    rule_from: Literal["plan", "level", "none"] = "none"
    rule: str = ""
    why: str

    @model_validator(mode="after")
    def _a_rule_has_words(self) -> "JudgedFault":
        if bool(self.rule) != (self.rule_from != "none"):
            raise ValueError("a rule is its words and where they stand")
        return self

    def holds(self) -> bool:
        return self.whose == "product" and self.rule_from != "none"

    def told(self) -> str:
        """For whoever is to put it right, or to know why the build is held."""
        return f"{self.said} The rule it breaks: {self.rule} ({self.why})"


class TesterReceipt(_Form):
    """``results`` are the tests of the product's functions, ``notes`` the stories that did
    not hold and ``judged`` whose fault each of these and each page finding is. A result that
    failed fails the round, and so does a fault that is the product's by a rule of the plan or
    of the level (owner, 30 Dec). Every other story and finding is a note and holds nothing."""

    schema_: Literal["qa_receipt.v1"] = Field(SCHEMA, alias="schema")
    role: Literal["tester"] = "tester"
    build_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    status: Literal["PASS", "FAIL"]
    results: List[ProbeResult]
    notes: List[ProbeResult] = Field(default_factory=list)
    judged: List[JudgedFault] = Field(default_factory=list)
    #: The tests of a call sent several times at once that showed nothing, for none was taken or no
    #: two met in the product. No fault of anybody: said to be untried, and told to nobody as wrong.
    not_shown: List[str] = Field(default_factory=list)
    reason: str = ""
    #: How long the tests took together, and how long they have. None in a receipt from before.
    seconds: Optional[float] = None
    limit_s: Optional[float] = None

    def held_for(self) -> List[JudgedFault]:
        return [one for one in self.judged if one.holds()]

    def judged_with(self, judged: List[JudgedFault]) -> "TesterReceipt":
        """This receipt with what the Architect said, and the status that follows from it."""
        held = [one for one in judged if one.holds()]
        reason = "; ".join([*([self.reason] if self.reason else []), *(one.name for one in held)])
        said = {**self.model_dump(by_alias=True), "judged": [one.model_dump() for one in judged], "reason": reason}
        return TesterReceipt.model_validate({**said, "status": "FAIL" if held else self.status})

    @model_validator(mode="after")
    def _status_follows_results(self) -> "TesterReceipt":
        clean = bool(self.results) and all(r.ran and not r.unmet for r in self.results) and not self.held_for()
        if self.status == "PASS" and not clean:
            raise ValueError("PASS needs every probe run and met, and at least one probe")
        if self.status == "FAIL" and clean:
            raise ValueError("FAIL with every probe run and met")
        if self.status == "FAIL" and not (self.reason or self.held_for() or any(r.unmet for r in self.results)):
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
    #: Beside each note the item of the list it is on; empty where no item asks for it.
    advisory_items: List[str] = Field(default_factory=list)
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


class InspectedItem(_Form):
    """One thing that was tried on the running product. ``steps`` are what code can do
    again; a fault counts once code did them again from a clean start (``replayed``)."""

    key: str = Field(min_length=1)
    status: Literal["held", "fault", "could_not_try"]
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    seen: str = ""
    expected: str = ""
    whose_words: str = ""
    replayed: bool = False
    reason: Literal["", "user_words", "level_rule", "loss", "cannot_do_main_work"] = ""
    #: False: the inspection ended, for the Factory's own reason, before it came to this item.
    come_to: bool = True

    @model_validator(mode="after")
    def _says_what_it_stands_on(self) -> "InspectedItem":
        if not self.seen.strip():
            raise ValueError(f"item {self.key} does not say what was seen")
        if self.status != "could_not_try" and not self.steps:
            raise ValueError(f"item {self.key} is {self.status} and names no step")
        if self.status == "fault" and not (self.reason and self.expected.strip()):
            raise ValueError(f"fault {self.key} gives no reason or not what should have been")
        if self.replayed and self.status != "fault":
            raise ValueError(f"item {self.key} is {self.status}; only a fault is replayed")
        if not self.come_to and self.status != "could_not_try":
            raise ValueError(f"item {self.key} is {self.status}, so it was come to")
        return self


class InspectionReceipt(_Form):
    """What came of using the running product. ``PASS``: everything that must be tried
    was tried and held. ``FAIL``: a fault was proven. ``NOT_RUN``: neither, so nothing
    can be said for the product. ``not_tried`` says in words what was left and why."""

    schema_: Literal["qa_receipt.v1"] = Field(SCHEMA, alias="schema")
    role: Literal["inspector"] = "inspector"
    build_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    status: Literal["PASS", "FAIL", "NOT_RUN"]
    items: List[InspectedItem]
    not_tried: List[str] = Field(default_factory=list)
    #: What is only untidy: for the user, to put right later. It holds nothing.
    notes: List[str] = Field(default_factory=list)
    #: Why the inspection itself could not go on: the Factory's own, no word about the product.
    ended_early: str = ""
    #: The keys it never came to because of that.
    not_come_to: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _status_follows_items(self) -> "InspectionReceipt":
        proven, untried = proven_faults(self), must_be_tried(self)
        if self.status == "PASS" and (not self.items or proven or untried or any(i.status == "fault" for i in self.items)):
            raise ValueError("PASS needs every item tried and held, a level's own item excepted")
        if (self.status == "FAIL") != bool(proven):
            raise ValueError("FAIL is a fault that was proven, and a fault that was proven is FAIL")
        if self.status == "NOT_RUN" and not self.not_tried:
            raise ValueError("NOT_RUN does not say what was not tried")
        if self.not_come_to != [i.key for i in self.items if not i.come_to] or (self.not_come_to and not self.ended_early):
            raise ValueError("not_come_to names the items that were not come to, and ended_early says why")
        return self


def proven_faults(receipt: InspectionReceipt) -> List[InspectedItem]:
    return [i for i in receipt.items if i.status == "fault" and i.replayed]


def must_be_tried(receipt: InspectionReceipt) -> List[InspectedItem]:
    """What was not tried and may not be left so. What the inspection never came to because it
    ended early is the Factory's own, and holds nothing of the product."""
    return [i for i in receipt.items if i.status == "could_not_try" and not i.key.startswith(NOT_OWED) and i.key not in receipt.not_come_to]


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


def write_inspection_receipt(qa_root: Path, receipt: InspectionReceipt, name: str = INSPECTION_FILE) -> Path:
    return _write(qa_root, name, receipt)


def load_inspection_receipt(qa_root: Path, name: str = INSPECTION_FILE) -> InspectionReceipt:
    return _read(qa_root, name, InspectionReceipt)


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

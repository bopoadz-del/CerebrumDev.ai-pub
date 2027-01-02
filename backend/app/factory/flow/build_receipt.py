"""Step 7 output: ``docs/BUILD_RECEIPT.json`` (schema ``build_receipt.v1``).

The receipt is the facts of one build round. ``status`` ``BUILT`` may only be
written when the facts allow it: no file of the manifest missing, the
self-test green, and a declared ``start``. The ``start`` block is declared by
the Writer; this module checks only its shape (whether the product really
starts is step 8's fact). The other facts (level, hashes, files written,
files missing) are never taken from a caller: ``make_receipt`` derives them
from the product root (``build_facts``), and ``write_receipt`` re-derives them
and refuses a receipt that differs.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.factory.flow.build_facts import RootFacts, derive_facts, inside_root, on_disk
from app.factory.flow.build_referee import Dispatch
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow import levels
from app.factory.flow.qa_brief import BOOT_RECEIPT_PROOF

RECEIPT_SCHEMA = "build_receipt.v1"
RECEIPT_RELPATH = "docs/BUILD_RECEIPT.json"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ReceiptError(ValueError):
    pass


class ReceiptNotFound(ReceiptError):
    pass


class ReceiptInvalid(ReceiptError):
    pass


class StartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    argv: list[str] = Field(min_length=1)
    port: int = Field(ge=1, le=65535, strict=True)
    health: str

    @field_validator("argv")
    @classmethod
    def _argv_items(cls, value: list[str]) -> list[str]:
        if not all(a for a in value):
            raise ValueError("start.argv holds an empty item")
        return value

    @field_validator("health")
    @classmethod
    def _health_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("start.health must be a path that starts with '/'")
        return value


class EnvironmentEntry(BaseModel):
    """The Writer's declaration for one environment item of the level: the
    repo-relative files that make it present."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    paths: list[str]

    @field_validator("paths")
    @classmethod
    def _in_the_product(cls, value: list[str]) -> list[str]:
        for path in value:
            if not inside_root(path):
                raise ValueError(f"{path!r} is not a path inside the product root")
        return value


def declared_environment_items(level_id: str) -> list[dict[str, str]]:
    """The level's environment items the Writer declares: every item no receipt
    proves. The one list ``environment_gaps`` holds the declaration to and the
    step-7 handoff names to the Writer (``close_declaration``)."""
    return [i for i in levels.environment_items(level_id) if i.get("proof") != BOOT_RECEIPT_PROOF]


def environment_gaps(root: Path, facts: RootFacts, environment: list[EnvironmentEntry]) -> list[str]:
    """The environment ids that are not properly declared, in level order, then
    any declared id the level does not ask for. An id is declared when exactly
    one entry names it, with one path or more, each inside the root, on disk
    and in the file manifest of the work plan."""
    wanted = [i["id"] for i in declared_environment_items(facts.level)]
    declared = [e.id for e in environment]
    gaps: list[str] = []
    for item_id in wanted:
        entries = [e for e in environment if e.id == item_id]
        ok = len(entries) == 1 and bool(entries[0].paths) and all(
            inside_root(p) and on_disk(root, p) and p in facts.manifest for p in entries[0].paths
        )
        if not ok:
            gaps.append(item_id)
    gaps += sorted({i for i in declared if i not in wanted})
    return gaps


class Takeover(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_item_id: str = Field(min_length=1)
    agent: str = Field(min_length=1)


class BuildReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_id: str = Field(alias="schema", default=RECEIPT_SCHEMA)
    build_id: str = Field(min_length=1)
    round: int = Field(ge=1, strict=True)
    status: Literal["BUILT", "NOT_BUILT"]
    level: str = Field(min_length=1)
    work_plan_sha256: str
    build_brief_sha256: str
    files_written: list[str]
    manifest_missing: list[str]
    environment: list[EnvironmentEntry] = Field(default_factory=list)
    environment_missing: list[str] = Field(default_factory=list)
    selftest: SelfTestResult
    start: StartSpec | None
    dispatches: list[Dispatch] = Field(default_factory=list)
    takeovers: list[Takeover] = Field(default_factory=list)
    #: What the Writer's sheet leaves open (``close_declaration.sheet_notes``): notes for
    #: the user, to fix later. They change no status.
    sheet_open: list[str] = Field(default_factory=list)
    #: What the plan itself still has wrong or open when the build closed: the faults its review
    #: still names (``plan_review.fault_lines``) and what its audit left open (``plan_audit.open_lines``).
    #: They stand on the label (``pilot_label.not_proven``) beside the sheet's notes.
    plan_open: list[str] = Field(default_factory=list)

    @field_validator("schema_id")
    @classmethod
    def _schema(cls, value: str) -> str:
        if value != RECEIPT_SCHEMA:
            raise ValueError(f"schema must be {RECEIPT_SCHEMA!r}")
        return value

    @field_validator("work_plan_sha256", "build_brief_sha256")
    @classmethod
    def _hash(cls, value: str) -> str:
        if not _SHA256.match(value):
            raise ValueError("a sha256 must be 64 lowercase hex characters")
        return value

    @field_validator("files_written", "manifest_missing")
    @classmethod
    def _relative(cls, value: list[str]) -> list[str]:
        for item in value:
            if not inside_root(item):
                raise ValueError(f"{item!r} is not a path inside the product root")
        return value

    @model_validator(mode="after")
    def _built_needs_facts(self) -> "BuildReceipt":
        if self.status != "BUILT":
            return self
        if self.manifest_missing:
            raise ValueError(f"BUILT with manifest files missing: {self.manifest_missing}")
        if self.environment_missing:
            raise ValueError(f"BUILT with environment items not declared: {self.environment_missing}")
        if self.selftest.exit_code != 0 or self.selftest.timed_out:
            raise ValueError("BUILT needs a green self-test (exit code 0, no timeout)")
        if self.start is None:
            raise ValueError("BUILT needs the start block the Writer declares")
        return self


#: The two statuses a step-7 round can end with, read from the receipt's own type.
BUILT, NOT_BUILT = get_args(BuildReceipt.model_fields["status"].annotation)


def make_receipt(
    root: Path,
    *,
    build_id: str,
    round: int,
    selftest: SelfTestResult,
    start: StartSpec | dict | None,
    environment: list[EnvironmentEntry | dict] | None = None,
    dispatches: list[Dispatch] | None = None,
    takeovers: list[Takeover] | None = None,
) -> BuildReceipt:
    """The receipt for the product at ``root``. Its facts come from the files;
    the status is ``BUILT`` only when those facts allow it."""
    facts = derive_facts(root)
    entries = [EnvironmentEntry.model_validate(e) for e in environment or []]
    gaps = environment_gaps(root, facts, entries)
    green = selftest.exit_code == 0 and not selftest.timed_out
    built = not facts.manifest_missing and not gaps and green and start is not None
    return BuildReceipt(
        build_id=build_id,
        round=round,
        status=BUILT if built else NOT_BUILT,
        level=facts.level,
        work_plan_sha256=facts.work_plan_sha256,
        build_brief_sha256=facts.build_brief_sha256,
        files_written=facts.files_written,
        manifest_missing=facts.manifest_missing,
        environment=entries,
        environment_missing=gaps,
        selftest=selftest,
        start=start,
        dispatches=dispatches or [],
        takeovers=takeovers or [],
    )


def write_receipt(root: Path, receipt: BuildReceipt) -> Path:
    facts = derive_facts(root)
    stated = {
        "level": receipt.level,
        "work_plan_sha256": receipt.work_plan_sha256,
        "build_brief_sha256": receipt.build_brief_sha256,
        "files_written": receipt.files_written,
        "manifest_missing": receipt.manifest_missing,
    }
    wrong = sorted(k for k, v in stated.items() if v != getattr(facts, k))
    if receipt.environment_missing != environment_gaps(Path(root), facts, receipt.environment):
        wrong.append("environment_missing")
    if wrong:
        raise ReceiptInvalid(f"the receipt states facts the product root does not bear out: {', '.join(wrong)}")
    path = Path(root) / RECEIPT_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(receipt.model_dump(by_alias=True), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def load_receipt(root: Path) -> BuildReceipt:
    path = Path(root) / RECEIPT_RELPATH
    if not path.is_file():
        raise ReceiptNotFound(f"no build receipt at {path}")
    try:
        return BuildReceipt.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, ValidationError) as exc:
        raise ReceiptInvalid(f"the build receipt at {path} is not valid: {exc}") from exc


# ---- the run record -------------------------------------------------------
#
# What is true while a round is still running: whether the owner asked it to
# stop, and whether the model call is open. The receipt is written at the
# close, so it cannot carry either. The record lives beside the product root,
# not inside it: the Writer's workspace is the product root. Each fact has its
# own file and every write replaces the whole file, so the writer of one fact
# never overwrites the other.

RUN_RECORD_SUFFIX = ".run_record"
_STOP = "stop.json"
_MODEL_CALL = "model_call.json"


class OwnerStopped(BaseException):
    """The owner asked the run to stop. A BaseException, so that no
    ``except Exception`` on the way out turns a stop into a retry or a failure."""


class StopRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested: bool = Field(strict=True)
    by: str | None = None
    at: float | None = None


class ModelCallRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    open: bool = Field(strict=True)


def run_record_dir(root: Path) -> Path:
    resolved = Path(root).resolve()
    return resolved.parent / (resolved.name + RUN_RECORD_SUFFIX)


def _write_record(root: Path, name: str, record: BaseModel) -> None:
    folder = run_record_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    handle, staging = tempfile.mkstemp(dir=folder, suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(record.model_dump_json() + "\n")
    os.replace(staging, folder / name)


def _read_record(root: Path, name: str, shape: type[BaseModel]) -> BaseModel | None:
    """The record, or None when none was written. A record that is there and
    cannot be read raises ``ReceiptInvalid``: it is not the same as none."""
    path = run_record_dir(root) / name
    try:
        return shape.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ReceiptInvalid(f"the run record at {path} could not be read: {exc}") from exc


def request_stop(root: Path, *, by: str | None = None, at: float | None = None) -> None:
    """The owner's Stop: written beside the product root, where the Writer
    cannot reach it. ``at`` is when it was pressed (epoch seconds)."""
    _write_record(root, _STOP, StopRecord(requested=True, by=by, at=at))


def clear_stop(root: Path) -> None:
    _write_record(root, _STOP, StopRecord(requested=False))


def stop_record(root: Path) -> StopRecord | None:
    """The stop record as written, or None when none was written."""
    record = _read_record(root, _STOP, StopRecord)
    return record if isinstance(record, StopRecord) else None


def stop_requested(root: Path) -> bool:
    """True once the owner asked the run to stop: the ``should_stop`` every
    flow model call is given. An unreadable record raises ``ReceiptInvalid``."""
    record = stop_record(root)
    return record is not None and record.requested


def check_stop(root: Path) -> None:
    """Call before a model call and while one runs: raises ``OwnerStopped``
    when a stop was asked for."""
    record = _read_record(root, _STOP, StopRecord)
    if record is not None and record.requested:
        raise OwnerStopped(f"the run was stopped by {record.by or 'the owner'}")


def set_model_call(root: Path, *, open: bool) -> None:
    _write_record(root, _MODEL_CALL, ModelCallRecord(open=open))


def model_call_open(root: Path) -> bool:
    record = _read_record(root, _MODEL_CALL, ModelCallRecord)
    return record is not None and record.open

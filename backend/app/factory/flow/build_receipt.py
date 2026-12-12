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
import re
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.factory.flow.build_facts import derive_facts
from app.factory.flow.build_referee import Dispatch
from app.factory.flow.build_selftest import SelfTestResult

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
    selftest: SelfTestResult
    start: StartSpec | None
    dispatches: list[Dispatch] = Field(default_factory=list)
    takeovers: list[Takeover] = Field(default_factory=list)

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
            posix = PurePosixPath(item.replace("\\", "/"))
            if posix.is_absolute() or ".." in posix.parts or re.match(r"^[A-Za-z]:", item):
                raise ValueError(f"{item!r} is not a path inside the product root")
        return value

    @model_validator(mode="after")
    def _built_needs_facts(self) -> "BuildReceipt":
        if self.status != "BUILT":
            return self
        if self.manifest_missing:
            raise ValueError(f"BUILT with manifest files missing: {self.manifest_missing}")
        if self.selftest.exit_code != 0 or self.selftest.timed_out:
            raise ValueError("BUILT needs a green self-test (exit code 0, no timeout)")
        if self.start is None:
            raise ValueError("BUILT needs the start block the Writer declares")
        return self


def make_receipt(
    root: Path,
    *,
    build_id: str,
    round: int,
    selftest: SelfTestResult,
    start: StartSpec | dict | None,
    dispatches: list[Dispatch] | None = None,
    takeovers: list[Takeover] | None = None,
) -> BuildReceipt:
    """The receipt for the product at ``root``. Its facts come from the files;
    the status is ``BUILT`` only when those facts allow it."""
    facts = derive_facts(root)
    green = selftest.exit_code == 0 and not selftest.timed_out
    built = not facts.manifest_missing and green and start is not None
    return BuildReceipt(
        build_id=build_id,
        round=round,
        status="BUILT" if built else "NOT_BUILT",
        level=facts.level,
        work_plan_sha256=facts.work_plan_sha256,
        build_brief_sha256=facts.build_brief_sha256,
        files_written=facts.files_written,
        manifest_missing=facts.manifest_missing,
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

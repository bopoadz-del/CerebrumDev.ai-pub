"""The architect order (contract 2, schema ``architect_order.v1``).

The Architect LLM drafts capabilities and SUGGESTS blocks (whole, partial or
none). Code checks facts about that draft and attaches the user's own words;
it never decides what a capability is, which block fits, or drops a pick.

Two shapes live here:

* ``ArchitectDraft``: what the LLM returns. A capability carries
  ``requirement_refs``: 1-based numbers of the user's lines (as shown to the
  LLM). It carries no requirement text.
* ``ArchitectOrder``: the order. ``requirements`` are the user's lines copied
  verbatim by ``order_from_draft``; the LLM cannot type them.
  ``unassigned_requirements`` are the user's lines no capability cites, also
  verbatim, so the plan review sees what the draft left out.
  ``out_of_scope`` are the user's lines the chat cited as out of scope,
  verbatim, attached by code from the chat brief.

The order is stored in the product root at ``ORDER_RELPATH``
(``docs/ARCHITECT_ORDER.json``): ``write_order`` writes it, ``load_order``
reads and validates it for the later stages.

Failures are typed so the caller can return the draft to the LLM with the
reason; nothing here cuts or repairs a list.
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

RuleLine = Annotated[str, Field(min_length=1)]

ORDER_SCHEMA = "architect_order.v1"
ORDER_RELPATH = "docs/ARCHITECT_ORDER.json"


class Usage(str, Enum):
    whole = "whole"
    partial = "partial"
    none = "none"


class Origin(str, Enum):
    user = "user"
    architect = "architect"


class OrderBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block_id: str = Field(min_length=1)
    usage: Usage
    suggestion: str = ""


class DraftCapability(BaseModel):
    """One capability as the LLM drafts it: no requirement text."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    origin: Origin
    requirement_refs: list[StrictInt] = Field(default_factory=list)
    blocks: list[OrderBlock] = Field(default_factory=list)


class Locale(BaseModel):
    """The country and the currency the user stated, as their standard codes."""

    model_config = ConfigDict(extra="forbid")

    country: str = Field(pattern=r"^[A-Z]{2}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class RecordRule(BaseModel):
    """What must stay true of one kind of record of this user's business, said by
    the Architect: the Writer builds to it, and it is tried on the running product."""

    model_config = ConfigDict(extra="forbid")

    record: str = Field(min_length=1)
    once_only: list[RuleLine] = Field(default_factory=list)
    only_forward: list[RuleLine] = Field(default_factory=list)
    needs_first: list[RuleLine] = Field(default_factory=list)
    ends: list[RuleLine] = Field(default_factory=list)


#: The kinds of rule a record has, in the order they are told, and how each is said.
RECORD_RULES = {
    "once_only": "happens only once",
    "only_forward": "only goes up or on",
    "needs_first": "must exist first",
    "ends": "how it ends",
}


class ArchitectDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    level: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    summary: str = ""
    locale: Locale | None = None
    capabilities: list[DraftCapability]
    records: list[RecordRule] = Field(default_factory=list)


class OrderCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    requirements: list[str] = Field(default_factory=list)
    origin: Origin
    blocks: list[OrderBlock] = Field(default_factory=list)


class ArchitectOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    summary: str = ""
    locale: Locale | None = None
    capabilities: list[OrderCapability]
    records: list[RecordRule] = Field(default_factory=list)
    unassigned_requirements: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    #: What the user's uploaded documents say, in their own words (written by code).
    documents: str = ""


class OrderError(ValueError):
    """The draft cannot become an order; ``str(err)`` is the reason for the LLM."""


class DraftOverLimit(OrderError):
    def __init__(self, count: int, limit: int) -> None:
        self.count = count
        self.limit = limit
        super().__init__(
            f"you drafted {count} capabilities and the limit is {limit}: "
            "merge capabilities or drop the ones outside this level"
        )


class OrderNotFound(OrderError):
    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"no architect order at {path}")


class InvalidRequirementRef(OrderError):
    def __init__(self, capability_id: str, ref: int, line_count: int) -> None:
        self.capability_id = capability_id
        self.ref = ref
        super().__init__(
            f"capability {capability_id!r} cites user line {ref}, "
            f"but the user has {line_count} line(s) numbered 1 to {line_count}"
        )


def _loads(raw: Any) -> Any:
    if isinstance(raw, (str, bytes)):
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise OrderError(f"the draft is not valid JSON: {exc}") from exc
    return raw


def _reason(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"]) or "draft"
        parts.append(f"{where}: {err['msg']}")
    return "the draft does not match the order shape: " + "; ".join(parts)


def _unique_ids(capabilities: list[Any]) -> None:
    seen: set[str] = set()
    for cap in capabilities:
        if cap.id in seen:
            raise OrderError(f"capability id {cap.id!r} appears more than once")
        seen.add(cap.id)


def _unique_records(records: list[RecordRule]) -> None:
    """One entry per kind of record: two would leave open which rules hold for it."""
    names = [rule.record for rule in records]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise OrderError(f"records names {', '.join(map(repr, twice))} more than once: give each kind of record one entry")


def validate_draft(raw: Any) -> ArchitectDraft:
    """Parse the LLM's JSON (text or dict) into a draft, or say why not."""
    try:
        draft = ArchitectDraft.model_validate(_loads(raw))
    except ValidationError as exc:
        raise OrderError(_reason(exc)) from exc
    _unique_ids(draft.capabilities)
    _unique_records(draft.records)
    return draft


def validate_order(raw: Any) -> ArchitectOrder:
    """Parse an order (text or dict); readers in other stages call this."""
    try:
        order = ArchitectOrder.model_validate(_loads(raw))
    except ValidationError as exc:
        raise OrderError(_reason(exc)) from exc
    _unique_ids(order.capabilities)
    _unique_records(order.records)
    return order


def check_count(draft: ArchitectDraft, max_capabilities: int) -> None:
    """Raise ``DraftOverLimit`` when the draft has more capabilities than the limit.

    The list is never shortened: the caller returns it to the LLM.
    """
    if len(draft.capabilities) > max_capabilities:
        raise DraftOverLimit(len(draft.capabilities), max_capabilities)


def attach_requirements(draft: ArchitectDraft, user_lines: list[str]) -> ArchitectOrder:
    """Build the order: copy each cited user line verbatim into its capability.

    ``requirement_refs`` are 1-based positions in ``user_lines``. The text is
    copied from ``user_lines``; nothing the LLM typed reaches ``requirements``.
    A reference outside the list raises ``InvalidRequirementRef``.
    Lines no capability cites go to ``unassigned_requirements``, in order.
    """
    caps: list[OrderCapability] = []
    cited: set[int] = set()
    for cap in draft.capabilities:
        picked: list[str] = []
        seen: set[int] = set()
        for ref in cap.requirement_refs:
            if not 1 <= ref <= len(user_lines):
                raise InvalidRequirementRef(cap.id, ref, len(user_lines))
            if ref in seen:
                continue
            seen.add(ref)
            cited.add(ref)
            picked.append(user_lines[ref - 1])
        caps.append(
            OrderCapability(
                id=cap.id,
                description=cap.description,
                requirements=picked,
                origin=cap.origin,
                blocks=list(cap.blocks),
            )
        )
    return ArchitectOrder(
        level=draft.level,
        product_name=draft.product_name,
        summary=draft.summary,
        locale=draft.locale,
        capabilities=caps,
        records=list(draft.records),
        unassigned_requirements=[
            line for n, line in enumerate(user_lines, start=1) if n not in cited
        ],
    )


def order_from_draft(
    raw: Any, user_lines: list[str], max_capabilities: int
) -> ArchitectOrder:
    """The whole check path: parse, count against the limit, attach the user's words."""
    draft = validate_draft(raw)
    check_count(draft, max_capabilities)
    return attach_requirements(draft, user_lines)


def write_order(root: str | Path, order: ArchitectOrder) -> Path:
    """Store the order at ``<root>/ORDER_RELPATH``; returns the path written."""
    path = Path(root) / ORDER_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(order.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def load_order(root: str | Path) -> ArchitectOrder:
    """Read and validate the order stored under the product root.

    Raises ``OrderNotFound`` when there is none, ``OrderError`` when the file
    does not match ``architect_order.v1``.
    """
    path = Path(root) / ORDER_RELPATH
    if not path.is_file():
        raise OrderNotFound(path)
    return validate_order(path.read_text(encoding="utf-8"))


def order_json_schema() -> dict[str, Any]:
    """The JSON schema twin (``standards/architect_order.v1.schema.json``)."""
    schema = ArchitectOrder.model_json_schema()
    schema["$id"] = ORDER_SCHEMA
    return schema

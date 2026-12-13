"""Step 7 referee: the two-fails counter, keyed by ``work_item_id``.

The Writer delegates work to sub-agents. Code counts the fails per work item
(not per agent name, so a fresh agent on the same work item does not reset the
count). At the second fail the work item is closed to delegation: the next
dispatch for it raises ``DispatchRefused`` and ``takeovers()`` names the agent
that holds the two fails, so the caller can put the compiler's alert into the
Writer's prompt (the alert text lives in the brief compiler, not here).

A work item is the sorted set of WORK_PLAN file-manifest paths a task targets.
Every path must be in the manifest of the approved plan, which the caller
passes in; an unknown path is refused with the reason for the Writer.

The ledger is stored in the product root at ``LEDGER_RELPATH``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

LEDGER_SCHEMA = "build_ledger.v1"
LEDGER_RELPATH = "docs/BUILD_LEDGER.json"
MAX_FAILS = 2
ID_SEPARATOR = "|"

Outcome = Literal["delivered", "accepted", "failed", "refused"]
NEEDS_REASON = ("failed", "refused")


class RefereeError(ValueError):
    """Base: ``str(err)`` is the reason that goes back to the Writer."""


class DispatchRefused(RefereeError):
    pass


class UnknownWorkItem(RefereeError):
    pass


class LedgerInvalid(RefereeError):
    pass


class LedgerNotFound(RefereeError):
    pass


class MissingReason(RefereeError):
    pass


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_item_id: str = Field(min_length=1)
    agent: str = Field(min_length=1)
    outcome: Outcome
    reason: str = ""

    @model_validator(mode="after")
    def _a_fail_has_a_reason(self) -> "Dispatch":
        if self.outcome in NEEDS_REASON and not self.reason.strip():
            raise ValueError(f"a {self.outcome} dispatch needs a non-empty reason")
        return self


class WorkItemState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fails: int = Field(ge=0, default=0)
    last_failed_agent: str = ""


class LedgerFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_id: str = Field(alias="schema")
    items: dict[str, WorkItemState] = Field(default_factory=dict)
    dispatches: list[Dispatch] = Field(default_factory=list)


def work_item_id(paths: Iterable[str]) -> str:
    """The key of a work item: its manifest paths, de-duplicated and sorted."""
    unique = sorted(set(paths))
    if not unique:
        raise UnknownWorkItem("a work item must name at least one file from the WORK_PLAN file manifest")
    return ID_SEPARATOR.join(unique)


class FailLedger:
    def __init__(self, manifest: Iterable[str]) -> None:
        self.manifest = frozenset(manifest)
        self.items: dict[str, WorkItemState] = {}
        self.dispatches: list[Dispatch] = []

    def resolve(self, paths: Iterable[str]) -> str:
        """The work item id for ``paths``, or ``UnknownWorkItem`` with the reason."""
        listed = list(paths)
        wid = work_item_id(listed)
        unknown = sorted(set(listed) - self.manifest)
        if unknown:
            raise UnknownWorkItem(
                f"{unknown} are not in the approved WORK_PLAN file manifest: "
                "name only files the plan lists"
            )
        return wid

    def check_dispatch(self, paths: Iterable[str], agent: str) -> str:
        """Return the work item id when a dispatch is allowed; else raise.

        A dispatch refused because the work item is closed is recorded with
        outcome ``refused``.
        """
        wid = self.resolve(paths)
        state = self.items.get(wid, WorkItemState())
        if state.fails >= MAX_FAILS:
            why = (
                f"work item {wid!r} has failed {state.fails} times: "
                "take over and write this code yourself; do not delegate again"
            )
            self.dispatches.append(
                Dispatch(work_item_id=wid, agent=agent, outcome="refused", reason=why)
            )
            raise DispatchRefused(why)
        return wid

    def record(self, paths: Iterable[str], agent: str, accepted: bool, reason: str = "") -> str:
        """Record the Writer's verdict on one agent's delivery, with the
        Writer's reason (required for a reject, optional for an accept);
        return the id. A reject with no reason is refused and counts nothing."""
        wid = self.resolve(paths)
        try:
            entry = Dispatch(
                work_item_id=wid,
                agent=agent,
                outcome="accepted" if accepted else "failed",
                reason=reason,
            )
        except ValidationError as exc:
            raise MissingReason(
                f"the reject of {agent!r} on work item {wid!r} gives no reason: say why the delivery failed"
            ) from exc
        state = self.items.setdefault(wid, WorkItemState())
        if not accepted:
            state.fails += 1
            state.last_failed_agent = agent
        self.dispatches.append(entry)
        return wid

    def deliver(self, paths: Iterable[str], agent: str) -> str:
        """Record that ``agent`` delivered files for the work item; the
        delivery awaits the Writer's verdict (``record``)."""
        wid = self.resolve(paths)
        self.dispatches.append(Dispatch(work_item_id=wid, agent=agent, outcome="delivered"))
        return wid

    def awaiting(self, wid: str) -> list[str]:
        """The agents whose last entry on work item ``wid`` is a delivery with
        no verdict yet, in order of delivery."""
        last: dict[str, str] = {}
        for d in self.dispatches:
            if d.work_item_id == wid and d.outcome != "refused":
                last.pop(d.agent, None)
                last[d.agent] = d.outcome
        return [agent for agent, outcome in last.items() if outcome == "delivered"]

    def takeovers(self) -> list[dict[str, str]]:
        """Work items closed to delegation, with the agent that holds the fails."""
        return [
            {"work_item_id": wid, "agent": st.last_failed_agent}
            for wid, st in sorted(self.items.items())
            if st.fails >= MAX_FAILS
        ]

    def save(self, root: Path) -> Path:
        path = Path(root) / LEDGER_RELPATH
        path.parent.mkdir(parents=True, exist_ok=True)
        body = LedgerFile(schema=LEDGER_SCHEMA, items=self.items, dispatches=self.dispatches)
        path.write_text(
            json.dumps(body.model_dump(by_alias=True), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, root: Path, manifest: Iterable[str]) -> "FailLedger":
        path = Path(root) / LEDGER_RELPATH
        if not path.is_file():
            raise LedgerNotFound(f"no build ledger at {path}")
        try:
            body = LedgerFile.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, ValidationError) as exc:
            raise LedgerInvalid(f"the build ledger at {path} is not valid: {exc}") from exc
        if body.schema_id != LEDGER_SCHEMA:
            raise LedgerInvalid(f"the build ledger schema is {body.schema_id!r}, not {LEDGER_SCHEMA!r}")
        ledger = cls(manifest)
        ledger.items = body.items
        ledger.dispatches = body.dispatches
        return ledger

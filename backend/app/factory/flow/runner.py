"""The flow's runner: takes the chat brief (step 1's output) and runs the
steps in order, recording each one in the ledger.

Step 2, the Architect: the LLM drafts the capabilities against the Store's
blocks and the order is written to ``docs/ARCHITECT_ORDER.json``.
Step 3, the Collector and Cloner: from that file, the suggested blocks the
Store has are pulled into the workspace, the rest go on the Build from Scratch
list, and the brief compiler writes ``docs/BUILD_BRIEF.md``. A step that
is refused records ``STEP_REFUSED`` with the reason, writes no file and raises
its own typed error; nothing after it runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from app.core.model_ladder import ModelUnavailable
from app.factory.flow.architect_draft import (
    ArchitectProviderFailure,
    ArchitectUnavailable,
    ChatBriefMalformed,
    LlmCall,
    UnknownBuildLevel,
    draft_order,
)
from app.factory.flow.architect_order import ArchitectOrder, OrderError, load_order, write_order
from app.factory.flow.brief_compiler import write_brief
from app.factory.flow.collector import CollectError, Collection, collect
from app.factory.flow.ledger import Ledger, StepEvent
from app.factory.flow.llm import CallStopped, CallTimedOut, NoJsonObject
from app.factory.flow.store import StoreReadError, block_lines

ARCHITECT_STEP = 2
COLLECT_STEP = 3

# Errors that refuse a step: recorded in the ledger, then raised unchanged.
_REFUSALS = (
    ArchitectUnavailable,
    ArchitectProviderFailure,
    ChatBriefMalformed,
    UnknownBuildLevel,
    OrderError,
    StoreReadError,
    ModelUnavailable,
    CallTimedOut,
    CallStopped,
)
# Errors that refuse step 3.
_COLLECT_REFUSALS = (OrderError, StoreReadError, CollectError)


@dataclass
class FlowResult:
    order: ArchitectOrder
    order_path: Path
    collection: Collection
    brief_path: Path
    ledger: List[Dict[str, Any]] = field(default_factory=list)


def _level(chat_brief: Dict[str, Any]) -> str:
    level = chat_brief.get("level") if isinstance(chat_brief, dict) else None
    if not isinstance(level, str) or not level:
        raise ChatBriefMalformed("the chat brief carries no saved level; nothing was drafted")
    return level


def _draft(chat_brief: Dict[str, Any], level: str, store_lines: List[str], llm: LlmCall | None) -> ArchitectOrder:
    """A reply that holds no JSON object is the provider's failure, typed
    (ruling 6.9 Q5); the provider ladder's own refusals stay as they are."""
    try:
        return draft_order(chat_brief, level, store_lines, llm)
    except NoJsonObject as err:
        raise ArchitectProviderFailure(f"the Architect's provider sent no JSON object: {err}") from err


def run(
    chat_brief: Dict[str, Any],
    *,
    workspace: Path,
    store_root: Path,
    llm: LlmCall | None,
) -> FlowResult:
    """Run the flow's steps from the chat brief. Steps after 2 are added by
    their own changes; each one starts from the file the step before wrote."""
    ledger = Ledger(Path(workspace))
    ledger.append(ARCHITECT_STEP, StepEvent.started)
    try:
        level = _level(chat_brief)
        order = _draft(chat_brief, level, block_lines(Path(store_root)), llm)
    except _REFUSALS as exc:
        ledger.append(ARCHITECT_STEP, StepEvent.refused, f"{type(exc).__name__}: {exc}")
        raise
    order_path = write_order(workspace, order)
    ledger.append(ARCHITECT_STEP, StepEvent.done, str(order_path.relative_to(workspace)))

    ledger.append(COLLECT_STEP, StepEvent.started)
    try:
        collected = load_order(workspace)
        collection = collect(collected, Path(store_root), Path(workspace))
    except _COLLECT_REFUSALS as exc:
        ledger.append(COLLECT_STEP, StepEvent.refused, f"{type(exc).__name__}: {exc}")
        raise
    brief_path = write_brief(Path(workspace), collected, collection)
    ledger.append(COLLECT_STEP, StepEvent.done, str(brief_path.relative_to(workspace)))
    return FlowResult(
        order=collected,
        order_path=order_path,
        collection=collection,
        brief_path=brief_path,
        ledger=ledger.read(),
    )

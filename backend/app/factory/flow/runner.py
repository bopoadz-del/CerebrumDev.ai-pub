"""The flow's runner: takes the chat brief (step 1's output) and runs the
steps in order, recording each one in the ledger. Each step starts from the
file the step before it wrote, so no step can start before the one before
it has finished.

Step 2, the Architect: the LLM drafts the capabilities against the Store's
blocks and the order is written to ``docs/ARCHITECT_ORDER.json``.
Step 3, the Collector and Cloner: from that file, the suggested blocks the
Store has are pulled into the workspace, the rest go on the Build from Scratch
list, and the brief compiler writes ``docs/BUILD_BRIEF.md``.
Step 4, the Writer's work plan: from the brief and the pulled blocks' specs,
the Writer LLM plans the build; ``docs/WORK_PLAN.md``. No production code.

A step that is refused records ``STEP_REFUSED`` with the reason, writes no
file and raises its own typed error; nothing after it runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Type, TypeVar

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
from app.factory.flow.brief_compiler import BRIEF_RELPATH, write_brief
from app.factory.flow.collector import COLLECTION_RELPATH, CollectError, Collection, collect, load_collection
from app.factory.flow.ledger import Ledger, StepEvent
from app.factory.flow import roles
from app.factory.flow.factory_stamp import StampError, writer_lines
from app.factory.flow.llm import CallTimedOut, NoJsonObject, Post
from app.factory.flow.store import StoreReadError, block_lines
from app.factory.flow.work_plan import (
    BriefMissing,
    FeedbackEmpty,
    PlanError,
    PlanMissing,
    WorkPlan,
    WriterProviderFailure,
    WriterUnavailable,
    PLAN_RELPATH,
    draft_plan,
    revise_plan,
    write_plan,
)

ARCHITECT_STEP = 2
COLLECT_STEP = 3
WRITER_STEP = 4
STEPS = (ARCHITECT_STEP, COLLECT_STEP, WRITER_STEP)

# The owner's Stop (``CallStopped``) is not a refusal: the run that asked
# for the call records the stop itself (``step_events.stopped``).
_PROVIDER_REFUSALS: Tuple[Type[BaseException], ...] = (ModelUnavailable, CallTimedOut)
# Errors that refuse each step: recorded in the ledger, then raised unchanged.
_REFUSALS: Dict[int, Tuple[Type[BaseException], ...]] = {
    ARCHITECT_STEP: (
        ArchitectUnavailable,
        ArchitectProviderFailure,
        ChatBriefMalformed,
        UnknownBuildLevel,
        OrderError,
        StoreReadError,
        *_PROVIDER_REFUSALS,
    ),
    COLLECT_STEP: (OrderError, StoreReadError, CollectError, StampError),
    WRITER_STEP: (
        OrderError,
        CollectError,
        BriefMissing,
        WriterUnavailable,
        WriterProviderFailure,
        PlanError,
        PlanMissing,
        FeedbackEmpty,
        *_PROVIDER_REFUSALS,
    ),
}

T = TypeVar("T")


class UnknownStep(ValueError):
    """The flow has no such step to run through."""


@dataclass
class FlowResult:
    order: ArchitectOrder
    order_path: Path
    collection: Optional[Collection] = None
    brief_path: Optional[Path] = None
    plan: Optional[WorkPlan] = None
    plan_path: Optional[Path] = None
    ledger: List[Dict[str, Any]] = field(default_factory=list)


def _level(chat_brief: Dict[str, Any]) -> str:
    level = chat_brief.get("level") if isinstance(chat_brief, dict) else None
    if not isinstance(level, str) or not level:
        raise ChatBriefMalformed("the chat brief carries no saved level; nothing was drafted")
    return level


def _step(ledger: Ledger, step: int, work: Callable[[], T]) -> T:
    """Run one step's work after STEP_STARTED; a refusal records STEP_REFUSED."""
    ledger.append(step, StepEvent.started)
    try:
        return work()
    except _REFUSALS[step] as exc:
        ledger.append(step, StepEvent.refused, f"{type(exc).__name__}: {exc}")
        raise


def _architect(chat_brief: Dict[str, Any], store_root: Path, workspace: Path, llm: LlmCall | None) -> Path:
    try:
        order = draft_order(chat_brief, _level(chat_brief), block_lines(store_root), llm)
    except NoJsonObject as err:
        # Ruling 6.9 Q5: a reply with no JSON object is the provider's failure, typed.
        raise ArchitectProviderFailure(f"the Architect's provider sent no JSON object: {err}") from err
    return write_order(workspace, order)


def _collect(store_root: Path, workspace: Path) -> Tuple[ArchitectOrder, Collection, Path]:
    order = load_order(workspace)
    collection = collect(order, store_root, workspace)
    return order, collection, write_brief(workspace, order, collection)


def _reasks(ledger: Ledger) -> Callable[[int, str], None]:
    """Each re-ask of the Writer is a step 4 start in the ledger, with what was wrong."""

    def record(number: int, reason: str) -> None:
        ledger.append(WRITER_STEP, StepEvent.started, f"re-ask {number}: {reason}")

    return record


def _writer(workspace: Path, llm: LlmCall | None, ledger: Ledger) -> Tuple[WorkPlan, Path]:
    brief_file = workspace / BRIEF_RELPATH
    if not brief_file.is_file():
        raise BriefMissing(f"step 3 has not written {BRIEF_RELPATH}; the Writer cannot plan")
    blocks_file = workspace / COLLECTION_RELPATH
    if not blocks_file.is_file():
        raise BriefMissing(f"step 3 has not written {COLLECTION_RELPATH}; the Writer cannot plan")
    order = load_order(workspace)
    collection = load_collection(workspace)
    try:
        plan = draft_plan(
            brief_file.read_text(encoding="utf-8"),
            blocks_file.read_text(encoding="utf-8"),
            order,
            collection,
            llm,
            _reasks(ledger),
            factory_files=writer_lines(workspace),
        )
    except NoJsonObject as err:
        raise WriterProviderFailure(f"the Writer's provider sent no JSON object: {err}") from err
    return plan, write_plan(workspace, plan, order)


def run(
    chat_brief: Dict[str, Any],
    *,
    workspace: Path,
    store_root: Path,
    through: int = WRITER_STEP,
    env: Optional[Mapping[str, str]] = None,
    post: Optional[Post] = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> FlowResult:
    """Run steps 2 to *through* from the chat brief.

    The Architect (step 2) and the Writer (step 4) are each called from
    their own role setting (``roles.role_call``); the caller chooses no
    model. A role the run needs and that is unset is refused by name before
    any step runs. ``should_stop`` is the owner's Stop, read before every
    model call."""
    if through not in STEPS:
        raise UnknownStep(f"the flow runs through steps {STEPS}, not {through!r}")
    llm = roles.role_call("architect", env=env, post=post, should_stop=should_stop)
    writer_llm = (
        roles.role_call("writer", env=env, post=post, should_stop=should_stop) if through >= WRITER_STEP else None
    )
    workspace, store_root = Path(workspace), Path(store_root)
    ledger = Ledger(workspace)

    order_path = _step(ledger, ARCHITECT_STEP, lambda: _architect(chat_brief, store_root, workspace, llm))
    ledger.append(ARCHITECT_STEP, StepEvent.done, str(order_path.relative_to(workspace)))
    result = FlowResult(order=load_order(workspace), order_path=order_path)

    if through >= COLLECT_STEP:
        result.order, result.collection, result.brief_path = _step(
            ledger, COLLECT_STEP, lambda: _collect(store_root, workspace)
        )
        ledger.append(COLLECT_STEP, StepEvent.done, str(result.brief_path.relative_to(workspace)))

    if through >= WRITER_STEP:
        result.plan, result.plan_path = _step(ledger, WRITER_STEP, lambda: _writer(workspace, writer_llm, ledger))
        ledger.append(WRITER_STEP, StepEvent.done, str(result.plan_path.relative_to(workspace)))

    result.ledger = ledger.read()
    return result


def planned_step(
    step: int,
    chat_brief: Dict[str, Any],
    *,
    workspace: Path,
    store_root: Path,
    architect_llm: LlmCall | None,
    writer_llm: LlmCall | None,
) -> Path:
    """Run one of steps 2 to 4 and return the one file it wrote; the caller
    records the step (``flow_run.record_planned_step``) and its ledger lines.
    Each step reads only what the steps before it wrote, so a run picked up
    again at step 3 or 4 does not ask the Architect again."""
    workspace, store_root = Path(workspace), Path(store_root)
    if step == ARCHITECT_STEP:
        return _architect(chat_brief, store_root, workspace, architect_llm)
    if step == COLLECT_STEP:
        return _collect(store_root, workspace)[2]
    if step == WRITER_STEP:
        return _writer(workspace, writer_llm, Ledger(workspace))[1]
    raise UnknownStep(f"step {step!r} is not one of the planned steps {STEPS}")


def _revise(workspace: Path, feedback: str, llm: LlmCall | None, ledger: Ledger) -> Tuple[WorkPlan, Path]:
    try:
        plan = revise_plan(workspace, feedback, llm, _reasks(ledger))
    except NoJsonObject as err:
        raise WriterProviderFailure(f"the Writer's provider sent no JSON object: {err}") from err
    return plan, workspace / PLAN_RELPATH


def revise(workspace: Path, feedback: str, *, writer_llm: LlmCall | None) -> WorkPlan:
    """Step 4 again after a plan-review round: the Writer revises
    ``docs/WORK_PLAN.md`` against *feedback*. Recorded in the ledger as a
    step 4 run (``revise`` in the detail); a refusal leaves the old plan."""
    workspace = Path(workspace)
    ledger = Ledger(workspace)
    plan, path = _step(ledger, WRITER_STEP, lambda: _revise(workspace, feedback, writer_llm, ledger))
    ledger.append(WRITER_STEP, StepEvent.done, f"revise: {path.relative_to(workspace)}")
    return plan


def writer_reviser(workspace: Path, writer_llm: LlmCall | None) -> Callable[[str], None]:
    """The step 4 Writer's revise entry for the plan reviewer, in the shape
    ``writer_revise(feedback: str) -> None``."""

    def writer_revise(feedback: str) -> None:
        revise(workspace, feedback, writer_llm=writer_llm)

    return writer_revise

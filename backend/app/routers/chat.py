import asyncio
import json
import logging
from datetime import datetime
from typing import AsyncGenerator, Optional
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..core.auth import Principal, require_api_key
from ..core.billing import assert_entitled
from ..core.session_guard import require_owned_session
from ..core.session_store import get_session, update_session
from ..core.llm_throttle import require_llm_rate
from ..core.trial_limits import TrialLimitExceeded, require_remaining, require_within_limit
from ..factory import platform_chat_flow
from ..factory.flow import chat as flow_chat
from ..factory.flow import levels as flow_levels
from ..factory.flow import runner as flow_runner
from ..factory.flow.llm import chat_provider_configured
from ..factory.floor_actions import (
    INTAKE_ACTIONS,
    REFINEMENT_ACTIONS,
    RUN_ACTIONS,
    FloorAction,
    FloorActionError,
    parse_action,
    require_build_level,
)
from ..models.session import SessionState

logger = logging.getLogger(__name__)
router = APIRouter()


class ChatMessage(BaseModel):
    message: str
    #: The build level picked in the Floor's edit sheet: a typed field that
    #: goes on the proposal (only Save stores it), the same write path as the
    #: one-field ``set_build_level`` action.
    build_level: Optional[str] = None
    #: What a Floor control asked the Factory to DO (app.factory.floor_actions:
    #: approve, continue, run_pilot, draft, add/remove_capability, rename,
    #: set_build_level, confirm_intake, list_capabilities ...) and its value.
    #: Typed -- the Factory never decides an action from the words in
    #: ``message``.
    action: Optional[str] = None
    value: Optional[str] = None


async def _stream_response(
    session_id: str,
    user_message: str,
    action: Optional[FloorAction] = None,
    value: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    state = get_session(session_id)
    if not state:
        yield _sse_event("error", "Session not found")
        return

    # Server-side trial boundary: chat messages are metered per account.
    try:
        require_within_limit(getattr(state, "user_id", None), "chat_message")
    except TrialLimitExceeded as exc:
        yield _sse_event("error", exc.detail["message"])
        yield _sse_event("done", "")
        return

    state.chat_history.append({"role": "user", "content": user_message})
    state.updated_at = datetime.utcnow()

    # Typed Floor actions are dispatched deterministically; free text goes to
    # the flow's chat (step 1), whose answer is a typed decision, or, with no
    # chat provider, to an honest pointer at the controls. Nothing reads the
    # user's words to pick an action.
    try:
        async for ev in _platform_turn(session_id, state, user_message, action, value):
            yield ev
    except Exception as exc:  # honest failure, stay in chat
        logger.exception("Platform flow failed")
        message = (
            "Platform flow hit a blocker: "
            f"{exc}. Nothing was generated; refine the brief or check the factory logs."
        )
        state.chat_history.append({"role": "assistant", "content": message})
        state.updated_at = datetime.utcnow()
        update_session(session_id, state)
        yield _sse_event("error", message)
        yield _sse_event("done", "")


def _sse_event(event: str, data: str) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _yield_platform_result(result: dict) -> AsyncGenerator[str, None]:
    """Emit one platform-flow result as SSE, then done.

    Blueprint/generation cards carry the summary; info replies also stream
    as deltas so they appear in the bubble without a card renderer.
    """
    sse = result.get("sse")
    if not sse:
        if result.get("generation"):
            sse = "generation"
        elif result.get("blueprint") and result.get("refined") is not False:
            sse = "blueprint"
        else:
            sse = "info"
    summary = result.get("summary") or ""
    if result.get("intake") is not None:
        # The Floor's intake line: the declared typed fields and any pending
        # proposal, as their own event so no card has to carry them.
        yield _sse_event("intake", json.dumps(result["intake"]))
    if sse in {"blueprint", "generation"}:
        yield _sse_event(sse, json.dumps(result))
    elif sse == "error":
        yield _sse_event("error", summary)
    else:
        yield _sse_event("info", json.dumps(result))
        if result.get("stream_delta", True):
            for word in summary.split(" "):
                yield _sse_event("delta", word + " ")
    yield _sse_event("done", "")


def _architect_refusals() -> tuple:
    """The Architect's typed refusals: the chat reports them, nothing is drafted."""
    from app.core.model_ladder import ModelUnavailable
    from app.factory.flow.architect_draft import (
        ArchitectProviderFailure,
        ArchitectUnavailable,
        ChatBriefMalformed,
        UnknownBuildLevel,
    )
    from app.factory.flow.architect_order import OrderError

    return (
        ArchitectUnavailable,
        ArchitectProviderFailure,
        ChatBriefMalformed,
        UnknownBuildLevel,
        OrderError,
        ModelUnavailable,
    )


#: The typed reason a brief reached the Architect and no feature list came back.
ARCHITECT_DID_NOT_DRAFT = "ARCHITECT_DID_NOT_DRAFT"


def _park_order(state: SessionState, chat_brief: dict, order) -> dict:
    """The Architect's order as the pending blueprint today's build reads
    (``order_to_blueprint``), parked on the session the way every draft is:
    nothing approved, nothing generated, the customer's own words as the
    build's brief."""
    from app.factory.build.customer_brief import emit_brief
    from app.factory.product_architect import (
        blueprint_to_yaml,
        order_to_blueprint,
        session_domain_from_blueprint,
    )
    from app.factory.store_kits import NO_VERTICAL

    pd = state.product_design
    bp = order_to_blueprint(order, vertical=pd.vertical or NO_VERTICAL)
    words = "\n".join(turn["text"] for turn in chat_brief["user_turns"])
    documents = list(state.source_files) if flow_levels.allows_uploads(order.level) else []
    pd.brief = emit_brief(words, documents)
    pd.blueprint = bp.model_dump(mode="json")
    pd.intake_blueprint = None
    pd.plan = None
    pd.blueprint_approved = False
    pd.generation = None
    pd.last_error = None
    pd.mode = "product"
    state.config.domain = session_domain_from_blueprint(bp)
    return {
        "sse": "blueprint",
        "ok": True,
        "summary": (
            f"Feature list drafted by the Architect: {bp.product_name}, "
            f"{len(bp.capabilities)} capabilities at the {order.level} level. "
            "Press Approve & build to build it, or change it in the feature-list editor."
        ),
        "blueprint": pd.blueprint,
        "yaml": blueprint_to_yaml(bp),
        "chat_brief": chat_brief,
        "architect_order": order.model_dump(mode="json"),
        "stream_delta": False,
    }


def _architect_door(state: SessionState):
    """Step 2's entry for this session: the chat brief goes to the Architect
    (``draft_architect_order``), and its order is parked as the pending
    blueprint. A typed refusal of the Architect is reported, nothing drafted."""

    def door(chat_brief: dict, level_id: str) -> dict:
        from app.factory.product_architect import draft_architect_order

        try:
            order = draft_architect_order(chat_brief, level_id)
        except _architect_refusals() as exc:
            logger.warning("the Architect did not draft: %s", exc)
            return {
                "sse": "info",
                "ok": False,
                "refused": ARCHITECT_DID_NOT_DRAFT,
                "summary": f"The Architect did not draft a feature list: {exc}",
            }
        return _park_order(state, chat_brief, order)

    return door


def _chat_call(messages: list) -> dict:
    """The chat model's JSON call, on the chat provider config."""
    from app.factory.product_architect import _llm_json_call

    return _llm_json_call(messages, use_chat_config=True)


def _session_facts(state: SessionState) -> flow_chat.SessionFacts:
    """The build's own state, as the chat's short typed facts."""
    if platform_chat_flow.has_running_build(state):
        build = flow_chat.BuildState.RUNNING
    elif platform_chat_flow.is_generation_terminal_failure(state):
        build = flow_chat.BuildState.FAILED
    elif platform_chat_flow.is_generation_complete(state):
        build = flow_chat.BuildState.FINISHED
    elif platform_chat_flow.is_generation_resumable(state):
        build = flow_chat.BuildState.STOPPED
    else:
        build = flow_chat.BuildState.NONE
    pending = platform_chat_flow.has_pending_blueprint(state)
    caps = (state.product_design.blueprint or {}).get("capabilities") or [] if pending else []
    return flow_chat.SessionFacts(
        blueprint_pending=pending,
        build=build,
        draft_refused=platform_chat_flow.draft_refused(state),
        level_frozen=platform_chat_flow.intake_frozen(state),
        capabilities=tuple(str(c.get("id") or "") for c in caps if isinstance(c, dict)),
    )


def _level_line(state: SessionState) -> dict:
    return flow_runner.level_view(
        state.product_design, reopened=platform_chat_flow.intake_reopened(state)
    )


def _floor_controls(why: str) -> dict:
    """No chat model answered: say why, and point at the controls. The
    Factory never guesses an action from the words."""
    return {
        "sse": "info",
        "ok": True,
        "summary": (
            "Use the Floor controls: Save sets the build level; Approve & build "
            "starts the coding agent; Try again resumes a stopped build; the "
            "feature-list editor and rename change a pending blueprint. "
            f"Free-text conversation is unavailable right now: {why}."
        ),
        "stream_delta": True,
    }


def _no_model_reason(kind: str) -> str:
    from app.core.model_ladder import floor_unavailable_reason

    if kind == flow_chat.NO_USABLE_ANSWER:
        return "the chat model did not return a usable answer this time"
    return floor_unavailable_reason(kind)


def _outcome_result(state: SessionState, outcome: flow_runner.TurnOutcome) -> dict:
    """One chat turn's outcome as the Floor's result."""
    kind = outcome.kind
    if kind is flow_runner.OutcomeKind.NO_MODEL:
        return _floor_controls(_no_model_reason(outcome.provider_kind))
    if kind is flow_runner.OutcomeKind.REFUSED:
        return {
            "sse": "info",
            "ok": False,
            "refused": outcome.refused,
            "summary": f"The chat could not give an answer the Factory accepts: {outcome.message}",
            "stream_delta": True,
        }
    if kind is flow_runner.OutcomeKind.BRIEF:
        result = dict(outcome.draft)
        if outcome.message:
            result["summary"] = f"{outcome.message} {result['summary']}"
        return result
    if kind is flow_runner.OutcomeKind.REFINE:
        refine = outcome.refine or {}
        refined = platform_chat_flow.apply_refinement(
            state, FloorAction(refine["op"]), refine.get("value")
        )
        if refined is None:
            return {
                "sse": "info",
                "ok": False,
                "summary": "There is no pending blueprint to change.",
                "stream_delta": True,
            }
        refined["sse"] = "blueprint" if refined.get("refined") else "info"
        refined["stream_delta"] = not refined.get("refined")
        return refined
    return {"sse": "info", "ok": True, "summary": outcome.message, "stream_delta": True}


async def _platform_turn(
    session_id: str,
    state: SessionState,
    user_message: str,
    action: Optional[FloorAction],
    value: Optional[str],
) -> AsyncGenerator[str, None]:
    """One platform-flow turn. Card events (blueprint/generation) carry their
    own summary; only ``info`` replies stream as deltas."""

    def _record(result):
        state.chat_history.append({"role": "assistant", "content": result["summary"]})
        state.updated_at = datetime.utcnow()
        update_session(session_id, state)

    if action is not None:
        async for ev in _typed_action(session_id, state, user_message, action, value, _record):
            yield ev
        return

    if not chat_provider_configured():
        flow_runner.receive_user_turn(state.product_design, user_message)
        from app.core.model_ladder import NOT_CONFIGURED

        result = _floor_controls(_no_model_reason(NOT_CONFIGURED))
    else:
        # The step runs off the event loop: it calls the chat model and, on a
        # brief, the Architect.
        outcome = await asyncio.to_thread(
            flow_runner.chat_turn,
            state,
            user_message,
            call=_chat_call,
            facts=_session_facts(state),
            architect=_architect_door(state),
        )
        result = _outcome_result(state, outcome)
    result = {**result, "intake": _level_line(state)}
    _record(result)
    async for ev in _yield_platform_result(result):
        yield ev


def _level_action(state: SessionState, action: FloorAction, value: Optional[str]) -> dict:
    """The user's typed level controls: Change puts a level on the proposal,
    Save saves it. A pending blueprint takes the saved level with it."""
    from ..factory.locale_choice import sync_blueprint_intake

    pd = state.product_design
    frozen = platform_chat_flow.intake_frozen(state)
    if action is FloorAction.SET_BUILD_LEVEL:
        done = flow_runner.propose_level(pd, value, frozen=frozen)
    else:
        done = flow_runner.save_level(pd, frozen=frozen)
        if done.ok:
            sync_blueprint_intake(pd)
    result = {"sse": "info", "ok": done.ok, "summary": done.summary, "intake": _level_line(state)}
    if done.refused:
        result["refused"] = done.refused
    if pd.blueprint:
        result["blueprint"] = pd.blueprint
    return result


def _picked_level(state: SessionState, build_level: Optional[str]) -> Optional[dict]:
    """The level the edit sheet sent beside the action. None when it sent
    none, or the level the frozen blueprint already holds; otherwise the
    result of putting it on the proposal (refused: the action does not run)."""
    if not build_level:
        return None
    frozen = platform_chat_flow.intake_frozen(state)
    if frozen and build_level == flow_runner.saved_level(state.product_design):
        return None
    done = flow_runner.propose_level(state.product_design, build_level, frozen=frozen)
    result = {"sse": "info", "ok": done.ok, "summary": done.summary, "intake": _level_line(state)}
    if done.refused:
        result["refused"] = done.refused
    return result


async def _typed_action(session_id, state, user_message, action, value, _record):
    """Dispatch a typed Floor action. Deterministic; no model, no prose."""
    if action is FloorAction.TAKE_COPY:
        result = platform_chat_flow.take_copy(state)
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    if action is FloorAction.CONTINUE_WITH_INTAKE:
        result = platform_chat_flow.continue_with_intake(state)
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    if action is FloorAction.CONFIRM_INTAKE and platform_chat_flow.intake_reopened(state):
        # Confirm on a re-opened intake resumes the platform: it spends a
        # generation exactly as Continue does.
        try:
            require_remaining(getattr(state, "user_id", None), "generation")
        except TrialLimitExceeded as exc:
            yield _sse_event("error", exc.detail["message"])
            yield _sse_event("done", "")
            return
        result = platform_chat_flow.confirm_and_continue(state)
        if result.get("ok") and not result.get("already_running"):
            require_within_limit(getattr(state, "user_id", None), "generation")
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    if action in INTAKE_ACTIONS:
        result = _level_action(state, action, value)
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    if action in RUN_ACTIONS:
        # No build without the user's chosen level -- no default, no guess.
        refused = require_build_level(state.product_design)
        if refused is not None:
            refused = {**refused, "intake": platform_chat_flow.intake_view(state)}
            _record(refused)
            async for ev in _yield_platform_result(refused):
                yield ev
            return

    if action in REFINEMENT_ACTIONS:
        refined = platform_chat_flow.apply_refinement(state, action, value)
        if refined is None:
            refined = {
                "sse": "info",
                "ok": False,
                "summary": "There is no pending blueprint to change. Draft one first.",
            }
        _record(refined)
        async for ev in _yield_platform_result(refined):
            yield ev
        return

    if action is FloorAction.DRAFT:
        # The user's "build now": the brief from what they said at the saved
        # level, handed to the Architect. A frozen blueprint or a running
        # build is refused exactly as POST /product/draft refuses it; no
        # saved level, or nothing said at it, is refused typed by the step.
        if platform_chat_flow.draft_refused(state):
            result = platform_chat_flow.frozen_draft_reply(state)
        else:
            outcome = await asyncio.to_thread(
                flow_runner.draft_now,
                state,
                user_message,
                facts=_session_facts(state),
                architect=_architect_door(state),
            )
            result = {**_outcome_result(state, outcome), "intake": _level_line(state)}
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    if action is FloorAction.APPROVE:
        if not platform_chat_flow.has_pending_blueprint(state):
            result = {"sse": "info", "ok": False, "summary": "There is no feature list waiting for approval."}
            _record(result)
            async for ev in _yield_platform_result(result):
                yield ev
            return
        try:
            require_remaining(getattr(state, "user_id", None), "generation")
        except TrialLimitExceeded as exc:
            yield _sse_event("error", exc.detail["message"])
            yield _sse_event("done", "")
            return
        result = platform_chat_flow.approve_and_generate(state)
        if result.get("ok") and not result.get("already_running") and result.get("sse") != "error":
            require_within_limit(getattr(state, "user_id", None), "generation")
            # F-10c-b: an approved build seeds the product's own corpus from the
            # session's uploaded documents (idempotent, no-op without uploads)
            # so the built platform retrieves them; a failure/missing-tenant is
            # recorded as a VISIBLE finding on the build, never silent.
            from app.factory.build.upload_corpus_seed import seed_uploaded_corpus

            seed_uploaded_corpus(state)
        if result.get("ok") and not result.get("sse"):
            result = {**result, "sse": "generation"}
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    if action is FloorAction.START_OVER:
        # The only door to a fresh workspace: the old head is tagged first.
        if platform_chat_flow.has_pending_blueprint(state) or not state.product_design.blueprint:
            result = {
                "sse": "info",
                "ok": False,
                "summary": "There is no built platform to start from scratch. Approve & build the feature list to build it.",
            }
            _record(result)
            async for ev in _yield_platform_result(result):
                yield ev
            return
        # A fresh workspace is irreversible for this run: a bare Start over
        # (a mis-click, or read as "build"/"continue") is answered with a
        # confirm that offers Continue instead; only the confirming second
        # click (value == START_OVER_CONFIRM) reaches start_over().
        if value != platform_chat_flow.START_OVER_CONFIRM:
            result = platform_chat_flow.start_over_confirm_prompt(state)
            _record(result)
            async for ev in _yield_platform_result(result):
                yield ev
            return
        try:
            require_remaining(getattr(state, "user_id", None), "generation")
        except TrialLimitExceeded as exc:
            yield _sse_event("error", exc.detail["message"])
            yield _sse_event("done", "")
            return
        result = platform_chat_flow.start_over(state)
        if result.get("ok") and not result.get("already_running"):
            require_within_limit(getattr(state, "user_id", None), "generation")
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return

    # CONTINUE / RUN_PILOT: a resume door, never a new draft.
    # A certification the Store gate has since withdrawn is the gate's
    # failure, recorded before anything reads the run as complete.
    platform_chat_flow.record_withdrawn_certification(state)
    resumable = (
        platform_chat_flow.has_pending_blueprint(state)
        or platform_chat_flow.is_generation_resumable(state)
        or platform_chat_flow.is_generation_complete(state)
        or platform_chat_flow.is_generation_terminal_failure(state)
        or platform_chat_flow.is_handoff_awaiting_n3(state)
    )
    if not resumable:
        # Only a session with no blueprint is asked to describe its platform.
        first = "" if state.product_design.blueprint else " Describe your platform first."
        result = {"sse": "info", "ok": False, "summary": "There is no build yet." + first}
        _record(result)
        async for ev in _yield_platform_result(result):
            yield ev
        return
    spends = (
        platform_chat_flow.has_pending_blueprint(state)
        or platform_chat_flow.is_generation_resumable(state)
        or platform_chat_flow.is_generation_terminal_failure(state)
        or (
            platform_chat_flow.is_generation_complete(state)
            and not platform_chat_flow.is_pilot_ready(state)
        )
    )
    if spends:
        try:
            require_remaining(getattr(state, "user_id", None), "generation")
        except TrialLimitExceeded as exc:
            yield _sse_event("error", exc.detail["message"])
            yield _sse_event("done", "")
            return
    result = platform_chat_flow.start_or_resume_coder(state)
    if not result.get("already_running") and not result.get("already_complete"):
        require_within_limit(getattr(state, "user_id", None), "generation")
    _record(result)
    async for ev in _yield_platform_result(result):
        yield ev


def _chat_starts_generation(state: SessionState, action: Optional[FloorAction]) -> bool:
    """True when this request's typed action will start or resume a build."""
    if action in RUN_ACTIONS and require_build_level(state.product_design) is not None:
        return False  # refused before anything starts: no level chosen
    if action is FloorAction.CONFIRM_INTAKE:
        # Confirm on a re-opened intake (after "Continue with new answers")
        # resumes the failed platform; any other Confirm only stores fields.
        return platform_chat_flow.intake_reopened(state)
    if action is FloorAction.APPROVE:
        return platform_chat_flow.has_pending_blueprint(state)
    if action is FloorAction.START_OVER:
        return bool(state.product_design.blueprint) and not platform_chat_flow.has_pending_blueprint(state)
    if action in RUN_ACTIONS:
        return (
            platform_chat_flow.has_pending_blueprint(state)
            or platform_chat_flow.is_generation_resumable(state)
            or platform_chat_flow.is_generation_complete(state)
            or platform_chat_flow.is_generation_terminal_failure(state)
        )
    return False


@router.post("/{session_id}/chat")
async def chat(
    body: ChatMessage,
    state: SessionState = Depends(require_owned_session),
    principal: Principal = Depends(require_api_key),
):
    # Burst throttle before the stream opens (429 is clean here; inside the
    # SSE generator it could only surface as an event). Quotas exempt
    # subscribers; this binds every account.
    require_llm_rate(getattr(state, "user_id", None), "chat")
    try:
        action = parse_action(body.action)
    except FloorActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # The tenant guard runs before anything is written: a request that is
    # refused 403 parks no answer on the session.
    if _chat_starts_generation(state, action):
        # Same tenant guard as the product build routes, fired at the chat
        # door before the SSE stream opens: a principal that owns the session
        # (require_owned_session passed) but is not its tenant — an admin
        # (no_tenant) or a dev principal on a real-owned session
        # (tenant_mismatch) — is refused 403 here, rather than 200-ing into a
        # stream that would later fail deep in the worker. A cross-tenant USER
        # already 404s at require_owned_session; this closes the admin/dev gap.
        from .session_product import _require_build_tenant

        _require_build_tenant(state, principal)
        assert_entitled(principal)
    # The build level the user picked in the edit sheet rides beside the
    # action as a typed field. One write path: it goes on the proposal,
    # persisted before the stream reloads the session, and only Save stores
    # it. A pick on a frozen level is refused, and then the action does not
    # run either.
    from ..factory.locale_choice import sync_blueprint_intake

    picked = _picked_level(state, body.build_level)
    if picked is not None and not picked["ok"]:
        return StreamingResponse(_yield_platform_result(picked), media_type="text/event-stream")
    # The stored blueprint keeps carrying exactly the declared answers on
    # EVERY request -- a blueprint drafted mid-chat picks them up before an approve.
    if sync_blueprint_intake(state.product_design) or picked is not None:
        update_session(state.session_id, state)
    return StreamingResponse(
        _stream_response(state.session_id, body.message, action, body.value),
        media_type="text/event-stream",
    )

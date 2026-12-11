"""Step 1 of the flow, as the runner calls it: one chat turn, and the user's
typed level controls.

``chat_turn`` is step 1's public entry. It stores the user's line, renders the
kernel from the level data, asks the model through the ``call`` it is given,
and applies the typed decision: a question is counted against the saved
level's own questions, a level the model names is only a proposal, a draft
becomes ``chat_brief.v1`` and is handed to the Architect through the
``architect`` it is given (step 2's entry). The user's own words are stored
once, verbatim; they are never rewritten.

The level is saved only by the user's typed controls (``propose_level`` puts a
level on the proposal; ``save_level`` saves the proposal), and both refuse
while the level is frozen (the caller says when, from the build's own rule).

The session is read and written through ``state.product_design``
(``build_level``, ``intake_proposal``, ``user_turns``, ``level_turn_mark``,
``level_questions_asked``) and ``state.chat_history`` / ``state.chunks`` /
``state.source_files``. This module imports nothing of the build machinery.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional

from app.factory.flow import chat, levels

Architect = Callable[[Dict[str, Any], str], Any]

#: Typed reasons a level control or a typed draft is refused.
LEVEL_FROZEN = "LEVEL_FROZEN"
UNKNOWN_LEVEL = "UNKNOWN_LEVEL"
NO_PROPOSED_LEVEL = "NO_PROPOSED_LEVEL"
NO_SAVED_LEVEL = "NO_SAVED_LEVEL"
DRAFT_REFUSED = "DRAFT_REFUSED"
NOTHING_SAID = "NOTHING_SAID"
#: The typed reason a turn ends with when the model, told why, still answered
#: with a decision the checks refuse.
DECISION_REFUSED = "CHAT_DECISION_REFUSED"


class OutcomeKind(str, Enum):
    ASKED_LEVEL = "asked_level"
    ASKED = "asked"
    REPLIED = "replied"
    BRIEF = "brief"
    REFINE = "refine"
    REFUSED = "refused"
    NO_MODEL = "no_model"


@dataclass
class TurnOutcome:
    """What one turn produced. ``draft`` is what the Architect returned."""

    kind: OutcomeKind
    message: str = ""
    refused: str = ""
    provider_kind: str = ""
    proposed_level: Optional[str] = None
    chat_brief: Optional[Dict[str, Any]] = None
    draft: Any = None
    refine: Optional[Dict[str, str]] = None
    asked: list = field(default_factory=list)


@dataclass(frozen=True)
class LevelResult:
    ok: bool
    summary: str
    refused: str = ""
    level: Optional[str] = None


def _chosen(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if text in levels.level_ids() else None


def saved_level(pd: Any) -> Optional[str]:
    """The saved level, when it is one of the level data's ids; anything else
    is not a saved level, so the chat asks the level question."""
    return _chosen(getattr(pd, "build_level", None))


def proposed_level(pd: Any) -> Optional[str]:
    """A level waiting for the user's Save, when it is one of the data's ids."""
    proposal = getattr(pd, "intake_proposal", None)
    if not isinstance(proposal, dict):
        return None
    return _chosen(proposal.get("build_level"))


def level_start(pd: Any) -> int:
    """The turn_index of the first user turn said after the level was saved.
    A session whose level was saved before turns were marked has every stored
    turn after its level, so its turns start at 0."""
    mark = getattr(pd, "level_turn_mark", None)
    turns = list(getattr(pd, "user_turns", None) or [])
    if isinstance(mark, int) and not isinstance(mark, bool) and 0 <= mark <= len(turns):
        return mark
    return 0


def receive_user_turn(pd: Any, message: str) -> Optional[int]:
    """Store the user's line once, verbatim; its turn_index, or None for a blank line."""
    text = (message or "").strip()
    if not text:
        return None
    pd.user_turns = [*list(pd.user_turns or []), text]
    return len(pd.user_turns) - 1


def _listing() -> str:
    return "; ".join(f"{lid} ({levels.specs_head(lid)})" for lid in levels.level_ids())


def propose_level(pd: Any, level_id: Optional[str], *, frozen: bool) -> LevelResult:
    """The user picked a level: it goes on the proposal and waits for Save."""
    if frozen:
        return LevelResult(
            False,
            "The build level is frozen with the approved blueprint, so nothing was changed.",
            LEVEL_FROZEN,
        )
    chosen = _chosen(level_id)
    if chosen is None:
        return LevelResult(
            False, f"{level_id!r} is not a build level. The levels: {_listing()}.", UNKNOWN_LEVEL
        )
    pd.intake_proposal = {**(pd.intake_proposal or {}), "build_level": chosen}
    return LevelResult(True, f"Build level {chosen} is waiting for Save.", level=chosen)


def save_level(pd: Any, *, frozen: bool) -> LevelResult:
    """The user's Save: the proposed level becomes the saved level. The
    level's questions start again from the first, and only turns said from
    now on are the level's turns."""
    if frozen:
        return LevelResult(
            False,
            "The build level is frozen with the approved blueprint, so nothing was changed.",
            LEVEL_FROZEN,
        )
    chosen = proposed_level(pd)
    if chosen is None:
        return LevelResult(
            False, f"There is no proposed build level to save. The levels: {_listing()}.", NO_PROPOSED_LEVEL
        )
    pd.build_level = chosen
    rest = {k: v for k, v in (pd.intake_proposal or {}).items() if k != "build_level"}
    pd.intake_proposal = rest or None
    pd.level_turn_mark = len(list(pd.user_turns or []))
    pd.level_questions_asked = []
    return LevelResult(
        True, f"Build level saved: {chosen}. {levels.specs_head(chosen)}", level=chosen
    )


def level_view(pd: Any, *, reopened: bool) -> Dict[str, Any]:
    """The Floor's level line: the saved level and the one waiting for Save."""
    proposed = proposed_level(pd)
    return {
        "declared": {"build_level": saved_level(pd)},
        "proposal": {"build_level": proposed} if proposed else None,
        "reopened": reopened,
    }


def context(state: Any, facts: chat.SessionFacts) -> chat.ChatContext:
    pd = state.product_design
    return chat.ChatContext(
        saved_level=saved_level(pd),
        proposed_level=proposed_level(pd),
        asked=tuple(pd.level_questions_asked or ()),
        turns=tuple(pd.user_turns or ()),
        level_start=level_start(pd),
        facts=facts,
    )


def _history_before(state: Any, message: str) -> list:
    """The conversation without the message being decided (the caller may
    already have appended it)."""
    history = list(getattr(state, "chat_history", None) or [])
    last = history[-1] if history else None
    if isinstance(last, dict) and last.get("role") == "user":
        if str(last.get("content") or "").strip() == (message or "").strip():
            history = history[:-1]
    return history


def _hand_to_architect(
    ctx: chat.ChatContext, decision: chat.Decision, architect: Architect
) -> TurnOutcome:
    level_id = str(ctx.saved_level)
    brief = chat.build_chat_brief(
        level_id,
        ctx.turns,
        ctx.level_start,
        decision.answered,
        decision.features,
        decision.out_of_scope,
        decision.brief,
    )
    draft = architect(brief, level_id)
    return TurnOutcome(OutcomeKind.BRIEF, decision.message, chat_brief=brief, draft=draft)


def chat_turn(
    state: Any,
    message: str,
    *,
    call: chat.ChatCall,
    facts: chat.SessionFacts,
    architect: Architect,
) -> TurnOutcome:
    """Step 1's public entry: one free-text turn of the chat."""
    pd = state.product_design
    receive_user_turn(pd, message)
    ctx = context(state, facts)
    history = chat.conversation(_history_before(state, message))
    digest = chat.document_digest(
        ctx.saved_level,
        list(getattr(state, "chunks", None) or []),
        list(getattr(state, "source_files", None) or []),
    )
    result = chat.decide(call, chat.chat_messages(ctx, history, digest, message), ctx)
    if isinstance(result, chat.ProviderRefused):
        return TurnOutcome(OutcomeKind.NO_MODEL, provider_kind=result.kind)
    if isinstance(result, chat.Refused):
        return TurnOutcome(OutcomeKind.REFUSED, result.reason, refused=DECISION_REFUSED)
    proposed = None
    if result.proposed_level and result.proposed_level != ctx.saved_level:
        proposed = propose_level(pd, result.proposed_level, frozen=facts.level_frozen).level
    if result.action is chat.Action.DRAFT:
        return _hand_to_architect(ctx, result, architect)
    if result.action is chat.Action.ASK:
        pd.level_questions_asked = [*ctx.asked, *result.question_ids]
        return TurnOutcome(
            OutcomeKind.ASKED, result.message, proposed_level=proposed, asked=list(result.question_ids)
        )
    if result.action is chat.Action.REFINE:
        return TurnOutcome(
            OutcomeKind.REFINE,
            result.message,
            refine={"op": result.refine.op, "value": result.refine.value},
        )
    kind = OutcomeKind.ASKED_LEVEL if result.action is chat.Action.ASK_LEVEL else OutcomeKind.REPLIED
    return TurnOutcome(kind, result.message, proposed_level=proposed)


def draft_now(
    state: Any, message: str, *, facts: chat.SessionFacts, architect: Architect
) -> TurnOutcome:
    """The user's typed Draft ("build now"): the line typed with it is stored
    as a user turn, then the brief from the turns said at the saved level,
    with no answers cited, is handed to the Architect."""
    pd = state.product_design
    receive_user_turn(pd, message)
    level_id = saved_level(pd)
    if level_id is None:
        return TurnOutcome(
            OutcomeKind.REFUSED,
            f'No build level is saved, so nothing was drafted. "{levels.level_question()}"',
            refused=NO_SAVED_LEVEL,
        )
    if facts.draft_refused:
        return TurnOutcome(
            OutcomeKind.REFUSED,
            "A new draft would replace an approved blueprint or one under a running "
            "build, so nothing was drafted.",
            refused=DRAFT_REFUSED,
        )
    turns = list(pd.user_turns or [])
    start = level_start(pd)
    if start >= len(turns):
        return TurnOutcome(
            OutcomeKind.REFUSED,
            "Nothing has been said since the build level was saved, so there is nothing to draft.",
            refused=NOTHING_SAID,
        )
    brief = chat.build_chat_brief(level_id, turns, start, (), (), (), "")
    return TurnOutcome(OutcomeKind.BRIEF, chat_brief=brief, draft=architect(brief, level_id))

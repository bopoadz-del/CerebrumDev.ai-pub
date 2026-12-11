"""The chat (locked flow, step 1): the kernel, the decision and the brief.

Everything the chat model is told is rendered from the level data
(``flow/standards/build_levels.json`` through ``levels``): the golden rules
first, then, until a level is saved, the level question and nothing else;
once a level is saved, that level's specs, its not-at-this-level list and its
questions. No level, question, figure or limit is written here.

The model answers with ONE typed decision (``Decision``). Code only checks
the decision (``decision_refusal``); a decision that fails a check goes back
to the model once with the reason (``decide``), and a model that still does
not comply ends the turn as a typed refusal. Code never rewrites a decision
and never drafts for the model. A provider that refuses is kept as its typed
kind so the user is told why there is no answer.

The brief is ``chat_brief.v1`` (``build_chat_brief``): the saved level, the
user's answers word for word (the model only cites ``{question_id,
turn_index}``; code attaches the stored turn), the features and out-of-scope
items the model read from them, the model's restatement, and every user turn
said after the level was saved, verbatim, in order.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from app.core.model_ladder import ModelUnavailable
from app.factory.flow import levels

logger = logging.getLogger(__name__)

CHAT_BRIEF_SCHEMA = "chat_brief.v1"

Messages = List[Dict[str, str]]
ChatCall = Callable[[Messages], Any]

#: The conversation the model is shown: a TOTAL character budget spent
#: newest-first, whole turns dropped (and counted) rather than every turn cut.
HISTORY_BUDGET_CHARS = 120_000
#: When the newest turn alone is over the budget, its head and its tail are
#: kept: the end of a long brief is where the asks often are.
SINGLE_TURN_TAIL_CHARS = 20_000
#: How much of the user's uploaded documents the model is shown.
DIGEST_BUDGET_CHARS = 4_000

#: The typed kind a turn ends with when the provider call raised something
#: that is not the model ladder's own typed refusal.
NO_USABLE_ANSWER = "no_usable_answer"


class Action(str, Enum):
    """What the model may decide. None of them starts, resumes or stops a build."""

    ASK_LEVEL = "ask_level"
    ASK = "ask"
    DRAFT = "draft"
    REFINE = "refine"
    REPLY = "reply"


#: The changes the model may ask for on a pending blueprint: the Floor's own
#: feature-list editor operations, applied by the caller.
REFINE_OPS = ("add_capability", "remove_capability", "rename", "list_capabilities")
REFINE_OPS_WITHOUT_VALUE = frozenset({"list_capabilities"})


class BuildState(str, Enum):
    NONE = "none"
    RUNNING = "running"
    STOPPED = "stopped"
    FAILED = "failed"
    FINISHED = "finished"


@dataclass(frozen=True)
class SessionFacts:
    """Short typed facts about the session, worked out by the caller from the
    build's own state: the chat never reads the build machinery itself."""

    blueprint_pending: bool
    build: BuildState
    #: The build lifecycle's own rule: a draft may not replace the blueprint now
    #: (it is approved, or a build is running on it).
    draft_refused: bool
    #: The level cannot change now (the blueprint is approved, or a build runs).
    level_frozen: bool
    capabilities: Tuple[str, ...] = ()


_BUILD_FACT = {
    BuildState.NONE: "No build has run.",
    BuildState.RUNNING: (
        "A build is running. Nothing said here starts, stops or changes it; "
        "never say a build started or stopped."
    ),
    BuildState.STOPPED: (
        "The last build stopped before it finished; the user's Try again control "
        "resumes it where it stopped."
    ),
    BuildState.FAILED: (
        "The last build failed. The user's Try again control resumes it at the "
        "failing phase with the rework budget it had left, and Start from scratch "
        "makes a fresh one; a new brief drafts a new platform."
    ),
    BuildState.FINISHED: "The last build finished.",
}


def render_facts(facts: SessionFacts) -> str:
    """The session facts as the model reads them."""
    if facts.blueprint_pending:
        caps = ", ".join(facts.capabilities) or "none"
        blueprint = (
            f"A blueprint waits for the user's approval (capabilities: {caps}); "
            "the user's Approve & build control starts its build."
        )
    else:
        blueprint = "No blueprint waits for approval."
    drafting = (
        "A new draft is refused now: it would replace an approved blueprint or "
        "one under a running build."
        if facts.draft_refused
        else "A new draft is allowed."
    )
    return f"SESSION FACTS: {blueprint} {_BUILD_FACT[facts.build]} {drafting}"


# --- the decision ------------------------------------------------------------


class DecisionMalformed(ValueError):
    """The model's reply is not a decision of the documented shape."""


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question_id: StrictStr
    turn_index: StrictInt


class Refine(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: StrictStr = ""
    value: StrictStr = ""


class Decision(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    action: Action
    message: StrictStr = ""
    proposed_level: StrictStr = ""
    question_ids: List[StrictStr] = Field(default_factory=list)
    answered: List[Citation] = Field(default_factory=list)
    features: List[StrictStr] = Field(default_factory=list)
    out_of_scope: List[StrictStr] = Field(default_factory=list)
    brief: StrictStr = ""
    refine: Refine = Field(default_factory=Refine)


def decision_of(raw: Any) -> Decision:
    """The model's reply as a typed decision; any other shape is
    ``DecisionMalformed`` with the reason the model is told."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise DecisionMalformed(f"the reply is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise DecisionMalformed(f"the reply must be one JSON object, not {type(raw).__name__}")
    try:
        return Decision.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'reply'}: {err['msg']}"
            for err in exc.errors()
        )
        raise DecisionMalformed(f"the reply does not fit the decision shape ({problems})") from exc


@dataclass(frozen=True)
class ChatContext:
    """What the checks and the kernel read about this turn."""

    saved_level: Optional[str]
    proposed_level: Optional[str]
    asked: Tuple[str, ...]
    #: Every user turn of the session, in order; a turn's index is its turn_index.
    turns: Tuple[str, ...]
    #: The turn_index of the first user turn said after the level was saved.
    level_start: int
    facts: SessionFacts


class ChatBriefError(ValueError):
    """The brief cannot be assembled: a cited question or turn does not exist."""


def build_chat_brief(
    level_id: str,
    turns: Sequence[str],
    level_start: int,
    answered: Sequence[Citation],
    features: Sequence[str],
    out_of_scope: Sequence[str],
    text: str,
) -> Dict[str, Any]:
    """``chat_brief.v1``. The answers' words are the stored user turns the
    model cited; a question id outside the saved level's list, or a turn that
    was not said at this level, is refused (``ChatBriefError``)."""
    if level_id not in levels.level_ids():
        raise ChatBriefError(f"build level {level_id!r} is not in the build level data")
    if not 0 <= level_start <= len(turns):
        raise ChatBriefError(f"level start {level_start} is outside the {len(turns)} user turns")
    allowed = [q["id"] for q in levels.questions_for(level_id)]
    answers = []
    for cite in answered:
        if cite.question_id not in allowed:
            raise ChatBriefError(
                f"question {cite.question_id!r} is not one of the {level_id} questions "
                f"({', '.join(allowed)})"
            )
        if not level_start <= cite.turn_index < len(turns):
            raise ChatBriefError(
                f"turn {cite.turn_index} is not a user turn said at this level "
                f"(turns {level_start} to {len(turns) - 1})"
            )
        answers.append(
            {
                "question_id": cite.question_id,
                "turn_index": cite.turn_index,
                "text": turns[cite.turn_index],
            }
        )
    return {
        "schema": CHAT_BRIEF_SCHEMA,
        "level": level_id,
        "answers": answers,
        "features": list(features),
        "out_of_scope": list(out_of_scope),
        "text": text,
        "user_turns": [
            {"turn_index": index, "text": turns[index]} for index in range(level_start, len(turns))
        ],
    }


def _no_level_reason() -> str:
    return f'No build level is saved. The only question to ask is: "{levels.level_question()}"'


def _check_ask_level(decision: Decision, ctx: ChatContext) -> Optional[str]:
    if ctx.saved_level is not None:
        return f"The build level {ctx.saved_level} is already saved; do not ask it again."
    if not decision.message.strip():
        return "ask_level carries no question in message."
    return None


def _check_ask(decision: Decision, ctx: ChatContext) -> Optional[str]:
    if ctx.saved_level is None:
        return _no_level_reason()
    if ctx.facts.blueprint_pending or ctx.facts.build is not BuildState.NONE:
        return "A blueprint is pending or a build exists: the level's questions are over."
    limit = len(levels.questions_for(ctx.saved_level))
    if len(ctx.asked) >= limit:
        return (
            f"All {limit} questions of the {ctx.saved_level} level have been asked: "
            "ask is not allowed now. Draft from what the user said, or reply."
        )
    if not decision.message.strip() or not decision.question_ids:
        return "ask carries no question in message or no question id in question_ids."
    allowed = [q["id"] for q in levels.questions_for(ctx.saved_level)]
    unknown = [qid for qid in decision.question_ids if qid not in allowed]
    if unknown:
        return (
            f"{', '.join(unknown)} is not a {ctx.saved_level} question; "
            f"ask only these: {', '.join(allowed)}."
        )
    repeated = [
        qid
        for index, qid in enumerate(decision.question_ids)
        if qid in ctx.asked or qid in decision.question_ids[:index]
    ]
    if repeated:
        return f"{', '.join(repeated)} was already asked; ask only questions not asked yet."
    return None


def _check_draft(decision: Decision, ctx: ChatContext) -> Optional[str]:
    if ctx.saved_level is None:
        return _no_level_reason() + " Nothing is drafted without a saved level."
    if ctx.facts.draft_refused:
        return (
            "A draft is refused now: it would replace an approved blueprint or one "
            "under a running build. Reply instead."
        )
    if ctx.level_start >= len(ctx.turns):
        return "The user has said nothing since the level was saved: there is nothing to draft."
    try:
        build_chat_brief(
            ctx.saved_level,
            ctx.turns,
            ctx.level_start,
            decision.answered,
            decision.features,
            decision.out_of_scope,
            decision.brief,
        )
    except ChatBriefError as exc:
        return f"answered cites something that does not exist: {exc}."
    return None


def _check_refine(decision: Decision, ctx: ChatContext) -> Optional[str]:
    if not ctx.facts.blueprint_pending:
        return "No blueprint waits for approval: there is nothing to refine."
    if decision.refine.op not in REFINE_OPS:
        return f"refine.op must be one of {', '.join(REFINE_OPS)}."
    if decision.refine.op not in REFINE_OPS_WITHOUT_VALUE and not decision.refine.value.strip():
        return f"refine.op {decision.refine.op} needs a value."
    return None


def _check_reply(decision: Decision, ctx: ChatContext) -> Optional[str]:
    if not decision.message.strip():
        return "reply carries no message."
    return None


_CHECKS: Dict[Action, Callable[[Decision, ChatContext], Optional[str]]] = {
    Action.ASK_LEVEL: _check_ask_level,
    Action.ASK: _check_ask,
    Action.DRAFT: _check_draft,
    Action.REFINE: _check_refine,
    Action.REPLY: _check_reply,
}


def decision_refusal(decision: Decision, ctx: ChatContext) -> Optional[str]:
    """Why the checks refuse the decision (what the model is told), or None."""
    if decision.proposed_level and decision.proposed_level not in levels.level_ids():
        return (
            f"proposed_level {decision.proposed_level!r} is not a build level; "
            f"use one of {', '.join(levels.level_ids())} or leave it empty."
        )
    return _CHECKS[decision.action](decision, ctx)


@dataclass(frozen=True)
class Refused:
    """The model, told why, still answered with a decision the checks refuse."""

    reason: str


@dataclass(frozen=True)
class ProviderRefused:
    """No model answered; ``kind`` is the typed reason the user is told."""

    kind: str


Outcome = Union[Decision, Refused, ProviderRefused]


def _ask_model(call: ChatCall, messages: Messages) -> Any:
    try:
        return call(messages)
    except ModelUnavailable as exc:
        logger.warning("flow chat: every provider refused (%s): %s", exc.kind, exc)
        return ProviderRefused(exc.kind)
    except Exception:
        logger.exception("flow chat: the provider call failed")
        return ProviderRefused(NO_USABLE_ANSWER)


def _judge(raw: Any, ctx: ChatContext) -> Tuple[Optional[Decision], Optional[str]]:
    try:
        decision = decision_of(raw)
    except DecisionMalformed as exc:
        return None, str(exc)
    reason = decision_refusal(decision, ctx)
    return (None, reason) if reason else (decision, None)


def decide(call: ChatCall, messages: Messages, ctx: ChatContext) -> Outcome:
    """Ask the model; a reply the checks refuse goes back once with the reason."""
    raw = _ask_model(call, messages)
    if isinstance(raw, ProviderRefused):
        return raw
    decision, reason = _judge(raw, ctx)
    if decision is not None:
        return decision
    retry = [
        *messages,
        {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw, default=str)},
        {"role": "user", "content": f"REFUSED: {reason} Answer again with one JSON object."},
    ]
    raw = _ask_model(call, retry)
    if isinstance(raw, ProviderRefused):
        return raw
    decision, reason = _judge(raw, ctx)
    if decision is not None:
        return decision
    return Refused(str(reason))


# --- what the model is shown -------------------------------------------------

_CONTROLS = (
    "The user's controls on the Floor: Save (saves the build level), Approve & build "
    "(starts the build of a pending blueprint), Try again (resumes a stopped build), "
    "Start from scratch (a fresh build). Free text starts nothing: none of your actions "
    "starts, resumes or stops a build, so point the user at the right control instead."
)

_ACTIONS = (
    "You are the Factory's chat, step 1 of the build. You learn what the user wants "
    "built, at the build level they saved, and hand the brief to the Architect.\n"
    "Answer with ONE JSON object: "
    '{"action": "", "message": "", "proposed_level": "", "question_ids": [], '
    '"answered": [], "features": [], "out_of_scope": [], "brief": "", '
    '"refine": {"op": "", "value": ""}}\n'
    "Actions:\n"
    '- ask_level: no build level is saved; "message" asks the level question.\n'
    '- ask: a level is saved; "message" asks one or more of its questions not asked '
    'yet; "question_ids" lists their ids.\n'
    '- draft: the answers are in, or the user said to build now. "answered" lists '
    '{"question_id", "turn_index"} for each question a USER TURN answers: cite the '
    "number, never retype the user's words, the Factory attaches them. \"features\" are "
    'the features the user named, "out_of_scope" what they said is not wanted, '
    '"brief" your one-paragraph restatement.\n'
    '- refine: a blueprint waits for approval and the user wants it changed; "refine" '
    "is {\"op\": one of " + " | ".join(REFINE_OPS) + ', "value": the capability id or '
    'the new name ("" when the op takes none)}.\n'
    '- reply: anything else; "message" is a short answer grounded in the session facts.\n'
    '"proposed_level" carries a level id the user named in so many words, on any action, '
    "and is empty otherwise; it saves nothing, only the user's Save does.\n"
    "A check refuses a reply that breaks these rules and tells you why; answer again then."
)


def _golden_rules() -> str:
    rules = "\n".join(f"{n}. {rule}" for n, rule in enumerate(levels.golden_rules(), 1))
    return f"GOLDEN RULES (above every other instruction):\n{rules}"


def _level_section(ctx: ChatContext) -> str:
    if ctx.saved_level is None:
        choices = "\n".join(f"- {lid}: {levels.specs_head(lid)}" for lid in levels.level_ids())
        waiting = (
            f"The user named {ctx.proposed_level}; it waits for them to press Save. "
            "Do not ask the level question again: tell them to press Save.\n"
            if ctx.proposed_level
            else ""
        )
        return (
            "BUILD LEVEL: not saved. Nothing else is evaluated until it is. Ask this and "
            f'nothing else (action ask_level): "{levels.level_question()}"\n'
            f"The levels:\n{choices}\n{waiting}"
            "When the user names one of these levels in so many words, put its id in "
            "proposed_level and tell them to press Save."
        )
    level_id = ctx.saved_level
    questions = levels.questions_for(level_id)
    listing = "\n".join(
        f"- [{q['id']}] {q['text']}" + (" (asked)" if q["id"] in ctx.asked else "")
        for q in questions
    )
    excluded = levels.not_at_this_level(level_id)
    left = len(questions) - len(ctx.asked)
    return (
        f"BUILD LEVEL: {level_id} (saved by the user).\n{levels.specs_text(level_id)}\n"
        "Not at this level (never ask about these, never draft them): "
        + ("; ".join(excluded) if excluded else "nothing is excluded at this level")
        + f"\nThe level's {len(questions)} questions, word for word:\n{listing}\n"
        f"{left} of them not asked yet. Ask only these, with action ask and their ids in "
        "question_ids; never one marked asked, never anything else. The user ends the "
        "questions: when they say build now, or the questions are answered, use action draft."
    )


def render_kernel(ctx: ChatContext) -> str:
    """The chat's whole system message: golden rules first, then the actions,
    the controls and the level section, all rendered for this session."""
    return "\n\n".join([_golden_rules(), _ACTIONS, _CONTROLS, _level_section(ctx)])


def conversation(
    history: Sequence[Mapping[str, Any]],
    budget: int = HISTORY_BUDGET_CHARS,
    tail: int = SINGLE_TURN_TAIL_CHARS,
) -> str:
    """The dialogue, oldest first, inside a total character budget spent
    newest-first. Older turns that do not fit are dropped whole and the drop
    is said, never silent; a newest turn larger than the budget keeps its head
    and its tail with the cut said in the middle."""
    turns = [
        ("User" if turn.get("role") == "user" else "Floor", str(turn.get("content") or "").strip())
        for turn in history
        if isinstance(turn, Mapping)
    ]
    rendered: List[str] = []
    spent = 0
    dropped = 0
    for who, text in reversed([t for t in turns if t[1]]):
        if dropped or spent + len(text) > budget:
            if not rendered and budget > 2 * tail:
                head = text[: budget - tail]
                end = text[-tail:]
                cut = len(text) - len(head) - len(end)
                rendered.append(
                    f"{who}: {head}\n[... {cut} characters cut from the middle of this "
                    f"turn; its start and its end are verbatim ...]\n{end}"
                )
                spent = budget
                continue
            dropped += 1
            continue
        rendered.append(f"{who}: {text}")
        spent += len(text)
    lines = list(reversed(rendered))
    if dropped:
        lines.insert(0, f"[{dropped} earlier turns dropped — ask rather than assume]")
    return "\n".join(lines)


def document_digest(
    level_id: Optional[str],
    chunks: Sequence[str],
    source_files: Sequence[str],
    budget: int = DIGEST_BUDGET_CHARS,
) -> str:
    """The user's uploaded documents as the model may read them: only when the
    saved level's data allows uploads, grouped by file, inside a budget."""
    if level_id is None or not levels.allows_uploads(level_id):
        return ""
    by_file: Dict[str, List[str]] = {}
    for index, chunk in enumerate(chunks):
        text = str(chunk or "").strip()
        if text:
            name = str(source_files[index]) if index < len(source_files) else "untitled upload"
            by_file.setdefault(name, []).append(text)
    parts = []
    left = budget
    for name, texts in by_file.items():
        if left <= 0:
            break
        body = " ".join(texts)[:left]
        left -= len(body)
        parts.append(f"[document:{name}] {body}")
    if not parts:
        return ""
    return (
        "UPLOADED DOCUMENTS (the user's own; cite as document:<name>, never invent):\n"
        + "\n".join(parts)
    )


def numbered_level_turns(ctx: ChatContext) -> str:
    """The user turns said at this level, numbered for citation in answered."""
    if ctx.saved_level is None or ctx.level_start >= len(ctx.turns):
        return ""
    lines = "\n".join(f"[{i}] {ctx.turns[i]}" for i in range(ctx.level_start, len(ctx.turns)))
    return "USER TURNS AT THIS LEVEL (cite these numbers in answered):\n" + lines


def chat_messages(ctx: ChatContext, history_text: str, digest: str, message: str) -> Messages:
    """The request for one turn: the kernel, then the facts, the documents the
    level allows, the conversation, the numbered turns and the user's message."""
    parts = [render_facts(ctx.facts), digest, f"CONVERSATION SO FAR:\n{history_text or '(none)'}"]
    parts += [numbered_level_turns(ctx), f"USER MESSAGE:\n{message}"]
    return [
        {"role": "system", "content": render_kernel(ctx)},
        {"role": "user", "content": "\n\n".join(p for p in parts if p)},
    ]

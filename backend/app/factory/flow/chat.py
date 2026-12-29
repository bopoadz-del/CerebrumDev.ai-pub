"""The chat (locked flow, step 1): from the first message to the chat brief.

The chat model is given a kernel rendered from the level data: the golden
rules on top, then, until the user saves a build level, the level question
and nothing else; once a level is saved, that level's specs, its
not-at-this-level list and its own questions. The model answers each user
turn with ONE typed decision. Code only checks the decision (its shape, the
action whitelist, the session's state, the citations); a decision a check
refuses goes back to the model once with the reason, and a model that still
does not comply ends the turn as a typed refusal. Code never rewrites a
decision, never picks an action from the user's words, and never answers in
the model's place: with no chat provider the turn ends with a typed reason
and the controls the user can press.

The model names the build level in its decision and the Factory stores it
in ``chat_session.set_level`` — the chat is enough, there is no Save
control. The model never starts a build: ``start_coder`` only points the
user at the typed Approve control. The draft is the chat brief
(``chat_brief.v1``) that step 2's Architect reads
(``flow.architect_draft.draft_order``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.core import llm_config
from app.core.model_ladder import ModelUnavailable, floor_unavailable_reason
from app.factory.flow import levels
from app.factory.flow.architect_order import OrderCapability, Origin
from app.factory.flow.chat_brief import ChatBriefError, Citation, build_chat_brief
from app.factory.flow.chat_session import (
    BuildState,
    ChatSession,
    Role,
    blueprint_pending,
    frozen,
    asked_before,
    count_question,
    is_a_new_question,
    question_limit,
    record_turn,
    render_conversation,
    session_facts,
    set_level,
    uploads_digest,
    user_texts,
)

Messages = List[Dict[str, str]]
LlmCall = Callable[[Messages], Any]


class Action(str, Enum):
    ask_user = "ask_user"
    reply = "reply"
    draft_platform = "draft_platform"
    refine_blueprint = "refine_blueprint"
    start_coder = "start_coder"


class RefineOp(str, Enum):
    add_capability = "add_capability"
    remove_capability = "remove_capability"
    rename = "rename"
    list_capabilities = "list_capabilities"


class ReplyKind(str, Enum):
    ask = "ask"
    reply = "reply"
    brief = "brief"
    refined = "refined"
    pointer = "pointer"
    refused = "refused"
    no_chat_model = "no_chat_model"
    provider_refused = "provider_refused"
    soft_miss = "soft_miss"
    model_error = "model_error"
    empty = "empty"


class Control(str, Enum):
    """The typed controls a reply may point the user at."""

    set_build_level = "set_build_level"
    confirm_level = "confirm_level"
    approve = "approve"


@dataclass
class Refine:
    op: str = ""
    value: str = ""
    description: str = ""


@dataclass
class Decision:
    action: Action
    message: str = ""
    level: str = ""
    refine: Refine = field(default_factory=Refine)
    answered: List[Citation] = field(default_factory=list)
    features: List[int] = field(default_factory=list)
    out_of_scope: List[int] = field(default_factory=list)
    #: At a level taught how to ask: how many features the talk has reached, as the model counts them.
    features_so_far: Optional[int] = None
    #: Which of the level's questions ``ask_user`` asks.
    question_id: str = ""


@dataclass
class ChatReply:
    kind: ReplyKind
    ok: bool
    message: str = ""
    reason: str = ""
    provider_refusal: str = ""
    control: Optional[Control] = None
    controls: List[Control] = field(default_factory=list)
    chat_brief: Optional[Dict[str, Any]] = None
    capabilities: List[str] = field(default_factory=list)


class ChatSoftMiss(RuntimeError):
    """The model answered with no action at all."""


class ChatModelError(RuntimeError):
    """The model's answer is not a JSON object."""


class DecisionInvalid(ValueError):
    """The model's answer is an object of the wrong shape; ``str`` is the reason."""


class DecisionRefused(ValueError):
    """The model, told why, still answered with a decision a check refuses."""


_TEACHING = """You are the Factory's chat. A user is describing the software \
platform they want built. You answer every user turn with ONE JSON object:

{"action": "ask_user | reply | draft_platform | start_coder",
 "message": "<what you say to the user>",
 "level": "<a build level id the user named in so many words, else \\"\\">",
 "question_id": "<with ask_user: the id of the level's question you ask, the same id when you ask it again; else \\"\\">",
 "answered": [{"question_id": "<id of the level's question>", "turn_index": <USER TURN number>}],
 "features": [<USER TURN numbers that name a feature the user wants>],
 "out_of_scope": [<USER TURN numbers that say what the user does not want>]}

Actions:
- ask_user: ask the next question the INTAKE section allows, in "message".
- reply: answer the user in "message" without asking an intake question.
- draft_platform: the user is ready (they said build now, or every question \
is answered). Cite in "answered" which USER TURN answers which question, and \
in "features" / "out_of_scope" the USER TURNS that say them. Cite each \
question once, with the USER TURN that holds most of its answer; a later \
turn that adds to an answer (a name, a detail) goes in "features". An answer \
that picks from what a question offers asks for what it picks, also when it \
says "only" or names what is not wanted beside it: that turn goes in \
"features" alone. A turn goes in "out_of_scope" only when it asks for nothing \
and says that something is not wanted. No turn goes in both. Cite \
numbers only: never retype the user's words, the Factory attaches them.
- When the user changes something after you drafted (adds or drops a feature, \
another name), answer with draft_platform again: cite the turns that say the \
change with the others.
- start_coder: the user wants the build to start. You cannot start it: only \
the user's Approve control does. Never say that a build started.
- "level": when the user names a build level, put it in "level" (one of the \
levels the INTAKE lists). The Factory stores it for the session directly, so \
never tell the user to press Save or Confirm and never ask again.
"""


def _golden_rules() -> str:
    rules = "\n".join(f"{n}. {rule}" for n, rule in enumerate(levels.golden_rules(), 1))
    return f"GOLDEN RULES (above every other instruction):\n{rules}\n"


def _intake_without_level(proposed: Optional[str]) -> str:
    choices = "\n".join(
        f"- {item['id']}: {item['goal']} {item['tier']}" for item in levels.load_levels()
    )
    return (
        "INTAKE. No build level is saved yet. If the user named one, put it in "
        '"level" — the Factory stores it for the session directly, so never '
        'ask the user to press Save or Confirm. Otherwise ask this and nothing else: '
        f'"{levels.level_question()}"\nThe levels:\n{choices}\n'
        "Do not ask any other question, do not evaluate anything else the user "
        "said, and do not draft until a level is saved."
    )


def _intake_for_level(level_id: str) -> str:
    questions = levels.questions_for(level_id)
    asked = "\n".join(f"- [{q['id']}] {q['text']}" for q in questions)
    outside = "\n".join(f"- {item}" for item in levels.not_at_this_level(level_id)) or "- (none)"
    asking = levels.asking_for(level_id)
    if asking is not None:
        return _taught_intake(level_id, asking, asked, outside)
    return (
        f"INTAKE. Build level saved: {level_id}.\n{levels.specs_text(level_id)}\n"
        f"Not at this level (never ask about these, never draft them):\n{outside}\n"
        f"Ask ONLY these {len(questions)} questions, word for word, one at a time, "
        f"skipping any the conversation already answers:\n{asked}\n"
        "Ask nothing that belongs to a higher level. The user ends the questions: "
        "when they say build now, draft on that turn."
    )


def _taught_intake(level_id: str, asking: Dict[str, Any], topics: str, outside: str) -> str:
    """The intake of a level whose chat is taught how to ask: the method and its
    worked talks. The level's own questions stand as what the build must know in
    the end, never as something to read out."""
    steps = "\n".join(f"- {step}" for step in asking["steps"])
    talks = "\n\n".join(
        f"A talk with {example['business']}:\n"
        + "\n".join(f"{who}: {said}" for who, said in example["talk"])
        + f"\nWhat it reached: {example['reached']}"
        for example in asking["examples"]
    )
    return (
        f"INTAKE. Build level saved: {level_id}.\n{levels.specs_text(level_id)}\n"
        f"Not at this level (never ask about these, never draft them):\n{outside}\n\n"
        f"HOW TO ASK\n{asking['idea']}\n{steps}\n\n{talks}\n"
        "The talks show the way of asking. Their businesses are not the user's: carry nothing over from them.\n\n"
        "WHAT THE BUILD MUST KNOW IN THE END (not questions to read out: most of it comes up while the user talks; "
        "ask for what is still missing in your own words, where it fits; cite the ids in \"answered\"):\n"
        f"{topics}\n"
        "WHEN IT ENDS. The user ends the questions: when they say build, start, enough or the like, draft on that turn and "
        "say in \"message\" what is still open. The level ends them too: it holds "
        f"{levels.max_capabilities(level_id)} features. With every ask_user give \"features_so_far\": how many different "
        "features the talk has reached by now, by your own count (one turn may name several, two turns may speak of one). "
        f"At {levels.max_capabilities(level_id)} ask no more: draft, and tell the user that the level is full. "
        "Do not hurry there: a feature with its rules is worth more than another feature."
    )


def render_kernel(level_id: Optional[str], proposed: Optional[str] = None) -> str:
    """The chat's system message: golden rules, the actions, then the intake
    for the session's level, all read from the level data."""
    if level_id is None:
        intake = _intake_without_level(proposed)
    else:
        intake = _intake_for_level(level_id)
    return _golden_rules() + "\n" + _TEACHING + "\n" + intake


def _numbered_turns(session: ChatSession) -> str:
    """Everything the user has said, by its citation number."""
    if session.level is None:
        return ""
    turns = user_texts(session)
    rows = "\n".join(f"[{i}] {turns[i]}" for i in range(len(turns)))
    return f"\n\nUSER TURNS (cite these numbers):\n{rows or '(none yet)'}"


def chat_messages(session: ChatSession, message: str) -> Messages:
    """The model's request for the turn the user just said (already stored)."""
    digest = uploads_digest(session)
    documents = f"\n\nUPLOADED DOCUMENTS (digest):\n{digest}" if digest else ""
    earlier = render_conversation(session.conversation[:-1]) or "(this is the first message)"
    user = (
        f"SESSION FACTS:\n{session_facts(session)}{documents}"
        f"\n\nCONVERSATION SO FAR:\n{earlier}"
        f"{_numbered_turns(session)}"
        f"\n\nUSER MESSAGE:\n{message}"
    )
    return [
        {"role": "system", "content": render_kernel(session.level, session.proposed_level)},
        {"role": "user", "content": user},
    ]


# ---- the decision ---------------------------------------------------------


def _object_of(raw: Any) -> Dict[str, Any]:
    """The model's answer as a JSON object; anything else is a model error."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ChatModelError(f"the chat model's answer is not JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ChatModelError(f"the chat model returned {type(raw).__name__}, not a JSON object")
    return raw


def _text(data: Dict[str, Any], key: str) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise DecisionInvalid(f'"{key}" must be a string')
    return value.strip()


def _whole_numbers(data: Dict[str, Any], key: str) -> List[int]:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or any(
        isinstance(i, bool) or not isinstance(i, int) for i in value
    ):
        raise DecisionInvalid(f'"{key}" must be a list of USER TURN numbers')
    return list(value)


def _count(data: Dict[str, Any], key: str) -> Optional[int]:
    value = data.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise DecisionInvalid(f'"{key}" must be a whole number')
    return value


def _citations(data: Dict[str, Any]) -> List[Citation]:
    value = data.get("answered")
    if value is None:
        return []
    if not isinstance(value, list):
        raise DecisionInvalid('"answered" must be a list')
    rows = []
    for item in value:
        qid = item.get("question_id") if isinstance(item, dict) else None
        index = item.get("turn_index") if isinstance(item, dict) else None
        if not isinstance(qid, str) or isinstance(index, bool) or not isinstance(index, int):
            raise DecisionInvalid(
                f'each "answered" row is {{"question_id": text, "turn_index": number}}, not {item!r}'
            )
        rows.append(Citation(qid, index))
    return rows


def _refine(data: Dict[str, Any]) -> Refine:
    value = data.get("refine")
    if value is None:
        return Refine()
    if not isinstance(value, dict):
        raise DecisionInvalid('"refine" must be an object')
    return Refine(_text(value, "op"), _text(value, "value"), _text(value, "description"))


def _read(faults: List[str], read: Callable[..., Any], data: Dict[str, Any], key: str, empty: Any) -> Any:
    """One field of the decision; a field of the wrong shape is a fault and
    reads as ``empty``, so the other fields are still read and checked."""
    try:
        return read(data, key) if key else read(data)
    except DecisionInvalid as err:
        faults.append(str(err))
        return empty


def read_decision(raw: Any) -> tuple[Optional[Decision], List[str]]:
    """The model's answer as a typed decision, with every shape fault found.

    Not a JSON object: ``ChatModelError``. No action: ``ChatSoftMiss``. An
    action outside the whitelist, a proposed level the data does not hold, or
    a field of the wrong shape is a fault; each is named, and the decision is
    None only when the action itself is not one.
    """
    data = _object_of(raw)
    faults: List[str] = []
    action = _read(faults, _text, data, "action", "")
    if not action and not faults:
        raise ChatSoftMiss("the chat model returned no action")
    if action and action not in Action.__members__:
        faults.append(f"{action!r} is not an action; use one of {', '.join(Action.__members__)}")
    level = _read(faults, _text, data, "level", "")
    if level and level not in levels.level_ids():
        faults.append(f"level {level!r} is not a build level; use one of {', '.join(levels.level_ids())} or \"\"")
        level = ""
    fields = dict(
        message=_read(faults, _text, data, "message", ""),
        refine=_read(faults, _refine, data, "", Refine()),
        answered=_read(faults, _citations, data, "", []),
        features=_read(faults, _whole_numbers, data, "features", []),
        out_of_scope=_read(faults, _whole_numbers, data, "out_of_scope", []),
        features_so_far=_read(faults, _count, data, "features_so_far", None),
        question_id=_read(faults, _text, data, "question_id", ""),
    )
    if action not in Action.__members__:
        return None, faults
    return Decision(action=Action(action), level=level, **fields), faults


def numbered(faults: Sequence[str]) -> str:
    """Every fault in one return: ``1) ... 2) ...``."""
    return " ".join(f"{n}) {fault}" for n, fault in enumerate(faults, 1))


def decision_of(raw: Any) -> Decision:
    """The model's answer as a typed decision; any shape fault is
    ``DecisionInvalid`` naming every fault found, numbered."""
    decision, faults = read_decision(raw)
    if faults or decision is None:
        raise DecisionInvalid(numbered(faults))
    return decision


# ---- checks: each returns the reason the model is told, or None ----------


def _check_says_something(session: ChatSession, decision: Decision) -> Optional[str]:
    if not decision.message:
        return f"{decision.action.value} carries nothing in \"message\"."
    return None


def level_is_full(session: ChatSession) -> bool:
    """The talk has reached the number of features a level taught how to ask holds."""
    return (
        session.level is not None
        and levels.asking_for(session.level) is not None
        and (session.features_so_far or 0) >= levels.max_capabilities(session.level)
    )


def features_reached(session: ChatSession, said: Optional[int]) -> int:
    """How many features the talk has reached. It never goes down, so what was refused
    at the level's number stays refused; and a question that comes without a count is
    one more, so the talk ends also with a model that never counts."""
    before = session.features_so_far or 0
    return max(before, said) if said is not None else before + 1


def _check_ask(session: ChatSession, decision: Decision) -> Optional[str]:
    if blueprint_pending(session) or frozen(session) or session.build is not BuildState.none:
        return "a blueprint exists or a build exists: the intake questions are over."
    limit = question_limit(session)
    all_asked = session.level is not None and limit is not None and session.questions_asked >= limit
    if all_asked and not is_a_new_question(session, decision.question_id):
        return (
            f"all {limit} questions of the {session.level} level have been asked: "
            "draft from what the user said, or reply."
        )
    if session.level is not None and limit is None:
        most = levels.max_capabilities(session.level)
        session.features_so_far = reached = min(most, features_reached(session, decision.features_so_far))
        if reached >= most:
            return f"the talk has reached the {most} features the {session.level} level holds: draft, and tell the user that the level is full."
    return _check_says_something(session, decision)


#: What the brief and the user are told of the level's questions that have no answer.
OPEN_HEADER = "WHAT THE USER HAS NOT ANSWERED of what this level asks, when the brief was written:"
STILL_OPEN = "Still open, and you can tell me now:"
#: Stands in the brief after the words the user pressed Approve on. A brief is read by the
#: build alone, and a build starts on that press alone.
APPROVED = (
    "THE USER APPROVED the last message above: the build was started on it. What it says the product does, holds to or "
    "leaves out is agreed and is in your order, a rule the chat chose for the user too; the user's own words above win over it."
)


def brief_of(session: ChatSession, decision: Decision) -> Dict[str, Any]:
    """The chat brief the decision cites, for the session's saved level."""
    if session.level is None:
        raise ChatBriefError(
            f'no build level is saved; the only question to ask is "{levels.level_question()}"'
        )
    brief = build_chat_brief(
        session.level,
        user_texts(session),
        decision.answered,
        decision.features,
        decision.out_of_scope,
        render_conversation(session.conversation),
        asked=asked_before(session) if levels.asking_for(session.level) else None,
    )
    # The words this decision is said to the user in are not in the conversation yet, and
    # they are what is approved: a real pilot lost the rules that stood only there.
    if decision.message:
        brief["text"] += f"\nFloor: {decision.message}\n\n{APPROVED}\n"
    # What nobody answered stands in the brief, so that whoever reads it does not take it for settled.
    said = {row["question_id"] for row in brief["answers"]}
    brief["open"] = [q for q in levels.questions_for(session.level) if q["id"] not in said]
    if brief["open"]:
        brief["text"] += "\n\n" + "\n".join([OPEN_HEADER, *(f"- {q['text']}" for q in brief["open"])]) + "\n"
    # What the uploaded documents say goes on with the brief to the Architect,
    # at a level whose chat reads them (``uploads_digest``), and by itself to
    # everyone after the Architect.
    documents = uploads_digest(session)
    if documents:
        brief["text"] += documents
        brief["documents"] = documents
    return brief


#: Stands over what was said between the blueprint and the press on Approve.
SAID_AFTER = (
    "SAID AFTER THAT BLUEPRINT, before the user pressed Approve. The user's words here are in your order like the others, "
    "and win over the blueprint where the two differ:"
)


def approved_brief(session: ChatSession) -> Dict[str, Any]:
    """The brief as the build gets it on Approve: the one that was drafted, with every word the
    user said since and the documents as they are now. The chat may answer such a word without
    drafting again, and the build then never heard of it."""
    brief = dict(session.chat_brief or {})
    turns = list(brief.get("user_turns") or [])
    spoken = [n for n, turn in enumerate(session.conversation) if turn.role is Role.user]
    said, documents = str(brief.get("text") or "").removesuffix(brief.get("documents") or ""), uploads_digest(session)
    if spoken[len(turns):]:
        taught = session.level is not None and levels.asking_for(session.level) is not None
        asked = asked_before(session) if taught else [""] * len(spoken)
        said += f"\n\n{SAID_AFTER}\n{render_conversation(session.conversation[spoken[len(turns)]:])}\n"
        brief["user_turns"] = turns + [
            {"turn_index": i, "text": session.conversation[spoken[i]].text, **({"asked": asked[i]} if asked[i].strip() else {})}
            for i in range(len(turns), len(spoken))
        ]
    elif documents == (brief.get("documents") or ""):
        return brief
    brief.pop("documents", None)
    return {**brief, "text": said + documents, **({"documents": documents} if documents else {})}


def _check_draft(session: ChatSession, decision: Decision) -> List[str]:
    """Every reason the draft is refused: a frozen or building session, or
    each citation the brief cannot hold."""
    if frozen(session):
        return ["the blueprint is approved: the brief is frozen and nothing is drafted."]
    if session.build is BuildState.running:
        return ["a build is running: nothing is drafted until it ends."]
    try:
        brief_of(session, decision)
    except ChatBriefError as err:
        return [f"{fault}." for fault in err.faults]
    return []


def _check_refine(session: ChatSession, decision: Decision) -> Optional[str]:
    if not blueprint_pending(session) or session.build is BuildState.running:
        return "there is no pending blueprint to change (none drafted, approved, or a build is running)."
    blueprint = session.blueprint
    assert blueprint is not None
    refine = decision.refine
    if refine.op not in RefineOp.__members__:
        return f"refine op {refine.op!r} is not one of {', '.join(RefineOp.__members__)}."
    op = RefineOp(refine.op)
    if op is not RefineOp.list_capabilities and not refine.value:
        return f"{op.value} needs a value."
    check = _REFINE_CHECKS.get(op)
    return check(session, refine, [cap.id for cap in blueprint.capabilities]) if check else None


def _check_add(session: ChatSession, refine: Refine, ids: Sequence[str]) -> Optional[str]:
    limit = levels.max_capabilities(session.level or "")
    if refine.value in ids:
        return f"capability {refine.value!r} is already in the blueprint."
    if len(ids) >= limit:
        return f"the blueprint holds {len(ids)} capabilities and the {session.level} level's limit is {limit}."
    if not refine.description:
        return "add_capability needs a description of what the capability does."
    return None


def _check_remove(session: ChatSession, refine: Refine, ids: Sequence[str]) -> Optional[str]:
    if refine.value not in ids:
        return f"capability {refine.value!r} is not in the blueprint ({', '.join(ids) or 'none'})."
    return None


#: The ops with a check of their own; rename and list need only their value.
_REFINE_CHECKS: Dict[RefineOp, Callable[[ChatSession, Refine, Sequence[str]], Optional[str]]] = {
    RefineOp.add_capability: _check_add,
    RefineOp.remove_capability: _check_remove,
}


def _one(check: Callable[[ChatSession, Decision], Optional[str]]) -> Callable[[ChatSession, Decision], List[str]]:
    def faults(session: ChatSession, decision: Decision) -> List[str]:
        reason = check(session, decision)
        return [reason] if reason else []

    return faults


#: The actions with a check; start_coder only ever points at the Approve control.
_CHECKS: Dict[Action, Callable[[ChatSession, Decision], List[str]]] = {
    Action.ask_user: _one(_check_ask),
    Action.reply: _one(_check_says_something),
    Action.draft_platform: _check_draft,
    Action.refine_blueprint: _one(_check_refine),
}


def decision_refusals(session: ChatSession, decision: Decision) -> List[str]:
    """Every reason a check refuses the decision; empty when none does. Checks only."""
    faults: List[str] = []
    if decision.level and frozen(session) and decision.level != session.level:
        faults.append("the blueprint is approved: the build level is frozen; propose no level.")
    check = _CHECKS.get(decision.action)
    return faults + (check(session, decision) if check else [])


def decision_refusal(session: ChatSession, decision: Decision) -> Optional[str]:
    """Why the checks refuse the decision, or None: the one reason as it is,
    or every reason numbered when there are several."""
    faults = decision_refusals(session, decision)
    if len(faults) > 1:
        return numbered(faults)
    return faults[0] if faults else None


def _checked(session: ChatSession, raw: Any) -> tuple[Optional[Decision], List[str]]:
    """The decision and every fault found in it: its shape first, then, when
    its action is one, the checks for that action."""
    decision, faults = read_decision(raw)
    if decision is not None:
        faults = faults + decision_refusals(session, decision)
    return decision, faults


def _store_named_level(session: ChatSession, raw: Any) -> bool:
    """Store the build level the model's answer names when the session has
    none, and say whether it did.

    The level is the user's own word, read by the model; it is a fact of the
    session whatever else the answer holds. Storing it here, before the
    checks, keeps a check from refusing the answer as "no build level is
    saved" on the very turn the user named one (the refusal then cost the
    level: the retry asked the level question again). A level the data does
    not hold is left to ``read_decision`` to name as a fault."""
    if session.level is not None:
        return False
    decision, _ = read_decision(raw)
    if decision is None or not decision.level:
        return False
    set_level(session, decision.level)
    return True


def decide(session: ChatSession, message: str, llm: LlmCall) -> Decision:
    """Ask the model for the turn's decision; a refused decision goes back once
    with every reason found, numbered, then ``DecisionRefused``."""
    messages = chat_messages(session, message)
    raw = llm(messages)
    if _store_named_level(session, raw):
        # The level is saved now, so this turn is decided under that level's
        # intake: the model was asked with the no-level intake and never saw
        # the level's questions.
        messages = chat_messages(session, message)
        raw = llm(messages)
    decision, faults = _checked(session, raw)
    if not faults and decision is not None:
        return decision
    retry = messages + [
        {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw, default=str)},
        {"role": "user", "content": f"REFUSED: {numbered(faults)} Answer again with one JSON object."},
    ]
    decision, faults = _checked(session, llm(retry))
    if not faults and decision is not None:
        return decision
    raise DecisionRefused(numbered(faults))


# ---- applying a checked decision ------------------------------------------


def _apply_refine(session: ChatSession, message: str, refine: Refine) -> ChatReply:
    blueprint = session.blueprint
    assert blueprint is not None
    op = RefineOp(refine.op)
    caps = list(blueprint.capabilities)
    if op is RefineOp.add_capability:
        caps.append(
            OrderCapability(
                id=refine.value,
                description=refine.description,
                requirements=[message],
                origin=Origin.user,
            )
        )
    elif op is RefineOp.remove_capability:
        caps = [cap for cap in caps if cap.id != refine.value]
    name = refine.value if op is RefineOp.rename else blueprint.product_name
    session.blueprint = blueprint.model_copy(update={"capabilities": caps, "product_name": name})
    return ChatReply(
        kind=ReplyKind.refined,
        ok=True,
        capabilities=[cap.id for cap in caps],
    )


def apply_decision(session: ChatSession, message: str, decision: Decision) -> ChatReply:
    """Carry out a checked decision against the session."""
    if decision.level and decision.level != session.level:
        # The user named a level in the conversation: store it directly.
        # The old engine asked the level as one of the few intake questions
        # and never made the user press a separate "Save" control; matching
        # that here (no propose-then-Save ceremony).
        set_level(session, decision.level)
    action = decision.action
    if action is Action.start_coder:
        reply = ChatReply(kind=ReplyKind.pointer, ok=True, control=Control.approve)
    elif action is Action.ask_user:
        count_question(session, decision.question_id)
        reply = ChatReply(kind=ReplyKind.ask, ok=True)
    elif action is Action.draft_platform:
        session.chat_brief = brief_of(session, decision)
        reply = ChatReply(kind=ReplyKind.brief, ok=True, chat_brief=session.chat_brief)
    elif action is Action.refine_blueprint:
        reply = _apply_refine(session, message, decision.refine)
    else:
        reply = ChatReply(kind=ReplyKind.reply, ok=True)
    reply.message = decision.message
    if action is Action.draft_platform and question_limit(session) is not None:
        # At a level taught how to ask, the model says it in words of its own (``_taught_intake``).
        unsaid = [q["text"] for q in session.chat_brief["open"] if q["text"] not in reply.message]
        reply.message += f"\n\n{STILL_OPEN} " + " ".join(unsaid) if unsaid else ""
    reply.controls = controls(session)
    return reply


# ---- the turn ---------------------------------------------------------------


def chat_enabled() -> bool:
    """The chat calls a model only when a chat provider is configured."""
    cfg = llm_config.get_llm_config()
    if cfg.get("error") or cfg.get("mock"):
        return False
    return bool(cfg.get("provider") and cfg.get("api_key"))


def controls(session: ChatSession) -> List[Control]:
    """The typed controls the user can press now.

    The chat sets the build level (the model's ``level`` in its decision is
    stored directly), so there is no Save/Confirm control in the flow chat.
    Approve opens on the drafted chat brief (step-1's output), which is what
    the typed Approve action consumes — not on the step-2 ArchitectOrder
    (``session.blueprint``) that only a refine ever sets.
    """
    if session.chat_brief is not None and not session.blueprint_approved:
        return [Control.approve]
    return []


def _unanswered(session: ChatSession, kind: ReplyKind, reason: str, refusal: str = "") -> ChatReply:
    return ChatReply(
        kind=kind,
        ok=False,
        reason=reason,
        provider_refusal=refusal,
        controls=controls(session),
    )


def chat_turn(session: ChatSession, message: str, llm: Optional[LlmCall]) -> ChatReply:
    """One user turn: store it as said, then ask the model and apply its
    checked decision. With no chat provider, a refused provider, or a model
    that gives no usable decision, the turn ends typed, naming why and the
    controls the user can press; nothing is answered in the model's place."""
    if not record_turn(session, Role.user, message):
        return _unanswered(session, ReplyKind.empty, "the message carries no words")
    if llm is None or not chat_enabled():
        return _unanswered(session, ReplyKind.no_chat_model, floor_unavailable_reason(None))
    try:
        decision = decide(session, message, llm)
    except ModelUnavailable as exc:
        return _unanswered(
            session, ReplyKind.provider_refused, floor_unavailable_reason(exc.kind), exc.kind
        )
    except ChatSoftMiss as exc:
        return _unanswered(session, ReplyKind.soft_miss, str(exc))
    except ChatModelError as exc:
        return _unanswered(session, ReplyKind.model_error, str(exc))
    except DecisionRefused as exc:
        reply = _unanswered(session, ReplyKind.refused, str(exc))
        if level_is_full(session):
            reply.message = levels.asking_for(session.level or "")["full"].format(most=levels.max_capabilities(session.level or ""))
        return reply
    reply = apply_decision(session, message, decision)
    record_turn(session, Role.floor, reply.message)
    return reply

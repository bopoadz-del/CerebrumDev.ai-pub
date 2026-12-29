"""The chat's session state (locked flow, step 1): what the user said, the
level they saved, and the short typed facts the chat model is shown.

The build level is stored here only by the user's own typed actions
(``set_level``, ``confirm_level``); the model may only propose one
(``proposed_level``). Once a blueprint is approved the level is frozen.

Everything level-specific (the level ids, how many questions a level has,
whether its chat reads uploaded documents) is read from the level data
through ``flow.levels``; no level is named here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Sequence

from app.factory.flow import levels
from app.factory.flow.architect_order import ArchitectOrder

#: The conversation the model is shown: a total character budget spent from the
#: newest turn back. Roughly 30k tokens, well inside the chat model's window.
CONVERSATION_BUDGET_CHARS = 120_000
#: When the newest turn alone is over the budget, its start and its end are
#: kept: the end of a long brief is where the asks usually are.
SINGLE_TURN_TAIL_CHARS = 20_000


class Role(str, Enum):
    user = "user"
    floor = "floor"


class BuildState(str, Enum):
    """Where the build stands, as later steps record it. The chat only reads it."""

    none = "none"
    running = "running"
    failed = "failed"
    finished = "finished"


@dataclass
class Turn:
    role: Role
    text: str


@dataclass
class ChatSession:
    """One user's chat with the Factory, from the first message to the brief."""

    conversation: List[Turn] = field(default_factory=list)
    #: The saved build level (an id from the level data), or None.
    level: Optional[str] = None
    #: A level the model heard the user name, waiting for the user's Save.
    proposed_level: Optional[str] = None
    #: How many of the saved level's questions the chat has asked: a question asked again,
    #: because its answer was not whole, is still one.
    questions_asked: int = 0
    #: Which of them, by the id the model gave with each.
    asked_ids: List[str] = field(default_factory=list)
    features_so_far: Optional[int] = None
    #: The pending blueprint (step 2's architect order), once one is drafted.
    blueprint: Optional[ArchitectOrder] = None
    #: Set by the typed Approve control: the level and the brief are frozen.
    blueprint_approved: bool = False
    build: BuildState = BuildState.none
    #: Where the build is, or where it ended, in the run record's own count ("step 7 of 9").
    build_at: str = ""
    #: The digest of the user's uploaded documents (made by the upload path).
    uploaded_digest: str = ""
    #: The step-1 output (``chat_brief.v1``) once the chat has drafted it.
    chat_brief: Optional[dict] = None


class LevelActionRefused(ValueError):
    """A typed level action the session cannot take; ``kind`` says why."""

    def __init__(self, kind: str, reason: str) -> None:
        self.kind = kind
        super().__init__(reason)


LEVEL_FROZEN = "level_frozen"
UNKNOWN_LEVEL = "unknown_level"
NO_PROPOSED_LEVEL = "no_proposed_level"


def user_texts(session: ChatSession) -> List[str]:
    """Every user turn, verbatim, in order; its position is its turn index."""
    return [turn.text for turn in session.conversation if turn.role is Role.user]


def record_turn(session: ChatSession, role: Role, text: str) -> bool:
    """Store one turn as it was said. A blank turn carries no words and is not stored."""
    if not text.strip():
        return False
    session.conversation.append(Turn(role, text))
    return True


def frozen(session: ChatSession) -> bool:
    """The level and the brief are frozen once a blueprint is approved."""
    return session.blueprint_approved


def blueprint_pending(session: ChatSession) -> bool:
    return session.blueprint is not None and not session.blueprint_approved


def set_level(session: ChatSession, level_id: str) -> ChatSession:
    """The user's typed Save of a build level (the level only).

    Refused on a frozen session and for an id the level data does not hold.
    Saving a different level starts that level's questions afresh and a brief
    drafted for another level no longer holds. What the user has said stays:
    a first message that names the level and describes the product is the
    description. Saving the level already saved changes nothing.
    """
    if frozen(session):
        raise LevelActionRefused(
            LEVEL_FROZEN, "the blueprint is approved: the build level is frozen"
        )
    if level_id not in levels.level_ids():
        raise LevelActionRefused(
            UNKNOWN_LEVEL,
            f"{level_id!r} is not a build level ({', '.join(levels.level_ids())})",
        )
    session.proposed_level = None
    if level_id == session.level:
        return session
    session.level = level_id
    session.questions_asked = 0
    session.asked_ids = []
    session.features_so_far = None
    session.chat_brief = None
    return session


def confirm_level(session: ChatSession) -> ChatSession:
    """The user's typed confirmation of the level the model proposed."""
    if session.proposed_level is None:
        raise LevelActionRefused(NO_PROPOSED_LEVEL, "no build level waits for confirmation")
    return set_level(session, session.proposed_level)


def asked_before(session: ChatSession) -> List[str]:
    """What the chat had said last before each user turn, in turn order; "" where
    the user spoke first."""
    said, last = [], ""
    for turn in session.conversation:
        if turn.role is Role.user:
            said.append("\n".join(last.splitlines()))
            last = ""
        else:
            last = turn.text
    return said


def question_limit(session: ChatSession) -> Optional[int]:
    """How many questions the saved level has (its own list length in the data);
    None at a level whose chat is taught how to ask: there is no number there."""
    if session.level is None:
        return 0
    if levels.asking_for(session.level) is not None:
        return None
    return len(levels.questions_for(session.level))


def is_a_new_question(session: ChatSession, question_id: str) -> bool:
    """Whether the level has this question and the chat has not asked it yet."""
    ids = [q["id"] for q in levels.questions_for(session.level)] if session.level is not None else []
    return question_id in ids and question_id not in session.asked_ids


def count_question(session: ChatSession, question_id: str) -> None:
    """One question was asked. One that was asked before is not counted again; one that
    came without an id of the level's is counted, for nobody can say which it was."""
    if session.level is None or question_id in session.asked_ids:
        return
    if is_a_new_question(session, question_id):
        session.asked_ids.append(question_id)
    session.questions_asked += 1


def uploads_digest(session: ChatSession) -> str:
    """The uploaded-documents digest, only when the saved level's data lets its
    chat read uploads; otherwise nothing reaches the chat."""
    if session.level is None or not levels.chat_uploads(session.level):
        return ""
    return session.uploaded_digest


def session_facts(session: ChatSession) -> str:
    """Short typed facts about the session, one per line."""
    at = f" ({session.build_at})" if session.build_at else ""
    limit = question_limit(session)
    lines = [
        f"Build level saved: {session.level or 'none'}.",
        f"Build level proposed, waiting for the user's Save: {session.proposed_level or 'none'}.",
        f"Questions asked at this level: {session.questions_asked}{'' if limit is None else f' of {limit}'}.",
        *([f"Features the talk has reached: {session.features_so_far} of {levels.max_capabilities(session.level)}."]
          if session.level is not None and session.features_so_far is not None else []),
        f"Blueprint pending: {'yes' if blueprint_pending(session) else 'no'}.",
        f"Blueprint approved (level and brief frozen): {'yes' if frozen(session) else 'no'}.",
        f"Build: {session.build.value}{at}.",
        *([f"Questions of this level you have asked: {', '.join(session.asked_ids) or 'none'}."] if session.level is not None and limit is not None else []),
    ]
    return "\n".join(lines)


def _speaker(turn: Turn) -> str:
    return "User" if turn.role is Role.user else "Floor"


def head_and_tail(text: str, budget: int, tail: int) -> str:
    """One turn bigger than the budget: its start and its end, verbatim, and
    how much was cut from the middle."""
    keep_tail = min(tail, budget // 2)
    head = text[: budget - keep_tail]
    end = text[len(text) - keep_tail :]
    cut = len(text) - len(head) - len(end)
    return (
        f"{head}\n[... {cut} characters cut from the middle of this turn; "
        f"its start and its end are verbatim ...]\n{end}"
    )


def render_conversation(
    turns: Sequence[Turn],
    budget: int = CONVERSATION_BUDGET_CHARS,
    tail: int = SINGLE_TURN_TAIL_CHARS,
) -> str:
    """The conversation, oldest first, kept newest-first inside ``budget``.

    Whole turns are kept from the newest back until the next would not fit;
    it and every older turn are dropped and counted in a notice, so the model
    never takes a trimmed conversation for the whole of it. When the newest
    turn alone does not fit, its start and its end are kept.
    """
    kept: List[str] = []
    spent = 0
    for turn in reversed(turns):
        line = f"{_speaker(turn)}: {turn.text}"
        if spent + len(line) > budget:
            if not kept:
                kept.append(head_and_tail(line, budget, tail))
            break
        kept.append(line)
        spent += len(line)
    dropped = len(turns) - len(kept)
    lines = list(reversed(kept))
    if dropped:
        lines.insert(0, f"[{dropped} earlier turns dropped — ask rather than assume]")
    return "\n".join(lines)

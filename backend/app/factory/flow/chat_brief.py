"""The chat brief (``chat_brief.v1``): step 1's output, step 2's input.

The chat model only CITES: which of the level's questions a user turn answers
(``{question_id, turn_index}``), and which user turns name a feature or put
something out of scope (turn indexes). Code attaches the user's own words
from the stored turns; nothing the model typed becomes the user's words, and
the model's restatement of the brief is not part of it.

Shape (read by ``flow.architect_draft.user_lines`` / ``draft_messages``)::

    {"schema": "chat_brief.v1",
     "level": <saved level id>,
     "answers": [{"question_id", "turn_index", "text"}],
     "user_turns": [{"turn_index", "text"}],   # every turn since the level was saved
     "features": [{"turn_index", "text"}],
     "out_of_scope": [{"turn_index", "text"}],
     "text": <each answered question from the level data, then the user's answer>}
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

from app.factory.flow import levels

SCHEMA = "chat_brief.v1"


class ChatBriefError(ValueError):
    """The model cited a question or a turn the brief cannot hold; ``str`` is
    the reason the model is told."""


@dataclass(frozen=True)
class Citation:
    question_id: str
    turn_index: int


def _turn_in_range(index: int, level_start: int, turn_count: int, what: str) -> int:
    """A cited turn must be one the user said after the level was saved."""
    if not level_start <= index < turn_count:
        raise ChatBriefError(
            f"{what} cites user turn {index}, but the turns said at this level are "
            f"numbered {level_start} to {turn_count - 1}"
        )
    return index


def _cited_turns(
    indexes: Sequence[int], turns: Sequence[str], level_start: int, what: str
) -> List[Dict[str, Any]]:
    return [
        {"turn_index": i, "text": turns[_turn_in_range(i, level_start, len(turns), what)]}
        for i in indexes
    ]


def _answers(
    level_id: str, turns: Sequence[str], level_start: int, answered: Sequence[Citation]
) -> List[Dict[str, Any]]:
    """Each cited answer with the user's words attached. A question that is not
    one of the level's own, or a question cited twice, is refused."""
    allowed = {q["id"] for q in levels.questions_for(level_id)}
    seen: set[str] = set()
    rows: List[Dict[str, Any]] = []
    for cite in answered:
        if cite.question_id not in allowed:
            raise ChatBriefError(
                f"question {cite.question_id!r} is not one of the {level_id} level's questions"
            )
        if cite.question_id in seen:
            raise ChatBriefError(f"question {cite.question_id!r} is cited twice")
        seen.add(cite.question_id)
        index = _turn_in_range(cite.turn_index, level_start, len(turns), cite.question_id)
        rows.append({"question_id": cite.question_id, "turn_index": index, "text": turns[index]})
    return rows


def _brief_text(level_id: str, answers: Sequence[Dict[str, Any]]) -> str:
    """Each answered question as the level data words it, then the user's answer."""
    asked = {q["id"]: q["text"] for q in levels.questions_for(level_id)}
    return "\n".join(f"{asked[a['question_id']]}\n{a['text']}" for a in answers)


def build_chat_brief(
    level_id: str,
    turns: Sequence[str],
    level_start: int,
    answered: Sequence[Citation],
    features: Sequence[int],
    out_of_scope: Sequence[int],
) -> Dict[str, Any]:
    """``chat_brief.v1`` for the saved level from the user's stored turns.

    ``turns`` are every user turn in order (a turn's position is its index);
    ``level_start`` is the index of the first turn said after the level was
    saved. Only those turns are the level's: a citation outside them is
    refused, and they all ride along under ``user_turns``.
    """
    if not 0 <= level_start <= len(turns):
        raise ChatBriefError(f"level start {level_start} is outside the {len(turns)} user turns")
    answers = _answers(level_id, turns, level_start, answered)
    return {
        "schema": SCHEMA,
        "level": level_id,
        "answers": answers,
        "user_turns": [
            {"turn_index": i, "text": turns[i]} for i in range(level_start, len(turns))
        ],
        "features": _cited_turns(features, turns, level_start, "a feature"),
        "out_of_scope": _cited_turns(out_of_scope, turns, level_start, "an out-of-scope item"),
        "text": _brief_text(level_id, answers),
    }

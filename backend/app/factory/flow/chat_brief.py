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
from typing import Any, Dict, List, Optional, Sequence

from app.factory.flow import levels

SCHEMA = "chat_brief.v1"


class ChatBriefError(ValueError):
    """The model cited a question or a turn the brief cannot hold. ``faults``
    holds every reason found, in the order found; ``str`` joins them."""

    def __init__(self, faults: "str | Sequence[str]") -> None:
        self.faults: List[str] = [faults] if isinstance(faults, str) else list(faults)
        super().__init__("; ".join(self.faults))


@dataclass(frozen=True)
class Citation:
    question_id: str
    turn_index: int


def _turn_fault(index: int, level_start: int, turn_count: int, what: str) -> Optional[str]:
    """A cited turn must be one the user said after the level was saved."""
    if not level_start <= index < turn_count:
        return (
            f"{what} cites user turn {index}, but the turns said at this level are "
            f"numbered {level_start} to {turn_count - 1}"
        )
    return None


def _cited_turns(
    indexes: Sequence[int], turns: Sequence[str], level_start: int, what: str, faults: List[str]
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for i in indexes:
        fault = _turn_fault(i, level_start, len(turns), what)
        if fault:
            faults.append(fault)
        else:
            rows.append({"turn_index": i, "text": turns[i]})
    return rows


def _answers(
    level_id: str,
    turns: Sequence[str],
    level_start: int,
    answered: Sequence[Citation],
    faults: List[str],
) -> List[Dict[str, Any]]:
    """Each cited answer with the user's words attached. A question that is not
    one of the level's own, or a question cited twice, is a fault; every fault
    is collected, none stops the reading."""
    allowed = {q["id"] for q in levels.questions_for(level_id)}
    seen: set[str] = set()
    rows: List[Dict[str, Any]] = []
    for cite in answered:
        if cite.question_id not in allowed:
            faults.append(f"question {cite.question_id!r} is not one of the {level_id} level's questions")
            continue
        if cite.question_id in seen:
            faults.append(
                f"question {cite.question_id!r} is cited twice: cite it once, with the USER TURN "
                "that holds most of its answer, and put a later turn that adds to it (a name, "
                "a detail) in features"
            )
            continue
        seen.add(cite.question_id)
        fault = _turn_fault(cite.turn_index, level_start, len(turns), cite.question_id)
        if fault:
            faults.append(fault)
            continue
        rows.append({"question_id": cite.question_id, "turn_index": cite.turn_index, "text": turns[cite.turn_index]})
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
    refused, and they all ride along under ``user_turns``. Every refused
    citation is named in the one ``ChatBriefError`` (``faults``).
    """
    if not 0 <= level_start <= len(turns):
        raise ChatBriefError(f"level start {level_start} is outside the {len(turns)} user turns")
    faults: List[str] = []
    answers = _answers(level_id, turns, level_start, answered, faults)
    cited_features = _cited_turns(features, turns, level_start, "a feature", faults)
    cited_out = _cited_turns(out_of_scope, turns, level_start, "an out-of-scope item", faults)
    if faults:
        raise ChatBriefError(faults)
    return {
        "schema": SCHEMA,
        "level": level_id,
        "answers": answers,
        "user_turns": [
            {"turn_index": i, "text": turns[i]} for i in range(level_start, len(turns))
        ],
        "features": cited_features,
        "out_of_scope": cited_out,
        "text": _brief_text(level_id, answers),
    }

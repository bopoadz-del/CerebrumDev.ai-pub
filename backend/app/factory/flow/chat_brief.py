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
     "user_turns": [{"turn_index", "text"}],   # everything the user said, in order;
                                               # "asked" beside it at a level taught how to ask
     "features": [{"turn_index", "text"}],
     "out_of_scope": [{"turn_index", "text"}],
     "text": <the whole chat, both sides, in order>}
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


def _turn_fault(index: int, turn_count: int, what: str) -> Optional[str]:
    """A cited turn must be one the user said."""
    if not 0 <= index < turn_count:
        return f"{what} cites user turn {index}, but the user's turns are numbered 0 to {turn_count - 1}"
    return None


def _cited_turns(
    indexes: Sequence[int], turns: Sequence[str], what: str, faults: List[str]
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for i in indexes:
        fault = _turn_fault(i, len(turns), what)
        if fault:
            faults.append(fault)
        else:
            rows.append({"turn_index": i, "text": turns[i]})
    return rows


def _answers(
    level_id: str,
    turns: Sequence[str],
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
        fault = _turn_fault(cite.turn_index, len(turns), cite.question_id)
        if fault:
            faults.append(fault)
            continue
        rows.append({"question_id": cite.question_id, "turn_index": cite.turn_index, "text": turns[cite.turn_index]})
    return rows


def build_chat_brief(
    level_id: str,
    turns: Sequence[str],
    answered: Sequence[Citation],
    features: Sequence[int],
    out_of_scope: Sequence[int],
    conversation: str = "",
    asked: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """``chat_brief.v1`` for the saved level from the user's stored turns.

    ``turns`` are every user turn in order (a turn's position is its index).
    They all ride along under ``user_turns``, whether cited or not: what the
    user said before the level, or in the same message with it, is theirs like
    the rest. ``conversation`` is the whole chat, so that a "yes" stands beside
    what it answers. ``asked``: what the chat had said before each turn, for a
    level whose rules are said back and agreed to: whoever gets the turn alone
    gets that with it. A citation outside the turns is refused. Every refused
    citation is named in the one ``ChatBriefError`` (``faults``).
    """
    faults: List[str] = []
    answers = _answers(level_id, turns, answered, faults)
    cited_features = _cited_turns(features, turns, "a feature", faults)
    cited_out = _cited_turns(out_of_scope, turns, "an out-of-scope item", faults)
    if faults:
        raise ChatBriefError(faults)
    return {
        "schema": SCHEMA,
        "level": level_id,
        "answers": answers,
        "user_turns": [
            {"turn_index": i, "text": text, **({"asked": asked[i]} if asked and asked[i].strip() else {})}
            for i, text in enumerate(turns)
        ],
        "features": cited_features,
        "out_of_scope": cited_out,
        "text": conversation,
    }

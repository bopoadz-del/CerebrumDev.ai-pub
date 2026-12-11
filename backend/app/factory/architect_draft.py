"""The Architect's level-aware draft (locked flow, step 2).

The Architect LLM is given the golden rules, the chosen build level (its goal,
specs, not-at-this-level list and capability limit, all read from the level
data), the Store's blocks with their specs, and the user's own lines from the
chat brief (contract 0). It drafts the capabilities and suggests, per block,
whole, partial or none. Code only checks facts about the reply (shape, count
against the level's limit, cited user lines) and attaches the user's words;
a reply that fails a check goes back to the LLM with the reason. Code never
cuts the list, never adds a capability or a block, and never drafts when
there is no LLM.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Sequence

from app.factory.architect_order import ArchitectOrder, OrderError, Origin, order_from_draft
from app.factory.build import level_specs

# A reply that fails a check is returned to the LLM at most this many times
# (the Architect's existing draft retry allowance, requirement_provenance).
from app.factory.requirement_provenance import MAX_RETRIES

Messages = List[Dict[str, str]]
LlmCall = Callable[[Messages], Any]

_TEACHING = """You are the Architect of a software Factory. You draft the \
capabilities a user's business needs at the build level they chose, and you \
suggest which Store blocks could help. You only suggest: the Writer decides.

Return ONLY a JSON object with this shape:
{
  "level": "<the build level id given below>",
  "product_name": "<the name the user gave, or their own words for it>",
  "summary": "<one paragraph: what the product does and who it serves>",
  "capabilities": [
    {
      "id": "<snake_case capability id, unique>",
      "description": "<what this capability does>",
      "origin": "user | architect",
      "requirement_refs": [<numbers of the USER LINES this capability serves>],
      "blocks": [
        {"block_id": "<an id from the STORE BLOCKS list>",
         "usage": "whole | partial | none",
         "suggestion": "<how the block could serve this capability>"}
      ]
    }
  ]
}

How to fill it:
- origin is "user" when the user asked for the capability, "architect" when
  it is your own engineering judgment; the user can remove yours.
- requirement_refs are numbers from the USER LINES list. Do not copy or
  retype the user's words: the Factory attaches them from the numbers.
- usage "whole": the block does the job as it is. "partial": the Writer wraps
  or configures it in its own code; the block's source is never edited.
  "none": you looked at the block and it does not serve this capability.
- A capability with no block is normal ("blocks": []). Never invent a
  capability so that a block is used.
- Stay inside the level: draft nothing from its not-at-this-level list.
"""


class ArchitectUnavailable(RuntimeError):
    """No Architect LLM is configured: nothing is drafted."""


class DraftRefused(OrderError):
    """The LLM's reply still failed a check after the retry allowance."""

    def __init__(self, attempts: int, reason: OrderError) -> None:
        self.attempts = attempts
        self.reason = reason
        super().__init__(f"after {attempts} replies the draft still fails: {reason}")


class ChatBriefMalformed(ValueError):
    """The chat brief does not carry the user's turns (contract 0, ``user_turns``)."""


class ArchitectProviderFailure(RuntimeError):
    """The provider's reply was not a JSON object: the provider failed, not the
    draft. Surfaced to the caller as it is; no retry loop of the Architect's own
    (ruling 6.9 Q5)."""


def user_lines(chat_brief: Dict[str, Any]) -> List[str]:
    """The user's own lines (ruling 6.9 Q1): every user turn after the level was
    saved, from ``chat_brief.user_turns`` (contract 0), verbatim, in turn order.

    Answers to the level's questions are among those turns; a turn that answers
    no question counts the same. Blank turns carry no words and are not numbered.
    """
    turns = chat_brief.get("user_turns")
    if not isinstance(turns, list):
        raise ChatBriefMalformed("the chat brief carries no user_turns list; nothing was drafted")
    ordered = sorted(turns, key=lambda t: int(t["turn_index"]))
    return [str(t["text"]) for t in ordered if str(t.get("text") or "").strip()]


def draft_messages(
    chat_brief: Dict[str, Any], level_id: str, store_blocks: Sequence[str]
) -> Messages:
    """The draft request: teaching, golden rules, the level and the Store's blocks
    (system), then the user's numbered lines and the brief text (user)."""
    rules = "\n".join(f"{n}. {r}" for n, r in enumerate(level_specs.golden_rules(), 1))
    outside = "\n".join(f"- {item}" for item in level_specs.not_at_this_level(level_id))
    blocks = "\n".join(store_blocks) or "- (the Store list is empty: every capability is built new)"
    system = (
        _TEACHING
        + f"\nGOLDEN RULES:\n{rules}\n"
        + f"\nBUILD LEVEL: {level_id}\n{level_specs.specs_text(level_id)}\n"
        + f"Not at this level:\n{outside}\n"
        + f"At most {level_specs.max_capabilities(level_id)} capabilities; there is no minimum.\n"
        + f"\nSTORE BLOCKS:\n{blocks}\n"
    )
    lines = user_lines(chat_brief)
    numbered = "\n".join(f"{n}. {line}" for n, line in enumerate(lines, 1)) or "(none)"
    user = f"USER LINES:\n{numbered}\n\nBRIEF:\n{chat_brief.get('text') or ''}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _check_level(raw: Any, level_id: str) -> None:
    got = raw.get("level") if isinstance(raw, dict) else None
    if got is not None and got != level_id:
        raise OrderError(f"the draft says level {got!r}, but the chosen level is {level_id!r}")


def draft_order(
    chat_brief: Dict[str, Any],
    level_id: str,
    store_blocks: Sequence[str],
    llm: LlmCall | None,
) -> ArchitectOrder:
    """Ask the LLM for the draft and turn it into the architect order.

    A reply that fails a check (shape, the level's limit, a cited line that
    does not exist, the wrong level) is returned to the LLM with the reason,
    at most ``MAX_RETRIES`` times; then ``DraftRefused`` carries the last
    reason (``DraftOverLimit`` included). The list is never cut.
    """
    if llm is None:
        raise ArchitectUnavailable("no Architect LLM is configured; nothing was drafted")
    limit = level_specs.max_capabilities(level_id)
    lines = user_lines(chat_brief)
    messages = draft_messages(chat_brief, level_id, store_blocks)
    last: OrderError | None = None
    failed = 0
    unbacked_returned = False
    while failed <= MAX_RETRIES:
        raw = llm(messages)
        try:
            _check_level(raw, level_id)
            order = order_from_draft(raw, lines, limit)
        except OrderError as err:
            last = err
            failed += 1
            messages = _returned(messages, raw, f"Your draft was returned: {err}.")
            continue
        unbacked = unbacked_user_capabilities(order)
        if not unbacked or unbacked_returned:
            return order
        # Returned once, outside the retry allowance; the next valid reply is
        # recorded as it stands (ruling 6.2).
        unbacked_returned = True
        messages = _returned(
            messages,
            raw,
            "Your draft was returned once: these capabilities say origin \"user\" "
            f"but cite no USER LINE: {', '.join(unbacked)}. Cite the lines they serve, "
            "or mark them \"architect\" if they are your own.",
        )
    assert last is not None
    raise DraftRefused(MAX_RETRIES + 1, last)


def unbacked_user_capabilities(order: ArchitectOrder) -> List[str]:
    """Ids of capabilities marked as the user's that carry none of the user's lines."""
    return [c.id for c in order.capabilities if c.origin is Origin.user and not c.requirements]


def _returned(messages: Messages, raw: Any, reason: str) -> Messages:
    reply = raw if isinstance(raw, str) else json.dumps(raw)
    return messages + [
        {"role": "assistant", "content": reply},
        {"role": "user", "content": f"{reason} Send the whole draft again, corrected."},
    ]

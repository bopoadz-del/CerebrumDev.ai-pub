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

from app.factory.flow import levels
from app.factory.flow.architect_order import DOCUMENT_KINDS, ArchitectOrder, OrderError, Origin, order_from_draft
from app.factory.flow.brief_compiler import KERNEL_RULE, level_kernel_lines


# A reply that fails a check is returned to the LLM at most this many times;
# the next failure ends the draft as ``DraftRefused`` (ruling 6.47).
MAX_RETRIES = 2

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
  "locale": {"country": "<two-letter country code>", "currency": "<three-letter currency code>"} | null,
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
  ],
  "records": [
    {
      "record": "<a kind of record this user's work turns on, in the user's own word>",
      "once_only": ["<what may happen to one of them only once>"],
      "only_forward": ["<what of it only goes up, or only moves on>"],
      "needs_first": ["<what must exist, or be agreed, before it>"],
      "ends": ["<each way it can end, and what must be done before it is closed>"]
    }
  ],
  "document_parts": [
    {
      "id": "<snake_case id, unique>",
      "kind": "formula | knowledge | teaching | skill | worked_chain",
      "document": "<the name of the file it stands in, as the line document:<name>: gives it>",
      "lines": [[<first line>, <last line>]],
      "capability_id": "<the id of the capability above that uses it>",
      "use": "<where in the product it is used, and for what>"
    }
  ],
  "document_set_aside": [{"lines": [[<first line>, <last line>]], "why": "<why the product needs nothing of them>"}]
}

How to fill it:
- origin is "user" when the user asked for the capability, "architect" when
  it is your own engineering judgment; the user can remove yours. A
  capability no USER LINE asks for is yours only when it stays inside the
  level and no USER LINE rules it out; otherwise drop it.
- Never draft what an OUT OF SCOPE line rules out.
- The product speaks the language the USER LINES are written in. Plan another
  language, or text in another script, only when a USER LINE asks for it: that
  a block can do it is no reason.
- A USER LINE that only asks to start or to go on needs no capability.
- requirement_refs are numbers from the USER LINES list. Do not copy or
  retype the user's words: the Factory attaches them from the numbers.
- locale is the country and the currency the USER LINES state, as their
  standard codes in capitals. The product is shipped with them. It is null
  when the user did not state both, or when the level has no money.
- records are the rules of this user's business, in the user's words: for each
  kind of record their work, goods or money turns on, what someone who runs such
  a business would never let happen to it. Each line is one rule that can be tried
  on the finished product. Leave a list empty where the business has no such rule.
- A rule line carries its whole condition, because the line is what gets tried:
  what the rule holds for and what it does not, what an entry must be before
  it counts, what happens when there are several, and what a refusal stops. A
  rule the user gave for one kind of thing is written for that kind, and says
  what becomes of the others. Two examples, of other businesses.
  The user said "a cake with cream is collected on the day it is baked; other
  cakes keep three days". Too short: "a cake is collected in time". Whole: "a
  cake with cream is not handed over after the day it was baked, any other
  cake not after the third day, and the kind is asked for before it answers".
  The user said "a lift goes back into service when the inspector passes it".
  Too short: "a lift needs a passed inspection". Whole: "a lift goes back into
  service only when every inspection open on it is passed; one that failed or
  is still open keeps it out, also beside a passed one, and an inspection made
  before the repair does not count".
- What you add yourself never loosens a rule of the user. A setting, a role or
  a shortcut of yours may make their rule stricter; only the way the user named
  relaxes it.
- Where two lines of the user disagree, or one would let somebody undo the
  other, do not choose in silence: write the stricter one as the rule and name
  both lines in the summary, as a point that is open for the user.
- Two rules can each be right and still shut each other out. When the lines of
  one record are written, take them together, and for each ending of the record
  ask: when this has happened, can what the other lines promise still be done,
  and by which step? Where one waits for something that can then never come, the
  user has not said what happens there. Keep both rules, name in the summary the
  case, the two lines and what is open, as a question to the user, and write in
  "ends" what is still to be done in that ending, so that the plan gives it a way.
  An example, a kennel. The user said "a dog goes home only when its stay is paid"
  and "a dog that falls ill goes home the same day, and the days it was here are
  charged". The bill is made on the last day of the stay, and for the ill dog that
  day never comes: it may not leave, or its days are never charged. "ends" says "a
  stay cut short by illness ends that day, with a bill for the days until then",
  and the summary asks whether that dog may leave before the bill is paid.
- Documents the user uploaded, when there are any, stand after the BRIEF as THE
  USER'S DOCUMENTS, each line with its number. Draft from what they say too, and
  name the document in the description of a capability that comes from one.
- You alone read those documents for the build, and you sort them: the Writer,
  the plan review and the Grader work from the parts you name and never see the
  rest. For each part say in document_parts what it is, by the KINDS OF DOCUMENT
  PART below. Judge by what the part does for this user, not by its heading or
  its looks: a table can be a formula, and a story can be a worked chain.
- A part is one thing that is used by itself. Take with it every line it needs to
  be read right: its heading, its units, its exceptions, what it holds for. Lines
  that do two jobs may stand in two parts.
- Give the numbers of the lines, never their words: the Factory copies the words.
- "use" says where the product uses the part and what for, so that anyone can see
  on the finished product whether it is used. A part nobody would use is none.
- Every line with words on it is in a part or in document_set_aside with the
  reason: a file's name, a greeting, a page number, what is OUT OF SCOPE or
  outside the level. A line that says it was not read, or that you cannot make out,
  is set aside too, and the summary names it as open for the user. With no
  documents both lists are empty.
- Where a document and a USER LINE disagree, do as with two lines that disagree.
- usage "whole": the block does the job as it is. "partial": the Writer takes
  what the product needs from it and changes that to suit, in the product's own
  files, or calls a part of it; say in the suggestion which part serves.
  "none": you looked at the block and it does not serve this capability.
- "requires" on a block's line names the blocks it cannot work without.
  Suggest it with them, or say in the suggestion what stands in their place.
- A pack that says it is loaded into a block does nothing without that block:
  suggest the two together, and the pack whose field is the user's.
- A capability with no block is normal ("blocks": []). Never invent a
  capability so that a block is used.
- A block whose purpose reads "(not declared)": judge it from its inputs and
  outputs, and say so in the suggestion.
- Stay inside the level: draft nothing from its not-at-this-level list.
- WHAT THE PRODUCT MUST MEET, below, is what a product of this level is held
  to. The Writer plans it; it is no list of capabilities and you add none for
  it. Read it so that what you draft can meet it: a description says who does
  the thing, what a right or a payment rests on and what ends it, and what
  becomes of it when one side goes silent or the same step comes twice. When
  two of your descriptions together would break one of its lines, change them.
"""


_KINDS_TOLD = "KINDS OF DOCUMENT PART (what it is, and what the Writer makes of it):\n" + "".join(
    f"- {kind}: {what}. Built as: {built}.\n" for kind, (what, built) in DOCUMENT_KINDS.items()
)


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


class UnknownBuildLevel(ValueError):
    """The level the caller passed is not in the build level data: nothing is drafted."""


class ArchitectProviderFailure(RuntimeError):
    """The provider's reply was not a JSON object: the provider failed, not the
    draft. Surfaced to the caller as it is; no retry loop of the Architect's own
    (ruling 6.9 Q5)."""


def user_lines(chat_brief: Dict[str, Any]) -> List[str]:
    """The user's own lines (ruling 6.9 Q1): every user turn, from
    ``chat_brief.user_turns`` (contract 0), verbatim, in turn order.

    Answers to the level's questions are among those turns; a turn that answers
    no question counts the same. Blank turns carry no words and are not numbered.
    A turn that came with what it answers (``asked``) has that behind it: "yes" and
    "my sister decides" mean nothing to a Writer who was not in the talk.
    """
    turns = chat_brief.get("user_turns")
    if not isinstance(turns, list):
        raise ChatBriefMalformed("the chat brief carries no user_turns list; nothing was drafted")
    ordered = sorted(turns, key=_turn_index)
    return [
        str(t["text"]) + (f"\n(said in answer to: {t['asked']})" if str(t.get("asked") or "").strip() else "")
        for t in ordered
        if str(t.get("text") or "").strip()
    ]


def out_of_scope_refs(chat_brief: Dict[str, Any]) -> List[int]:
    """The numbers, in the USER LINES list, of the turns the chat cited as out
    of scope (``chat_brief.out_of_scope``), in line order."""
    cited = {_turn_index(t) for t in chat_brief.get("out_of_scope") or []}
    turns = sorted(chat_brief.get("user_turns") or [], key=_turn_index)
    spoken = [t for t in turns if str(t.get("text") or "").strip()]
    return [n for n, t in enumerate(spoken, 1) if _turn_index(t) in cited]


def documents_of(chat_brief: Dict[str, Any]) -> str:
    """What the user's uploaded documents say, as the chat handed it on."""
    return str(chat_brief.get("documents") or "").strip()


def _turn_index(turn: Any) -> int:
    """A user turn's place in the chat; a turn without one cannot be ordered."""
    index = turn.get("turn_index") if isinstance(turn, dict) else None
    try:
        return int(index)
    except (TypeError, ValueError) as exc:
        raise ChatBriefMalformed(
            f"a user turn carries no whole-number turn_index ({turn!r}); "
            "the user's lines cannot be ordered and nothing was drafted"
        ) from exc


def draft_messages(
    chat_brief: Dict[str, Any], level_id: str, store_blocks: Sequence[str]
) -> Messages:
    """The draft request: teaching, golden rules, the level and the Store's blocks
    (system), then the user's numbered lines and the brief text (user).

    A level that is not in the build level data is ``UnknownBuildLevel``.
    """
    if level_id not in levels.level_ids():
        raise UnknownBuildLevel(
            f"build level {level_id!r} is not in the build level data "
            f"({', '.join(levels.level_ids())}); nothing was drafted"
        )
    rules = "\n".join(f"{n}. {r}" for n, r in enumerate(levels.golden_rules(), 1))
    outside = "\n".join(f"- {item}" for item in levels.not_at_this_level(level_id))
    blocks = "\n".join(store_blocks) or "- (the Store list is empty: every capability is built new)"
    system = (
        _TEACHING
        + (f"\n{_KINDS_TOLD}" if documents_of(chat_brief) else "")
        + f"\nGOLDEN RULES:\n{rules}\n"
        + f"\nBUILD LEVEL: {level_id}\n{levels.specs_text(level_id)}\n"
        + f"Not at this level:\n{outside}\n"
        + f"At most {levels.max_capabilities(level_id)} capabilities; there is no minimum.\n"
        + "\n" + "\n".join(line for line in level_kernel_lines(level_id) if line != KERNEL_RULE) + "\n"
        + f"\nSTORE BLOCKS:\n{blocks}\n"
    )
    lines = user_lines(chat_brief)
    numbered = "\n".join(f"{n}. {line}" for n, line in enumerate(lines, 1)) or "(none)"
    scope = ", ".join(str(n) for n in out_of_scope_refs(chat_brief)) or "(none)"
    documents = documents_of(chat_brief)
    listed = "\n".join(f"{n}| {line}" for n, line in enumerate(documents.splitlines(), 1))
    # The brief's text ends with the documents as they stand; here each line has its number.
    said = str(chat_brief.get("text") or "").removesuffix(str(chat_brief.get("documents") or ""))
    user = (
        f"USER LINES:\n{numbered}\n\nOUT OF SCOPE (the user's words): lines {scope}"
        f"\n\nBRIEF (the whole chat, both sides):\n{said}"
        + (f"\n\nTHE USER'S DOCUMENTS (line number| the line):\n{listed}" if listed else "")
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _check_level(raw: Any, level_id: str) -> Any:
    """Compare the level the LLM typed, when it typed one, with the chosen
    level (a mismatch goes back to the LLM), then write the chosen level into
    the reply: the order's level is set by code, never taken from the LLM."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise OrderError(f"the draft is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise OrderError(f"the draft must be a JSON object, not {type(raw).__name__}")
    got = raw.get("level")
    if got is not None and got != level_id:
        raise OrderError(f"the draft says level {got!r}, but the chosen level is {level_id!r}")
    return {**raw, "level": level_id}


def _check_backed(order: ArchitectOrder) -> None:
    """A capability marked as the user's must cite a user line; it is never
    recorded as the user's without one (golden rule 3)."""
    unbacked = unbacked_user_capabilities(order)
    if unbacked:
        raise OrderError(
            "these capabilities say origin \"user\" but cite no USER LINE: "
            f"{', '.join(unbacked)}. Cite the lines they serve. A capability no "
            "USER LINE asks for is yours only when it stays inside the level and "
            "no USER LINE rules it out; otherwise drop it"
        )


def draft_order(
    chat_brief: Dict[str, Any],
    level_id: str,
    store_blocks: Sequence[str],
    llm: LlmCall | None,
) -> ArchitectOrder:
    """Ask the LLM for the draft and turn it into the architect order.

    A reply that fails a check (shape, the level's limit, a cited line that
    does not exist, the wrong level, a capability marked as the user's that
    cites no user line, a line of a document left unsaid) is returned to the LLM with the reason, at most
    ``MAX_RETRIES`` times; then ``DraftRefused`` carries the last reason
    (``DraftOverLimit`` included). The list is never cut. The order's level
    is the chosen ``level_id``, its ``out_of_scope`` lines are the user's
    words of the turns the chat cited as out of scope, and its ``documents`` are
    what the user uploaded, all written by code.
    """
    if llm is None:
        raise ArchitectUnavailable("no Architect LLM is configured; nothing was drafted")
    messages = draft_messages(chat_brief, level_id, store_blocks)
    limit = levels.max_capabilities(level_id)
    lines = user_lines(chat_brief)
    failed = 0
    while True:
        raw = llm(messages)
        try:
            order = order_from_draft(_check_level(raw, level_id), lines, limit, documents_of(chat_brief))
            _check_backed(order)
        except OrderError as err:
            failed += 1
            if failed > MAX_RETRIES:
                raise DraftRefused(failed, err) from err
            messages = _returned(messages, raw, f"Your draft was returned: {err}.")
            continue
        return order.model_copy(
            update={"out_of_scope": [lines[n - 1] for n in out_of_scope_refs(chat_brief)]}
        )


def unbacked_user_capabilities(order: ArchitectOrder) -> List[str]:
    """Ids of capabilities marked as the user's that carry none of the user's lines."""
    return [c.id for c in order.capabilities if c.origin is Origin.user and not c.requirements]


def _returned(messages: Messages, raw: Any, reason: str) -> Messages:
    reply = raw if isinstance(raw, str) else json.dumps(raw)
    return messages + [
        {"role": "assistant", "content": reply},
        {"role": "user", "content": f"{reason} Send the whole draft again, corrected."},
    ]

"""Layer 5 claim splitter for Floor chat outbound responses (Phase 2).

The chat model's outbound text arrives as typed segments — the splitter
never infers a segment's class from its wording. Three classes:

- ``state_claim`` — any assertion about PR/SHA/build/test/queue/capability
  state, including negated and parametric forms. Must carry one or more
  turn-scoped tool-call ids minted by this turn's ``ToolCallLedger``; every
  asserted value must string-match the recorded result excerpt. An unbacked
  claim is *replaced* (not stripped) with a hedge naming what was checked.
- ``ledger_fact`` — a durable fact read from the session/build ledger. Must
  carry the ledger record id and an origin class; only deterministic,
  operator, or tool-result origins qualify. Labelled ledger-sourced.
- ``suggestion_or_question`` — passes unhedged.

A blanket hedge on every sentence is a design failure: segments that carry
valid backing pass through unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .tool_call_ledger import ToolCallLedger, ToolCallLedgerError

KIND_STATE_CLAIM = "state_claim"
KIND_LEDGER_FACT = "ledger_fact"
KIND_SUGGESTION_OR_QUESTION = "suggestion_or_question"
_SEGMENT_KINDS = (KIND_STATE_CLAIM, KIND_LEDGER_FACT, KIND_SUGGESTION_OR_QUESTION)

FORM_POSITIVE = "positive"
FORM_NEGATED = "negated"
FORM_PARAMETRIC = "parametric"
_CLAIM_FORMS = (FORM_POSITIVE, FORM_NEGATED, FORM_PARAMETRIC)

ORIGIN_DETERMINISTIC = "deterministic"
ORIGIN_OPERATOR = "operator"
ORIGIN_TOOL_RESULT = "tool_result"
_LEDGER_ORIGINS = (ORIGIN_DETERMINISTIC, ORIGIN_OPERATOR, ORIGIN_TOOL_RESULT)


class ClaimSplitterError(Exception):
    """Base class for splitter refusals (malformed input, unknown class)."""


@dataclass(frozen=True)
class Segment:
    kind: str
    text: str
    claim_form: str = FORM_POSITIVE
    pointers: Tuple[str, ...] = ()
    asserted_values: Tuple[str, ...] = ()
    ledger_record_id: Optional[str] = None
    origin_class: Optional[str] = None


@dataclass(frozen=True)
class SplitSegment:
    kind: str
    text: str
    backed: bool
    hedged: bool = False
    ledger_sourced: bool = False
    backing_call_ids: Tuple[str, ...] = ()


def _hedge_for_unbacked(segment: Segment, ledger: ToolCallLedger) -> str:
    """Informative hedge naming what was checked — never a blanket hedge."""
    if segment.pointers:
        names: List[str] = []
        for pid in segment.pointers:
            try:
                names.append(ledger.resolve(pid).tool_name)
            except ToolCallLedgerError:
                names.append("unresolvable read")
        checked = ", ".join(names)
        return f"Not verified in current store state — checked {checked}"
    return "Not verified in current store state — no same-turn read backs this claim"


def _split_state_claim(segment: Segment, ledger: ToolCallLedger) -> SplitSegment:
    if not segment.pointers:
        return SplitSegment(
            kind=KIND_STATE_CLAIM,
            text=_hedge_for_unbacked(segment, ledger),
            backed=False,
            hedged=True,
        )
    backing: List[str] = []
    try:
        for pid in segment.pointers:
            ledger.resolve(pid)  # rejects unknown / prior-turn ids
            backing.append(pid)
    except ToolCallLedgerError:
        return SplitSegment(
            kind=KIND_STATE_CLAIM,
            text=_hedge_for_unbacked(segment, ledger),
            backed=False,
            hedged=True,
        )
    for value in segment.asserted_values:
        if not any(ledger.supports(pid, value) for pid in backing):
            return SplitSegment(
                kind=KIND_STATE_CLAIM,
                text=_hedge_for_unbacked(segment, ledger),
                backed=False,
                hedged=True,
            )
    return SplitSegment(
        kind=KIND_STATE_CLAIM,
        text=segment.text,
        backed=True,
        backing_call_ids=tuple(backing),
    )


def _split_ledger_fact(segment: Segment) -> SplitSegment:
    if not segment.ledger_record_id or segment.origin_class not in _LEDGER_ORIGINS:
        raise ClaimSplitterError(
            "ledger_fact requires a ledger record id and an origin class in "
            f"{_LEDGER_ORIGINS}"
        )
    return SplitSegment(
        kind=KIND_LEDGER_FACT,
        text=segment.text,
        backed=True,
        ledger_sourced=True,
    )


def split_segments(
    segments: Sequence[Segment], ledger: ToolCallLedger
) -> List[SplitSegment]:
    """Validate and rewrite one turn's outbound segments."""
    out: List[SplitSegment] = []
    for segment in segments:
        if segment.kind not in _SEGMENT_KINDS:
            raise ClaimSplitterError(f"unknown segment kind {segment.kind!r}")
        if segment.kind == KIND_STATE_CLAIM:
            if segment.claim_form not in _CLAIM_FORMS:
                raise ClaimSplitterError(
                    f"unknown claim form {segment.claim_form!r}"
                )
            out.append(_split_state_claim(segment, ledger))
        elif segment.kind == KIND_LEDGER_FACT:
            out.append(_split_ledger_fact(segment))
        else:
            out.append(
                SplitSegment(
                    kind=KIND_SUGGESTION_OR_QUESTION,
                    text=segment.text,
                    backed=True,
                )
            )
    return out

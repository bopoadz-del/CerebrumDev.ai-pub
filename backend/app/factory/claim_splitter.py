"""Layer 5 claim splitter for Floor chat outbound responses (Phase 2).

The chat model's outbound text arrives as typed segments — the splitter
never infers a segment's class from its wording. Three classes:

- ``state_claim`` — any assertion about PR/SHA/build/test/queue/capability
  state, including negated and parametric forms. Must carry one or more
  turn-scoped tool-call ids minted by this turn's ``ToolCallLedger``; every
  asserted value must string-match the recorded result excerpt. A pointer
  whose recorded fingerprint has gone stale is excluded from backing (and
  counted on the ledger). An unbacked claim is *replaced* (not stripped)
  with a hedge naming what was checked.
- ``ledger_fact`` — a durable fact read from the session/build ledger. Must
  carry the ledger record id and an origin class; only deterministic,
  operator, or tool-result origins qualify. Labelled ledger-sourced.
- ``suggestion_or_question`` — passes unhedged.

A blanket hedge on every sentence is a design failure: segments that carry
valid backing pass through unchanged.

Every splitter decision emits one structured telemetry event (gate id, role,
decision, reason code, hedge/backed counts, tool-call count, turn id, model
version, brief sha, mode) to the caller-supplied sink.

Rollback: the gate mode comes from ``GATE_MODE_<GATE_ID>`` (for this gate,
``GATE_MODE_FLOOR_CLAIM_SPLITTER``) — ``enforce`` (default) or ``warn``.
Warn mode still renders every hedge exactly as enforce does (hedge
substitution is never disabled); only the telemetry decision changes to
``would_block`` so operators can measure what enforcement would have done.
Warn is opt-in: ``gate_mode`` honours ``warn`` only when the calling gate
passes ``warn_allowed=True``. Gates that must never run in warn mode simply
never opt in, so they always enforce — the never-warn property is
structural, not a list of gate names.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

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

GATE_FLOOR_CLAIM_SPLITTER = "floor_claim_splitter"

MODE_ENFORCE = "enforce"
MODE_WARN = "warn"

DECISION_PASS = "pass"
DECISION_HEDGE = "hedge"
DECISION_WOULD_BLOCK = "would_block"
DECISION_REJECT = "reject"

REASON_BACKED = "backed"
REASON_NO_POINTER = "no_same_turn_pointer"
REASON_POINTER_UNRESOLVABLE = "pointer_unresolvable"
REASON_POINTER_STALE = "pointer_stale"
REASON_VALUE_NOT_MATCHED = "value_not_in_excerpt"
REASON_LEDGER_SOURCED = "ledger_sourced"
REASON_NO_BACKING_REQUIRED = "no_backing_required"
REASON_MALFORMED_SEGMENT = "malformed_segment"

TelemetrySink = Callable[[Dict[str, Any]], None]


class ClaimSplitterError(Exception):
    """Base class for splitter refusals (malformed input, unknown class)."""


def gate_mode(
    gate_id: str,
    env: Optional[Mapping[str, str]] = None,
    warn_allowed: bool = False,
) -> str:
    """Resolve a gate's mode from ``GATE_MODE_<GATE_ID>``.

    Default is enforce. ``warn`` is honoured only for a gate that opts in
    with ``warn_allowed=True``; a gate that never opts in can never be
    talked into warn mode by configuration. Any other value (including
    unset) enforces.
    """
    source = os.environ if env is None else env
    key = f"GATE_MODE_{str(gate_id).upper()}"
    value = str(source.get(key, "") or "").strip().lower()
    if warn_allowed and value == MODE_WARN:
        return MODE_WARN
    return MODE_ENFORCE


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


@dataclass(frozen=True)
class SplitterContext:
    """Who is speaking and under which gate; rides every telemetry event."""

    gate_id: str = GATE_FLOOR_CLAIM_SPLITTER
    role: str = "floor_chat"
    model_version: str = ""
    brief_sha: str = ""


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


def _split_state_claim(
    segment: Segment, ledger: ToolCallLedger
) -> Tuple[SplitSegment, str]:
    if not segment.pointers:
        return (
            SplitSegment(
                kind=KIND_STATE_CLAIM,
                text=_hedge_for_unbacked(segment, ledger),
                backed=False,
                hedged=True,
            ),
            REASON_NO_POINTER,
        )
    backing: List[str] = []
    saw_stale = False
    saw_unresolvable = False
    for pid in segment.pointers:
        try:
            ledger.resolve(pid)  # rejects unknown / prior-turn ids
        except ToolCallLedgerError:
            saw_unresolvable = True
            continue
        if ledger.is_stale(pid):
            # Stale facts are excluded from backing and counted on the
            # ledger; a claim backed only by stale reads is unbacked.
            saw_stale = True
            continue
        backing.append(pid)
    if not backing:
        if saw_stale and not saw_unresolvable:
            reason = REASON_POINTER_STALE
        else:
            reason = REASON_POINTER_UNRESOLVABLE
        return (
            SplitSegment(
                kind=KIND_STATE_CLAIM,
                text=_hedge_for_unbacked(segment, ledger),
                backed=False,
                hedged=True,
            ),
            reason,
        )
    for value in segment.asserted_values:
        if not any(ledger.supports(pid, value) for pid in backing):
            return (
                SplitSegment(
                    kind=KIND_STATE_CLAIM,
                    text=_hedge_for_unbacked(segment, ledger),
                    backed=False,
                    hedged=True,
                ),
                REASON_VALUE_NOT_MATCHED,
            )
    return (
        SplitSegment(
            kind=KIND_STATE_CLAIM,
            text=segment.text,
            backed=True,
            backing_call_ids=tuple(backing),
        ),
        REASON_BACKED,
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


def _emit(
    telemetry: Optional[TelemetrySink],
    context: SplitterContext,
    ledger: ToolCallLedger,
    mode: str,
    decision: str,
    reason_code: str,
    hedged: bool,
    backed: bool,
) -> None:
    if telemetry is None:
        return
    telemetry(
        {
            "gate_id": context.gate_id,
            "role": context.role,
            "decision": decision,
            "reason_code": reason_code,
            "hedge_count": 1 if hedged else 0,
            "backed_claim_count": 1 if backed else 0,
            "tool_call_count": len(ledger.records()),
            "turn_id": ledger.turn_id,
            "model_version": context.model_version,
            "brief_sha": context.brief_sha,
            "mode": mode,
        }
    )


def split_segments(
    segments: Sequence[Segment],
    ledger: ToolCallLedger,
    context: Optional[SplitterContext] = None,
    telemetry: Optional[TelemetrySink] = None,
    env: Optional[Mapping[str, str]] = None,
) -> List[SplitSegment]:
    """Validate and rewrite one turn's outbound segments.

    In warn mode the rendered output is identical to enforce mode — hedges
    are still substituted — and each would-have-blocked decision is logged
    with ``decision="would_block"`` instead.
    """
    ctx = context or SplitterContext()
    # The Floor claim splitter opts into warn mode; every other gate keeps
    # the default and always enforces.
    mode = gate_mode(ctx.gate_id, env, warn_allowed=True)
    out: List[SplitSegment] = []
    for segment in segments:
        try:
            if segment.kind not in _SEGMENT_KINDS:
                raise ClaimSplitterError(f"unknown segment kind {segment.kind!r}")
            if segment.kind == KIND_STATE_CLAIM:
                if segment.claim_form not in _CLAIM_FORMS:
                    raise ClaimSplitterError(
                        f"unknown claim form {segment.claim_form!r}"
                    )
                result, reason = _split_state_claim(segment, ledger)
            elif segment.kind == KIND_LEDGER_FACT:
                result, reason = _split_ledger_fact(segment), REASON_LEDGER_SOURCED
            else:
                result, reason = (
                    SplitSegment(
                        kind=KIND_SUGGESTION_OR_QUESTION,
                        text=segment.text,
                        backed=True,
                    ),
                    REASON_NO_BACKING_REQUIRED,
                )
        except ClaimSplitterError:
            _emit(
                telemetry, ctx, ledger, mode,
                DECISION_REJECT, REASON_MALFORMED_SEGMENT,
                hedged=False, backed=False,
            )
            raise
        decision = DECISION_PASS
        if result.hedged:
            decision = (
                DECISION_WOULD_BLOCK if mode == MODE_WARN else DECISION_HEDGE
            )
        _emit(
            telemetry, ctx, ledger, mode, decision, reason,
            hedged=result.hedged, backed=result.backed,
        )
        out.append(result)
    return out

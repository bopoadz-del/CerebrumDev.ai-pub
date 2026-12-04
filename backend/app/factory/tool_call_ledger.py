"""Turn-scoped tool-call ledger for Floor chat claim binding (Phase 2, Note 11).

One ``ToolCallLedger`` exists per assistant turn. Every deterministic tool
read the pipeline performs during that turn is minted exactly one call id;
the claim splitter validates every ``state_claim`` pointer against this
ledger. Prior-turn or unknown ids are rejected — a claim is backed only by
a read performed in the same turn.

This is not a service and stores nothing beyond the turn: records live in
memory on the ledger instance, which is discarded when the turn ends.
Digests are sha256 of a canonical JSON encoding so a pointer can be
re-verified against the recorded params/result without trusting prose.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

# Bounded excerpt of the tool result kept for claim string-matching. The
# splitter must be able to find the asserted value in this excerpt before it
# lets a hedge template name the checked value.
MAX_RESULT_EXCERPT_CHARS = 512


class ToolCallLedgerError(Exception):
    """Base class for tool-call ledger refusals."""


class UnknownCallError(ToolCallLedgerError):
    """A pointer named a call id this turn's ledger never minted."""


class PriorTurnCallError(ToolCallLedgerError):
    """A pointer named a call id minted for a different turn."""


def _canonical_digest(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _bounded_excerpt(result: Any) -> str:
    if isinstance(result, str):
        text = result
    else:
        text = json.dumps(result, sort_keys=True, default=str)
    return text[:MAX_RESULT_EXCERPT_CHARS]


@dataclass(frozen=True)
class ToolCallRecord:
    call_id: str
    turn_id: str
    tool_name: str
    params_digest: str
    result_digest: str
    result_excerpt: str
    created_at: float
    result_ref: Optional[str] = None
    # Content fingerprint for results that reference content that can change
    # after the read (e.g. a file blob or a mutable record). ``None`` means
    # the result is turn-stable and can never go stale.
    fingerprint: Optional[str] = None


@dataclass
class ToolCallLedger:
    turn_id: str
    _records: Dict[str, ToolCallRecord] = field(default_factory=dict)
    _order: List[str] = field(default_factory=list)
    _stale: Set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if not str(self.turn_id or "").strip():
            raise ToolCallLedgerError("turn_id must be a non-empty identifier")

    def record(
        self,
        tool_name: str,
        params: Any,
        result: Any,
        result_ref: Optional[str] = None,
        fingerprint: Optional[str] = None,
    ) -> ToolCallRecord:
        """Mint one id for one tool call. Ids are never reused within a turn."""
        name = str(tool_name or "").strip()
        if not name:
            raise ToolCallLedgerError("tool_name must be a non-empty identifier")
        call_id = uuid.uuid4().hex
        rec = ToolCallRecord(
            call_id=call_id,
            turn_id=self.turn_id,
            tool_name=name,
            params_digest=_canonical_digest(params),
            result_digest=_canonical_digest(result),
            result_excerpt=_bounded_excerpt(result),
            created_at=time.time(),
            result_ref=result_ref,
            fingerprint=fingerprint,
        )
        self._records[call_id] = rec
        self._order.append(call_id)
        return rec

    def resolve(self, call_id: str, turn_id: Optional[str] = None) -> ToolCallRecord:
        """Validate a claim pointer. Raises on unknown or prior-turn ids."""
        rec = self._records.get(str(call_id or ""))
        if rec is None:
            raise UnknownCallError(f"call id {call_id!r} was not minted this turn")
        expected = self.turn_id if turn_id is None else turn_id
        if rec.turn_id != expected:
            raise PriorTurnCallError(
                f"call id {call_id!r} belongs to turn {rec.turn_id!r}, not {expected!r}"
            )
        return rec

    def supports(self, call_id: str, asserted_value: str) -> bool:
        """True only if the recorded excerpt contains the asserted value.

        This is the string-match the hedge templates rely on: the splitter
        never takes the model's word that a value was read.
        """
        rec = self.resolve(call_id)
        if self.is_stale(rec.call_id):
            return False
        needle = str(asserted_value or "")
        if not needle:
            return False
        return needle in rec.result_excerpt

    def refresh_fingerprint(self, call_id: str, current_fingerprint: str) -> bool:
        """Re-check a fingerprinted record against the content's current state.

        Returns True while the record is fresh. A record whose stored
        fingerprint no longer matches is marked stale (permanently, for this
        turn) and excluded from backing; the ledger counts stale records so
        the exclusion is observable. Records minted without a fingerprint
        reference turn-stable content and are never stale.
        """
        rec = self.resolve(call_id)
        if rec.fingerprint is None:
            return True
        if rec.fingerprint != str(current_fingerprint or ""):
            self._stale.add(rec.call_id)
            return False
        return rec.call_id not in self._stale

    def is_stale(self, call_id: str) -> bool:
        return str(call_id or "") in self._stale

    @property
    def stale_count(self) -> int:
        return len(self._stale)

    def records(self) -> List[ToolCallRecord]:
        return [self._records[cid] for cid in self._order]

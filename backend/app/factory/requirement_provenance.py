"""Architect requirement-provenance gate (Phase 3A).

Every capability requirement on an architect-drafted blueprint must trace to
an exact span of the pinned ``customer_brief.v1`` text. A requirement the
customer never wrote is model-authored invention; the gate rejects it with
the requirement text, the span (``None`` when no span exists), and the
pinned brief hash in the failure.

The same validation covers the compiled writer brief
(``roles_handlers._compiled_writer_brief``): every section is tagged with
its source — ``customer_brief``, ``compiled_cbrief``, ``blueprint``,
``store`` or ``ledger`` — and requirement text in a model-authored
(``blueprint``) section that does not trace to the pinned brief is removed
before the writer ever sees it.

Retry ladder, exactly: the draft is retried at most ``MAX_RETRIES`` times,
then the deterministic fallback runs (untraceable requirements are dropped
by code, never rewritten), and only a fallback that still fails validation
produces a typed ``operator_escalation`` record.

This gate never runs in warn mode: there is no mode to configure, so
``GATE_MODE_*`` cannot talk it down — the never-warn property is
structural, the same shape the claim splitter documents for gates that
never opt in.

Every decision emits one telemetry event (gate id, decision, reason code,
attempt, model version, brief sha) to the caller-supplied sink.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

GATE_ID = "architect_requirement_provenance"

#: The retry ladder allows at most this many retries of the draft before
#: the deterministic fallback runs.
MAX_RETRIES = 2

# Section source tags. Only ``blueprint`` sections carry model-authored
# requirement text; the others are verbatim customer text or deterministic
# compiler output, traceable by construction.
SOURCE_CUSTOMER_BRIEF = "customer_brief"
SOURCE_COMPILED_CBRIEF = "compiled_cbrief"
SOURCE_BLUEPRINT = "blueprint"
SOURCE_STORE = "store"
SOURCE_LEDGER = "ledger"
SECTION_SOURCES = (
    SOURCE_CUSTOMER_BRIEF,
    SOURCE_COMPILED_CBRIEF,
    SOURCE_BLUEPRINT,
    SOURCE_STORE,
    SOURCE_LEDGER,
)

DECISION_PASS = "pass"
DECISION_RETRY = "retry"
DECISION_FALLBACK = "deterministic_fallback"
DECISION_ESCALATE = "operator_escalation"

REASON_TRACED = "traced_to_brief_span"
REASON_UNTRACEABLE = "requirement_not_in_brief"
REASON_STALE_BRIEF_HASH = "stale_brief_hash"
REASON_FALLBACK_CLEAN = "fallback_removed_untraceable"

ESCALATION_KIND = "operator_escalation"

TelemetrySink = Callable[[Dict[str, Any]], None]


def brief_sha256(brief_text: str) -> str:
    """The pin every validation is checked against."""
    return "sha256:" + hashlib.sha256(brief_text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ProvenanceFailure:
    """One untraceable requirement, with everything needed to act on it."""

    requirement_text: str
    span: Optional[Tuple[int, int]]
    brief_sha: str
    capability_id: str = ""
    section_source: str = SOURCE_BLUEPRINT
    reason: str = REASON_UNTRACEABLE

    def to_dict(self) -> Dict[str, Any]:
        return {
            "requirement_text": self.requirement_text,
            "span": list(self.span) if self.span is not None else None,
            "brief_sha": self.brief_sha,
            "capability_id": self.capability_id,
            "section_source": self.section_source,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class TaggedSection:
    """One writer-brief section with the source that authored it."""

    source: str
    text: str


@dataclass(frozen=True)
class OperatorEscalation:
    """Typed record raised when even the deterministic fallback fails."""

    kind: str
    gate_id: str
    attempts: int
    failures: Tuple[ProvenanceFailure, ...]
    brief_sha: str
    model_version: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "gate_id": self.gate_id,
            "attempts": self.attempts,
            "failures": [f.to_dict() for f in self.failures],
            "brief_sha": self.brief_sha,
            "model_version": self.model_version,
        }


class ProvenanceEscalation(RuntimeError):
    """The deterministic fallback still failed validation."""

    def __init__(self, record: OperatorEscalation):
        super().__init__(
            f"{record.gate_id}: deterministic fallback failed after "
            f"{record.attempts} attempt(s); operator escalation"
        )
        self.record = record


@dataclass(frozen=True)
class GateContext:
    """Who is drafting and under which pinned brief; rides every event."""

    gate_id: str = GATE_ID
    model_version: str = ""
    brief_sha: str = ""


def _requirements_of(blueprint: Any) -> List[Tuple[str, str]]:
    """(capability_id, requirement) pairs from a blueprint or payload dict."""
    if isinstance(blueprint, dict):
        caps = blueprint.get("capabilities") or []
    else:
        caps = getattr(blueprint, "capabilities", None) or []
    out: List[Tuple[str, str]] = []
    for cap in caps:
        if isinstance(cap, dict):
            cid = str(cap.get("id", "") or "")
            reqs = cap.get("requirements") or []
        else:
            cid = str(getattr(cap, "id", "") or "")
            reqs = getattr(cap, "requirements", None) or []
        for req in reqs:
            text = str(req).strip()
            if text:
                out.append((cid, text))
    return out


def _validate_requirement_provenance(
    blueprint: Any,
    brief_text: str,
    brief_sha: str,
) -> List[ProvenanceFailure]:
    """Every capability requirement must be an exact span of the pinned brief.

    A ``brief_sha`` that does not match the brief text is stale: every
    requirement fails, because nothing can be traced against a pin that
    does not describe the brief in hand.
    """
    failures: List[ProvenanceFailure] = []
    stale = brief_sha != brief_sha256(brief_text)
    for capability_id, requirement in _requirements_of(blueprint):
        start = brief_text.find(requirement)
        if stale:
            span = (start, start + len(requirement)) if start >= 0 else None
            failures.append(
                ProvenanceFailure(
                    requirement_text=requirement,
                    span=span,
                    brief_sha=brief_sha,
                    capability_id=capability_id,
                    reason=REASON_STALE_BRIEF_HASH,
                )
            )
        elif start < 0:
            failures.append(
                ProvenanceFailure(
                    requirement_text=requirement,
                    span=None,
                    brief_sha=brief_sha,
                    capability_id=capability_id,
                    reason=REASON_UNTRACEABLE,
                )
            )
    return failures


def _emit(
    telemetry: Optional[TelemetrySink],
    context: GateContext,
    decision: str,
    reason_code: str,
    attempt: int,
    failure_count: int,
) -> None:
    if telemetry is None:
        return
    telemetry(
        {
            "gate_id": context.gate_id,
            "decision": decision,
            "reason_code": reason_code,
            "attempt": attempt,
            "failure_count": failure_count,
            "model_version": context.model_version,
            "brief_sha": context.brief_sha,
        }
    )


def deterministic_fallback(blueprint: Any, brief_text: str) -> Any:
    """Drop every untraceable requirement; code never rewrites one.

    Works on the dict payload shape (a copy) and on blueprint objects
    (mutated in place, since the architect owns the draft at this point).
    Returns the same object it was given, cleaned.
    """
    if isinstance(blueprint, dict):
        caps = blueprint.get("capabilities") or []
        getter = lambda c: c.get("requirements") or []  # noqa: E731
        setter = lambda c, r: c.__setitem__("requirements", r)  # noqa: E731
    else:
        caps = getattr(blueprint, "capabilities", None) or []
        getter = lambda c: getattr(c, "requirements", None) or []  # noqa: E731
        setter = lambda c, r: setattr(c, "requirements", r)  # noqa: E731
    for cap in caps:
        kept = [r for r in getter(cap) if str(r).strip() and str(r).strip() in brief_text]
        setter(cap, kept)
    return blueprint


def run_requirement_provenance_gate(
    draft: Callable[[int], Any],
    brief_text: str,
    brief_sha: str,
    *,
    telemetry: Optional[TelemetrySink] = None,
    context: Optional[GateContext] = None,
    fallback: Optional[Callable[[Any, str], Any]] = None,
) -> Any:
    """The retry ladder: draft, retry <= MAX_RETRIES, fallback, escalate.

    ``draft(attempt)`` returns a blueprint (object or dict payload).
    Returns the first draft that validates, or the cleaned fallback.
    Raises :class:`ProvenanceEscalation` — carrying the typed
    ``operator_escalation`` record — only when the fallback itself fails
    validation.
    """
    ctx = context or GateContext(brief_sha=brief_sha)
    fallback_fn = fallback or deterministic_fallback
    last: Any = None
    failures: List[ProvenanceFailure] = []
    for attempt in range(MAX_RETRIES + 1):
        last = draft(attempt)
        failures = _validate_requirement_provenance(last, brief_text, brief_sha)
        if not failures:
            _emit(telemetry, ctx, DECISION_PASS, REASON_TRACED, attempt, 0)
            return last
        _emit(
            telemetry, ctx, DECISION_RETRY, failures[0].reason, attempt, len(failures)
        )
    cleaned = fallback_fn(last, brief_text)
    failures = _validate_requirement_provenance(cleaned, brief_text, brief_sha)
    if not failures:
        _emit(
            telemetry, ctx, DECISION_FALLBACK, REASON_FALLBACK_CLEAN,
            MAX_RETRIES + 1, 0,
        )
        return cleaned
    record = OperatorEscalation(
        kind=ESCALATION_KIND,
        gate_id=ctx.gate_id,
        attempts=MAX_RETRIES + 2,
        failures=tuple(failures),
        brief_sha=brief_sha,
        model_version=ctx.model_version,
    )
    _emit(
        telemetry, ctx, DECISION_ESCALATE, failures[0].reason,
        MAX_RETRIES + 1, len(failures),
    )
    logger.error("requirement provenance gate escalated: %s", record.to_dict())
    raise ProvenanceEscalation(record)


# --- compiled writer brief sections ---------------------------------------

#: Section headers the composer writes, mapped to their source tag. A
#: header outside this map is model-authored until proven otherwise, so it
#: is tagged ``blueprint`` and its requirement lines are validated.
_HEADER_SOURCES = {
    "USER BRIEF": SOURCE_CUSTOMER_BRIEF,
    "COMPILED C-BRIEF": SOURCE_COMPILED_CBRIEF,
    "CAPABILITIES": SOURCE_BLUEPRINT,
    "STORE": SOURCE_STORE,
    "LEDGER": SOURCE_LEDGER,
}

_REQUIREMENT_PREFIX = "requirement:"


def tag_writer_brief_sections(
    sections: Sequence[str], brief_text: str
) -> List[TaggedSection]:
    """Tag each composed section with the source that authored it.

    Authorship is provenance, never formatting: a header-less section is
    the customer brief only when it IS the pinned quote byte for byte.
    Anything else without a known header — a single line or many — is
    model-authored, so its requirement lines are validated, never trusted
    by default.
    """
    tagged: List[TaggedSection] = []
    for section in sections:
        head = section.partition("\n")[0]
        source = _HEADER_SOURCES.get(head.strip())
        if source is None:
            source = (
                SOURCE_CUSTOMER_BRIEF
                if brief_text and section == brief_text
                else SOURCE_BLUEPRINT
            )
        tagged.append(TaggedSection(source=source, text=section))
    return tagged


def _validate_compiled_writer_brief(
    tagged: Sequence[TaggedSection],
    brief_text: str,
    brief_sha: str,
) -> List[ProvenanceFailure]:
    """Requirement lines in model-authored sections must trace to the brief."""
    failures: List[ProvenanceFailure] = []
    stale = brief_sha != brief_sha256(brief_text)
    for section in tagged:
        if section.source != SOURCE_BLUEPRINT:
            continue
        for line in section.text.splitlines():
            stripped = line.strip()
            if not stripped.startswith(_REQUIREMENT_PREFIX):
                continue
            requirement = stripped[len(_REQUIREMENT_PREFIX):].strip()
            if not requirement:
                continue
            start = brief_text.find(requirement)
            if stale or start < 0:
                failures.append(
                    ProvenanceFailure(
                        requirement_text=requirement,
                        span=(start, start + len(requirement)) if start >= 0 else None,
                        brief_sha=brief_sha,
                        section_source=section.source,
                        reason=(
                            REASON_STALE_BRIEF_HASH if stale else REASON_UNTRACEABLE
                        ),
                    )
                )
    return failures


def enforce_writer_brief_provenance(
    sections: List[str],
    brief_text: str,
    brief_sha: str,
    *,
    telemetry: Optional[TelemetrySink] = None,
    context: Optional[GateContext] = None,
) -> List[str]:
    """Validate the composed writer brief; drop untraceable requirement lines.

    Deterministic fallback is the only remedy available at composition time
    (there is no model to retry here): a ``requirement:`` line in a
    model-authored section that is not an exact span of the pinned brief is
    removed. If anything untraceable survives that, the gate escalates with
    a typed ``operator_escalation`` record.
    """
    ctx = context or GateContext(brief_sha=brief_sha)
    tagged = tag_writer_brief_sections(sections, brief_text)
    failures = _validate_compiled_writer_brief(tagged, brief_text, brief_sha)
    if not failures:
        _emit(telemetry, ctx, DECISION_PASS, REASON_TRACED, 0, 0)
        return sections
    bad = {f.requirement_text for f in failures}
    cleaned: List[str] = []
    for section in tagged:
        if section.source != SOURCE_BLUEPRINT:
            cleaned.append(section.text)
            continue
        kept_lines = [
            line
            for line in section.text.splitlines()
            if not (
                line.strip().startswith(_REQUIREMENT_PREFIX)
                and line.strip()[len(_REQUIREMENT_PREFIX):].strip() in bad
            )
        ]
        text = "\n".join(kept_lines)
        # A section whose every line was removed carries nothing; shipping
        # the empty shell would only pad the writer brief.
        if text.strip():
            cleaned.append(text)
    remaining = _validate_compiled_writer_brief(
        tag_writer_brief_sections(cleaned, brief_text), brief_text, brief_sha
    )
    if remaining:
        record = OperatorEscalation(
            kind=ESCALATION_KIND,
            gate_id=ctx.gate_id,
            attempts=1,
            failures=tuple(remaining),
            brief_sha=brief_sha,
            model_version=ctx.model_version,
        )
        _emit(
            telemetry, ctx, DECISION_ESCALATE, remaining[0].reason, 1,
            len(remaining),
        )
        raise ProvenanceEscalation(record)
    _emit(
        telemetry, ctx, DECISION_FALLBACK, REASON_FALLBACK_CLEAN, 1, len(failures)
    )
    return cleaned

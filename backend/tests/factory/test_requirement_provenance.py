"""Phase 3A architect requirement-provenance gate.

Every capability requirement must trace to an exact span of the pinned
customer_brief.v1 text; the same validation covers the compiled writer
brief's model-authored sections. Retry ladder: retry <= 2, deterministic
fallback, escalation only on fallback failure. Never warn.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.factory.build.customer_brief import emit_brief, stage_quote
from app.factory.build.roles_handlers import _compiled_writer_brief
from app.factory.requirement_provenance import (
    DECISION_FALLBACK,
    DECISION_PASS,
    DECISION_RETRY,
    GATE_ID,
    MAX_RETRIES,
    REASON_STALE_BRIEF_HASH,
    REASON_UNTRACEABLE,
    SOURCE_BLUEPRINT,
    SOURCE_COMPILED_CBRIEF,
    SOURCE_CUSTOMER_BRIEF,
    ProvenanceEscalation,
    brief_sha256,
    enforce_writer_brief_provenance,
    run_requirement_provenance_gate,
    tag_writer_brief_sections,
    _validate_requirement_provenance,
)

BRIEF_A = "Track pallets on the dock and count items on hand each shift."
BRIEF_B = "Log every delivery and flag any crate that arrives damaged."
REQ_A = "count items on hand each shift"
REQ_B = "flag any crate that arrives damaged"


def _blueprint(requirements, cap_id="cap_one"):
    return {
        "capabilities": [
            {"id": cap_id, "description": "does a thing", "requirements": requirements}
        ]
    }


class _Ctx:
    def __init__(self, brief, capabilities, summary=""):
        self.state = {"brief": brief}
        self.blueprint = SimpleNamespace(capabilities=capabilities, summary=summary)
        self.workspace = SimpleNamespace(exists=lambda _rel: False)


@pytest.mark.parametrize(
    "brief,req",
    [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)],
)
def test_valid_span_accepted(brief, req):
    sha = brief_sha256(brief)
    failures = _validate_requirement_provenance(_blueprint([req]), brief, sha)
    assert failures == []


@pytest.mark.parametrize(
    "brief,req",
    [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)],
)
def test_traced_requirement_emits_pass(brief, req):
    sha = brief_sha256(brief)
    events = []
    out = run_requirement_provenance_gate(
        lambda _attempt: _blueprint([req]),
        brief,
        sha,
        telemetry=events.append,
    )
    assert _validate_requirement_provenance(out, brief, sha) == []
    assert [e["decision"] for e in events] == [DECISION_PASS]
    assert events[0]["gate_id"] == GATE_ID
    assert events[0]["brief_sha"] == sha
    assert "model_version" in events[0]


@pytest.mark.parametrize(
    "brief,fabricated",
    [
        (BRIEF_A, "email the supplier a weekly summary"),
        (BRIEF_B, "forecast next quarter's demand"),
    ],
)
def test_fabricated_requirement_rejected(brief, fabricated):
    sha = brief_sha256(brief)
    failures = _validate_requirement_provenance(_blueprint([fabricated]), brief, sha)
    assert len(failures) == 1
    failure = failures[0]
    assert failure.requirement_text == fabricated
    assert failure.span is None
    assert failure.brief_sha == sha
    assert failure.reason == REASON_UNTRACEABLE


@pytest.mark.parametrize(
    "brief,req,wrong",
    [
        (BRIEF_A, REQ_A, "count items on hand every shift"),
        (BRIEF_B, REQ_B, "flag any crate that arrives late"),
    ],
)
def test_wrong_span_rejected(brief, req, wrong):
    """A near-copy with one word changed is not an exact span."""
    sha = brief_sha256(brief)
    assert req in brief
    failures = _validate_requirement_provenance(_blueprint([wrong]), brief, sha)
    assert [f.requirement_text for f in failures] == [wrong]
    assert failures[0].span is None


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_stale_brief_hash_rejected(brief, req):
    other = BRIEF_B if brief is BRIEF_A else BRIEF_A
    stale_sha = brief_sha256(other)
    failures = _validate_requirement_provenance(_blueprint([req]), brief, stale_sha)
    assert len(failures) == 1
    assert failures[0].reason == REASON_STALE_BRIEF_HASH
    assert failures[0].brief_sha == stale_sha


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_object_shaped_blueprint_validated(brief, req):
    bp = SimpleNamespace(
        capabilities=[SimpleNamespace(id="cap_x", requirements=[req])]
    )
    assert _validate_requirement_provenance(bp, brief, brief_sha256(brief)) == []


@pytest.mark.parametrize(
    "brief,traced,fabricated",
    [(BRIEF_A, REQ_A, "email the supplier a weekly summary"),
     (BRIEF_B, REQ_B, "forecast next quarter's demand")],
)
def test_writer_brief_untraceable_section_rejected(brief, traced, fabricated):
    sha = brief_sha256(brief)
    sections = [
        f"USER BRIEF\n{brief}",
        "CAPABILITIES\n- cap_one: does a thing\n"
        f"    requirement: {traced}\n"
        f"    requirement: {fabricated}",
    ]
    events = []
    cleaned = enforce_writer_brief_provenance(
        sections, brief, sha, telemetry=events.append
    )
    body = "\n\n".join(cleaned)
    assert traced in body
    assert fabricated not in body
    assert [e["decision"] for e in events] == [DECISION_FALLBACK]


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_writer_brief_traced_section_passes_untouched(brief, req):
    """Negative: a fully traced brief must not be rewritten, and the gate
    records a pass — not a fallback."""
    sha = brief_sha256(brief)
    sections = [
        f"USER BRIEF\n{brief}",
        "COMPILED C-BRIEF\nrequirement: this line is compiler output, not validated",
        f"CAPABILITIES\n- cap_one: does a thing\n    requirement: {req}",
    ]
    events = []
    assert enforce_writer_brief_provenance(sections, brief, sha, telemetry=events.append) == sections
    assert [e["decision"] for e in events] == [DECISION_PASS]


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_gate_runs_without_a_telemetry_sink(brief, req):
    """telemetry=None is a supported call: no sink, no crash, same result."""
    sha = brief_sha256(brief)
    out = run_requirement_provenance_gate(lambda _a: _blueprint([req]), brief, sha)
    assert _validate_requirement_provenance(out, brief, sha) == []
    sections = [f"CAPABILITIES\n- cap_one: x\n    requirement: {req}"]
    assert enforce_writer_brief_provenance(sections, brief, sha) == sections


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_failure_to_dict_carries_text_span_and_hash(brief, req):
    fabricated = req + " and then some"
    sha = brief_sha256(brief)
    (failure,) = _validate_requirement_provenance(_blueprint([fabricated]), brief, sha)
    record = failure.to_dict()
    assert record["requirement_text"] == fabricated
    assert record["span"] is None
    assert record["brief_sha"] == sha
    assert record["reason"] == REASON_UNTRACEABLE


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_writer_brief_escalates_when_cleaning_cannot_clear(brief, req, monkeypatch):
    """If validation still fails after the deterministic cleaning, the gate
    raises the typed operator_escalation — it never ships the section."""
    import app.factory.requirement_provenance as rp

    sha = brief_sha256(brief)
    persistent = rp.ProvenanceFailure(
        requirement_text=req, span=None, brief_sha=sha, reason=REASON_UNTRACEABLE
    )
    monkeypatch.setattr(
        rp, "_validate_compiled_writer_brief", lambda *a, **k: [persistent]
    )
    events = []
    with pytest.raises(ProvenanceEscalation) as caught:
        rp.enforce_writer_brief_provenance(
            [f"CAPABILITIES\n- cap_one: x\n    requirement: {req}"],
            brief,
            sha,
            telemetry=events.append,
        )
    assert caught.value.record.kind == "operator_escalation"
    assert events[-1]["decision"] == "operator_escalation"


@pytest.mark.parametrize("brief,req", [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)])
def test_section_tagging(brief, req):
    tagged = tag_writer_brief_sections(
        [
            brief,  # bare pinned quote, no header
            f"USER BRIEF\n{brief}",
            "COMPILED C-BRIEF\ncontracts",
            "CAPABILITIES\n- cap: x",
            "STORE\nblocks",
            "LEDGER\nrecords",
        ],
        brief,
    )
    assert [t.source for t in tagged] == [
        SOURCE_CUSTOMER_BRIEF,
        SOURCE_CUSTOMER_BRIEF,
        SOURCE_COMPILED_CBRIEF,
        SOURCE_BLUEPRINT,
        "store",
        "ledger",
    ]


@pytest.mark.parametrize(
    "brief,invented,fabricated",
    [
        (
            "Track pallets on the dock.",
            "requirement: invented thing",
            "requirement: fabricated one-liner",
        ),
        (
            "Log each delivery at the gate.",
            "requirement: invented manifest",
            "requirement: fabricated label",
        ),
    ],
)
def test_headerless_single_line_section_is_provenance_not_format(
    brief, invented, fabricated
):
    """Grader counterexample (PR #367 FAIL at a46f4a8): a header-less
    single-line section is the customer brief only when it IS the pinned
    quote; otherwise it is model-authored and its requirement lines are
    validated — formatting never confers trust."""
    sha = brief_sha256(brief)
    sections = [brief, f"CAPABILITIES\n{invented}", fabricated]
    tagged = tag_writer_brief_sections(sections, brief)
    assert [t.source for t in tagged] == [
        SOURCE_CUSTOMER_BRIEF,
        SOURCE_BLUEPRINT,
        SOURCE_BLUEPRINT,
    ]
    cleaned = enforce_writer_brief_provenance(sections, brief, sha)
    body = "\n\n".join(cleaned)
    assert brief in body
    assert invented.split(": ", 1)[1] not in body
    assert fabricated.split(": ", 1)[1] not in body
    # A section whose every line was fabricated is dropped, not shipped empty.
    assert all(s.strip() for s in cleaned)


@pytest.mark.parametrize(
    "summary_req",
    ["requirement: fabricated one-liner", "requirement: another invented ask"],
)
def test_no_brief_composer_path_validates_headerless_summary(summary_req):
    """The real no-brief composer path appends the model-authored summary
    header-less; a single-line summary opening with ``requirement:`` must
    not bypass the gate."""
    fabricated = summary_req.split(": ", 1)[1]
    ctx = _Ctx("", [], summary=summary_req)
    out = _compiled_writer_brief(ctx)
    assert fabricated not in out
    events = ctx.state["requirement_provenance_events"]
    assert any(e["decision"] == DECISION_FALLBACK for e in events)


@pytest.mark.parametrize(
    "brief,fabricated",
    [(BRIEF_A, "email the supplier a weekly summary"),
     (BRIEF_B, "forecast next quarter's demand")],
)
def test_fallback_path_cleans_without_escalation(brief, fabricated):
    sha = brief_sha256(brief)
    events = []
    out = run_requirement_provenance_gate(
        lambda _attempt: _blueprint([fabricated]),
        brief,
        sha,
        telemetry=events.append,
    )
    assert out["capabilities"][0]["requirements"] == []
    decisions = [e["decision"] for e in events]
    assert decisions == [DECISION_RETRY] * (MAX_RETRIES + 1) + [DECISION_FALLBACK]


@pytest.mark.parametrize(
    "brief,fabricated",
    [(BRIEF_A, "email the supplier a weekly summary"),
     (BRIEF_B, "forecast next quarter's demand")],
)
def test_escalation_only_after_fallback_failure(brief, fabricated):
    sha = brief_sha256(brief)
    events = []
    with pytest.raises(ProvenanceEscalation) as caught:
        run_requirement_provenance_gate(
            lambda _attempt: _blueprint([fabricated]),
            brief,
            sha,
            telemetry=events.append,
            fallback=lambda bp, _text: bp,  # a fallback that fixes nothing
        )
    record = caught.value.record
    assert record.kind == "operator_escalation"
    assert record.gate_id == GATE_ID
    assert record.attempts == MAX_RETRIES + 2
    assert record.brief_sha == sha
    assert [f.requirement_text for f in record.failures] == [fabricated]
    assert events[-1]["decision"] == "operator_escalation"


@pytest.mark.parametrize(
    "brief,req",
    [(BRIEF_A, REQ_A), (BRIEF_B, REQ_B)],
)
def test_retry_ladder_stops_when_a_retry_traces(brief, req):
    """A draft that traces on the second retry passes; no fallback runs."""
    sha = brief_sha256(brief)
    drafts = [
        _blueprint(["email the supplier a weekly summary"]),
        _blueprint(["forecast next quarter's demand"]),
        _blueprint([req]),
    ]
    events = []
    out = run_requirement_provenance_gate(
        lambda attempt: drafts[attempt], brief, sha, telemetry=events.append
    )
    assert out is drafts[2]
    assert [e["decision"] for e in events] == [
        DECISION_RETRY,
        DECISION_RETRY,
        DECISION_PASS,
    ]


@pytest.mark.parametrize(
    "ask,traced,fabricated",
    [
        ("Count the items on hand.", "items on hand", "email the supplier"),
        ("Log each delivery.", "each delivery", "forecast demand"),
    ],
)
def test_compiled_writer_brief_public_path(ask, traced, fabricated):
    """Through the real composer: untraceable blueprint requirements never
    reach the writer; traced ones do."""
    raw = emit_brief(ask)
    quote = stage_quote(raw)
    assert quote is not None and traced in quote
    ctx = _Ctx(
        raw,
        [
            SimpleNamespace(
                id="cap_one",
                description="does a thing",
                requirements=[traced, fabricated],
            )
        ],
    )
    out = _compiled_writer_brief(ctx)
    assert traced in out
    assert fabricated not in out
    events = ctx.state["requirement_provenance_events"]
    assert events and all(e["gate_id"] == GATE_ID for e in events)
    assert any(e["decision"] == DECISION_FALLBACK for e in events)


# --- draft-time enforcement through the public architect draft path ---------

from app.factory import product_architect  # noqa: E402

_DRAFT_BRIEF_A = "Track pallets on the dock and count items on hand each shift."
_DRAFT_BRIEF_B = "Log every delivery and flag any crate that arrives damaged."
_DRAFT_REQ_A = "count items on hand each shift"
_DRAFT_REQ_B = "flag any crate that arrives damaged"


def _llm_payload(requirements):
    return {
        "product_name": "Dock Platform",
        "summary": "A platform for the dock.",
        "capabilities": [
            {
                "id": "cap_one",
                "description": "does a thing",
                "requirements": list(requirements),
                "block_ids": [],
                "strategy_hint": "GENERATE",
            }
        ],
    }


def _draft_through_public_path(monkeypatch, brief, payloads):
    """draft_blueprint_from_brief on the LLM path with a scripted model.

    Returns (blueprint_or_exception, call_count)."""
    calls = []

    def fake_llm(messages):
        calls.append(messages)
        return payloads[min(len(calls) - 1, len(payloads) - 1)]

    monkeypatch.setattr(product_architect, "_llm_json_call", fake_llm)
    monkeypatch.setattr(product_architect, "dual_registered_ids", lambda: [])
    return calls


@pytest.mark.parametrize(
    "brief,traced,fabricated",
    [
        (_DRAFT_BRIEF_A, _DRAFT_REQ_A, "email the supplier a weekly summary"),
        (_DRAFT_BRIEF_B, _DRAFT_REQ_B, "forecast next quarter's demand"),
    ],
)
def test_draft_path_fabricated_requirement_retries_then_fallback_drops(
    monkeypatch, brief, traced, fabricated
):
    """Through the public draft path: a model that keeps inventing a
    requirement is retried MAX_RETRIES times, then the deterministic
    fallback drops the fabrication — the draft ships without it."""
    calls = _draft_through_public_path(
        monkeypatch, brief, [_llm_payload([traced, fabricated])]
    )
    bp = product_architect.draft_blueprint_from_brief(brief, use_llm=True)
    assert len(calls) == MAX_RETRIES + 1
    assert bp.drafting_mode == "architect_llm"
    kept = [r for cap in bp.capabilities for r in cap.requirements]
    assert traced in kept
    assert fabricated not in kept


@pytest.mark.parametrize(
    "brief,traced",
    [(_DRAFT_BRIEF_A, _DRAFT_REQ_A), (_DRAFT_BRIEF_B, _DRAFT_REQ_B)],
)
def test_draft_path_traced_requirement_passes_first_attempt(monkeypatch, brief, traced):
    """Negative: a fully traced draft must not be retried or rewritten."""
    calls = _draft_through_public_path(monkeypatch, brief, [_llm_payload([traced])])
    bp = product_architect.draft_blueprint_from_brief(brief, use_llm=True)
    assert len(calls) == 1
    kept = [r for cap in bp.capabilities for r in cap.requirements]
    assert kept == [traced]


@pytest.mark.parametrize(
    "brief,fabricated",
    [
        (_DRAFT_BRIEF_A, "email the supplier a weekly summary"),
        (_DRAFT_BRIEF_B, "forecast next quarter's demand"),
    ],
)
def test_draft_path_fallback_failure_escalates_not_falls_back(
    monkeypatch, brief, fabricated
):
    """A fallback that fixes nothing escalates through the public draft
    path as the typed operator_escalation — it is never hidden behind the
    keyword-template availability fallback."""
    import app.factory.requirement_provenance as rp

    _draft_through_public_path(monkeypatch, brief, [_llm_payload([fabricated])])
    monkeypatch.setattr(rp, "deterministic_fallback", lambda bp, _text: bp)
    with pytest.raises(ProvenanceEscalation) as caught:
        product_architect.draft_blueprint_from_brief(brief, use_llm=True)
    assert caught.value.record.kind == "operator_escalation"

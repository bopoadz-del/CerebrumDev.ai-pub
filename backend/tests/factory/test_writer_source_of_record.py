"""The writer receives the customer's per-capability requirements verbatim,
and the prompt states the source-of-record and requirements-coverage
contracts.

Live pilot 42481327502 graded NOT_CERTIFIED on
``contract_and_boq_source_of_record`` and ``claim_review_and_dispute_resolution``:
the writer only ever received one-line capability descriptions, never the
customer's per-capability asks (clause/BOQ/traceability), and the prompt had
no immutable-ingestion contract. The requirements now travel architect ->
blueprint -> plan -> intake -> brief, and the prompt states the contract.
"""

from __future__ import annotations

import pytest

from app.factory.blueprint import CapabilitySpec, ProductBlueprint
from app.factory.build.brief_compiler import compile_brief
from app.factory.build.intake_blueprint import intake_from_product_blueprint
from app.factory.build.writer_prompt import PROMPT_VERSION, render_writer_prompt
from app.factory.product_architect import _blueprint_from_llm_payload, plan_blueprint


def _blueprint(requirements):
    """Two inputs per decision: a capability with no asks, and one with asks."""
    cap = CapabilitySpec(
        id="contract_and_boq_source_of_record",
        description="Contract and BOQ ingest",
        block_ids=[],
        strategy_hint="GENERATE",
        requirements=requirements,
    )
    return ProductBlueprint(
        schema_version="product_blueprint.v1",
        product_id="test-product",
        product_name="Test Product",
        vertical="construction",
        summary="test",
        capabilities=[cap],
    )


@pytest.mark.parametrize(
    "requirements,expected",
    [
        ([], []),
        (["clause traceability"], ["clause traceability"]),
    ],
)
def test_capability_spec_keeps_requirements(requirements, expected):
    assert _blueprint(requirements).capabilities[0].requirements == expected


@pytest.mark.parametrize(
    "requirements,expected",
    [
        ([], []),
        (["a", "b"], ["a", "b"]),
    ],
)
def test_planner_carries_requirements(requirements, expected):
    assert plan_blueprint(_blueprint(requirements)).capabilities[0].requirements == expected


@pytest.mark.parametrize(
    "requirements,brief,expected",
    [
        (["keep these words"], "long user turn " + "x" * 500, ["keep these words"]),
        ([], "short", []),
    ],
)
def test_intake_carries_requirements(requirements, brief, expected):
    intake = intake_from_product_blueprint(_blueprint(requirements), brief=brief)
    cap = intake["capabilities"][0]
    assert cap["requirements"] == expected


@pytest.mark.parametrize(
    "requirements",
    [
        ["clause 8.2 traceable", "BOQ P1-P5"],
        [],
    ],
)
def test_brief_renders_requirements_verbatim(requirements):
    bp = _blueprint(requirements)
    text = compile_brief(bp, plan_blueprint(bp)).text
    for req in requirements:
        assert f"requirement: {req}" in text
    if not requirements:
        assert "requirement: clause 8.2 traceable" not in text


@pytest.mark.parametrize(
    "requirements",
    [
        [],
        ["clause 8.2 traceable"],
    ],
)
def test_writer_prompt_states_source_of_record_and_coverage(requirements):
    text = render_writer_prompt(_blueprint(requirements), brief="build it")
    assert PROMPT_VERSION == "writer_worker_prompt.v22"
    assert "SOURCE OF RECORD" in text
    assert "REQUIREMENTS COVERAGE" in text


def _llm_payload(requirements):
    return {
        "product_name": "Test Product",
        "summary": "test",
        "capabilities": [
            {
                "id": "contract_and_boq_source_of_record",
                "description": "Contract and BOQ ingest",
                "block_ids": [],
                "requirements": requirements,
            }
        ],
    }


@pytest.mark.parametrize(
    "requirements,expected",
    [
        (["clause 8.2", "BOQ P1-P5"], ["clause 8.2", "BOQ P1-P5"]),
        (["  keep  ", 42, {"nested": True}, "", "x" * 500], ["keep", "x" * 400]),
    ],
)
def test_architect_llm_payload_sanitizes_requirements(requirements, expected):
    bp = _blueprint_from_llm_payload(_llm_payload(requirements), "brief", "construction", [])
    assert bp.capabilities[0].requirements == expected


@pytest.mark.parametrize(
    "payload",
    [
        "not-a-dict",
        {},
        {"capabilities": []},
        {"capabilities": [{"id": ""}, 42]},
    ],
)
def test_architect_llm_payload_refuses_malformed(payload):
    with pytest.raises(ValueError):
        _blueprint_from_llm_payload(payload, "brief", "construction", [])


@pytest.mark.parametrize(
    "user_brief,requirements,kept",
    [
        ("", [], []),
        # Traceable: every requirement is an exact span of the user's brief.
        (
            "build me a claims ledger with clause 8.2 traceable and BOQ P1-P5",
            ["clause 8.2 traceable", "BOQ P1-P5"],
            ["clause 8.2 traceable", "BOQ P1-P5"],
        ),
        # Untraceable: the provenance gate drops requirements the user never
        # wrote, so none reach the writer.
        (
            "build me a claims ledger",
            ["clause 8.2 traceable", "BOQ P1-P5"],
            [],
        ),
    ],
)
def test_writer_seam_brief_carries_user_words_and_requirements(
    tmp_path, user_brief, requirements, kept
):
    """The WRITER seam (_compiled_writer_brief) is where the requirements
    actually reach the worker: the user's Floor words appear only when given,
    and a requirement is rendered under its capability exactly when it is an
    exact span of the pinned brief (Phase 3A provenance gate), none when
    empty."""
    from app.factory.build.authority import BuildRole
    from app.factory.build.roles_handlers import _compiled_writer_brief
    from app.factory.build.roles_models import RoleContext
    from app.factory.build.workspace import RoleWorkspace

    bp = _blueprint(requirements)
    ctx = RoleContext(
        role=BuildRole.WRITER,
        workspace=RoleWorkspace("WRITER", tmp_path),
        blueprint=bp,
        plan=plan_blueprint(bp),
        state={"brief": user_brief},
    )
    brief = _compiled_writer_brief(ctx)
    assert isinstance(brief, str)
    cap = bp.capabilities[0]
    assert f"- {cap.id}: {cap.description}" in brief
    assert ("USER BRIEF" in brief) == bool(user_brief)
    if user_brief:
        assert user_brief in brief
    assert brief.count("requirement: ") == len(kept)
    for req in kept:
        assert f"    requirement: {req}" in brief
    for req in requirements:
        if req not in kept:
            assert req not in brief

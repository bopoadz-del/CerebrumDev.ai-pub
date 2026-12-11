"""architect_order.v1: parse, count against the limit, attach the user's words.

Functions covered: validate_draft, validate_order, check_count,
attach_requirements, order_from_draft, order_json_schema (module
app.factory.architect_order). Ids and texts are synthetic; no model is called.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.architect_order import (
    DraftOverLimit,
    InvalidRequirementRef,
    OrderError,
    attach_requirements,
    check_count,
    order_from_draft,
    order_json_schema,
    validate_draft,
    validate_order,
)

LINES = ["first user line", "second user line", "third user line"]


def _cap(cid="c1", refs=(1,), origin="user", blocks=None, **extra):
    return {
        "id": cid,
        "description": f"does {cid}",
        "origin": origin,
        "requirement_refs": list(refs),
        "blocks": blocks if blocks is not None else [],
        **extra,
    }


def _draft(*caps, level="lvl_a"):
    return {"level": level, "product_name": "Thing", "summary": "s", "capabilities": list(caps)}


# ---- validate_draft ----------------------------------------------------

def test_validate_draft_accepts_dict_and_json_text():
    raw = _draft(_cap("c1"), _cap("c2", refs=(2, 3), origin="architect"))
    assert [c.id for c in validate_draft(raw).capabilities] == ["c1", "c2"]
    assert [c.id for c in validate_draft(json.dumps(raw)).capabilities] == ["c1", "c2"]


@pytest.mark.parametrize(
    "raw, needle",
    [
        ("{not json", "not valid JSON"),
        (_draft(_cap(origin="someone")), "origin"),
        (_draft(_cap(blocks=[{"block_id": "b", "usage": "all"}])), "usage"),
        (_draft(_cap(blocks=[{"block_id": "", "usage": "whole"}])), "block_id"),
        (_draft(_cap(refs=(True,))), "requirement_refs"),
        (_draft(_cap("dup"), _cap("dup")), "more than once"),
        ({"level": "l", "capabilities": []}, "product_name"),
        ([], "draft"),
    ],
)
def test_validate_draft_refuses_with_a_reason(raw, needle):
    with pytest.raises(OrderError) as err:
        validate_draft(raw)
    assert needle in str(err.value)


def test_a_capability_with_no_block_is_normal_and_usage_none_is_kept():
    d = validate_draft(
        _draft(_cap("a"), _cap("b", blocks=[{"block_id": "x", "usage": "none", "suggestion": "no fit"}]))
    )
    assert d.capabilities[0].blocks == []
    assert d.capabilities[1].blocks[0].usage.value == "none"


def test_an_unknown_block_id_is_kept_not_dropped():
    d = validate_draft(_draft(_cap(blocks=[{"block_id": "not_in_any_store", "usage": "whole"}])))
    assert d.capabilities[0].blocks[0].block_id == "not_in_any_store"


# ---- check_count -------------------------------------------------------

def test_check_count_returns_the_draft_to_the_llm_when_over():
    d = validate_draft(_draft(*[_cap(f"c{i}") for i in range(4)]))
    with pytest.raises(DraftOverLimit) as err:
        check_count(d, 3)
    assert (err.value.count, err.value.limit) == (4, 3)
    assert "4" in str(err.value) and "3" in str(err.value)
    assert len(d.capabilities) == 4  # never cut


def test_check_count_boundary_at_the_limit_passes():
    d = validate_draft(_draft(*[_cap(f"c{i}") for i in range(3)]))
    check_count(d, 3)
    check_count(d, 10)
    with pytest.raises(DraftOverLimit):
        check_count(d, 2)


# ---- attach_requirements -----------------------------------------------

def test_requirements_are_the_users_lines_verbatim():
    d = validate_draft(_draft(_cap("a", refs=(3, 1)), _cap("b", refs=(2,))))
    o = attach_requirements(d, LINES)
    assert o.capabilities[0].requirements == [LINES[2], LINES[0]]
    assert o.capabilities[1].requirements == [LINES[1]]


def test_text_the_llm_types_as_requirements_never_reaches_the_order():
    typed = _cap("a", refs=(1,), requirements=["the model's own wording"])
    o = attach_requirements(validate_draft(_draft(typed)), LINES)
    assert o.capabilities[0].requirements == [LINES[0]]
    assert "own wording" not in o.model_dump_json()


def test_duplicate_refs_are_listed_once_and_empty_refs_give_none():
    o = attach_requirements(validate_draft(_draft(_cap("a", refs=(2, 2, 2)), _cap("b", refs=()))), LINES)
    assert o.capabilities[0].requirements == [LINES[1]]
    assert o.capabilities[1].requirements == []


@pytest.mark.parametrize("ref", [0, 4, -1])
def test_a_ref_outside_the_users_lines_is_returned_to_the_llm(ref):
    d = validate_draft(_draft(_cap("a", refs=(ref,))))
    with pytest.raises(InvalidRequirementRef) as err:
        attach_requirements(d, LINES)
    assert "a" in str(err.value) and str(ref) in str(err.value)


def test_no_user_lines_means_every_ref_is_invalid():
    with pytest.raises(InvalidRequirementRef):
        attach_requirements(validate_draft(_draft(_cap("a", refs=(1,)))), [])


# ---- order_from_draft / validate_order ---------------------------------

def test_order_from_draft_round_trips_through_validate_order():
    raw = _draft(_cap("a", refs=(1,), blocks=[{"block_id": "b1", "usage": "partial", "suggestion": "use the form"}]))
    order = order_from_draft(raw, LINES, 5)
    again = validate_order(order.model_dump_json())
    assert again == order
    assert again.capabilities[0].blocks[0].suggestion == "use the form"


def test_order_from_draft_checks_count_before_refs():
    raw = _draft(*[_cap(f"c{i}", refs=(99,)) for i in range(3)])
    with pytest.raises(DraftOverLimit):
        order_from_draft(raw, LINES, 2)
    with pytest.raises(InvalidRequirementRef):
        order_from_draft(raw, LINES, 3)


def test_validate_order_refuses_extra_and_missing_fields():
    good = order_from_draft(_draft(_cap("a")), LINES, 5).model_dump(mode="json")
    validate_order(good)
    with pytest.raises(OrderError):
        validate_order({**good, "kit_ids": ["k"]})
    bad = {k: v for k, v in good.items() if k != "level"}
    with pytest.raises(OrderError):
        validate_order(bad)


# ---- schema twin -------------------------------------------------------

def test_json_schema_file_matches_the_models():
    path = Path(__file__).resolve().parents[2] / "app/factory/standards/architect_order.v1.schema.json"
    assert json.loads(path.read_text(encoding="utf-8")) == json.loads(json.dumps(order_json_schema(), sort_keys=True))

"""architect_order.v1: parse, count against the limit, attach the user's words.

Functions covered: validate_draft, validate_order, check_count,
attach_requirements, order_from_draft, order_json_schema, write_order,
load_order (module app.factory.flow.architect_order). Ids and texts are synthetic; no model is called.
Every value test runs on two or more distinct inputs (CI-M-b).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.flow.architect_order import (
    DraftOverLimit,
    InvalidRequirementRef,
    ORDER_RELPATH,
    OrderError,
    OrderNotFound,
    attach_requirements,
    check_count,
    load_order,
    order_from_draft,
    order_json_schema,
    validate_draft,
    validate_order,
    write_order,
)

LINES = ["first user line", "second user line", "third user line"]
OTHER_LINES = ["alpha said this", "beta said that", "gamma asked for more", "delta closed it"]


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

@pytest.mark.parametrize(
    "caps, ids",
    [
        ((_cap("c1"), _cap("c2", refs=(2, 3), origin="architect")), ["c1", "c2"]),
        ((_cap("only", refs=()),), ["only"]),
    ],
)
def test_validate_draft_accepts_dict_and_json_text(caps, ids):
    raw = _draft(*caps)
    assert [c.id for c in validate_draft(raw).capabilities] == ids
    assert [c.id for c in validate_draft(json.dumps(raw)).capabilities] == ids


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


@pytest.mark.parametrize(
    "blocks, usages",
    [
        ([{"block_id": "x", "usage": "none", "suggestion": "no fit"}], ["none"]),
        (
            [{"block_id": "x", "usage": "none"}, {"block_id": "y", "usage": "partial", "suggestion": "wrap it"}],
            ["none", "partial"],
        ),
    ],
)
def test_a_capability_with_no_block_is_normal_and_usage_none_is_kept(blocks, usages):
    d = validate_draft(_draft(_cap("a"), _cap("b", blocks=blocks)))
    assert d.capabilities[0].blocks == []
    assert [b.usage.value for b in d.capabilities[1].blocks] == usages


@pytest.mark.parametrize("block_id", ["not_in_any_store", "zz.other-block"])
def test_an_unknown_block_id_is_kept_not_dropped(block_id):
    d = validate_draft(_draft(_cap(blocks=[{"block_id": block_id, "usage": "whole"}])))
    assert d.capabilities[0].blocks[0].block_id == block_id


# ---- check_count -------------------------------------------------------

@pytest.mark.parametrize("count, limit", [(4, 3), (11, 10)])
def test_check_count_returns_the_draft_to_the_llm_when_over(count, limit):
    d = validate_draft(_draft(*[_cap(f"c{i}") for i in range(count)]))
    with pytest.raises(DraftOverLimit) as err:
        check_count(d, limit)
    assert (err.value.count, err.value.limit) == (count, limit)
    assert str(count) in str(err.value) and str(limit) in str(err.value)
    assert len(d.capabilities) == count  # never cut


def test_check_count_boundary_at_the_limit_passes():
    d = validate_draft(_draft(*[_cap(f"c{i}") for i in range(3)]))
    check_count(d, 3)
    check_count(d, 10)
    with pytest.raises(DraftOverLimit):
        check_count(d, 2)


# ---- attach_requirements -----------------------------------------------

@pytest.mark.parametrize(
    "lines, refs_a, refs_b",
    [
        (LINES, (3, 1), (2,)),
        (OTHER_LINES, (4,), (1, 2, 3)),
    ],
)
def test_requirements_are_the_users_lines_verbatim(lines, refs_a, refs_b):
    d = validate_draft(_draft(_cap("a", refs=refs_a), _cap("b", refs=refs_b)))
    o = attach_requirements(d, lines)
    assert o.capabilities[0].requirements == [lines[r - 1] for r in refs_a]
    assert o.capabilities[1].requirements == [lines[r - 1] for r in refs_b]


@pytest.mark.parametrize(
    "typed, ref",
    [("the model's own wording", 1), ("a paraphrase the model made up", 3)],
)
def test_text_the_llm_types_as_requirements_never_reaches_the_order(typed, ref):
    cap = _cap("a", refs=(ref,), requirements=[typed])
    o = attach_requirements(validate_draft(_draft(cap)), LINES)
    assert o.capabilities[0].requirements == [LINES[ref - 1]]
    assert typed not in o.model_dump_json()


@pytest.mark.parametrize(
    "refs, expected",
    [((2, 2, 2), [LINES[1]]), ((3, 1, 3, 1), [LINES[2], LINES[0]])],
)
def test_duplicate_refs_are_listed_once_and_empty_refs_give_none(refs, expected):
    o = attach_requirements(validate_draft(_draft(_cap("a", refs=refs), _cap("b", refs=()))), LINES)
    assert o.capabilities[0].requirements == expected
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


# ---- unassigned_requirements -------------------------------------------

@pytest.mark.parametrize(
    "lines, refs, expected",
    [
        (LINES, (2,), [LINES[0], LINES[2]]),
        (OTHER_LINES, (1, 4), [OTHER_LINES[1], OTHER_LINES[2]]),
    ],
)
def test_lines_no_capability_cites_are_listed_verbatim_in_order(lines, refs, expected):
    o = attach_requirements(validate_draft(_draft(_cap("a", refs=refs))), lines)
    assert o.unassigned_requirements == expected


@pytest.mark.parametrize(
    "lines, refs_a, refs_b",
    [(LINES, (1, 3), (2,)), (OTHER_LINES, (4, 1), (3, 2))],
)
def test_every_line_cited_leaves_nothing_unassigned(lines, refs_a, refs_b):
    d = validate_draft(_draft(_cap("a", refs=refs_a), _cap("b", refs=refs_b, origin="architect")))
    assert attach_requirements(d, lines).unassigned_requirements == []


@pytest.mark.parametrize("lines", [["same words", "same words"], ["again", "again", "again"]])
def test_unassigned_is_by_position_so_two_equal_lines_count_apart(lines):
    o = attach_requirements(validate_draft(_draft(_cap("a", refs=(1,)))), lines)
    assert o.unassigned_requirements == lines[1:]
    o2 = attach_requirements(validate_draft(_draft(_cap("a", refs=()))), lines)
    assert o2.unassigned_requirements == lines


@pytest.mark.parametrize("typed", [["typed by model"], [LINES[0]]])
def test_the_llm_cannot_set_unassigned_requirements(typed):
    raw = {**_draft(_cap("a", refs=(1, 2, 3))), "unassigned_requirements": typed}
    assert order_from_draft(raw, LINES, 5).unassigned_requirements == []


# ---- write_order / load_order ------------------------------------------

@pytest.mark.parametrize(
    "caps, unassigned",
    [
        ((_cap("a", refs=(1,)), _cap("b", refs=())), [LINES[1], LINES[2]]),
        ((_cap("solo", refs=(3, 2), blocks=[{"block_id": "k", "usage": "whole"}]),), [LINES[0]]),
    ],
)
def test_write_then_load_returns_the_same_order(tmp_path, caps, unassigned):
    order = order_from_draft(_draft(*caps), LINES, 5)
    path = write_order(tmp_path, order)
    assert path == tmp_path / ORDER_RELPATH
    loaded = load_order(tmp_path)
    assert loaded == order
    assert loaded.unassigned_requirements == unassigned


@pytest.mark.parametrize("ids_one, ids_two", [(["x"], ["y", "z"]), (["p", "q", "r"], ["s"])])
def test_load_order_reads_a_second_root_independently(tmp_path, ids_one, ids_two):
    one, two = tmp_path / "one", tmp_path / "two"
    write_order(one, order_from_draft(_draft(*[_cap(i) for i in ids_one]), LINES, 5))
    write_order(two, order_from_draft(_draft(*[_cap(i) for i in ids_two]), LINES, 5))
    assert [c.id for c in load_order(one).capabilities] == ids_one
    assert [c.id for c in load_order(two).capabilities] == ids_two


@pytest.mark.parametrize("old, new", [(["old"], ["new"]), (["a", "b"], ["c"])])
def test_a_second_write_replaces_the_first(tmp_path, old, new):
    write_order(tmp_path, order_from_draft(_draft(*[_cap(i) for i in old]), LINES, 5))
    write_order(tmp_path, order_from_draft(_draft(*[_cap(i) for i in new]), LINES, 5))
    assert [c.id for c in load_order(tmp_path).capabilities] == new


@pytest.mark.parametrize("sub", [".", "nested/product root"])
def test_load_order_with_no_file_says_where_it_looked(tmp_path, sub):
    root = tmp_path / sub
    with pytest.raises(OrderNotFound) as err:
        load_order(root)
    assert err.value.path == root / ORDER_RELPATH
    assert isinstance(err.value, OrderError)


@pytest.mark.parametrize("text", ["{broken", "", "[]", json.dumps({"level": "l"})])
def test_load_order_refuses_a_file_that_is_not_an_order(tmp_path, text):
    path = tmp_path / ORDER_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(OrderError):
        load_order(tmp_path)


# ---- order_from_draft / validate_order ---------------------------------

@pytest.mark.parametrize(
    "usage, suggestion",
    [("partial", "use the form"), ("whole", "call it as it is")],
)
def test_order_from_draft_round_trips_through_validate_order(usage, suggestion):
    raw = _draft(_cap("a", refs=(1,), blocks=[{"block_id": "b1", "usage": usage, "suggestion": suggestion}]))
    order = order_from_draft(raw, LINES, 5)
    again = validate_order(order.model_dump_json())
    assert again == order
    assert again.capabilities[0].blocks[0].usage.value == usage
    assert again.capabilities[0].blocks[0].suggestion == suggestion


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

_SCHEMA_FILE = Path(__file__).resolve().parents[3] / "app/factory/standards/architect_order.v1.schema.json"


@pytest.mark.parametrize("section", [None, "$defs", "properties", "required"])
def test_json_schema_file_matches_the_models(section):
    on_disk = json.loads(_SCHEMA_FILE.read_text(encoding="utf-8"))
    from_models = json.loads(json.dumps(order_json_schema(), sort_keys=True))
    if section is None:
        assert on_disk == from_models
    else:
        assert on_disk[section] == from_models[section]

"""The grading levels as data: the per-build list and the three-level fold.

Owner's ruling (9 Dec 2026): the level rules are one versioned data file;
the per-build list is produced from that file and the build's blueprint.
Two different blueprints give two different lists; two levels give two
different lists from one blueprint; every test of the producer uses at
least two inputs, and each rule has a case where it must NOT fire.
"""

from __future__ import annotations

import pytest

from app.factory.build.build_level import BuildLevel, parse_build_level
from app.factory.build.grading_list import (
    ITEM_BLOCKER,
    ITEM_FEATURE,
    ITEM_PRODUCT,
    canonical_level,
    level_aliases,
    produce_grading_list,
)


def _bp(level, *caps):
    return {
        "build_level": level,
        "capabilities": [
            {"id": c, "description": f"{c} description"} for c in caps
        ],
    }


BP_ONE = _bp("prototype", "alpha_records", "beta_bookings")
BP_TWO = _bp("prototype", "gamma_roster")


# -- the list is produced from the data and the blueprint --------------------


def test_two_blueprints_give_two_different_lists_at_one_level():
    one = produce_grading_list(BP_ONE)
    two = produce_grading_list(BP_TWO)
    ids_one = {i.capability_id for i in one.items if i.kind == ITEM_FEATURE}
    ids_two = {i.capability_id for i in two.items if i.kind == ITEM_FEATURE}
    assert ids_one == {"alpha_records", "beta_bookings"}
    assert ids_two == {"gamma_roster"}
    assert ids_one != ids_two


def test_two_levels_give_two_different_lists_from_one_blueprint():
    proto = produce_grading_list(BP_ONE)
    pilot = produce_grading_list(_bp("pilot", "alpha_records", "beta_bookings"))
    prod = produce_grading_list(_bp("production", "alpha_records", "beta_bookings"))
    assert proto.level == "prototype" and pilot.level == "pilot" and prod.level == "production"
    n_proto = len([i for i in proto.items if i.kind == ITEM_FEATURE])
    n_pilot = len([i for i in pilot.items if i.kind == ITEM_FEATURE])
    n_prod = len([i for i in prod.items if i.kind == ITEM_FEATURE])
    assert n_pilot > n_proto and n_prod > n_proto
    pilot_texts = {i.text for i in pilot.items}
    prod_texts = {i.text for i in prod.items}
    assert pilot_texts != prod_texts != {i.text for i in proto.items}
    assert any("Speed under load" in t for t in prod_texts)
    assert not any("Speed under load" in t for t in pilot_texts)


def test_every_list_carries_the_two_blockers_at_every_level():
    for bp in (
        BP_ONE,
        _bp("pilot", "alpha_records"),
        _bp("production", "alpha_records"),
    ):
        blockers = [i for i in produce_grading_list(bp).items if i.kind == ITEM_BLOCKER]
        assert len(blockers) == 2, bp["build_level"]
        joined = " ".join(b.text.lower() for b in blockers)
        assert "placeholder" in joined and "hardwiring" in joined


def test_feature_lines_are_instantiated_with_the_capabilitys_own_words():
    items = produce_grading_list(BP_ONE).items
    alpha = [i for i in items if i.capability_id == "alpha_records"]
    assert alpha and all("alpha_records" in i.text for i in alpha)
    beta = [i for i in items if i.capability_id == "beta_bookings"]
    assert beta and all("beta_bookings" in i.text for i in beta)
    # A capability id that is not in the blueprint must NOT appear.
    assert not any(i.capability_id == "gamma_roster" for i in items)


def test_product_lines_carry_no_capability():
    items = produce_grading_list(BP_ONE).items
    products = [i for i in items if i.kind == ITEM_PRODUCT]
    assert products
    assert all(i.capability_id is None for i in products)


# -- negatives and edges ------------------------------------------------------


def test_no_level_no_list():
    with pytest.raises(ValueError):
        produce_grading_list(_bp(None, "alpha_records"))
    with pytest.raises(ValueError):
        produce_grading_list(_bp("zorblat", "alpha_records"))
    with pytest.raises(ValueError):
        produce_grading_list({"capabilities": [{"id": "alpha_records"}]})


def test_empty_capabilities_still_give_blockers_and_product_lines():
    result = produce_grading_list(_bp("prototype"))
    kinds = {i.kind for i in result.items}
    assert ITEM_BLOCKER in kinds and ITEM_PRODUCT in kinds
    assert ITEM_FEATURE not in kinds


# -- the light fold: by data, not by a special case ---------------------------


def test_light_reads_as_prototype_by_the_data_alias():
    assert level_aliases()["light"] == "prototype"
    assert canonical_level("light") == "prototype"
    assert canonical_level(" prototype ") == "prototype"
    assert parse_build_level("light") is BuildLevel.PROTOTYPE
    listed = produce_grading_list(_bp("light", "alpha_records"))
    assert listed.level == "prototype"
    # A value the data declares nothing for is NOT folded.
    assert canonical_level("lantern") is None
    with pytest.raises(Exception):
        parse_build_level("lantern")


def test_three_levels_only():
    assert [lv.value for lv in BuildLevel] == ["prototype", "pilot", "production"]

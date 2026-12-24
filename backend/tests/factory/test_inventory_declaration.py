"""Factory inventory declaration: ready verticals and honest draft notes."""

from __future__ import annotations

import pytest

from app.factory.inventory import (
    inventory_drafting_note,
    ready_kit,
    vertical_is_excluded,
)
from app.factory.product_architect import draft_blueprint_from_brief


class TestReadyVerticals:
    @pytest.mark.parametrize("vertical", ["insurance", "construction"])
    def test_the_declared_ready_map_to_store_kits(self, vertical):
        assert ready_kit(vertical) == vertical
        assert inventory_drafting_note(vertical) == ""

    @pytest.mark.parametrize("vertical, words", [("veterinary", "excluded by Store kit ready"), ("clinics", "no domain kit in the Store")])
    def test_an_excluded_vertical_carries_the_stronger_note(self, store_with_an_excluded_vertical, vertical, words):
        assert vertical_is_excluded(vertical)
        note = inventory_drafting_note(vertical)
        assert "no domain kit" in note and "declared-ready" in note and words in note

    @pytest.mark.parametrize("vertical", ["", "  "])
    def test_no_vertical_carries_no_note(self, vertical):
        assert inventory_drafting_note(vertical) == ""

    @pytest.mark.parametrize("vertical, held", [
        ("finance", "the Store holds no kit for this vertical"),
        ("estate", "the Store kit for this vertical is unverified"),
    ])
    def test_a_vertical_that_is_not_ready_is_told_why(self, vertical, held):
        assert not vertical_is_excluded(vertical)
        note = inventory_drafting_note(vertical)
        assert "not on the declared-ready list" in note and held in note


class TestDomainGaps:
    def test_generic_plumbing_only_is_a_domain_gap(self):
        from app.factory.inventory import domain_gaps

        gaps = domain_gaps(
            "insurance",
            [
                {"capability_id": "orders", "block_ids": ["database", "workflow"]},
                {"capability_id": "products", "block_ids": ["producer_record"]},
            ],
        )
        assert len(gaps) == 1
        assert gaps[0]["capability_id"] == "orders"
        assert "generic blocks only" in gaps[0]["note"]

    def test_domain_block_satisfies_the_capability(self):
        from app.factory.inventory import domain_gaps

        gaps = domain_gaps("insurance", [{"capability_id": "claims", "block_ids": ["agency_hierarchy"]}])
        assert gaps == []

    def test_excluded_vertical_has_no_kit_gap_opinion(self):
        from app.factory.inventory import domain_gaps

        assert domain_gaps("veterinary", [{"capability_id": "x", "block_ids": ["database"]}]) == []


class TestDraftCarriesTheDeclaration:
    def test_excluded_vertical_draft_warns_instead_of_silent(self, monkeypatch, store_with_an_excluded_vertical):
        # No LLM: deterministic keyword drafting so the test is offline.
        monkeypatch.setenv("FACTORY_CODER_ENABLED", "0")
        bp = draft_blueprint_from_brief(
            "Build a platform for a veterinary clinic",
            vertical_hint="veterinary",
            use_llm=False,
        )
        assert bp.drafting_note and "no domain kit" in bp.drafting_note

    def test_ready_vertical_draft_has_no_inventory_warning(self, monkeypatch):
        monkeypatch.setenv("FACTORY_CODER_ENABLED", "0")
        bp = draft_blueprint_from_brief(
            "Build a platform for an insurance agency",
            vertical_hint="insurance",
            use_llm=False,
        )
        assert not bp.drafting_note or "inventory" not in bp.drafting_note

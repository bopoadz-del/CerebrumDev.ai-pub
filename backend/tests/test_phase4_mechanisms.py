"""Phase 4 mechanisms the steward kit ships: scope refusal + layer precedence."""

from __future__ import annotations

import importlib.util
import sys
import types


def _estate_kit():
    """The estate kit lives in the Store (the Factory holds no kits)."""
    from app.factory.kit_pack import store_kit_dir

    kit = store_kit_dir("private_estate_operations")
    assert kit is not None, "Store estate kit not found -- set CEREBRUM_BLOCKS_ROOT"
    return kit


KIT = (_estate_kit() / "steward_runtime")


def _load_kit_grounding():
    sys.modules.setdefault("app.steward", types.ModuleType("app.steward"))
    fake_store = types.ModuleType("app.steward.audit_store")
    fake_store.persist_audit_event = lambda *a, **k: {"stubbed": True}
    sys.modules["app.steward.audit_store"] = fake_store
    spec = importlib.util.spec_from_file_location(
        "steward_grounding_p4", KIT / "grounding.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestStewardKitMechanisms:
    def test_kit_ships_scope_refusal(self):
        module = _load_kit_grounding()
        hit = module.check_scope_refusal(
            "What morphine dose should I administer to the patient?"
        )
        assert hit is not None and hit["reason"]
        assert module.check_scope_refusal("next service due for vehicle 12?") is None

    def test_steward_query_wires_refusal(self):
        api_src = (KIT / "api.py").read_text(encoding="utf-8")
        assert "check_scope_refusal" in api_src, "steward query path has no scope refusal"

    def test_combined_search_discloses_layer_precedence(self):
        retrieval_src = (KIT / "retrieval.py").read_text(encoding="utf-8")
        assert '"precedence"' in retrieval_src, (
            "combined search must disclose which layer wins and why"
        )
        assert "estate_overrides_platform" in retrieval_src

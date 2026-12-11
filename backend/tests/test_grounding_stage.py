"""The emitted steward runtime routes retrieval through a grounding stage.

Verdicts are persisted; a retrieval with no hits answers null, never a raw
ungrounded fallback.
"""

from __future__ import annotations


def _estate_kit():
    """The estate kit lives in the Store (the Factory holds no kits)."""
    from app.factory.kit_pack import store_kit_dir

    kit = store_kit_dir("private_estate_operations")
    assert kit is not None, "Store estate kit not found -- set CEREBRUM_BLOCKS_ROOT"
    return kit



class TestFactoryEmitsGroundingStage:
    def test_steward_runtime_query_carries_grounding_verdict(self):
        """The emitted steward runtime must route retrieval through the stage:
        the kit source wires a grounding verdict + audit persistence."""

        kit = (_estate_kit() / "steward_runtime")
        api_src = (kit / "api.py").read_text(encoding="utf-8")
        assert "retrieval_verdict" in api_src, "steward query path has no grounding stage"
        assert "record_verdict" in api_src, "steward query path does not persist verdicts"
        grounding_src = (kit / "grounding.py").read_text(encoding="utf-8")
        assert "persist_audit_event" in grounding_src

    def test_retrieval_verdict_zero_hits_is_insufficient_with_null_answer(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "steward_grounding_under_test",
            (_estate_kit() / "steward_runtime/grounding.py"),
        )
        module = importlib.util.module_from_spec(spec)
        # The kit imports app.steward.audit_store, absent on the platform —
        # stub it so the pure verdict function is testable here.
        import sys
        import types

        sys.modules.setdefault("app.steward", types.ModuleType("app.steward"))
        fake_store = types.ModuleType("app.steward.audit_store")
        fake_store.persist_audit_event = lambda *a, **k: {}
        sys.modules["app.steward.audit_store"] = fake_store
        spec.loader.exec_module(module)

        verdict = module.retrieval_verdict([])
        assert verdict["verdict"] == "insufficient_sources"
        assert verdict["answer"] is None
        ok = module.retrieval_verdict([{"chunk_id": "c1"}])
        assert ok["verdict"] == "grounded"

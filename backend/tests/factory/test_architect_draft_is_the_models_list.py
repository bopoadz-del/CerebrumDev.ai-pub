"""The architect's draft is the model's own list of capabilities.

Code checks each pick on facts and adds no capability of its own: not for a
block of the vertical's kit the model left out, not for a governance block,
and not for a block whose id happens to appear in the brief's text. Two
inputs per test. Ids are synthetic; no vertical or brief is named by the code.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.factory import store_kits
from app.factory.build.authority import BuildRole
from app.factory.build.ledger import BuildLedger, EventKind
from app.factory.build.runner import RoleRunner
from app.factory.product_architect import _blueprint_from_llm_payload

_PAYLOAD = {
    "product_name": "Synthetic",
    "capabilities": [
        {"id": "cap_a", "description": "first", "block_ids": []},
        {"id": "cap_b", "description": "second", "block_ids": ["k3"], "inputs": ["q"]},
    ],
}
_ONE_CAP = {"capabilities": [{"id": "cap_z", "description": "only", "block_ids": []}]}
_DUAL = ["k1", "k2", "k3", "site_ledger"]
_MANIFESTS = {b: {"inputs": [{"name": "q"}]} for b in _DUAL}


def _draft(monkeypatch, kit: frozenset, payload: dict | None = None, brief: str = "a brief naming no block"):
    monkeypatch.setattr(store_kits, "kit_closure", lambda vertical, *a, **k: kit)
    monkeypatch.setattr(store_kits, "block_manifests", lambda store_root=None: dict(_MANIFESTS))
    return _blueprint_from_llm_payload(dict(payload or _PAYLOAD), brief, "v", list(_DUAL))


def _shape(bp) -> list:
    return [(cap.id, list(cap.block_ids)) for cap in bp.capabilities]


@pytest.mark.parametrize("kit", [frozenset({"k1", "k2"}), frozenset({"k1", "k2", "k3", "site_ledger"})])
def test_kit_blocks_the_model_left_out_add_no_capability(monkeypatch, kit: frozenset) -> None:
    bp = _draft(monkeypatch, kit)
    # Exactly the model's two capabilities with the model's own kept pick.
    assert _shape(bp) == [("cap_a", []), ("cap_b", ["k3"])]
    assert all("reused from the block store" not in cap.description for cap in bp.capabilities)


@pytest.mark.parametrize(
    "brief",
    [
        "we keep a site ledger and want k1 beside it",
        "site_ledger, k1 and k2 are named here word for word",
    ],
)
def test_a_block_id_in_the_briefs_text_adds_no_capability(monkeypatch, brief: str) -> None:
    for payload, want in ((_PAYLOAD, [("cap_a", []), ("cap_b", ["k3"])]), (_ONE_CAP, [("cap_z", [])])):
        assert _shape(_draft(monkeypatch, frozenset({"k3"}), payload, brief)) == want


@pytest.mark.parametrize(
    "payload, want_ids",
    [(_PAYLOAD, ["cap_a", "cap_b"]), (_ONE_CAP, ["cap_z"])],
)
def test_an_empty_kit_says_why_and_changes_nothing(monkeypatch, payload: dict, want_ids: list) -> None:
    bp = _draft(monkeypatch, frozenset(), payload)
    assert [cap.id for cap in bp.capabilities] == want_ids
    assert bp.drafting_note and "closure empty" in bp.drafting_note
    # A kit that serves the vertical leaves no note and the same capabilities.
    served = _draft(monkeypatch, frozenset({"k1"}), payload)
    assert [cap.id for cap in served.capabilities] == want_ids
    assert served.drafting_note is None


@pytest.mark.parametrize(
    "note, want_details",
    [("closure empty: synthetic", ["architect: closure empty: synthetic"]), ("", [])],
)
def test_note_drafting_note_reaches_the_timeline(tmp_path: Path, note: str, want_details: list) -> None:
    """_note_drafting_note writes one COLLECTOR NOTE only when the blueprint
    carries a note. constant_return writes nothing for a real note; drop_rule
    writes an empty `architect: ` note when there is none."""
    ledger = BuildLedger(tmp_path / "l.jsonl")
    ledger.start_run(product_id="p", inputs_hash="h")
    ns = SimpleNamespace(ledger=ledger, blueprint=SimpleNamespace(drafting_note=note))
    RoleRunner._note_drafting_note(ns)

    notes = [
        e for e in ledger.events()
        if e.kind is EventKind.NOTE and "drafting_note" in (e.payload or {})
    ]
    assert [e.detail for e in notes] == want_details
    assert all(e.role is BuildRole.COLLECTOR for e in notes)

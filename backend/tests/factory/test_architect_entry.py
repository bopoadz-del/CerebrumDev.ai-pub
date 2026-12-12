"""The Architect's entry for the locked flow: Store lines in, order stored, interim blueprint.

No model is called: the LLM call is replaced by a recorded callable.
"""

from __future__ import annotations

import pytest

import app.factory.product_architect as product_architect
import app.factory.store_kits as store_kits
from app.factory.flow.architect_order import validate_order


def _store(monkeypatch, ids):
    monkeypatch.setattr(product_architect, "dual_registered_ids", lambda: set(ids))
    monkeypatch.setattr(
        store_kits, "block_manifests", lambda: {b: {"name": b, "description": f"does {b}"} for b in ids}
    )


@pytest.mark.parametrize("ids", [["blk_a"], ["blk_b", "blk_c"]])
def test_store_block_lines_are_every_registered_block(monkeypatch, ids):
    _store(monkeypatch, ids)
    lines = product_architect.store_block_lines()
    assert [line.split(":")[0] for line in lines] == [f"- {b}" for b in sorted(ids)]
    assert all(f"for: does {b}" in line for b, line in zip(sorted(ids), lines))


def _order(level_id, usages, origins=None):
    origins = origins or ["user"] * len(usages)
    return validate_order(
        {
            "level": level_id,
            "product_name": "Named By User",
            "summary": "what it does",
            "capabilities": [
                {
                    "id": f"cap_{n}",
                    "description": "d",
                    "requirements": [f"user line {n}"],
                    "origin": origins[n],
                    "blocks": [{"block_id": f"blk_{n}", "usage": u, "suggestion": ""}],
                }
                for n, u in enumerate(usages)
            ],
            "unassigned_requirements": [],
        }
    )


@pytest.mark.parametrize(
    "level_id, usages, bound",
    [
        ("pilot", ["whole", "none"], [["blk_0"], []]),
        ("production", ["none", "partial", "whole"], [[], ["blk_1"], ["blk_2"]]),
    ],
)
def test_interim_blueprint_binds_whole_and_partial_never_none(level_id, usages, bound):
    bp = product_architect.order_to_blueprint(_order(level_id, usages), vertical="v")
    assert [c.block_ids for c in bp.capabilities] == bound
    assert [c.strategy_hint.value for c in bp.capabilities] == ["REUSE" if b else "GENERATE" for b in bound]
    assert [c.requirements for c in bp.capabilities] == [[f"user line {n}"] for n in range(len(usages))]
    assert bp.build_level == level_id
    assert bp.connectors == []
    assert len(bp.capabilities) == len(usages)


@pytest.mark.parametrize(
    "origins, usages",
    [(["user", "architect"], ["whole", "none"]), (["architect", "user", "architect"], ["none", "partial", "whole"])],
)
def test_interim_blueprint_carries_each_capabilitys_origin(origins, usages):
    bp = product_architect.order_to_blueprint(_order("pilot", usages, origins), vertical="v")
    assert [c.origin.value for c in bp.capabilities] == origins
    assert [c.strategy_hint.value for c in bp.capabilities] == [
        "GENERATE" if u == "none" else "REUSE" for u in usages
    ]

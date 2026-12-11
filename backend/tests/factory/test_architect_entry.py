"""The Architect's entry for the locked flow: Store lines in, order stored, interim blueprint.

No model is called: the LLM call is replaced by a recorded callable.
"""

from __future__ import annotations

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.product_architect as product_architect
import app.factory.store_kits as store_kits
from app.factory.flow.architect_order import ORDER_RELPATH, load_order, validate_order


def _brief(lines):
    return {
        "level": "x",
        "answers": [{"question_id": f"q{i}", "turn_index": i, "text": t} for i, t in enumerate(lines)],
        "user_turns": [{"turn_index": i, "text": t} for i, t in enumerate(lines)],
        "features": [],
        "out_of_scope": [],
        "text": " ".join(lines),
    }


def _store(monkeypatch, ids):
    monkeypatch.setattr(product_architect, "dual_registered_ids", lambda: set(ids))
    monkeypatch.setattr(
        store_kits, "block_manifests", lambda: {b: {"name": b, "description": f"does {b}"} for b in ids}
    )


def _reply(level_id, block_id):
    return {
        "level": level_id,
        "product_name": "Named By User",
        "summary": "s",
        "capabilities": [
            {
                "id": "cap_one",
                "description": "d",
                "origin": "user",
                "requirement_refs": [1],
                "blocks": [{"block_id": block_id, "usage": "partial", "suggestion": "wrap it"}],
            }
        ],
    }


@pytest.mark.parametrize("ids", [["blk_a"], ["blk_b", "blk_c"]])
def test_store_block_lines_are_every_registered_block(monkeypatch, ids):
    _store(monkeypatch, ids)
    lines = product_architect.store_block_lines()
    assert [line.split(":")[0] for line in lines] == [f"- {b}" for b in sorted(ids)]
    assert all(f"for: does {b}" in line for b, line in zip(sorted(ids), lines))


@pytest.mark.parametrize("level_id, ids", [("prototype", ["blk_a"]), ("production", ["blk_b", "blk_c"])])
def test_entry_shows_the_store_and_stores_the_order(monkeypatch, tmp_path, level_id, ids):
    _store(monkeypatch, ids)
    seen = []

    def fake_call(messages, **_kw):
        seen.append(messages)
        return _reply(level_id, ids[-1])

    monkeypatch.setattr(product_architect, "_llm_json_call", fake_call)
    order = product_architect.draft_architect_order(
        _brief(["the user's first line"]), level_id, root=tmp_path, use_llm=True
    )
    for b in ids:
        assert f"- {b}: for: does {b}" in seen[0][0]["content"]
    assert f"BUILD LEVEL: {level_id}" in seen[0][0]["content"]
    stored = load_order(tmp_path)
    assert stored == order
    assert stored.capabilities[0].requirements == ["the user's first line"]
    assert (tmp_path / ORDER_RELPATH).is_file()


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_entry_without_an_llm_drafts_and_stores_nothing(monkeypatch, tmp_path, level_id):
    _store(monkeypatch, ["blk_a"])
    with pytest.raises(architect_draft.ArchitectUnavailable):
        product_architect.draft_architect_order(_brief(["x"]), level_id, root=tmp_path, use_llm=False)
    assert not (tmp_path / ORDER_RELPATH).exists()


@pytest.mark.parametrize(
    "setting, level_id, drafts",
    [("1", "prototype", True), ("true", "production", True), ("0", "pilot", False), ("off", "prototype", False)],
)
def test_draft_architect_order_without_use_llm_reads_the_drafting_setting(
    monkeypatch, tmp_path, setting, level_id, drafts
):
    """``use_llm`` left out: ``draft_architect_order`` asks
    ``llm_drafting_enabled()``. On, the LLM drafts and the order is stored;
    off, ``ArchitectUnavailable`` and the provider is never called."""
    _store(monkeypatch, ["blk_a"])
    monkeypatch.setenv(product_architect.LLM_DRAFTING_ENV, setting)
    calls = []

    def fake_call(messages, **_kw):
        calls.append(messages)
        return _reply(level_id, "blk_a")

    monkeypatch.setattr(product_architect, "_llm_json_call", fake_call)
    if drafts:
        order = product_architect.draft_architect_order(_brief(["first"]), level_id, root=tmp_path)
        assert len(calls) == 1
        assert order.level == level_id
        assert load_order(tmp_path) == order
    else:
        with pytest.raises(architect_draft.ArchitectUnavailable):
            product_architect.draft_architect_order(_brief(["first"]), level_id, root=tmp_path)
        assert calls == []
        assert not (tmp_path / ORDER_RELPATH).exists()


@pytest.mark.parametrize(
    "reply_text",
    ["User Safety: safe", "", '{"level": "pilot", "capabilities": [', "{}"],
    ids=["prose", "empty", "unbalanced", "empty_object"],
)
def test_a_reply_that_is_not_json_is_a_typed_provider_failure(monkeypatch, tmp_path, reply_text):
    # Ruling 6.9 Q5: the reply goes through the real parser; no retry loop of the Architect's own.
    _store(monkeypatch, ["blk_a"])
    calls = []

    def _provider(messages):
        calls.append(messages)
        return product_architect._extract_json(reply_text)

    monkeypatch.setattr(product_architect, "_llm_json_call", _provider)
    with pytest.raises(architect_draft.ArchitectProviderFailure):
        product_architect.draft_architect_order(_brief(["x"]), "pilot", root=tmp_path, use_llm=True)
    assert len(calls) == 1
    assert not (tmp_path / ORDER_RELPATH).exists()


@pytest.mark.parametrize("kind", ["not_configured", "payment_refused"])
def test_a_provider_refusal_stays_the_ladders_own_type(monkeypatch, tmp_path, kind):
    from app.core.model_ladder import ModelUnavailable

    _store(monkeypatch, ["blk_a"])

    def _refused(messages):
        raise ModelUnavailable(kind, f"refused: {kind}")

    monkeypatch.setattr(product_architect, "_llm_json_call", _refused)
    with pytest.raises(ModelUnavailable) as got:
        product_architect.draft_architect_order(_brief(["x"]), "pilot", root=tmp_path, use_llm=True)
    assert got.value.kind == kind
    assert not isinstance(got.value, architect_draft.ArchitectProviderFailure)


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

"""build_manifest.v1 (contract 3): Store facts per order, no halt, no judgment."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.build.build_manifest as bm
from app.factory.blocks_lock import block_content_hash


def _store(tmp_path: Path, blocks: dict[str, bool]) -> Path:
    """A Store with ``block_registry/<id>``; the bool says whether block.py exists."""
    root = tmp_path / "store"
    for block_id, has_handler in blocks.items():
        d = root / "block_registry" / block_id
        d.mkdir(parents=True)
        (d / "block.json").write_text(json.dumps({"id": block_id}), encoding="utf-8")
        if has_handler:
            (d / "block.py").write_text(f"NAME = {block_id!r}\n", encoding="utf-8")
    (root / "block_registry").mkdir(parents=True, exist_ok=True)
    return root


def _order(*caps: dict) -> dict:
    return {"level": "prototype", "product_name": "p", "summary": "", "capabilities": list(caps)}


def _cap(cap_id: str, *blocks: tuple[str, str, str]) -> dict:
    return {
        "id": cap_id,
        "description": "d",
        "requirements": [],
        "origin": "user",
        "blocks": [{"block_id": b, "usage": u, "suggestion": s} for b, u, s in blocks],
    }


@pytest.mark.parametrize(
    "block_id,usage,suggestion",
    [("alpha_blk", "whole", "call it as is"), ("beta_blk", "partial", "wrap the parser")],
)
def test_compose_manifest_fetches_store_block_with_hash(tmp_path, block_id, usage, suggestion):
    root = _store(tmp_path, {block_id: True})
    m = bm.compose_manifest(_order(_cap("cap_one", (block_id, usage, suggestion))), root)
    assert m.build_from_scratch == ()
    (row,) = m.fetched
    assert (row.block_id, row.usage, row.suggestion, row.capability_id, row.note) == (
        block_id, usage, suggestion, "cap_one", ""
    )
    assert row.content_hash == block_content_hash(root / "block_registry" / block_id)
    assert row.content_hash.startswith("sha256:")
    assert m.lines() == [f"Block: {block_id}. Usage: {usage}. Suggestion: {suggestion}"]


@pytest.mark.parametrize("missing", ["ghost_one", "ghost_two"])
def test_compose_manifest_missing_block_moves_to_scratch_no_halt(tmp_path, missing):
    root = _store(tmp_path, {"alpha_blk": True})
    order = _order(_cap("cap_a", (missing, "whole", "x")), _cap("cap_b", ("alpha_blk", "whole", "y")))
    m = bm.compose_manifest(order, root)
    assert m.build_from_scratch == (bm.ScratchItem("cap_a", "missing_in_store", missing),)
    assert [r.block_id for r in m.fetched] == ["alpha_blk"]
    assert "Build from scratch: cap_a. Reason: missing_in_store." in m.lines()


@pytest.mark.parametrize(
    "block_id,used_usage",
    [("alpha_blk", "partial"), ("beta_blk", "whole")],
)
def test_compose_manifest_architect_reason_for_no_block_and_all_none(tmp_path, block_id, used_usage):
    root = _store(tmp_path, {block_id: True})
    order = _order(
        _cap("cap_empty"),
        _cap("cap_none", (block_id, "none", "not needed")),
        _cap("cap_used", (block_id, used_usage, "wrap")),
    )
    m = bm.compose_manifest(order, root)
    assert m.build_from_scratch == (
        bm.ScratchItem("cap_empty", "architect"),
        bm.ScratchItem("cap_none", "architect"),
    )
    # usage none is listed, not dropped
    assert [(r.capability_id, r.block_id, r.usage) for r in m.fetched] == [
        ("cap_none", block_id, "none"),
        ("cap_used", block_id, used_usage),
    ]


@pytest.mark.parametrize("block_id", ["no_py_one", "no_py_two"])
def test_compose_manifest_block_without_handler_stays_fetched_with_note(tmp_path, block_id):
    root = _store(tmp_path, {block_id: False})
    m = bm.compose_manifest(_order(_cap("c", (block_id, "whole", "s"))), root)
    (row,) = m.fetched
    assert row.note == bm.NO_HANDLER_NOTE
    assert m.build_from_scratch == ()
    assert m.lines() == [f"Block: {block_id}. Usage: whole. Suggestion: s. Note: no handler source"]


@pytest.mark.parametrize(
    "block_id,edited_file,edited_text",
    [("alpha_blk", "block.py", "NAME = 'edited'\n"), ("beta_blk", "block.json", '{"id": "beta_blk", "v": 2}')],
)
def test_compose_manifest_hash_changes_when_store_block_changes(tmp_path, block_id, edited_file, edited_text):
    root = _store(tmp_path, {block_id: True})
    order = _order(_cap("c", (block_id, "whole", "s")))
    first = bm.compose_manifest(order, root).fetched[0].content_hash
    assert bm.compose_manifest(order, root).fetched[0].content_hash == first
    (root / "block_registry" / block_id / edited_file).write_text(edited_text, encoding="utf-8")
    assert bm.compose_manifest(order, root).fetched[0].content_hash != first


@pytest.mark.parametrize(
    "block_id,usage",
    [("alpha_blk", "whole"), ("beta_blk", "partial")],
)
def test_compose_manifest_accepts_pydantic_like_order(tmp_path, block_id, usage):
    root = _store(tmp_path, {block_id: True})

    class Model:
        def model_dump(self, mode: str = "python") -> dict:
            return _order(_cap("c", (block_id, usage, "s")))

    rows = bm.compose_manifest(Model(), root).fetched
    assert [(r.block_id, r.usage) for r in rows] == [(block_id, usage)]


@pytest.mark.parametrize(
    "order,needle",
    [
        (_order(), "capabilities is empty"),
        (_order(_cap("c", ("alpha_blk", "most", "s"))), "usage is 'most'"),
        (_order(_cap("c", (" ", "whole", "s"))), "block_id is blank"),
        (_order(_cap("c"), _cap("c")), "repeats 'c'"),
        ({"capabilities": "c"}, "not a list"),
        ([], "order is not an object"),
        (_order({"id": None, "blocks": []}), "id is blank"),
    ],
)
def test_compose_manifest_refuses_bad_order_naming_the_input(tmp_path, order, needle):
    root = _store(tmp_path, {"alpha_blk": True})
    with pytest.raises(bm.ManifestError, match=needle.replace("(", r"\(")):
        bm.compose_manifest(order, root)


@pytest.mark.parametrize("bad", [5, ["alpha_blk"]])
def test_compose_manifest_refuses_non_text_block_id(tmp_path, bad):
    root = _store(tmp_path, {"alpha_blk": True})
    order = _order({"id": "c", "blocks": [{"block_id": bad, "usage": "whole", "suggestion": ""}]})
    with pytest.raises(bm.ManifestError, match="block_id is not text"):
        bm.compose_manifest(order, root)


@pytest.mark.parametrize("cap_id", ["cap_null_one", "cap_null_two"])
def test_compose_manifest_null_blocks_is_no_block(tmp_path, cap_id):
    root = _store(tmp_path, {"alpha_blk": True})
    m = bm.compose_manifest(_order({"id": cap_id, "blocks": None}), root)
    assert m.fetched == ()
    assert m.build_from_scratch == (bm.ScratchItem(cap_id, "architect"),)


def test_compose_manifest_refuses_root_without_registry(tmp_path):
    with pytest.raises(bm.ManifestError, match="no Store block_registry"):
        bm.compose_manifest(_order(_cap("c")), tmp_path / "nowhere")


@pytest.mark.parametrize(
    "caps",
    [
        (("a", ("alpha_blk", "whole", "s1")), ("b", ("beta_blk", "partial", "s2"), ("gone", "whole", "s3"))),
        (("x", ("beta_blk", "none", "skip")), ("y",), ("z", ("alpha_blk", "partial", "wrap"))),
    ],
)
def test_write_then_load_manifest_round_trips(tmp_path, caps):
    root = _store(tmp_path, {"alpha_blk": True, "beta_blk": False})
    order = _order(*(_cap(cap_id, *blocks) for cap_id, *blocks in caps))
    m = bm.compose_manifest(order, root)
    ws = tmp_path / "ws"
    path = bm.write_manifest(ws, m)
    assert path == ws / "docs" / "BUILD_MANIFEST.json"
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == "build_manifest.v1"
    assert bm.load_manifest(ws) == m


def test_load_manifest_absent_is_none(tmp_path):
    assert bm.load_manifest(tmp_path) is None


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (lambda d: d.update(schema="build_manifest.v0"), "schema"),
        (lambda d: d["fetched"][0].update(usage="most"), "usage is 'most'"),
        (lambda d: d["fetched"][0].update(extra="x"), "unknown fields"),
        (lambda d: d["fetched"][0].pop("content_hash"), "content_hash is blank"),
        (lambda d: d["build_from_scratch"][0].update(reason="halt"), "reason is 'halt'"),
        (lambda d: d["build_from_scratch"][0].update(block_id=""), "names no block_id"),
    ],
)
def test_load_manifest_refuses_bad_stored_manifest(tmp_path, mutate, needle):
    root = _store(tmp_path, {"alpha_blk": True})
    m = bm.compose_manifest(_order(_cap("a", ("alpha_blk", "whole", "s")), _cap("b", ("gone", "whole", "s"))), root)
    data = m.to_dict()
    mutate(data)
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "BUILD_MANIFEST.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(bm.ManifestError, match=needle):
        bm.load_manifest(ws)


def test_load_manifest_refuses_non_json(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "BUILD_MANIFEST.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(bm.ManifestError, match="is not JSON"):
        bm.load_manifest(tmp_path)

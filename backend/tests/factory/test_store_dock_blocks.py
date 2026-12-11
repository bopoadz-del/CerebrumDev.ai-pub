"""Store dock check 2 (fetched half): two links, each failure names its block."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import app.factory.build.store_dock_blocks as dock_blocks
from app.factory.blocks_lock import block_content_hash
from app.factory.build.store_override import tree_hash

BLOCKS = {
    "alpha_block": {"block.py": "def execute(x):\n    return x + 1\n", "block.json": '{"name": "alpha_block"}\n'},
    "beta_block": {"block.py": "def execute(rows):\n    return sorted(rows)\n", "block.json": '{"name": "beta_block", "version": "2"}\n', "helpers/util.py": "K = 3\n"},
}


def _store_and_product(tmp_path: Path, blocks=BLOCKS):
    store = tmp_path / "store"
    product = tmp_path / "product"
    rows, cloned = [], {}
    for block_id, files in blocks.items():
        src = store / "block_registry" / block_id
        for rel, text in files.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(text, encoding="utf-8")
        dst = product / "vendor" / "blocks" / block_id
        shutil.copytree(src, dst)
        rows.append(dock_blocks.FetchedRow(block_id, block_content_hash(src)))
        cloned[block_id] = tree_hash(dst)
    return store, product, rows, cloned


@pytest.mark.parametrize(
    "block_ids", [("alpha_block",), ("beta_block",), ("alpha_block", "beta_block")]
)
def test_unmodified_fetched_blocks_pass(tmp_path, block_ids):
    blocks = {b: BLOCKS[b] for b in block_ids}
    store, product, rows, cloned = _store_and_product(tmp_path, blocks)
    cert = dock_blocks.certify_fetched(product, store, rows, cloned)
    assert cert.ok
    assert cert.unmodified == block_ids
    assert cert.reasons == ()


@pytest.mark.parametrize(
    ("block_id", "change", "reason"),
    [
        ("alpha_block", "add", "the shipped files differ from the copy cloned from the Store"),
        ("beta_block", "edit", "the shipped files differ from the copy cloned from the Store"),
        ("alpha_block", "remove_shipped", "the shipped copy vendor/blocks/alpha_block is missing"),
        ("beta_block", "store_moved", "the manifest's content_hash is not the pinned Store copy"),
        ("alpha_block", "store_gone", "the pinned Store has no such block"),
        ("beta_block", "no_record", "the Factory holds no record of vendoring it"),
    ],
)
def test_one_changed_block_fails_with_its_id_and_reason(tmp_path, block_id, change, reason):
    store, product, rows, cloned = _store_and_product(tmp_path)
    shipped = product / "vendor" / "blocks" / block_id
    src = store / "block_registry" / block_id
    if change == "add":
        (shipped / "extra.py").write_text("X = 1\n", encoding="utf-8")
    elif change == "edit":
        (shipped / "block.py").write_text("def execute(rows):\n    return rows\n", encoding="utf-8")
    elif change == "remove_shipped":
        shutil.rmtree(shipped)
    elif change == "store_moved":
        (src / "block.py").write_text("def execute(rows):\n    return list(rows)\n", encoding="utf-8")
    elif change == "store_gone":
        shutil.rmtree(src)
    elif change == "no_record":
        del cloned[block_id]
    cert = dock_blocks.certify_fetched(product, store, rows, cloned)
    other = next(b for b in BLOCKS if b != block_id)
    assert not cert.ok
    assert cert.reasons == (f"{block_id}: {reason}",)
    assert cert.unmodified == (other,)


@pytest.mark.parametrize("cloned", [None, {}])
def test_no_clone_record_fails_every_row(tmp_path, cloned):
    store, product, rows, _ = _store_and_product(tmp_path)
    cert = dock_blocks.certify_fetched(product, store, rows, cloned)
    assert not cert.ok
    assert cert.unmodified == ()
    assert cert.reasons == tuple(
        f"{b}: the Factory holds no record of vendoring it" for b in BLOCKS
    )

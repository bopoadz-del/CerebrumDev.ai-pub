"""Store dock check 2 (fetched half): one strict comparison (ruling 6.11).

The shipped ``vendor/blocks/<block_id>/``, every file on disk counted, must
hash to the manifest's ``content_hash``, which must be the pinned Store's.
Each failure names its block and its reason.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import app.factory.build.store_dock_blocks as dock_blocks
from app.factory.blocks_lock import block_content_hash

BLOCKS = {
    "alpha_block": {"block.py": "def execute(x):\n    return x + 1\n", "block.json": '{"name": "alpha_block"}\n'},
    "beta_block": {"block.py": "def execute(rows):\n    return sorted(rows)\n", "block.json": '{"name": "beta_block", "version": "2"}\n', "helpers/util.py": "K = 3\n"},
}


def _store_and_product(tmp_path: Path, blocks=BLOCKS):
    store = tmp_path / "store"
    product = tmp_path / "product"
    rows = []
    for block_id, files in blocks.items():
        src = store / "block_registry" / block_id
        for rel, text in files.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(text, encoding="utf-8")
        shutil.copytree(src, product / "vendor" / "blocks" / block_id)
        rows.append(dock_blocks.FetchedRow(block_id, block_content_hash(src)))
    return store, product, rows


@pytest.mark.parametrize(
    "block_ids", [("alpha_block",), ("beta_block",), ("alpha_block", "beta_block")]
)
def test_unmodified_fetched_blocks_pass_with_their_pristine_hash(tmp_path, block_ids):
    blocks = {b: BLOCKS[b] for b in block_ids}
    store, product, rows = _store_and_product(tmp_path, blocks)
    cert = dock_blocks.certify_fetched(product, store, rows)
    assert cert.ok
    assert cert.unmodified == block_ids
    assert cert.reasons == ()
    store_hashes = tuple(
        (b, block_content_hash(store / "block_registry" / b)) for b in block_ids
    )
    assert cert.pristine == store_hashes
    assert len({h for _, h in cert.pristine}) == len(block_ids)


NOT_IDENTICAL = "the shipped files are not byte-identical to the Store's content_hash"


@pytest.mark.parametrize(
    ("block_id", "change", "reason"),
    [
        ("alpha_block", "add", NOT_IDENTICAL),
        ("beta_block", "edit", NOT_IDENTICAL),
        ("beta_block", "delete_one_file", NOT_IDENTICAL),
        ("alpha_block", "factory_rewrite_block_json", NOT_IDENTICAL),
        ("alpha_block", "remove_shipped", "the shipped copy vendor/blocks/alpha_block is missing"),
        ("beta_block", "store_moved", "the manifest's content_hash is not the pinned Store copy"),
        ("alpha_block", "store_gone", "the pinned Store has no such block"),
    ],
)
def test_one_changed_block_fails_with_its_id_and_reason(tmp_path, block_id, change, reason):
    store, product, rows = _store_and_product(tmp_path)
    shipped = product / "vendor" / "blocks" / block_id
    src = store / "block_registry" / block_id
    if change == "add":
        (shipped / "extra.py").write_text("X = 1\n", encoding="utf-8")
    elif change == "edit":
        (shipped / "block.py").write_text("def execute(rows):\n    return rows\n", encoding="utf-8")
    elif change == "delete_one_file":
        (shipped / "helpers" / "util.py").unlink()
    elif change == "factory_rewrite_block_json":
        # The kind of change the Cloner makes today (an image pin rewritten
        # into block.json): no longer allowed inside the block's folder.
        meta = json.loads((shipped / "block.json").read_text(encoding="utf-8"))
        meta["image"] = "registry.example/alpha@sha256:" + "0" * 64
        (shipped / "block.json").write_text(json.dumps(meta) + "\n", encoding="utf-8")
    elif change == "remove_shipped":
        shutil.rmtree(shipped)
    elif change == "store_moved":
        (src / "block.py").write_text("def execute(rows):\n    return list(rows)\n", encoding="utf-8")
    elif change == "store_gone":
        shutil.rmtree(src)
    cert = dock_blocks.certify_fetched(product, store, rows)
    other = next(b for b in BLOCKS if b != block_id)
    assert not cert.ok
    assert cert.reasons == (f"{block_id}: {reason}",)
    assert cert.unmodified == (other,)
    assert [b for b, _ in cert.pristine] == [other]


@pytest.mark.parametrize("block_id", ["alpha_block", "beta_block"])
def test_a_manifest_hash_rewritten_to_the_shipped_copy_is_still_refused(tmp_path, block_id):
    # A product that edits its copy and carries the matching hash in its
    # manifest is caught: the hash compared must be the pinned Store's.
    store, product, rows = _store_and_product(tmp_path)
    shipped = product / "vendor" / "blocks" / block_id
    (shipped / "block.py").write_text("def execute(*a):\n    return None\n", encoding="utf-8")
    forged = [
        dock_blocks.FetchedRow(r.block_id, block_content_hash(shipped)) if r.block_id == block_id else r
        for r in rows
    ]
    cert = dock_blocks.certify_fetched(product, store, forged)
    assert not cert.ok
    assert cert.reasons == (f"{block_id}: the manifest's content_hash is not the pinned Store copy",)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True,
    )


@pytest.mark.parametrize(
    ("block_id", "untracked"),
    [("alpha_block", "extra.py"), ("beta_block", "helpers/more.py")],
)
def test_an_untracked_file_in_a_git_product_still_fails(tmp_path, block_id, untracked):
    # Every file on disk counts: a product that is a git repo cannot hide an
    # added file in its block's folder by leaving it untracked.
    store, product, rows = _store_and_product(tmp_path)
    _git(product, "init", "-q")
    _git(product, "add", "-A")
    _git(product, "commit", "-q", "-m", "vendored")
    (product / "vendor" / "blocks" / block_id / untracked).write_text("Y = 2\n", encoding="utf-8")
    cert = dock_blocks.certify_fetched(product, store, rows)
    assert not cert.ok
    assert cert.reasons == (f"{block_id}: {NOT_IDENTICAL}",)

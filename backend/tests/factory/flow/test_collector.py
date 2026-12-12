"""Step 3's Collector and Cloner on a real tmp Store: no block halts the step."""

from __future__ import annotations

import json
import shutil

import pytest

import app.factory.flow.collector as collector
from app.factory.flow.architect_order import validate_order
from app.factory.flow.store import MANIFEST, REGISTRY


def _store(root, blocks):
    for bid, files in blocks.items():
        folder = root / REGISTRY / bid
        folder.mkdir(parents=True)
        (folder / MANIFEST).write_text(json.dumps({"id": bid, "description": f"does {bid}"}), encoding="utf-8")
        for name, body in files.items():
            (folder / name).write_text(body, encoding="utf-8")
    return root


def _order(caps):
    return validate_order({
        "level": "prototype",
        "product_name": "P",
        "capabilities": [
            {"id": cid, "description": "d", "origin": "architect",
             "blocks": [{"block_id": b, "usage": u, "suggestion": s} for b, u, s in blocks]}
            for cid, blocks in caps
        ],
    })


@pytest.mark.parametrize(
    "caps, pulled, scratch",
    [
        ([("c1", [("alpha", "whole", ""), ("ghost", "partial", "make it")])], ["alpha"], ["ghost"]),
        ([("c1", [("beta", "partial", "")]), ("c2", [("beta", "whole", ""), ("ghost", "whole", ""), ("ghost", "partial", "")])],
         ["beta"], ["ghost"]),
        ([("c1", [("alpha", "none", "not needed"), ("ghost", "none", "")])], [], []),
    ],
)
def test_store_blocks_are_pulled_and_missing_ones_go_to_build_from_scratch(tmp_path, caps, pulled, scratch):
    store = _store(tmp_path / "store", {"alpha": {"block.py": "A = 1\n"}, "beta": {"block.py": "B = 2\n"}})
    ws = tmp_path / "ws"
    got = collector.collect(_order(caps), store, ws)
    assert sorted(got.pulled) == pulled
    assert got.from_scratch == scratch
    assert sorted(p.name for p in (ws / collector.VENDOR_RELPATH).glob("*")) == pulled
    saved = json.loads((ws / collector.COLLECTION_RELPATH).read_text(encoding="utf-8"))
    assert saved["from_scratch"] == scratch
    assert saved["manifest"] == got.manifest_lines()


@pytest.mark.parametrize("body", ["A = 1\n", "B = 'two'\n"])
def test_a_pulled_block_is_the_store_copy_with_its_hash(tmp_path, body):
    store = _store(tmp_path / "store", {"alpha": {"block.py": body}})
    got = collector.collect(_order([("c1", [("alpha", "whole", "")])]), store, tmp_path / "ws")
    dest = tmp_path / "ws" / collector.VENDOR_RELPATH / "alpha"
    assert (dest / "block.py").read_text(encoding="utf-8") == body
    assert got.pulled["alpha"]["sha256"] == collector.tree_sha256(store / REGISTRY / "alpha")
    assert got.pulled["alpha"]["block"]["description"] == "does alpha"


@pytest.mark.parametrize("stale", ["old.py", "left_over.txt"])
def test_a_second_pull_leaves_nothing_from_the_first(tmp_path, stale):
    store = _store(tmp_path / "store", {"alpha": {"block.py": "A = 1\n"}})
    ws = tmp_path / "ws"
    (ws / collector.VENDOR_RELPATH / "alpha").mkdir(parents=True)
    (ws / collector.VENDOR_RELPATH / "alpha" / stale).write_text("x", encoding="utf-8")
    collector.collect(_order([("c1", [("alpha", "whole", "")])]), store, ws)
    assert not (ws / collector.VENDOR_RELPATH / "alpha" / stale).exists()


@pytest.mark.parametrize("reason", ["disk full", "permission denied"])
def test_a_copy_that_fails_is_a_typed_error(tmp_path, monkeypatch, reason):
    store = _store(tmp_path / "store", {"alpha": {}})

    def refuse(src, dst):
        raise OSError(reason)

    monkeypatch.setattr(shutil, "copytree", refuse)
    with pytest.raises(collector.CollectError, match=reason):
        collector.collect(_order([("c1", [("alpha", "whole", "")])]), store, tmp_path / "ws")


@pytest.mark.parametrize(
    "use, line",
    [
        (collector.BlockUse("c", "alpha", collector.Usage.whole, "  wire it\n as is "),
         "Block: alpha. Usage: whole. Suggestion: wire it as is"),
        (collector.BlockUse("c", "beta", collector.Usage.none, ""),
         "Block: beta. Usage: none. Suggestion: (none given)"),
    ],
)
def test_manifest_line_has_the_locked_form(use, line):
    assert use.manifest_line() == line


@pytest.mark.parametrize("first, second", [({"a.py": "1"}, {"a.py": "2"}), ({"a.py": "1"}, {"b.py": "1"})])
def test_tree_hash_changes_with_any_file(tmp_path, first, second):
    hashes = []
    for n, files in enumerate((first, second)):
        folder = tmp_path / str(n)
        folder.mkdir()
        for name, body in files.items():
            (folder / name).write_text(body, encoding="utf-8")
        hashes.append(collector.tree_sha256(folder))
    assert hashes[0] != hashes[1]


@pytest.mark.parametrize("caps", [[("c1", [("alpha", "whole", ""), ("ghost", "whole", "")])], [("c1", [])]])
def test_load_collection_reads_back_what_collect_wrote(tmp_path, caps):
    store = _store(tmp_path / "store", {"alpha": {}})
    wrote = collector.collect(_order(caps), store, tmp_path / "ws")
    read = collector.load_collection(tmp_path / "ws")
    assert (read.pulled, read.from_scratch) == (wrote.pulled, wrote.from_scratch)


@pytest.mark.parametrize("body, reason", [(None, "cannot be read"), ("{bad", "cannot be read"), ("[1]", "not a JSON object")])
def test_load_collection_refuses_a_missing_or_bad_file(tmp_path, body, reason):
    if body is not None:
        path = tmp_path / collector.COLLECTION_RELPATH
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    with pytest.raises(collector.CollectError, match=reason):
        collector.load_collection(tmp_path)

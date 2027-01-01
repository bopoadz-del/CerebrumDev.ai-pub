"""Step 3's Collector and Cloner on a real tmp Store: no block halts the step."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest

import app.factory.flow.collector as collector
from app.factory.flow.architect_order import validate_order
from app.factory.flow.store import MANIFEST, PACK_MANIFEST, PACKS, REGISTRY, StoreReadError
from tests.factory.flow.store_certificates import certify


def _store(root, blocks):
    for bid, files in blocks.items():
        folder = root / REGISTRY / bid
        folder.mkdir(parents=True)
        digests = {MANIFEST: "0" * 64}
        digests.update({name: hashlib.sha256(body.encode("utf-8")).hexdigest() for name, body in files.items()})
        manifest = {"id": bid, "description": f"does {bid}", "digests": digests}
        (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        certify(folder)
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

    monkeypatch.setattr(shutil, "copy2", refuse)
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


def _packs(root, packs):
    for pid, files in packs.items():
        folder = root / PACKS / pid
        folder.mkdir(parents=True)
        (folder / PACK_MANIFEST).write_text(json.dumps({"id": pid, "name": f"the {pid}"}), encoding="utf-8")
        for name, body in files.items():
            (folder / name).write_text(body, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "caps, packs_pulled, scratch",
    [
        ([("c1", [("floor", "whole", "the console"), ("alpha", "whole", ""), ("ghost", "partial", "make it")])],
         ["floor"], ["ghost"]),
        ([("c1", [("floor", "partial", "restyle it"), ("floor", "whole", "")]),
          ("c2", [("unused_pack", "none", "not needed")])],
         ["floor"], []),
    ],
)
def test_a_suggested_pack_is_pulled_like_a_block(tmp_path, caps, packs_pulled, scratch):
    store = _store(tmp_path / "store", {"alpha": {"block.py": "A = 1\n"}})
    _packs(store, {
        "floor": {"run.py": "import missing_lib\n", "page.html": "<html>floor</html>\n"},
        "unused_pack": {"page.html": "<html>unused</html>\n"},
    })
    ws = tmp_path / "ws"
    got = collector.collect(_order(caps), store, ws)
    assert sorted(got.packs) == packs_pulled
    assert "floor" not in got.pulled
    assert got.from_scratch == scratch
    dest = ws / collector.PACKS_VENDOR_RELPATH / "floor"
    assert (dest / "page.html").read_text(encoding="utf-8") == "<html>floor</html>\n"
    assert got.packs["floor"]["sha256"] == collector.tree_sha256(store / PACKS / "floor")
    assert got.packs["floor"]["path"] == "vendor/packs/floor"
    assert got.packs["floor"]["manifest"]["name"] == "the floor"
    assert got.packs["floor"]["imports_outside"] == ["missing_lib"]
    saved = json.loads((ws / collector.COLLECTION_RELPATH).read_text(encoding="utf-8"))
    assert saved["packs"] == got.packs
    assert sorted(p.name for p in (ws / collector.PACKS_VENDOR_RELPATH).glob("*")) == packs_pulled


@pytest.mark.parametrize("folder, pack_id", [("stored_one", "pack_one"), ("stored_two", "pack_two")])
def test_a_pack_is_vendored_under_its_manifest_id(tmp_path, folder, pack_id):
    store = _store(tmp_path / "store", {"alpha": {}})
    pack_dir = store / PACKS / folder
    pack_dir.mkdir(parents=True)
    (pack_dir / PACK_MANIFEST).write_text(json.dumps({"id": pack_id, "name": f"the {pack_id}"}), encoding="utf-8")
    (pack_dir / "page.html").write_text("<html/>\n", encoding="utf-8")
    ws = tmp_path / "ws"
    got = collector.collect(_order([("c1", [(pack_id, "whole", "")])]), store, ws)
    assert sorted(got.packs) == [pack_id]
    assert got.packs[pack_id]["path"] == f"vendor/packs/{pack_id}"
    assert (ws / collector.PACKS_VENDOR_RELPATH / pack_id / "page.html").is_file()


@pytest.mark.parametrize("shared", ["floor", "console"])
def test_a_store_that_holds_one_id_as_block_and_pack_is_refused(tmp_path, shared):
    store = _packs(_store(tmp_path / "store", {shared: {}}), {shared: {}})
    with pytest.raises(StoreReadError, match=shared):
        collector.collect(_order([("c1", [(shared, "whole", "")])]), store, tmp_path / "ws")


@pytest.mark.parametrize("caps", [
    [("c1", [("alpha", "whole", ""), ("ghost", "whole", ""), ("floor", "whole", "the console")])],
    [("c1", [])],
])
def test_load_collection_reads_back_what_collect_wrote(tmp_path, caps):
    store = _packs(_store(tmp_path / "store", {"alpha": {}}), {"floor": {"page.html": "<html/>\n"}})
    wrote = collector.collect(_order(caps), store, tmp_path / "ws")
    read = collector.load_collection(tmp_path / "ws")
    assert (read.pulled, read.packs, read.from_scratch) == (wrote.pulled, wrote.packs, wrote.from_scratch)


@pytest.mark.parametrize("body, reason", [(None, "cannot be read"), ("{bad", "cannot be read"), ("[1]", "not a JSON object")])
def test_load_collection_refuses_a_missing_or_bad_file(tmp_path, body, reason):
    if body is not None:
        path = tmp_path / collector.COLLECTION_RELPATH
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    with pytest.raises(collector.CollectError, match=reason):
        collector.load_collection(tmp_path)

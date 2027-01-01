"""Order 1 / PR C: the Collector refuses a Store block whose ``block.json``
carries no ``digests`` map, or an empty one, with the block id named, before
anything is hashed or copied. A block with a valid ``digests`` map still goes
through and is pulled as before.
"""

from __future__ import annotations

import hashlib
import json

import pytest

import app.factory.flow.collector as collector
from app.factory.flow.architect_order import validate_order
from app.factory.flow.store import MANIFEST, REGISTRY
from tests.factory.flow.store_certificates import certify

BODY = "A = 1\n"
DIGESTS = {MANIFEST: "0" * 64, "block.py": hashlib.sha256(BODY.encode("utf-8")).hexdigest()}


def _store(root, blocks, body=BODY):
    """blocks: block id -> its manifest fields (``id``/``description`` added)."""
    for bid, fields in blocks.items():
        folder = root / REGISTRY / bid
        folder.mkdir(parents=True)
        manifest = {"id": bid, "description": f"does {bid}", **fields}
        (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        certify(folder)
        (folder / "block.py").write_text(body, encoding="utf-8")
    return root


def _order(*block_ids):
    return validate_order({
        "level": "prototype",
        "product_name": "P",
        "capabilities": [{
            "id": "c1", "description": "d", "origin": "architect",
            "blocks": [{"block_id": bid, "usage": "whole", "suggestion": ""} for bid in block_ids],
        }],
    })


@pytest.mark.parametrize("fields", [
    {},               # no digests key at all
    {"digests": {}},  # an empty digests map
])
def test_a_block_without_non_empty_digests_is_refused_by_id_and_nothing_is_copied(tmp_path, fields):
    store = _store(tmp_path / "store", {"alpha": fields})
    ws = tmp_path / "ws"
    with pytest.raises(collector.CollectError, match="alpha") as err:
        collector.collect(_order("alpha"), store, ws)
    assert "digests" in str(err.value)
    assert not (ws / collector.VENDOR_RELPATH / "alpha").exists()
    assert not (ws / collector.COLLECTION_RELPATH).exists()


@pytest.mark.parametrize("fields", [{}, {"digests": {}}])
def test_the_refusal_happens_at_the_entry_before_a_valid_block_is_copied(tmp_path, fields):
    """The guard runs on the Store read at the Collector's entry: a legacy
    block it holds is named and refused even when a valid block is listed
    first, so nothing at all has been hashed or copied."""
    store = _store(tmp_path / "store", {"good": {"digests": DIGESTS}, "legacy": fields})
    ws = tmp_path / "ws"
    with pytest.raises(collector.CollectError, match="legacy"):
        collector.collect(_order("good", "legacy"), store, ws)
    assert not (ws / collector.VENDOR_RELPATH / "good").exists()
    assert not (ws / collector.VENDOR_RELPATH / "legacy").exists()
    assert not (ws / collector.COLLECTION_RELPATH).exists()


def test_the_offending_ids_are_all_named(tmp_path):
    store = _store(tmp_path / "store", {
        "missing_one": {}, "empty_one": {"digests": {}}, "good": {"digests": DIGESTS},
    })
    with pytest.raises(collector.CollectError) as err:
        collector.collect(_order("good", "missing_one", "empty_one"), store, tmp_path / "ws")
    for bid in ("missing_one", "empty_one"):
        assert bid in str(err.value)
    assert "good" not in str(err.value).split("have missing")[0]


@pytest.mark.parametrize("body", [BODY, "B = 2\n"])
def test_a_block_with_a_valid_digests_map_is_hashed_and_copied(tmp_path, body):
    digests = {MANIFEST: "0" * 64, "block.py": hashlib.sha256(body.encode("utf-8")).hexdigest()}
    store = _store(tmp_path / "store", {"alpha": {"digests": digests}}, body=body)
    ws = tmp_path / "ws"
    got = collector.collect(_order("alpha"), store, ws)
    dest = ws / collector.VENDOR_RELPATH / "alpha"
    assert (dest / "block.py").read_text(encoding="utf-8") == body
    assert got.pulled["alpha"]["sha256"] == collector.tree_sha256(store / REGISTRY / "alpha")
    assert got.pulled["alpha"]["block"]["digests"] == digests

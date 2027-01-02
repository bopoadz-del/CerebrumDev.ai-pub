"""Step 3 and the Store's own word about a block. A block whose card says it is not a part
the Factory attaches is not offered to the Architect and not copied: it goes on the Build
from Scratch list with the card's reason. What the certificate says of a block (a verdict,
a level) keeps no block out; the limits it states go to the Writer with the block."""

from __future__ import annotations

import hashlib
import json

import pytest

import app.factory.flow.collector as collector
from app.factory.flow import levels
from app.factory.flow.architect_order import validate_order
from app.factory.flow.brief_compiler import STATED_LIMITS, pulled_line, scratch_lines
from app.factory.flow.store import CERTIFICATE, MANIFEST, REGISTRY, block_lines, not_for_the_factory, stated_limits

BODY = "def run(rows):\n    return rows\n"
LEVELS = levels.level_ids()


def _store(root, block_id, certificate=None, card=None):
    folder = root / REGISTRY / block_id
    folder.mkdir(parents=True)
    manifest = {"id": block_id, "description": f"does {block_id}", **(card or {}),
                "digests": {MANIFEST: "0" * 64, "block.py": hashlib.sha256(BODY.encode("utf-8")).hexdigest()}}
    (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "block.py").write_text(BODY, encoding="utf-8")
    if certificate is not None:
        (folder / CERTIFICATE).write_text(certificate if isinstance(certificate, str) else json.dumps(certificate), encoding="utf-8")
    return root


def _order(block_id, level):
    return validate_order({"level": level, "product_name": "P", "capabilities": [
        {"id": "c1", "description": "d", "origin": "architect", "blocks": [{"block_id": block_id, "usage": "whole", "suggestion": ""}]}]})


@pytest.mark.parametrize("block_id, card, level, why", [
    ("order_book", {"factory_attach": {"cleared": False, "reason": "serves its own  surface"}}, LEVELS[0],
     "its card says it is not a part the Factory attaches: serves its own surface"),
    ("loan_desk", {"factory_attach": {"cleared": False}}, LEVELS[-1], "its card says it is not a part the Factory attaches: (not declared)"),
], ids=["with_a_reason", "no_reason"])
def test_a_block_its_card_keeps_from_the_factory_is_not_offered_and_not_taken_and_its_reason_is_told(tmp_path, block_id, card, level, why):
    store, ws = _store(tmp_path / "store", block_id, {"verdict": "pass", "level": LEVELS[-1]}, card), tmp_path / "ws"
    order = _order(block_id, level)
    # The Architect is not offered it.
    assert block_lines(store) == []
    # Named all the same, it is not copied, and everything that lists it says why.
    collection = collector.collect(order, store, ws)
    assert collection.pulled == {} and collection.from_scratch == [block_id] and collection.not_taken == {block_id: why}
    assert not (ws / collector.VENDOR_RELPATH / block_id).exists()
    assert collection.manifest_lines() == [f"Block: {block_id}. Usage: whole. Suggestion: (none given) "
                                           f"(In the Store, not taken: {why}. It is on the Build from Scratch list.)"]
    assert scratch_lines(order, collection) == [f"Scratch: {block_id}. Capability: c1. Reason: the Store holds {block_id}, and it was not taken: {why}."]
    # Written down, the reason is read back with the list.
    assert collector.load_collection(ws).not_taken == {block_id: why}


@pytest.mark.parametrize("block_id, certificate, card, level", [
    ("order_book", None, None, LEVELS[-1]),
    ("loan_desk", "{ not json", None, LEVELS[0]),
    ("order_book", {"verdict": "fail"}, None, LEVELS[-1]),
    ("loan_desk", {"verdict": "not_run", "level": LEVELS[0]}, None, LEVELS[-1]),
    ("order_book", {"verdict": "pass_with_limits", "level": LEVELS[0]}, None, LEVELS[-1]),
    ("loan_desk", {"verdict": "pass", "level": LEVELS[-1]}, {"factory_attach": {"cleared": True}}, LEVELS[0]),
    ("order_book", {"verdict": "pass", "level": LEVELS[-1]}, {"factory_attach": "no"}, LEVELS[0]),
], ids=["no_certificate", "unreadable", "failed", "not_run", "a_level_below_the_orders", "cleared", "no_word_on_its_card"])
def test_what_a_certificate_says_keeps_no_block_out(tmp_path, block_id, certificate, card, level):
    store, ws = _store(tmp_path / "store", block_id, certificate, card), tmp_path / "ws"
    assert not_for_the_factory(json.loads((store / REGISTRY / block_id / MANIFEST).read_text(encoding="utf-8"))) == ""
    assert len(block_lines(store)) == 1 and block_lines(store)[0].startswith(f"- {block_id}: ")
    collection = collector.collect(_order(block_id, level), store, ws)
    assert list(collection.pulled) == [block_id] and collection.from_scratch == [] and collection.not_taken == {}
    assert (ws / collector.VENDOR_RELPATH / block_id / "block.py").read_text(encoding="utf-8") == BODY
    assert collection.manifest_lines() == [f"Block: {block_id}. Usage: whole. Suggestion: (none given)"]


@pytest.mark.parametrize("block_id, certificate, limits", [
    ("order_book", {"verdict": "pass_with_limits", "level": LEVELS[0], "limits": ["one shop  at a time", "", "no refunds"]}, ["one shop at a time", "no refunds"]),
    ("loan_desk", {"verdict": "fail", "limits": "shown with a stand-in for the desk"}, ["shown with a stand-in for the desk"]),
    ("order_book", {"verdict": "pass", "level": LEVELS[-1], "limits": []}, []),
    ("loan_desk", {"verdict": "pass", "limits": {"a": 1}}, []),
    ("order_book", "[1, 2]", []),
    ("loan_desk", None, []),
], ids=["a_list", "one_text", "none_stated", "not_a_list", "not_an_object", "no_certificate"])
def test_the_writer_is_told_the_limits_the_store_states_for_a_block_he_got(tmp_path, block_id, certificate, limits):
    store, ws = _store(tmp_path / "store", block_id, certificate), tmp_path / "ws"
    assert stated_limits(store / REGISTRY / block_id) == limits
    collector.collect(_order(block_id, LEVELS[0]), store, ws)
    entry = collector.load_collection(ws).pulled[block_id]
    assert entry["limits"] == limits
    line = pulled_line(block_id, entry)
    if limits:
        assert f" | {STATED_LIMITS}: {'; '.join(limits)} | " in line
    else:
        assert STATED_LIMITS not in line
    # The Architect's line is the block's card alone.
    assert STATED_LIMITS not in block_lines(store)[0]


@pytest.mark.parametrize("block_id, level", [("order_book", LEVELS[0]), ("loan_desk", LEVELS[-1])], ids=["order_book", "loan_desk"])
def test_a_collection_written_before_this_still_loads_and_its_line_is_as_it_was(tmp_path, block_id, level):
    store, ws = _store(tmp_path / "store", block_id, {"verdict": "pass", "limits": ["one shop at a time"]}), tmp_path / "ws"
    collector.collect(_order(block_id, level), store, ws)
    path = ws / collector.COLLECTION_RELPATH
    now = json.loads(path.read_text(encoding="utf-8"))
    then = {key: value for key, value in now.items() if key != "not_taken"}
    then["pulled"] = {name: {key: value for key, value in entry.items() if key != "limits"} for name, entry in now["pulled"].items()}
    assert then != now
    path.write_text(json.dumps(then), encoding="utf-8")
    loaded = collector.load_collection(ws)
    assert loaded.not_taken == {} and list(loaded.pulled) == [block_id] and loaded.manifest_lines() == [f"Block: {block_id}. Usage: whole. Suggestion: (none given)"]
    assert STATED_LIMITS not in pulled_line(block_id, loaded.pulled[block_id])

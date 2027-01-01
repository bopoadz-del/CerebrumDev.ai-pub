"""Step 3 takes a Store block by its certificate: a block the Store did not pass, whose card
keeps it from the Factory, or whose certificate is for a level below the order's, is not
copied and goes on the Build from Scratch list with the reason. The Architect's line and the
Writer's line say what the certificate says."""

from __future__ import annotations

import hashlib
import json

import pytest

import app.factory.flow.collector as collector
from app.factory.flow import levels
from app.factory.flow.architect_order import validate_order
from app.factory.flow.brief_compiler import pulled_line, scratch_lines
from app.factory.flow.store import CERTIFICATE, MANIFEST, REGISTRY, block_lines
from tests.factory.flow.store_certificates import passed

BODY = "def run(rows):\n    return rows\n"
LEVELS = levels.level_ids()


def _store(root, block_id, certificate, card=None):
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


REFUSED = [
    ("order_book", None, None, LEVELS[0], "it has no certificate.json: the Store has not said it passed it"),
    ("loan_desk", "{ not json", None, LEVELS[0], "it has no certificate.json: the Store has not said it passed it"),
    ("order_book", passed(verdict="fail"), None, LEVELS[0], "its certificate's verdict is fail, not pass or pass_with_limits"),
    ("loan_desk", passed(verdict=""), None, LEVELS[0], "its certificate's verdict is (not declared), not pass or pass_with_limits"),
    ("order_book", passed(), {"factory_attach": {"cleared": False, "reason": "serves its own surface"}}, LEVELS[0],
     "its card says it is not cleared for the Factory: serves its own surface"),
    ("loan_desk", passed(), {"factory_attach": {"cleared": False}}, LEVELS[0], "its card says it is not cleared for the Factory: (not declared)"),
    ("order_book", passed(level=LEVELS[0]), None, LEVELS[1], f"its certificate is for the {LEVELS[0]} level, below this order's {LEVELS[1]}"),
    ("loan_desk", passed(level=LEVELS[1]), None, LEVELS[-1], f"its certificate is for the {LEVELS[1]} level, below this order's {LEVELS[-1]}"),
    ("order_book", passed(level="gold"), None, LEVELS[0], f"its certificate names no level of the Factory (gold), so it is not known to be for {LEVELS[0]}"),
]


@pytest.mark.parametrize("block_id, certificate, card, level, why", REFUSED,
                         ids=["no_certificate", "unreadable", "failed", "no_verdict", "not_cleared", "not_cleared_no_reason",
                              "below_by_one", "below_the_top", "unknown_level"])
def test_a_block_the_store_did_not_pass_for_this_level_is_not_taken_and_its_reason_is_told(tmp_path, block_id, certificate, card, level, why):
    store, ws = _store(tmp_path / "store", block_id, certificate, card), tmp_path / "ws"
    order = _order(block_id, level)
    collection = collector.collect(order, store, ws)
    assert collection.pulled == {} and collection.from_scratch == [block_id] and collection.not_taken == {block_id: why}
    assert not (ws / collector.VENDOR_RELPATH / block_id).exists()
    assert collection.manifest_lines() == [f"Block: {block_id}. Usage: whole. Suggestion: (none given) "
                                           f"(In the Store, not taken: {why}. It is on the Build from Scratch list.)"]
    assert scratch_lines(order, collection) == [f"Scratch: {block_id}. Capability: c1. Reason: the Store holds {block_id}, and it was not taken: {why}."]
    # Written down, the reason is read back with the list.
    assert collector.load_collection(ws).not_taken == {block_id: why}


@pytest.mark.parametrize("block_id, certificate, card, level", [
    ("order_book", passed(level=LEVELS[1]), None, LEVELS[1]),
    ("loan_desk", passed(verdict="pass_with_limits", level=LEVELS[-1], limits=["one shop at a time"]), None, LEVELS[0]),
    ("order_book", passed(), {"factory_attach": {"cleared": True}}, LEVELS[-1]),
], ids=["pass_at_its_level", "with_limits_above_it", "cleared"])
def test_a_passed_block_of_the_orders_level_or_above_is_pulled_as_before(tmp_path, block_id, certificate, card, level):
    store, ws = _store(tmp_path / "store", block_id, certificate, card), tmp_path / "ws"
    collection = collector.collect(_order(block_id, level), store, ws)
    assert list(collection.pulled) == [block_id] and collection.from_scratch == [] and collection.not_taken == {}
    assert (ws / collector.VENDOR_RELPATH / block_id / "block.py").read_text(encoding="utf-8") == BODY
    assert collection.pulled[block_id]["certificate"] == {"verdict": certificate["verdict"], "level": certificate["level"], "limits": certificate["limits"]}


@pytest.mark.parametrize("block_id, certificate, said", [
    ("order_book", passed(level=LEVELS[1]), f"certificate: pass at the {LEVELS[1]} level; limits: none stated"),
    ("loan_desk", passed(verdict="pass_with_limits", level=LEVELS[-1], limits=["one shop at a time", "no refunds"]),
     f"certificate: pass_with_limits at the {LEVELS[-1]} level; limits: one shop at a time; no refunds"),
    ("order_book", None, "certificate: none (no certificate.json)"),
], ids=["pass", "with_limits", "none"])
def test_the_architects_line_and_the_writers_line_say_what_the_certificate_says(tmp_path, block_id, certificate, said):
    store, ws = _store(tmp_path / "store", block_id, certificate), tmp_path / "ws"
    (line,) = block_lines(store)
    assert line.endswith(f" | {said}")
    collection = collector.collect(_order(block_id, LEVELS[0]), store, ws)
    if certificate is None:
        assert collection.pulled == {}
        return
    assert f" | {said} | " in pulled_line(block_id, collector.load_collection(ws).pulled[block_id])

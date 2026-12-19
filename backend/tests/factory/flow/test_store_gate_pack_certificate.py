"""The Store gate certifies a pulled pack like a pulled block (Advisor order,
19 Dec 2026).

Before the fix, a pulled pack's hash was recorded in BLOCKS_COLLECTED.json but
``certify_blocks`` only walked ``pulled``: the vendored pack under
``vendor/packs/<id>/`` was never checked against the Store. Now a pack joins the
same ``fetched`` list the certificate checks, compared file by file (a pack
declares no digests, so the pack copy's kept files are the Store side).

Each value case runs on two different packs (CI-M-b). The pack ids are
arbitrary: no rule knows a pack's name.
"""

from __future__ import annotations

import hashlib
import json

import pytest

import app.factory.flow.collector as collector
import app.factory.flow.store_gate as store_gate
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability
from app.factory.flow.store import MANIFEST, PACK_MANIFEST, PACKS, REGISTRY
from app.factory.flow.store_gate import FAILED, PASSED, certify_blocks, check_block_certificate
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, WorkPlan, write_plan

BUILD = "b" * 32
PAIRS = [("alpha", "console_floor"), ("beta", "side_rail")]


def _store(root, block_id, pack_id, pack_files):
    body = f"V = '{block_id}'\n"
    folder = root / REGISTRY / block_id
    folder.mkdir(parents=True)
    digests = {MANIFEST: "0" * 64, "block.py": hashlib.sha256(body.encode("utf-8")).hexdigest()}
    (folder / MANIFEST).write_text(json.dumps({"id": block_id, "description": "d", "digests": digests}), encoding="utf-8")
    (folder / "block.py").write_text(body, encoding="utf-8")
    pack = root / PACKS / pack_id
    pack.mkdir(parents=True)
    (pack / PACK_MANIFEST).write_text(json.dumps({"id": pack_id, "name": f"the {pack_id}"}), encoding="utf-8")
    for name, text in pack_files.items():
        (pack / name).write_text(text, encoding="utf-8")
    return root


def _order(block_id, pack_id):
    return ArchitectOrder(level="prototype", product_name="Neutral", capabilities=[
        OrderCapability(id="c1", description="d", requirements=["r"], origin="user",
                        blocks=[OrderBlock(block_id=block_id, usage="whole", suggestion="b"),
                                OrderBlock(block_id=pack_id, usage="whole", suggestion="p")])])


def _collected_product(tmp_path, block_id, pack_id, pack_files):
    """Step 3 for real, then a minimal approved plan on disk (no build-new
    block), so ``certify_blocks`` has both inputs it reads."""
    store = _store(tmp_path / "store", block_id, pack_id, pack_files)
    ws = tmp_path / "ws"
    order = _order(block_id, pack_id)
    collector.collect(order, store, ws)
    plan = WorkPlan(files=[PlannedFile(path="app.py", purpose="x")],
                    capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="a")])
    write_plan(ws, plan, order)
    return store, ws


PACK_FILES = {"run.py": "print(1)\n", "page.html": "<html/>\n"}


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_pristine_pack_is_in_the_certificate_and_passes(tmp_path, block_id, pack_id):
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    certificate = certify_blocks(ws, store, BUILD)
    pack_entry = next(e for e in certificate["fetched"] if e["block_id"] == pack_id)
    assert pack_entry["identical"] is True and pack_entry["differs"] == []
    assert pack_entry["recorded_sha256"] == collector.tree_sha256(store / PACKS / pack_id)
    assert check_block_certificate(certificate).state == PASSED


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_tampered_vendored_pack_fails_the_certificate(tmp_path, block_id, pack_id):
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    (ws / collector.PACKS_VENDOR_RELPATH / pack_id / "run.py").write_text("TAMPERED\n", encoding="utf-8")
    certificate = certify_blocks(ws, store, BUILD)
    pack_entry = next(e for e in certificate["fetched"] if e["block_id"] == pack_id)
    assert pack_entry["identical"] is False and "run.py: changed" in pack_entry["differs"]
    assert check_block_certificate(certificate).state == FAILED


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_missing_vendored_pack_folder_fails_the_certificate(tmp_path, block_id, pack_id):
    import shutil

    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    shutil.rmtree(ws / collector.PACKS_VENDOR_RELPATH / pack_id)
    certificate = certify_blocks(ws, store, BUILD)
    pack_entry = next(e for e in certificate["fetched"] if e["block_id"] == pack_id)
    assert pack_entry["identical"] is False
    assert any("folder missing" in d for d in pack_entry["differs"])
    assert check_block_certificate(certificate).state == FAILED

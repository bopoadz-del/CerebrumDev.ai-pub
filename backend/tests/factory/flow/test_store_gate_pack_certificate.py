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
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.store import MANIFEST, PACK_MANIFEST, PACKS, REGISTRY
from app.factory.flow.store_gate import _list_faults, FAILED, PASSED, StoreGateError, certify_blocks, check_block_certificate
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, WorkPlan, write_plan
from tests.factory.flow.store_certificates import certify

BUILD = "b" * 32
PAIRS = [("alpha", "console_floor"), ("beta", "side_rail")]


def _store(root, block_id, pack_id, pack_files):
    body = f"V = '{block_id}'\n"
    folder = root / REGISTRY / block_id
    folder.mkdir(parents=True)
    digests = {MANIFEST: "0" * 64, "block.py": hashlib.sha256(body.encode("utf-8")).hexdigest()}
    (folder / MANIFEST).write_text(json.dumps({"id": block_id, "description": "d", "digests": digests}), encoding="utf-8")
    certify(folder)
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
    return store, _collect(tmp_path / "ws", store, block_id, pack_id)


def _collect(ws, store, block_id, pack_id):
    order = _order(block_id, pack_id)
    collector.collect(order, store, ws)
    plan = WorkPlan(files=[PlannedFile(path="app.py", purpose="x")],
                    capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="a")])
    write_plan(ws, plan, order)
    write_order(ws, _order(block_id, pack_id))  # step 2 wrote it before step 3 collected
    return ws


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


def _entry(certificate, block_id):
    return next(e for e in certificate["fetched"] if e["block_id"] == block_id)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_bytecode_cache_the_build_left_in_a_pack_or_block_passes(tmp_path, block_id, pack_id):
    # Step 7 imports a module of the vendored copy; the interpreter writes a
    # cache beside it. The copy rule drops caches on the Store side, so the
    # fetched side drops them too: an untouched pack and block still certify.
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    for folder in (ws / collector.PACKS_VENDOR_RELPATH / pack_id, ws / collector.VENDOR_RELPATH / block_id):
        cache = folder / "__pycache__"
        cache.mkdir()
        (cache / f"{folder.name}.cpython-311.pyc").write_bytes(b"\x00cache")
    certificate = certify_blocks(ws, store, BUILD)
    assert _entry(certificate, pack_id)["differs"] == []
    assert _entry(certificate, block_id)["differs"] == []
    assert check_block_certificate(certificate).state == PASSED


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_file_added_inside_a_pack_still_fails_beside_a_cache(tmp_path, block_id, pack_id):
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    folder = ws / collector.PACKS_VENDOR_RELPATH / pack_id
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "run.cpython-311.pyc").write_bytes(b"\x00cache")
    (folder / f"added_{pack_id}.py").write_text("X = 1\n", encoding="utf-8")
    certificate = certify_blocks(ws, store, BUILD)
    assert _entry(certificate, pack_id)["differs"] == [f"added_{pack_id}.py: extra"]
    assert check_block_certificate(certificate).state == FAILED


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_pulled_pack_the_store_no_longer_holds_is_refused_by_name(tmp_path, block_id, pack_id):
    import shutil

    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    shutil.rmtree(store / PACKS / pack_id)
    with pytest.raises(StoreGateError) as err:
        certify_blocks(ws, store, BUILD)
    assert f"pack {pack_id} was pulled but the Store has no such pack" in str(err.value)


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_packs_entry_that_is_not_an_object_is_refused(tmp_path, block_id, pack_id):
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    path = ws / collector.COLLECTION_RELPATH
    data = json.loads(path.read_text(encoding="utf-8"))
    data["packs"] = [pack_id]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StoreGateError) as err:
        certify_blocks(ws, store, BUILD)
    assert "packs that is not an object" in str(err.value)


# ---- the Store moves on while a build runs ----------------------------------


def _signed_store(root, block_id, pack_id, body, pack_files):
    """A Store with a publisher's key: the block is signed as the Store signs."""
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from app.factory.flow.store_signature import _canonical

    store = _store(root, block_id, pack_id, pack_files)
    folder = store / REGISTRY / block_id
    (folder / "block.py").write_text(body, encoding="utf-8")
    key = Ed25519PrivateKey.from_private_bytes(b"7" * 32)
    card = {"id": block_id, "description": "d", "publisher_id": "house"}
    card["digests"] = {"block.py": hashlib.sha256(body.encode("utf-8")).hexdigest(), MANIFEST: hashlib.sha256(_canonical(card)).hexdigest()}
    card["signature"] = base64.b64encode(key.sign(_canonical({"publisher_id": "house", "digests": card["digests"]}))).decode()
    (folder / MANIFEST).write_text(json.dumps(card), encoding="utf-8")
    public = base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    (store / "data").mkdir(exist_ok=True)
    (store / "data" / "publishers.json").write_text(json.dumps({"publishers": [{"publisher_id": "house", "public_key": public}]}), encoding="utf-8")
    return store


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_copy_of_an_earlier_day_is_the_stores_own_until_somebody_touches_it(tmp_path, block_id, pack_id):
    """The Factory moved to a new Store while the owner's build ran (24 December): every block
    changed since then would have ended the finished product as not ready, for good."""
    then = _signed_store(tmp_path / "then", block_id, pack_id, "V = 1\n", PACK_FILES)
    now = _signed_store(tmp_path / "now", block_id, pack_id, "V = 2\n", {**PACK_FILES, "run.py": "print(2)\n"})
    ws, qa = _collect(tmp_path / "ws", then, block_id, pack_id), tmp_path / "qa"
    collector.seal_collection(ws, qa)
    sealed = collector.load_seal(qa)

    certificate = certify_blocks(ws, now, BUILD, sealed)
    assert check_block_certificate(certificate).state == PASSED
    assert {e["block_id"]: e.get("of_another_day") for e in certificate["fetched"]} == {
        block_id: "as step 3 copied it", pack_id: "as step 3 copied it", "vendor/store": None}  # compared with step 3's list alone
    assert next(e for e in certify_blocks(ws, now, BUILD)["fetched"] if e["block_id"] == block_id)["of_another_day"] == "an earlier version, as the Store signed it"

    for touched, text in ((collector.VENDOR_RELPATH / block_id / "block.py", "V = 3\n"), (collector.VENDOR_RELPATH / block_id / "more.py", "x"),
                          (collector.PACKS_VENDOR_RELPATH / pack_id / "run.py", "print(3)\n")):
        before = (ws / touched).read_text(encoding="utf-8") if (ws / touched).exists() else None
        (ws / touched).write_text(text, encoding="utf-8")
        assert check_block_certificate(certify_blocks(ws, now, BUILD, sealed)).state == FAILED, touched
        (ws / touched).unlink() if before is None else (ws / touched).write_text(before, encoding="utf-8")


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_certificate_given_or_taken_since_changes_nothing(tmp_path, block_id, pack_id):
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    (store / PACKS / pack_id / "certificate.json").write_text("{}", encoding="utf-8")
    certificate = certify_blocks(ws, store, BUILD)
    assert check_block_certificate(certificate).state == PASSED
    (ws / collector.PACKS_VENDOR_RELPATH / pack_id / "run.py").write_text("TAMPERED\n", encoding="utf-8")
    assert check_block_certificate(certify_blocks(ws, store, BUILD)).state == FAILED


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_a_signed_copy_of_a_block_the_store_has_retired_is_still_its_own(tmp_path, block_id, pack_id):
    import shutil

    store = _signed_store(tmp_path / "store", block_id, pack_id, "V = 1\n", PACK_FILES)
    ws = _collect(tmp_path / "ws", store, block_id, pack_id)
    shutil.rmtree(store / REGISTRY / block_id)
    assert check_block_certificate(certify_blocks(ws, store, BUILD)).state == PASSED


@pytest.mark.parametrize("with_seal", [True, False])
@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_nothing_gets_round_the_gate_by_what_stands_in_the_product(tmp_path, block_id, pack_id, with_seal):
    """Found in the grade: the list and the cards stand where a pass of the Writer that never
    ended may have left them changed."""
    import shutil

    store = _signed_store(tmp_path / "store", block_id, pack_id, "V = 1\n", PACK_FILES)
    other = _signed_store(tmp_path / "other", "stranger", "odd_pack", "V = 9\n", PACK_FILES)
    shutil.copytree(other / REGISTRY / "stranger", store / REGISTRY / "stranger")
    ws, qa = _collect(tmp_path / "ws", store, block_id, pack_id), tmp_path / "qa"
    collector.seal_collection(ws, qa)
    seal = collector.load_seal(qa) if with_seal else None
    gate = lambda: check_block_certificate(certify_blocks(ws, store, BUILD, seal)).state
    assert gate() == PASSED
    listed = ws / collector.COLLECTION_RELPATH
    whole = listed.read_text(encoding="utf-8")

    for kind, name in (("pulled", block_id), ("packs", pack_id)):  # taken off the list, nobody would compare it
        data = json.loads(whole)
        del data[kind][name]
        listed.write_text(json.dumps(data), encoding="utf-8")
        assert gate() == FAILED, name
    listed.write_text(whole + " ", encoding="utf-8")  # every name is there, and it is still not what step 3 wrote
    assert gate() == (FAILED if with_seal else PASSED)
    listed.write_text(whole, encoding="utf-8")

    genuine = store / REGISTRY / "stranger"  # another block's own files, signed, in this one's place
    for place in (ws / collector.VENDOR_RELPATH / block_id, ws / collector.PACKS_VENDOR_RELPATH / pack_id):
        kept = tmp_path / "kept"
        shutil.move(place, kept)
        shutil.copytree(genuine, place)
        assert gate() == FAILED, place
        shutil.rmtree(place)
        shutil.move(kept, place)

    verdict = ws / collector.PACKS_VENDOR_RELPATH / pack_id / "certificate.json"  # a verdict the Store never gave
    verdict.write_text('{"verdict": "pass"}', encoding="utf-8")
    assert gate() == FAILED
    verdict.unlink()
    assert gate() == PASSED


@pytest.mark.parametrize("block_id, pack_id", PAIRS)
def test_without_a_seal_an_honest_product_is_not_stopped(tmp_path, block_id, pack_id):
    """A build whose step 3 is older than the seal: the Writer's own folder and a cache stand
    beside the copies, and the Store has since got a block the product had to build."""
    store, ws = _collected_product(tmp_path, block_id, pack_id, PACK_FILES)
    for own in ("my_helpers", "__pycache__"):
        (ws / collector.VENDOR_RELPATH / own).mkdir()
        (ws / collector.VENDOR_RELPATH / own / "own.py").write_text("V = 1\n", encoding="utf-8")
    order = _order(block_id, pack_id)
    order.capabilities[0].blocks.append(OrderBlock(block_id="newcomer", usage="whole", suggestion="s"))
    write_order(ws, order)
    listed = ws / collector.COLLECTION_RELPATH
    data = json.loads(listed.read_text(encoding="utf-8"))
    listed.write_text(json.dumps({**data, "from_scratch": ["newcomer"]}), encoding="utf-8")
    collection = {**data, "from_scratch": ["newcomer"]}
    has = {block_id: None, "newcomer": None}
    assert _list_faults(ws, collection, has, {pack_id: None}, None) == []
    assert len(_list_faults(ws, data, has, {pack_id: None}, None)) == 1


@pytest.mark.parametrize("text", ["{", "[]"])
def test_a_seal_that_cannot_be_read_lets_nothing_pass(tmp_path, text):
    (tmp_path / collector.SEAL).write_text(text, encoding="utf-8")
    with pytest.raises(collector.CollectError):
        collector.load_seal(tmp_path)


def test_a_build_from_before_the_seal_has_none_and_that_is_no_error(tmp_path):
    assert collector.load_seal(tmp_path) is None

"""The Store this Factory is pinned to, whole, through the code of steps 2, 3 and 9:
every block and pack is offered with what it is for, copied, and passes the gate, and
every block runs from its copy in a product that has a package ``app`` of its own.
A block whose own card says it is not a part the Factory attaches is the one exception:
it is not offered and not copied, and the reason its card gives is told.

A block whose third-party package is not installed here cannot load; then its line must
name that package, which is what the Writer goes by."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.brief_compiler import pulled_line
from app.factory.flow.collector import collect, load_seal, seal_collection
from app.factory.flow.store import NOT_DECLARED, block_lines, not_for_the_factory, read_blocks, read_packs
from app.factory.flow.store_gate import PASSED, certify_blocks, check_block_certificate
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, WorkPlan, write_plan
from tests.factory.blocks_root import real_blocks_root


@pytest.fixture(scope="module")
def store():
    root = real_blocks_root()
    if root is None:
        pytest.fail("no Store checkout: set CEREBRUM_BLOCKS_ROOT")
    return root


@pytest.mark.parametrize("read, marked", [(read_blocks, False), (read_packs, True)])
def test_every_line_the_architect_reads_says_what_it_is_for(store, read, marked):
    lines = [line for line in block_lines(store) if (" (pack): " in line.split(" for: ")[0]) is marked]
    kept_out = [] if marked else _kept_out(store)
    assert len(lines) == len(read(store)) - len(kept_out) > 0
    assert [line for line in lines if f"for: {NOT_DECLARED}" in line] == []
    # What its own card keeps from the Factory is not offered to the Architect.
    assert [name for name in kept_out if any(line.startswith(f"- {name}: ") for line in lines)] == []


def _kept_out(store):
    """The Store's blocks whose own card says they are not a part the Factory attaches."""
    return sorted(name for name, (_, manifest) in read_blocks(store).items() if not_for_the_factory(manifest))


def _order(ids):
    return ArchitectOrder(level="prototype", product_name="Neutral", capabilities=[
        OrderCapability(id="c1", description="d", requirements=["r"], origin="user",
                        blocks=[OrderBlock(block_id=i, usage="whole", suggestion="s") for i in ids])])


@pytest.mark.parametrize("kind, read", [("pulled", read_blocks), ("packs", read_packs)])
def test_everything_the_store_holds_is_copied_and_passes_the_gate(store, tmp_path, kind, read):
    ids = sorted(read(store))
    order = _order(ids)
    product, qa = tmp_path / "product", tmp_path / "qa"
    collection = collect(order, store, product)
    kept_out = _kept_out(store) if kind == "pulled" else []
    assert sorted(getattr(collection, kind)) == [name for name in ids if name not in kept_out]
    # Only what its own card keeps from the Factory is not copied, and each says why.
    assert sorted(collection.from_scratch) == kept_out == sorted(collection.not_taken) and all(collection.not_taken.values())
    seal_collection(product, qa)
    write_plan(product, WorkPlan(files=[PlannedFile(path="app.py", purpose="x")],
                                 capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="a")]), order)
    write_order(product, order)
    for seal in (None, load_seal(qa)):
        certificate = certify_blocks(product, store, "b" * 32, seal)
        assert [e["block_id"] for e in certificate["fetched"] if not e["identical"]] == []
        assert check_block_certificate(certificate).state == PASSED


def _run(product, code, data):
    """*code* in a process of the product's own, with nothing of the Factory or the Store on its path."""
    (product / "app" / "core").mkdir(parents=True, exist_ok=True)
    (product / "app" / "__init__.py").write_text("NAME = 'mine'\n")
    (product / "app" / "core" / "__init__.py").write_text("")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "CEREBRUM_BLOCKS_ROOT", "CEREBRUM_BLOCKS_PATH")}
    done = subprocess.run([sys.executable, "-c", code], cwd=product, capture_output=True, text=True, timeout=600,
                          env={**env, "DATA_DIR": str(data), "PYTHONIOENCODING": "utf-8"}, encoding="utf-8")
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.splitlines()[-1])


LOAD = """
import json, pathlib, sys
import app, app.core
from factory_stamped.store_blocks import load
from cerebrum_store.app import blocks
mine, got = {n: m for n, m in sys.modules.items() if n.split(".")[0] == "app"}, {}
for folder in sorted(pathlib.Path("vendor/blocks").iterdir()):
    try:
        module = load(folder.name)
        if "get_block(" in pathlib.Path(module.__file__).read_text(encoding="utf-8"):
            blocks.BLOCK_REGISTRY[folder.name]
        got[folder.name] = "loads" if callable(module.run) else "has no run"
    except ModuleNotFoundError as exc:
        got[folder.name] = "lacks " + exc.name
assert {n: m for n, m in sys.modules.items() if n.split(".")[0] in ("app", "block_registry")} == mine
print(json.dumps(got))
"""
UNLIKE = ["audit", "construction_v2", "cpm_engine", "payment_escrow", "ppm_licensing_resolver", "program_engine", "traffic_manager"]


@pytest.mark.parametrize("ids", [None, UNLIKE], ids=["every block", "a few unlike ones"])
def test_every_block_loads_from_its_copy_beside_a_product_called_app(store, tmp_path, ids):
    product = tmp_path / "product"
    pulled = collect(_order(ids or sorted(read_blocks(store))), store, product).pulled
    assert [block_id for block_id, entry in pulled.items() if entry["unread"] or entry["notes"]] == []
    got = _run(product, LOAD, tmp_path / "data")
    assert sorted(got) == sorted(pulled) and "loads" in got.values()
    lines = {block_id: pulled_line(block_id, entry).split(" | ", 5)[-1].lower() for block_id, entry in pulled.items()}
    unsaid = {b: said for b, said in got.items() if said != "loads" and said.removeprefix("lacks ").split(".")[0].lower() not in lines[b]}
    assert unsaid == {}


WORK = """
import asyncio, concurrent.futures, json, os
from factory_stamped.store_blocks import load, run
AMOUNTS, RATE, WAY = CASE
def deal(n):
    run("offer_bidding", operation="place", input={"task_id": f"t{n}", "provider_id": "p", "amount": AMOUNTS[n], "currency": "AED"})
    taken = run("offer_bidding", operation="accept", input={"offer_id": f"t{n}:p", "customer_id": "c"})
    held = run("payment_escrow", operation="hold", input={"payment_id": f"t{n}", "amount": AMOUNTS[n]}, platform_fee_rate=RATE, currency="AED")
    return [taken["state"], held["state"], held["platform_fee"], held["provider_net"]]
async def served():
    return await asyncio.gather(*(asyncio.to_thread(deal, n) for n in range(len(AMOUNTS))))
if WAY == "threads":
    with concurrent.futures.ThreadPoolExecutor(2) as pool: got = list(pool.map(deal, range(len(AMOUNTS))))
else:
    got = asyncio.run(served())
book = load("audit").Trail("sqlite:///" + os.environ["DATA_DIR"] + "/app.db", folder=os.environ["DATA_DIR"] + "/waiting")
for n, one in enumerate(got): book.record("c1", "u1", "escrow.hold", resource_id=f"t{n}", details={"net": one[3]})
try: run("payment_escrow", operation="hold", input={"payment_id": "bad", "amount": "ten"}, platform_fee_rate=RATE, currency="AED")
except RuntimeError as exc: got.append(str(exc))
print(json.dumps(got))
"""
LATER = """
import json, os
from factory_stamped.store_blocks import load, run
book = load("audit").Trail("sqlite:///" + os.environ["DATA_DIR"] + "/app.db", folder=os.environ["DATA_DIR"] + "/waiting")
nets = {e["resource_id"]: e["details"]["net"] for e in book.read("c1")["events"]}
print(json.dumps([book.verify("c1")["verified"], {n: [net, run("payment_escrow", operation="release", input={"payment_id": n}, release_id="r")["provider_net"]]
                                                   for n, net in nets.items()}]))
"""


@pytest.mark.parametrize("amounts, rate, way, held", [
    (["120.00", "80.00"], 0.1, "threads", [["12.00", "108.00"], ["8.00", "72.00"]]),
    (["200.00", "10.00", "99.99"], 0.25, "a server's loop", [["50.00", "150.00"], ["2.50", "7.50"], ["25.00", "74.99"]]),
])
def test_blocks_hand_on_real_work_and_the_next_process_goes_on_with_it(store, tmp_path, amounts, rate, way, held):
    product, data = tmp_path / "product", tmp_path / "data"
    collect(_order(["offer_bidding", "payment_escrow", "audit"]), store, product)
    data.mkdir()
    seal_collection(product, tmp_path / "qa")
    got = _run(product, WORK.replace("CASE", repr((amounts, rate, way))), data)
    assert got == [*(["accepted", "held", *one] for one in held), "amount must be a number, not 'ten'"]
    assert _run(product, LATER, data) == [True, {f"t{n}": [net, net] for n, (_, net) in enumerate(held)}]
    # what ran left the Store's files as they were; one that is changed is caught
    write_plan(product, WorkPlan(files=[PlannedFile(path="app.py", purpose="x")],
                                 capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="a")]), _order(["audit"]))
    seal = load_seal(tmp_path / "qa")
    assert check_block_certificate(certify_blocks(product, store, "b" * 32, seal)).reasons == []
    shared = product / "vendor" / "store" / "app" / "core" / "kept.py"
    shared.write_bytes(shared.read_bytes() + b"\n")
    assert check_block_certificate(certify_blocks(product, store, "b" * 32, seal)).reasons == [
        "fetched block vendor/store differs from the Store: app/core/kept.py: changed"]

"""The Store this Factory is pinned to, whole, through the code of steps 2, 3 and 9:
every block and pack is offered with what it is for, copied, and passes the gate."""

from __future__ import annotations

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.collector import collect, load_seal, seal_collection
from app.factory.flow.store import NOT_DECLARED, block_lines, read_blocks, read_packs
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
    assert len(lines) == len(read(store)) > 0
    assert [line for line in lines if f"for: {NOT_DECLARED}" in line] == []


@pytest.mark.parametrize("kind, read", [("pulled", read_blocks), ("packs", read_packs)])
def test_everything_the_store_holds_is_copied_and_passes_the_gate(store, tmp_path, kind, read):
    ids = sorted(read(store))
    order = ArchitectOrder(level="prototype", product_name="Neutral", capabilities=[
        OrderCapability(id="c1", description="d", requirements=["r"], origin="user",
                        blocks=[OrderBlock(block_id=i, usage="whole", suggestion="s") for i in ids])])
    product, qa = tmp_path / "product", tmp_path / "qa"
    collection = collect(order, store, product)
    assert sorted(getattr(collection, kind)) == ids and collection.from_scratch == []
    seal_collection(product, qa)
    write_plan(product, WorkPlan(files=[PlannedFile(path="app.py", purpose="x")],
                                 capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="a")]), order)
    write_order(product, order)
    for seal in (None, load_seal(qa)):
        certificate = certify_blocks(product, store, "b" * 32, seal)
        assert [e["block_id"] for e in certificate["fetched"] if not e["identical"]] == []
        assert check_block_certificate(certificate).state == PASSED

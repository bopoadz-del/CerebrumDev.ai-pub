"""The finished platform of the new engine, from the run record to the zip.

The live server listed no download for a store-green run, so a finished build
stayed on the server's disk. Here a real product folder (a real order, plan and
run record, with the coder's home, caches and the Factory's own records beside
the product) goes through ``GET /product/package``. Functions named here:
``flow_package.require_store_green``, ``flow_package.ships``,
``session_product._flow_package``, ``zip_generated_product``.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.auth import Principal, require_api_key
from app.factory import flow_package
from app.factory.flow import flow_run, work_plan
from app.factory.flow.architect_order import write_order
from app.routers import session_product
from tests.factory.flow import test_flow_run_step8_9 as step8_9

#: The Factory's records of the build, and what the coder and its tools leave.
NOT_THE_PRODUCT = (
    "docs/BUILD_BRIEF.md", "docs/FLOW_LEDGER.jsonl", "docs/PLAN_REVIEW.json", "docs/writer_prompt.txt",
    "docs/flow_stops/1.json", ".codewhale-home/.codewhale/sessions/s.json", ".codewhale/state/a.lock",
    ".pytest_cache/README.md", "app/__pycache__/main.cpython-311.pyc", "node_modules/x/index.js",
)
#: What the Writer built beside the planned files.
BUILT = ("README.md", ".github/workflows/ci.yml", "factory_stamped/constraints.txt", "vendor/blocks/b/block.py")


def _finished(tmp_path: Path, name: str, planned: tuple, outcome: str = "store_green") -> Path:
    root = tmp_path / "flow_ws"
    order = step8_9.order_for(product_name=name)
    write_order(root, order)
    work_plan.write_plan(root, step8_9.plan_for(extra_files=planned), order)
    for rel in ("server.py", *planned, *BUILT, *NOT_THE_PRODUCT):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel} of {name}\n", encoding="utf-8")
    flow_run.write_flow_run(root, {"build_id": "b" * 32, "outcome": outcome, "steps": [
        {"step": s, "status": st, "files": [{"file": "f", "sha256": "0" * 64}]} for s, st in ((2, "written"), (3, "written"))]})
    return root


def _client(monkeypatch, root, counted: list) -> TestClient:
    state = SimpleNamespace(product_design=SimpleNamespace(generation={"engine": "flow", "output_dir": str(root)}))
    monkeypatch.setattr(session_product, "_require_session", lambda sid, principal: state)
    monkeypatch.setattr(session_product, "_enforce_export_quota", counted.append)
    app = FastAPI()
    app.include_router(session_product.router, prefix="/v1/sessions")
    app.dependency_overrides[require_api_key] = lambda: Principal(kind="user", account_id="acct1")
    return TestClient(app)


@pytest.mark.parametrize(
    "name,planned,filename",
    [("Bakery Orders", ("app/main.py",), "bakery-orders.zip"), ("***", ("docs/GUIDE.md", "data/rates.json"), "platform.zip")],
)
def test_a_store_green_product_is_handed_over_whole_and_without_the_factorys_records(
    tmp_path, monkeypatch, name, planned, filename
):
    root = _finished(tmp_path, name, planned)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
    counted: list = []
    reply = _client(monkeypatch, root, counted).get("/v1/sessions/s1/product/package")
    assert reply.status_code == 200 and filename in reply.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        held = {n: archive.read(n).decode("utf-8") for n in archive.namelist()}
    # Every planned file ships, one under docs/ or data/ too; nothing of the
    # Factory's or the coder's does; the product folder is as it was.
    assert held == {rel: f"{rel} of {name}\n" for rel in ("server.py", *planned, *BUILT)}
    assert counted == ["acct1"]
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == before


@pytest.mark.parametrize("outcome", ["running", "held_qa", "not_ready"])
@pytest.mark.parametrize("query", ["", "?as_is=1"])
def test_a_run_that_is_not_store_green_is_never_handed_over_nor_counted(tmp_path, monkeypatch, outcome, query):
    """The old route judged by the old engine's ledger, which these builds do
    not have, so it would have served a held build."""
    root = _finished(tmp_path, "Bakery Orders", ("app/main.py",), outcome)
    counted: list = []
    reply = _client(monkeypatch, root, counted).get(f"/v1/sessions/s1/product/package{query}")
    assert reply.status_code == 409 and "has not passed all its steps" in reply.json()["detail"]
    assert counted == [] and not list(tmp_path.glob("*.zip"))
    with pytest.raises(flow_package.NotStoreGreen):
        flow_package.require_store_green(root)


@pytest.mark.parametrize("missing", ["", "gone"])
def test_a_product_that_is_not_on_disk_is_named_as_missing(tmp_path, monkeypatch, missing):
    root = tmp_path / missing if missing else ""
    reply = _client(monkeypatch, root, []).get("/v1/sessions/s1/product/package")
    assert reply.status_code == 404

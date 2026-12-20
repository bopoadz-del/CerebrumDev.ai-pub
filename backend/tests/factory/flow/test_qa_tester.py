"""Step 8's Tester for the generated Testing List: it runs the sealed pytest
module in-process against a copy of the product and records each test's outcome,
with a could-not-run module kept apart from a product failure.

Every value case runs on two products (CI-M-b): one whose protected route truly
refuses, one that leaks it.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderCapability
from app.factory.flow.qa_gen import QA_TESTING_MODULE_NAME, generate_testing
from app.factory.flow.qa_tester import run_generated_round
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, PlannedRoute, WorkPlan

BUILD_ID = "b" * 32


@dataclass
class _Start:
    argv: list
    port: int
    health: str


@dataclass
class _Build:
    build_id: str
    round: int
    status: str
    start: Optional[_Start]


def _build() -> _Build:
    return _Build(build_id=BUILD_ID, round=1, status="BUILT", start=_Start(argv=["x"], port=8000, health="/health"))


def _plan() -> WorkPlan:
    return WorkPlan(
        files=[PlannedFile(path="main.py", purpose="app")],
        routes=[
            PlannedRoute(method="GET", path="/health", file="main.py", purpose="health",
                         reply=["ok"], reply_types={"ok": "boolean"}),
            PlannedRoute(method="POST", path="/items", file="main.py", purpose="create",
                         request=["name"], reply=["item_id"],
                         request_types={"name": "text"}, reply_types={"item_id": "text"}),
            PlannedRoute(method="GET", path="/items", file="main.py", purpose="list",
                         reply=["items"], reply_types={"items": "list"}),
        ],
        capabilities=[CapabilityPlan(capability_id="items", routes=["POST /items", "GET /items"], approach="x")],
        readiness={"health_route": "GET /health", "open_routes": ["GET /health"]},
        data_dir_setting="ITEMS_DIR", app_entry="main:app",
    )


def _order() -> ArchitectOrder:
    return ArchitectOrder(level="prototype", product_name="Items", capabilities=[
        OrderCapability(id="items", description="items", requirements=["r"], origin="user", blocks=[])])


# A product whose /items routes refuse without a bearer token (GOOD) or answer
# 200 with no token (LEAKS, so the generated refuse-without-sign-in test fails).
_APP = '''
import os
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
app = FastAPI()
_DATA = []
@app.get("/health")
def health():
    return {"ok": True}
class Item(BaseModel):
    name: str = ""
@app.post("/items")
def make(item: Item, authorization: str | None = Header(default=None)):
    if __GUARD__ and not authorization:
        raise HTTPException(status_code=401, detail="no auth")
    _DATA.append(item.name)
    return {"item_id": str(len(_DATA))}
@app.get("/items")
def listing(authorization: str | None = Header(default=None)):
    if __GUARD__ and not authorization:
        raise HTTPException(status_code=401, detail="no auth")
    return {"items": list(_DATA)}
'''


def _write_product(tmp_path: Path, *, guard: bool) -> Path:
    product = tmp_path / "product"
    product.mkdir()
    (product / "main.py").write_text(_APP.replace("__GUARD__", "True" if guard else "False"), encoding="utf-8")
    gen = generate_testing(_plan(), _order(), "prototype", seed="7" * 64)
    # The generated module is sealed in qa_root at step 6; here we pass its text.
    product.joinpath(".seed_module_check").write_text("ok", encoding="utf-8")
    return product


def _run(tmp_path: Path, qa: Path, *, guard: bool):
    product = _write_product(tmp_path, guard=guard)
    module_text = generate_testing(_plan(), _order(), "prototype", seed="7" * 64).module_text
    return run_generated_round(
        _build(), 1, product, qa, module_text,
        fingerprint="f" * 64, tests_timeout_s=120,
    )


@pytest.mark.parametrize("guard, status", [(True, "PASS"), (False, "FAIL")])
def test_the_runner_reports_per_test_and_passes_only_a_sound_product(tmp_path, guard, status):
    qa = tmp_path / "qa"
    qa.mkdir()
    outcome = _run(tmp_path, qa, guard=guard)
    assert outcome.could_not_run is False
    assert outcome.receipt.status == status
    assert outcome.receipt.results, "the runner recorded no test result"
    assert (qa / "TESTER_RECEIPT.json").is_file()
    if status == "FAIL":
        # the refuse-without-sign-in test is the one that fails on the leaky product
        assert any("refuse" in r.item_id and r.unmet for r in outcome.receipt.results)
    else:
        assert all(not r.unmet for r in outcome.receipt.results)


@pytest.mark.parametrize("junk", ["import no_such_module_xyz\n", "def oops(:\n  pass\n"])
def test_a_module_that_cannot_be_collected_is_could_not_run(tmp_path, junk):
    """When the generated module itself cannot be imported or parsed (a generator
    bug, a missing test dependency), the round is could-not-run, not a product
    fault."""
    qa = tmp_path / "qa"
    qa.mkdir()
    product = tmp_path / "product"
    product.mkdir()
    (product / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    outcome = run_generated_round(_build(), 1, product, qa, junk, fingerprint="f" * 64, tests_timeout_s=120)
    assert outcome.could_not_run is True
    assert outcome.receipt.status == "FAIL"
    assert any("could not run" in u for r in outcome.receipt.results for u in r.unmet)


@pytest.mark.parametrize("broken", ["main:does_not_exist", "no_such_module:app"])
def test_a_product_whose_app_cannot_be_imported_fails_and_is_not_could_not_run(tmp_path, broken):
    """A product whose declared app entry does not import is a product FAIL
    (every test errors in setup), not a could-not-run of the module."""
    qa = tmp_path / "qa"
    qa.mkdir()
    product = tmp_path / "product"
    product.mkdir()
    (product / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    plan = _plan()
    plan.app_entry = broken
    module_text = generate_testing(plan, _order(), "prototype", seed="7" * 64).module_text
    outcome = run_generated_round(_build(), 1, product, qa, module_text, fingerprint="f" * 64, tests_timeout_s=120)
    assert outcome.could_not_run is False
    assert outcome.receipt.status == "FAIL"
    # the client-dependent tests error in setup; the no-client capability-count test still passes
    assert any(r.unmet for r in outcome.receipt.results)

"""Step 8's Tester for the generated Testing List: it runs the sealed pytest
module in-process against a copy of the product and records each test's outcome,
with a could-not-run module kept apart from a product failure.

Every value case runs on two products (CI-M-b): one whose protected route truly
refuses, one that leaks it.
"""

from __future__ import annotations

import os
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderCapability
from app.factory.flow.qa_gen import generate_testing
from app.factory.flow import grader, qa_ground, qa_tester
from app.factory.flow.build_selftest import minimal_env, packages_dir
from app.factory.flow.qa_receipts import load_boot_receipt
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
                         request=["name"], sample={"name": "first"}, reply=["item_id"],
                         request_types={"name": "text"}, reply_types={"item_id": "id_ref"}),
            PlannedRoute(method="GET", path="/items", file="main.py", purpose="list",
                         reply=["items"], reply_types={"items": "list"}),
        ],
        capabilities=[CapabilityPlan(capability_id="items", routes=["POST /items", "GET /items"], approach="x")],
        readiness={"health_route": "GET /health", "open_routes": ["GET /health", "POST /items", "GET /items"]},
        data_dir_setting="ITEMS_DIR", app_entry="main:app",
    )


def _order() -> ArchitectOrder:
    return ArchitectOrder(level="prototype", product_name="Items", capabilities=[
        OrderCapability(id="items", description="items", requirements=["r"], origin="user", blocks=[])])


# An open-route product. Sound: /health replies the declared boolean. Faulty:
# it replies a string, so only the /health route's generated test fails.
_APP = '''
from fastapi import FastAPI
from pydantic import BaseModel
app = FastAPI()
_DATA = []
@app.get("/health")
def health():
    return {"ok": __OK__}
class Item(BaseModel):
    name: str = ""
@app.post("/items")
def make(item: Item):
    _DATA.append(item.name)
    return {"item_id": str(len(_DATA))}
@app.get("/items")
def listing():
    return {"items": list(_DATA)}
'''


def _write_product(tmp_path: Path, *, faulty: bool) -> Path:
    product = tmp_path / "product"
    product.mkdir()
    (product / "main.py").write_text(_APP.replace("__OK__", '"yes"' if faulty else "True"), encoding="utf-8")
    return product


def _run(tmp_path: Path, qa: Path, *, faulty: bool):
    product = _write_product(tmp_path, faulty=faulty)
    gen = generate_testing(_plan(), _order(), "prototype", seed="7" * 64)
    return run_generated_round(
        _build(), 1, product, qa, gen.module_text, [e["id"] for e in gen.manifest],
        fingerprint="f" * 64, tests_timeout_s=120,
    )


@pytest.mark.parametrize("faulty, status", [(False, "PASS"), (True, "FAIL")])
def test_the_runner_reports_per_test_and_passes_only_a_sound_product(tmp_path, faulty, status):
    qa = tmp_path / "qa"
    qa.mkdir()
    outcome = _run(tmp_path, qa, faulty=faulty)
    assert outcome.could_not_run is False
    assert outcome.receipt.status == status
    assert outcome.receipt.results, "the runner recorded no test result"
    assert (qa / "TESTER_RECEIPT.json").is_file()
    if status == "FAIL":
        assert any("health" in r.item_id and r.unmet for r in outcome.receipt.results)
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
    outcome = run_generated_round(_build(), 1, product, qa, junk, ["test_a", "test_b"], fingerprint="f" * 64, tests_timeout_s=120)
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
    gen = generate_testing(plan, _order(), "prototype", seed="7" * 64)
    outcome = run_generated_round(_build(), 1, product, qa, gen.module_text, [e["id"] for e in gen.manifest],
                                  fingerprint="f" * 64, tests_timeout_s=120)
    assert outcome.could_not_run is False
    assert outcome.receipt.status == "FAIL"
    # the client-dependent tests error in setup; the no-client capability-count test still passes
    assert any(r.unmet for r in outcome.receipt.results)


# ---- the round's clean ground (qa_ground): what the Tester runs the product on


def _scratch(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    return scratch


def _link_data(product, kind):
    (product / "realdata").mkdir()
    (product / "data").symlink_to(product / "realdata" if kind == "absolute" else "realdata", target_is_directory=True)


@pytest.mark.parametrize("kind", ["absolute", "relative"])
def test_the_round_copy_keeps_a_link_and_points_it_into_the_copy(tmp_path, monkeypatch, kind):
    product = tmp_path / "product"
    product.mkdir()
    _link_data(product, kind)
    scratch = _scratch(tmp_path, monkeypatch)
    with qa_ground.round_ground(product, {}) as (ground, _):
        assert (ground / "data").is_symlink()
        assert (ground / "data").resolve() == (ground / "realdata").resolve()
        (ground / "data" / "written.txt").write_text("x", encoding="utf-8")
    assert list((product / "realdata").iterdir()) == []
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("relpath", [".codewhale-home/agent.sock", "assets/pipe"])
def test_a_round_copies_past_a_socket_or_a_pipe_and_leaves_the_coders_folders(tmp_path, monkeypatch, relpath):
    product = tmp_path / "product"
    target = product / relpath
    target.parent.mkdir(parents=True)
    (product / "main.py").write_text("X = 1\n", encoding="utf-8")
    monkeypatch.chdir(target.parent)
    held = None
    if relpath.endswith(".sock"):
        held = socket.socket(socket.AF_UNIX)
        held.bind("agent.sock")  # relative: a unix socket path has a short length limit
    else:
        os.mkfifo(target.name)
    try:
        _scratch(tmp_path, monkeypatch)
        with qa_ground.round_ground(product, {}) as (ground, _):
            assert (ground / "main.py").is_file()
            assert not os.path.lexists(ground / relpath)
            assert not (ground / qa_ground.WORKER_CLI_HOME_DIR).exists()
    finally:
        if held is not None:
            held.close()
    assert qa_ground.ROUND_SKIP_DIRS == grader.WORKSPACE_DIRS - {"node_modules", ".venv", "venv"}


@pytest.mark.parametrize("installed", [True, False])
def test_the_round_copy_imports_the_packages_installed_beside_the_product_root(tmp_path, monkeypatch, installed):
    product = tmp_path / "product"
    product.mkdir()
    if installed:
        packages_dir(product).mkdir()
        (packages_dir(product) / "kept.py").write_text("X = 1\n", encoding="utf-8")
    _scratch(tmp_path, monkeypatch)
    with qa_ground.round_ground(product, {}) as (ground, _):
        copied = packages_dir(ground) / "kept.py"
        assert (copied.is_file() and not copied.is_symlink() and not packages_dir(ground).is_symlink()) is installed
        assert not installed or copied.resolve() != (packages_dir(product) / "kept.py").resolve()
        paths = [Path(part).resolve() for part in minimal_env(ground)["PYTHONPATH"].split(os.pathsep)]
        assert paths == ([ground.resolve(), packages_dir(ground).resolve()] if installed else [ground.resolve()])
    assert (packages_dir(product) / "kept.py").is_file() is installed


@pytest.mark.parametrize("value,expect", [
    ("{root}/var/store", "{ground}/var/store"),
    ("{root}/var/store/", "{ground}/var/store/"),
    ("{root}", "{ground}"),
    ("{other}/elsewhere", "{other}/elsewhere"),
    ("sqlite://{root}/var/db", "sqlite://{ground}/var/db"),
    ("dir={root}/var/db", "dir={ground}/var/db"),
    ("{root}2/x", "{root}2/x"),
    ("data", "data"),
    ("probe-secret-1", "probe-secret-1"),
])
def test_only_a_value_that_is_a_path_inside_the_product_root_is_moved_into_the_round_copy(tmp_path, monkeypatch, value, expect):
    root, ground, other = tmp_path / "product", tmp_path / "copy" / "product", tmp_path / "other"
    root.mkdir()
    monkeypatch.chdir(root)  # a relative value is the started product's to resolve, never the Factory's
    fill = {"root": str(root), "ground": str(ground), "other": str(other)}
    assert qa_ground.repoint_setting(root, ground, value.format(**fill)) == expect.format(**fill)


@pytest.mark.parametrize("value", ["/qa_prefix_no_such_folder", "/qa_static_no_such_folder/"])
def test_an_absolute_value_with_no_folder_below_the_filesystem_root_is_not_a_store_and_stays(tmp_path, value):
    """A URL prefix or a route is an absolute value too. Nothing of it exists
    below the filesystem root, so the round leaves it as written; a path under
    an existing outside folder still goes with the round."""
    root, ground, holder = tmp_path / "product", tmp_path / "holder" / "product", tmp_path / "holder"
    for folder in (root, ground):
        folder.mkdir(parents=True)
    assert qa_ground.repoint_setting(root, ground, value, holder) == value
    assert not (holder / "outside").exists()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    stored = str(outside / value.strip("/"))
    moved = qa_ground.repoint_setting(root, ground, stored, holder)
    assert moved != stored and Path(moved).is_relative_to(holder / "outside")


# ---- the runner: what a test's outcome becomes, and what never reaches it ----


@pytest.mark.parametrize("outcome, said, ran, unmet", [
    ("passed", "", True, []),
    ("failed", "GET /x answered 500", True, ["GET /x answered 500"]),
    ("skipped", "not run: POST /a, which must come first, answered 500", False,
     ["not run: POST /a, which must come first, answered 500"]),
    ("skipped", "", False, ["the test was skipped and did not run"]),
])
def test_a_skipped_test_is_not_run_and_a_failed_one_carries_its_message(outcome, said, ran, unmet):
    report = {"results": [{"id": "test_qa_generated.py::test_route_get_x", "outcome": outcome, "longrepr": said}]}
    (result,) = qa_tester._results_from_report(report)
    assert (result.ran, result.unmet) == (ran, unmet)


@pytest.mark.parametrize("budget", [0.0, -1.0])
def test_tests_that_run_out_of_time_fail_the_round_without_being_could_not_run(tmp_path, budget):
    qa = tmp_path / "qa"
    qa.mkdir()
    product = _write_product(tmp_path, faulty=False)
    gen = generate_testing(_plan(), _order(), "prototype", seed="7" * 64)
    outcome = run_generated_round(_build(), 1, product, qa, gen.module_text, [e["id"] for e in gen.manifest],
                                  fingerprint="f" * 64, tests_timeout_s=budget)
    assert outcome.could_not_run is False
    assert outcome.receipt.status == "FAIL" and "did not finish" in outcome.receipt.reason
    assert load_boot_receipt(qa).booted is False


@pytest.mark.parametrize("hangs,sound", [
    ("test_the_shop_closes", ["test_the_app_boots", "test_the_shop_opens"]),
    ("test_a_visit_is_booked", ["test_the_app_boots", "test_a_visit_is_seen"]),
])
def test_one_test_that_never_ends_is_named_and_what_the_others_saw_stands(tmp_path, hangs, sound):
    """One call that never answered threw away every result, and the Writer was told that
    the product does not start."""
    qa, product = tmp_path / "qa", tmp_path / "product"
    qa.mkdir()
    product.mkdir()
    module = "import time\n" + "".join(f"def {name}():\n    pass\n" for name in sound) + f"def {hangs}():\n    time.sleep(600)\n"
    outcome = run_generated_round(_build(), 1, product, qa, module, [*sound, hangs], fingerprint="f" * 64, tests_timeout_s=12)
    assert outcome.could_not_run is False and outcome.receipt.status == "FAIL"
    seen = {r.item_id.rsplit("::", 1)[-1]: r for r in outcome.receipt.results}
    assert set(seen) == {*sound, hangs} and all(seen[name].ran and not seen[name].unmet for name in sound)
    assert not seen[hangs].ran and seen[hangs].unmet == [f"{hangs} did not finish within the 12s the tests have"]
    assert "1 of 3 generated tests did not finish within 12s" in outcome.receipt.reason
    assert load_boot_receipt(qa).booted is True  # it started: nobody is told that it did not

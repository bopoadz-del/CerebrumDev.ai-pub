"""The QA Tester generator (step 6) writes the Testing List as chained pytest
tests from the approved plan and the level data, for any product at any level.

The plans here are invented and unlike the Con101 example. The core proof is a
real, correct fake product (sign-in, a project, a work item nested under the
project, and read-backs) on which every generated route test passes — and the
same product with one planted fault, where only that one route's test fails.
"""

from __future__ import annotations

import compileall
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderCapability
from app.factory.flow.qa_gen import (
    QA_TESTING_MODULE_NAME,
    QaGenRefused,
    generate_testing,
    generated_fingerprint,
)
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, PlannedRoute, ReplyId, WorkPlan

LEVELS = ["prototype", "pilot", "production"]


def _order(product: str, caps: list[str]) -> ArchitectOrder:
    return ArchitectOrder(
        level="prototype",
        product_name=product,
        capabilities=[
            OrderCapability(id=c, description=f"{c} does its thing", requirements=["the user asked"], origin="user", blocks=[])
            for c in caps
        ],
    )


# ---- a realistic, nested plan (a project, then items under it) ------------


def _nested_plan() -> WorkPlan:
    return WorkPlan(
        files=[PlannedFile(path="main.py", purpose="app")],
        routes=[
            PlannedRoute(method="GET", path="/health", file="main.py", purpose="health",
                         reply=["ok"], reply_types={"ok": "boolean"}),
            PlannedRoute(method="POST", path="/login", file="main.py", purpose="sign in",
                         request=["user", "password"], reply=["token"],
                         request_types={"user": "text", "password": "text"}, reply_types={"token": "text"}),
            PlannedRoute(method="POST", path="/projects", file="main.py", purpose="make a project",
                         request=["name"], required=["name"], reply=["project_id", "name"],
                         request_types={"name": "text"}, reply_types={"project_id": "id_ref", "name": "text"}),
            PlannedRoute(method="GET", path="/projects/{project_id}", file="main.py", purpose="read a project",
                         reply=["project_id", "name"],
                         reply_types={"project_id": "id_ref", "name": "text"},
                         id_sources={"project_id": ReplyId(from_route="POST /projects", field="project_id")}),
            PlannedRoute(method="POST", path="/projects/{project_id}/items", file="main.py", purpose="add an item",
                         request=["title", "quantity"], required=["title"], reply=["item_id", "title", "quantity"],
                         request_types={"title": "text", "quantity": "whole_number"},
                         reply_types={"item_id": "id_ref", "title": "text", "quantity": "whole_number"},
                         id_sources={"project_id": ReplyId(from_route="POST /projects", field="project_id")}),
            PlannedRoute(method="GET", path="/projects/{project_id}/items/{item_id}", file="main.py", purpose="read an item",
                         reply=["item_id", "title", "quantity"],
                         reply_types={"item_id": "id_ref", "title": "text", "quantity": "whole_number"},
                         id_sources={"project_id": ReplyId(from_route="POST /projects", field="project_id"),
                                     "item_id": ReplyId(from_route="POST /projects/{project_id}/items", field="item_id")}),
        ],
        capabilities=[
            CapabilityPlan(capability_id="projects", routes=["POST /projects", "GET /projects/{project_id}"], approach="x"),
            CapabilityPlan(capability_id="items",
                           routes=["POST /projects/{project_id}/items", "GET /projects/{project_id}/items/{item_id}"],
                           approach="x"),
        ],
        readiness={"sign_in_route": "POST /login", "open_routes": ["GET /health"]},
        data_dir_setting="APP_DATA", app_entry="main:app",
    )


# A correct FastAPI product for the nested plan. Auth is a header the close
# declaration names (X-Auth); records are kept in memory (fresh per import).
_CORRECT_APP = '''
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
app = FastAPI()
P, I = {}, {}
def _auth(x):
    if not x:
        raise HTTPException(status_code=401, detail="sign in")
@app.get("/health")
def health(): return {"ok": True}
class Login(BaseModel):
    user: str = ""
    password: str = ""
@app.post("/login")
def login(_b: Login): return {"token": "t-123"}
class Project(BaseModel):
    name: str
@app.post("/projects")
def make_project(b: Project, x_auth: str | None = Header(default=None)):
    _auth(x_auth); pid = "p%d" % (len(P)+1); P[pid] = {"project_id": pid, "name": b.name}; return P[pid]
@app.get("/projects/{project_id}")
def read_project(project_id: str, x_auth: str | None = Header(default=None)):
    _auth(x_auth)
    if project_id not in P: raise HTTPException(status_code=404, detail="no project")
    return P[project_id]
class Item(BaseModel):
    title: str
    quantity: int = 0
@app.post("/projects/{project_id}/items")
def make_item(project_id: str, b: Item, x_auth: str | None = Header(default=None)):
    _auth(x_auth)
    if project_id not in P: raise HTTPException(status_code=404, detail="no project")
    iid = "i%d" % (len(I)+1); I[iid] = {"item_id": iid, "title": b.title, "quantity": b.quantity}; return I[iid]
@app.get("/projects/{project_id}/items/{item_id}")
def read_item(project_id: str, item_id: str, x_auth: str | None = Header(default=None)):
    _auth(x_auth)
    if item_id not in I: raise HTTPException(status_code=404, detail="no item")
    return I[item_id]
'''

_CLOSE_DECLARATION = {"sign_in_route": "POST /login", "credential_header": "X-Auth", "credential_prefix": ""}


def _write_product(tmp_path: Path, app_src: str) -> Path:
    product = tmp_path / "product"
    (product / "docs").mkdir(parents=True)
    (product / "main.py").write_text(app_src, encoding="utf-8")
    (product / "docs" / "CLOSE_DECLARATION.json").write_text(json.dumps(_CLOSE_DECLARATION), encoding="utf-8")
    gen = generate_testing(_nested_plan(), _order("nested", ["projects", "items"]), "prototype", seed="7" * 64)
    (product / QA_TESTING_MODULE_NAME).write_text(gen.module_text, encoding="utf-8")
    return product


def _run_pytest(product: Path) -> tuple[int, str]:
    import os

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", QA_TESTING_MODULE_NAME, "-q", "--tb=no", "-p", "no:cacheprovider"],
        cwd=str(product),
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(product)},
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _failed_tests(output: str) -> set[str]:
    return set(re.findall(r"FAILED \S+::(\w+)", output))


# ---- the core proof: correct product passes; one fault fails one route -----


# Two genuinely distinct correct products: one mints record ids from a counter,
# one from a uuid. The generated tests take each record's id from its own reply
# and read it back, so both pass every route test regardless of the id scheme.
_CORRECT_VARIANTS = {
    "counter": _CORRECT_APP,
    "uuid": _CORRECT_APP
    .replace('pid = "p%d" % (len(P)+1)', 'pid = "proj-" + __import__("uuid").uuid4().hex[:8]')
    .replace('iid = "i%d" % (len(I)+1)', 'iid = "item-" + __import__("uuid").uuid4().hex[:8]'),
}


@pytest.mark.parametrize("variant", list(_CORRECT_VARIANTS))
def test_a_correct_product_passes_every_generated_route_test(tmp_path, variant):
    product = _write_product(tmp_path, _CORRECT_VARIANTS[variant])
    code, output = _run_pytest(product)
    assert code == 0, f"the correct product did not pass every generated test:\n{output}"


_FAULTS = {
    # Each fault is isolated to one route (it corrupts no shared id and no
    # read-back value); only that route's generated test fails.
    "health_wrong_type": (
        'def health(): return {"ok": True}',
        'def health(): return {"ok": "yes"}',
        "test_route_get_health",
    ),
    "items_not_required": (
        "class Item(BaseModel):\n    title: str\n    quantity: int = 0",
        "class Item(BaseModel):\n    title: str = 'default'\n    quantity: int = 0",
        "test_route_post_projects_project_id_items",
    ),
    "item_reply_wrong_type": (
        '    if item_id not in I: raise HTTPException(status_code=404, detail="no item")\n    return I[item_id]',
        '    if item_id not in I: raise HTTPException(status_code=404, detail="no item")\n    return {**I[item_id], "quantity": str(I[item_id]["quantity"])}',
        "test_route_get_projects_project_id_items_item_id",
    ),
}


@pytest.mark.parametrize("fault", list(_FAULTS))
def test_one_planted_fault_fails_only_that_routes_test(tmp_path, fault):
    old, new, expected = _FAULTS[fault]
    assert old in _CORRECT_APP, f"fault {fault} anchor not found"
    product = _write_product(tmp_path, _CORRECT_APP.replace(old, new))
    code, output = _run_pytest(product)
    assert code != 0, f"the planted fault {fault} did not fail any test:\n{output}"
    failed = _failed_tests(output)
    assert failed == {expected}, f"fault {fault} should fail only {expected}, got {failed}:\n{output}"


# ---- generality: three unlike products at three levels --------------------


def _weather_plan() -> WorkPlan:
    return WorkPlan(
        files=[PlannedFile(path="app.py", purpose="app")],
        routes=[
            PlannedRoute(method="GET", path="/", file="app.py", purpose="page", reply=["title"], reply_types={"title": "text"}),
            PlannedRoute(method="POST", path="/readings", file="app.py", purpose="add",
                         request=["station", "celsius"], required=["station"], reply=["reading_id"],
                         request_types={"station": "text", "celsius": "number"}, reply_types={"reading_id": "id_ref"}),
        ],
        capabilities=[CapabilityPlan(capability_id="log", routes=["POST /readings"], approach="x")],
        readiness={"page_route": "GET /", "open_routes": ["GET /", "POST /readings"]},
        data_dir_setting="WX_DIR", app_entry="app:app",
    )


PLANS = [("nested", _nested_plan, ["projects", "items"]), ("weather", _weather_plan, ["log"])]


@pytest.mark.parametrize("name, build, caps", PLANS)
@pytest.mark.parametrize("level", LEVELS)
def test_generator_writes_a_valid_module_and_manifest_for_any_product_and_level(tmp_path, name, build, caps, level):
    plan = build()
    gen = generate_testing(plan, _order(name, caps), level, seed="7" * 64)
    module_path = tmp_path / QA_TESTING_MODULE_NAME
    module_path.write_text(gen.module_text, encoding="utf-8")
    assert compileall.compile_file(str(module_path), quiet=1)
    covered = {c["capability_id"] for e in gen.manifest for c in e["covers"] if c.get("capability_id")}
    assert covered == set(caps)
    # one route test per route, named for the route
    assert sum(1 for e in gen.manifest if e["id"].startswith("test_route_")) == len(plan.routes)


@pytest.mark.parametrize("name, build, caps", PLANS)
def test_no_probe_dsl_is_emitted(tmp_path, name, build, caps):
    text = generate_testing(build(), _order(name, caps), "prototype", seed="7" * 64).module_text
    for token in ('"kind": "http"', '"kind": "command"', "body_contains", "json_path_equals"):
        assert token not in text


# ---- refusals: a QA fault, never a Writer product fault --------------------


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda p: setattr(p, "routes", []), "no route to test"),
        (lambda p: setattr(p, "data_dir_setting", None), "no data-folder setting"),
        (lambda p: setattr(p, "app_entry", None), "no app entry"),
        (lambda p: setattr(p, "capabilities", []), "maps no capability"),
        (lambda p: p.routes[2].request_types.pop("name"), "declares no type"),
    ],
)
def test_a_plan_that_lacks_a_needed_fact_is_refused_and_held(mutate, needle):
    plan = _nested_plan()
    mutate(plan)
    with pytest.raises(QaGenRefused) as err:
        generate_testing(plan, _order("nested", ["projects", "items"]), "prototype", seed="7" * 64)
    assert needle in str(err.value)


@pytest.mark.parametrize("name, build, caps", PLANS)
def test_the_fingerprint_is_stable(name, build, caps):
    a = generate_testing(build(), _order(name, caps), "prototype", seed="7" * 64)
    b = generate_testing(build(), _order(name, caps), "prototype", seed="7" * 64)
    assert generated_fingerprint(a.module_text, a.manifest) == generated_fingerprint(b.module_text, b.manifest)

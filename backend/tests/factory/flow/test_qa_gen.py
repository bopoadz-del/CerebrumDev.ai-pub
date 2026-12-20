"""The QA Tester generator (step 6) writes the Testing List as a pytest module
and a coverage manifest from the approved plan and the level data, for any
product at any level.

The plans here are invented and unlike each other (different domains, different
route shapes, with and without a nested id, with and without a file-import
route); none is the Con101 example. Every value case runs on all three levels
(CI-M-b), and the generated module is compiled and run against a toy product so
the tests prove themselves, not just their text.
"""

from __future__ import annotations

import compileall
import json
import sys
import textwrap
from pathlib import Path

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderCapability
from app.factory.flow.qa_gen import (
    QA_TESTING_MANIFEST_SCHEMA,
    GeneratedTests,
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


# ---- three unlike invented products ---------------------------------------


def _library_plan() -> WorkPlan:
    """A library catalogue: open browse, sign-in, a create+read of a loan with a
    nested id carried from the loan reply."""
    return WorkPlan(
        files=[PlannedFile(path="svc/main.py", purpose="app")],
        routes=[
            PlannedRoute(method="GET", path="/catalogue", file="svc/main.py", purpose="browse",
                         reply=["books"], reply_types={"books": "list"}),
            PlannedRoute(method="POST", path="/session", file="svc/main.py", purpose="sign in",
                         request=["card", "pin"], reply=["token"],
                         request_types={"card": "text", "pin": "text"}, reply_types={"token": "text"}),
            PlannedRoute(method="POST", path="/loans", file="svc/main.py", purpose="make a loan",
                         request=["book_id"], reply=["loan_id"],
                         request_types={"book_id": "text"}, reply_types={"loan_id": "id_ref"}),
            PlannedRoute(method="GET", path="/loans/{loan_id}", file="svc/main.py", purpose="read a loan",
                         reply=["loan_id", "book_id"],
                         reply_types={"loan_id": "id_ref", "book_id": "text"},
                         reply_ids={"loan_id": ReplyId(from_route="POST /loans", field="loan_id")}),
        ],
        capabilities=[
            CapabilityPlan(capability_id="browse", routes=["GET /catalogue"], approach="x"),
            CapabilityPlan(capability_id="loans", routes=["POST /loans", "GET /loans/{loan_id}"], approach="x"),
        ],
        readiness={"sign_in_route": "POST /session", "open_routes": ["GET /catalogue"],
                   "create_route": "POST /loans", "read_route": "GET /loans/{loan_id}"},
        data_dir_setting="LIB_STORE", app_entry="svc.main:app",
    )


def _weather_plan() -> WorkPlan:
    """A weather log: no sign-in at all, a reading posted and listed, numbers and
    dates, no nested id."""
    return WorkPlan(
        files=[PlannedFile(path="app.py", purpose="app")],
        routes=[
            PlannedRoute(method="GET", path="/", file="app.py", purpose="page", reply=["title"], reply_types={"title": "text"}),
            PlannedRoute(method="POST", path="/readings", file="app.py", purpose="add",
                         request=["station", "celsius", "day"], reply=["reading_id"],
                         request_types={"station": "text", "celsius": "number", "day": "date"},
                         reply_types={"reading_id": "text"}),
            PlannedRoute(method="GET", path="/readings", file="app.py", purpose="list",
                         reply=["readings"], reply_types={"readings": "list"}),
        ],
        capabilities=[CapabilityPlan(capability_id="log", routes=["POST /readings", "GET /readings"], approach="x")],
        readiness={"page_route": "GET /", "open_routes": ["GET /", "POST /readings", "GET /readings"]},
        data_dir_setting="WX_DIR", app_entry="app:app",
    )


def _invoices_plan() -> WorkPlan:
    """An invoicing tool: sign-in, a CSV import route (object + text), a boolean
    flag, a create and read."""
    return WorkPlan(
        files=[PlannedFile(path="billing/asgi.py", purpose="app")],
        routes=[
            PlannedRoute(method="POST", path="/login", file="billing/asgi.py", purpose="sign in",
                         request=["email", "secret"], reply=["token"],
                         request_types={"email": "text", "secret": "text"}, reply_types={"token": "text"}),
            PlannedRoute(method="POST", path="/invoices", file="billing/asgi.py", purpose="create",
                         request=["amount", "paid"], reply=["invoice_id"],
                         request_types={"amount": "number", "paid": "boolean"}, reply_types={"invoice_id": "id_ref"}),
            PlannedRoute(method="GET", path="/invoices/{invoice_id}", file="billing/asgi.py", purpose="read",
                         reply=["invoice_id", "amount"],
                         reply_types={"invoice_id": "id_ref", "amount": "number"},
                         reply_ids={"invoice_id": ReplyId(from_route="POST /invoices", field="invoice_id")}),
            PlannedRoute(method="POST", path="/import", file="billing/asgi.py", purpose="csv import",
                         request=["csv_text", "column_map"], reply=["accepted"],
                         request_types={"csv_text": "text", "column_map": "object"},
                         reply_types={"accepted": "whole_number"}),
        ],
        capabilities=[
            CapabilityPlan(capability_id="billing", routes=["POST /invoices", "GET /invoices/{invoice_id}"], approach="x"),
            CapabilityPlan(capability_id="imports", routes=["POST /import"], approach="x"),
        ],
        readiness={"sign_in_route": "POST /login", "open_routes": [],
                   "create_route": "POST /invoices", "read_route": "GET /invoices/{invoice_id}"},
        data_dir_setting="BILL_DATA", app_entry="billing.asgi:app",
    )


PLANS = [("library", _library_plan), ("weather", _weather_plan), ("invoices", _invoices_plan)]


@pytest.mark.parametrize("name, build", PLANS)
@pytest.mark.parametrize("level", LEVELS)
def test_generator_writes_a_module_and_manifest_for_any_product_and_level(tmp_path, name, build, level):
    plan = build()
    order = _order(name, [c.capability_id for c in plan.capabilities])
    gen = generate_testing(plan, order, level, seed="7" * 64)
    assert isinstance(gen, GeneratedTests)
    # The module is valid Python.
    module_path = tmp_path / "test_qa_generated.py"
    module_path.write_text(gen.module_text, encoding="utf-8")
    assert compileall.compile_file(str(module_path), quiet=1)
    # Every capability the plan maps to a tested route is covered by the manifest.
    covered = {c["capability_id"] for e in gen.manifest for c in e["covers"] if c.get("capability_id")}
    assert covered == {c.capability_id for c in plan.capabilities}
    doc = gen.manifest_document(build_id="b" * 32, level=level, seed="7" * 64)
    assert doc["schema"] == QA_TESTING_MANIFEST_SCHEMA and doc["level"] == level


@pytest.mark.parametrize("name, build", PLANS)
def test_no_probe_dsl_is_emitted(tmp_path, name, build):
    """The generated module is pytest, not the old probe language: it carries no
    probe/expect/carry DSL."""
    plan = build()
    order = _order(name, [c.capability_id for c in plan.capabilities])
    text = generate_testing(plan, order, "prototype", seed="7" * 64).module_text
    for token in ('"kind": "http"', '"kind": "command"', "body_contains", "json_path_equals", '"carry"'):
        assert token not in text


# ---- the generated tests run against a toy product ------------------------

_TOY_APP = textwrap.dedent(
    '''
    import os
    from fastapi import FastAPI, Header, HTTPException
    from pydantic import BaseModel

    app = FastAPI()
    _DATA = {}

    @app.get("/")
    def page():
        return {"title": "toy"}

    @app.get("/catalogue")
    def catalogue():
        return {"books": []}

    class Body(BaseModel):
        card: str = ""
        pin: str = ""

    @app.post("/session")
    def session(_b: Body):
        return {"token": "t"}

    @app.post("/loans")
    def make_loan(authorization: str | None = Header(default=None)):
        if not authorization:
            raise HTTPException(status_code=401, detail="no auth")
        lid = str(len(_DATA) + 1)
        _DATA[lid] = True
        return {"loan_id": lid}

    @app.get("/loans/{loan_id}")
    def read_loan(loan_id: str, authorization: str | None = Header(default=None)):
        if not authorization:
            raise HTTPException(status_code=401, detail="no auth")
        return {"loan_id": loan_id, "book_id": "b"}
    '''
)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_the_generated_module_runs_against_a_toy_product(tmp_path, level):
    """A library-shaped toy app: the generated module imports it in-process and
    its tests pass (open route answers, protected routes refuse without
    sign-in, the capability count is within the limit)."""
    product = tmp_path / "product"
    product.mkdir()
    (product / "svc").mkdir()
    (product / "svc" / "__init__.py").write_text("", encoding="utf-8")
    (product / "svc" / "main.py").write_text(_TOY_APP, encoding="utf-8")
    plan = _library_plan()
    order = _order("library", [c.capability_id for c in plan.capabilities])
    gen = generate_testing(plan, order, level, seed="7" * 64)
    (product / "test_qa_generated.py").write_text(gen.module_text, encoding="utf-8")
    result = _run_pytest(product)
    assert result == 0, "the generated module did not pass against the toy product"


def _run_pytest(product: Path) -> int:
    import subprocess

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "test_qa_generated.py", "-q", "-p", "no:cacheprovider"],
        cwd=str(product),
        env={"PATH": __import__("os").environ["PATH"], "PYTHONPATH": str(product)},
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(proc.stdout, proc.stderr)
    return proc.returncode


# ---- refusals: a QA fault, never a Writer product fault --------------------


def _refusal_reasons(mutate) -> str:
    plan = _library_plan()
    mutate(plan)
    order = _order("library", [c.capability_id for c in plan.capabilities])
    with pytest.raises(QaGenRefused) as err:
        generate_testing(plan, order, "prototype", seed="7" * 64)
    return str(err.value)


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda p: setattr(p, "routes", []), "no route to test"),
        (lambda p: setattr(p, "data_dir_setting", None), "no data-folder setting"),
        (lambda p: setattr(p, "app_entry", None), "no app entry"),
        (lambda p: setattr(p, "app_entry", "notcolon"), "not of the form"),
        (lambda p: setattr(p, "capabilities", []), "maps no capability"),
        (lambda p: p.routes[1].request_types.pop("pin"), "declares no type for request field"),
    ],
)
def test_a_plan_that_lacks_a_needed_fact_is_refused_and_held(mutate, needle):
    assert needle in _refusal_reasons(mutate)


@pytest.mark.parametrize("name, build", PLANS)
def test_the_fingerprint_is_stable_and_shape_sensitive(name, build):
    plan = build()
    order = _order(name, [c.capability_id for c in plan.capabilities])
    gen = generate_testing(plan, order, "prototype", seed="7" * 64)
    again = generate_testing(build(), order, "prototype", seed="7" * 64)
    assert generated_fingerprint(gen.module_text, gen.manifest) == generated_fingerprint(again.module_text, again.manifest)
    other = generate_testing(build(), order, "pilot", seed="7" * 64)
    # a different level changes the spec (the capability limit), so the module differs
    assert generated_fingerprint(other.module_text, other.manifest) != generated_fingerprint(gen.module_text, gen.manifest)

"""An inspection of a finished build that the owner asks for (``inspection_trial``): on a
copy, for no more than he allows, through the admin routes."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.factory import inspection_trial
from app.factory.flow import architect_order, flow_run, qa_receipts, roles
from app.routers import admin_ops, session_product
from tests.factory.flow.small_products import BAKERY, BOTH, LIBRARY
from tests.factory.flow.test_inspection_round import Inspector, _met, _step8, _world, tests_of_the_product  # noqa: F401 - a fixture

PRICES = {"input_tokens": 2.0, "output_tokens": 10.0}


class _Call:
    """The Grader's model: the scripted inspector, using so many tokens each time."""

    def __init__(self, small, tokens=1000):
        self.inspector, self.tokens, self.used = Inspector(small), tokens, {}

    def __call__(self, messages):
        self.used = {"calls": self.used.get("calls", 0) + 1, "input_tokens": self.used.get("input_tokens", 0) + self.tokens}
        return self.inspector(messages)


def _tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}


def _built(tmp_path, small, *wrong):
    """A build that was tested, with its receipts and its QA folder where the server keeps it."""
    product, qa = _world(tmp_path, small, *wrong)
    _step8(product, qa, grader=_met)
    flow_run.end_run(product, "interrupted")
    qa.rename(tmp_path / "product.qa")
    return product


def _client(monkeypatch, product):
    monkeypatch.setenv("CEREBRUM_DEV_API_KEY", "the-owners")
    made = {"engine": "flow", "output_dir": str(product)} if product else {}
    monkeypatch.setattr(session_product, "_require_session", lambda sid, admin: SimpleNamespace(product_design=SimpleNamespace(generation=made)))
    app = FastAPI()
    app.include_router(admin_ops.router, prefix="/v1/admin")
    return TestClient(app, headers={"X-API-Key": "the-owners"})


@pytest.fixture
def at_once(monkeypatch):
    real = inspection_trial.start
    monkeypatch.setattr(inspection_trial, "start", lambda *args: real(*args, run=lambda work: work()))


@pytest.mark.parametrize("small, wrong, result", [(BAKERY, ("twice",), "FAIL"), (LIBRARY, (), "PASS")], ids=["orders", "loans"])
def test_a_finished_build_is_used_on_a_copy_and_stays_as_it_was(tmp_path, monkeypatch, at_once, small, wrong, result):
    product = _built(tmp_path, small, *wrong)
    before, qa_before = _tree(product), _tree(tmp_path / "product.qa")
    monkeypatch.setattr(roles, "role_call", lambda role, *, env: _Call(small))
    client = _client(monkeypatch, product)
    assert client.get("/v1/admin/inspection/s1").json() == {"state": "none"}
    assert client.post("/v1/admin/inspection/s1", json={"limit_usd": 5, "usd_per_million": PRICES}).status_code == 202
    said = client.get("/v1/admin/inspection/s1").json()
    assert (said["state"], said["result"], said["records"]) == ("done", result, 1)
    assert said[qa_receipts.INSPECTION_FILE]["status"] == result and said["INSPECTION_LOG.json"]["used"]["usd"] == pytest.approx(0.004)
    assert "work" not in said["INSPECTION_LOG.json"] and client.get("/v1/admin/inspection/s1?whole=1").json()["INSPECTION_LOG.json"]["work"]
    assert _tree(product) == before and _tree(tmp_path / "product.qa") == qa_before
    assert not inspection_trial.build_selftest.packages_dir(product).exists()


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_no_more_is_spent_than_was_allowed_and_what_was_left_is_no_pass(tmp_path, monkeypatch, at_once, small):
    product = _built(tmp_path, small)
    call = _Call(small, tokens=1_000_000)
    monkeypatch.setattr(roles, "role_call", lambda role, *, env: call)
    inspection_trial.start(product, PRICES, 1.5)
    said = inspection_trial.state(product)
    assert said["result"] == "NOT_RUN" and len(call.inspector.seen) == 1
    assert "the 1.5 dollars allowed" in said[qa_receipts.INSPECTION_FILE]["not_tried"][0]


@pytest.mark.parametrize("used, usd", [
    ({"calls": 3, "input_tokens": 1_000_000}, 2.0), ({"calls": 1, "output_tokens": 500_000, "total_tokens": 9_000_000}, 5.0),
    ({"calls": 1, "a_new_kind": 100_000}, 1.0),
])
def test_what_it_cost_is_worked_out_from_what_the_provider_counted(used, usd):
    assert inspection_trial.Metered(SimpleNamespace(used=used), PRICES, 10).used["usd"] == usd


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_an_order_of_before_gets_its_rules_from_the_architect_and_nothing_else(tmp_path, monkeypatch, at_once, small):
    product = _built(tmp_path, small)
    order = architect_order.load_order(product)
    architect_order.write_order(product, order.model_copy(update={"records": []}))
    (product / "docs" / "CHAT_BRIEF.json").write_text("{}", encoding="utf-8")
    asked = []

    def step2(step, brief, *, workspace, store_root, architect_llm, writer_llm):
        asked.append((step, brief))
        architect_order.write_order(workspace, order.model_copy(update={"product_name": "Another"}))

    monkeypatch.setattr(inspection_trial.runner, "planned_step", step2)
    monkeypatch.setattr(inspection_trial, "resolve_blocks_root", lambda: tmp_path)
    call = _Call(small)
    monkeypatch.setattr(roles, "role_call", lambda role, *, env: call)
    inspection_trial.start(product, PRICES, 5)
    assert asked == [(2, {})] and inspection_trial.state(product)["result"] == "PASS"
    first = call.inspector.seen[0][1]["content"]
    assert f"PRODUCT: {order.product_name}" in first and f"record:{small.thing}:once_only:0" in first
    assert architect_order.load_order(product).records == []


@pytest.mark.parametrize("case, why", [
    ("prices", "how much may be spent"), ("running", "still running"), ("not tested", "not built and tested"), ("another", "another inspection"), ("none", "no build"),
])
def test_what_cannot_be_inspected_is_said_and_costs_nothing(tmp_path, monkeypatch, case, why):
    product = None if case == "none" else _built(tmp_path, LIBRARY if case == "running" else BAKERY)
    body = {"limit_usd": 0 if case == "prices" else 5, "usd_per_million": PRICES}
    if case == "running":
        monkeypatch.setattr(inspection_trial, "flow_build_in_flight", lambda root: True)
    if case == "not tested":
        (tmp_path / "product.qa" / qa_receipts.GRADER_FILE).unlink()
    if case == "another":
        inspection_trial._ONE.acquire()
    try:
        reply = _client(monkeypatch, product).post("/v1/admin/inspection/s1", json=body)
    finally:
        if case == "another":
            inspection_trial._ONE.release()
    assert reply.status_code == (404 if case == "none" else 409) and why in reply.json()["detail"]
    assert product is None or not inspection_trial.folder_of(product).exists()
    assert product is None or flow_run.load_flow_run(product)["outcome"] == "interrupted"


@pytest.mark.parametrize("fault", ["install", "order"])
def test_one_that_breaks_off_says_why_and_the_next_can_start(tmp_path, monkeypatch, at_once, fault):
    product = _built(tmp_path, BAKERY if fault == "install" else LIBRARY)

    def broken(*args, **kwargs):
        raise OSError("no room is left")

    monkeypatch.setattr(*((inspection_trial.build_selftest, "install_requirements") if fault == "install" else (inspection_trial, "_order_with_records")), broken)
    for _ in range(2):
        inspection_trial.start(product, PRICES, 5)
        said = inspection_trial.state(product)
        assert said["state"] == "failed" and "no room is left" in said["why"]
    assert json.loads(json.dumps(said)) == said


@pytest.mark.parametrize("small, exit_code", [(BAKERY, 1), (LIBRARY, 3)], ids=["orders", "loans"])
def test_a_product_whose_needs_do_not_install_is_not_looked_at(tmp_path, monkeypatch, at_once, small, exit_code):
    product, call = _built(tmp_path, small), _Call(small)
    monkeypatch.setattr(roles, "role_call", lambda role, *, env: call)
    failed = SimpleNamespace(exit_code=exit_code, output_tail="no such package")
    monkeypatch.setattr(inspection_trial.build_selftest, "install_requirements", lambda root, timeout_s: failed)
    inspection_trial.start(product, PRICES, 5)
    said = inspection_trial.state(product)
    assert said["state"] == "failed" and "did not install: no such package" in said["why"] and call.inspector.seen == []


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_an_order_of_before_gets_no_rules_where_the_store_is_not(tmp_path, monkeypatch, at_once, small):
    product = _built(tmp_path, small)
    order = architect_order.load_order(product)
    architect_order.write_order(product, order.model_copy(update={"records": []}))
    (product / "docs" / "CHAT_BRIEF.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(inspection_trial, "resolve_blocks_root", lambda: None)
    monkeypatch.setattr(roles, "role_call", lambda role, *, env: _Call(small))
    monkeypatch.setattr(inspection_trial.runner, "planned_step", lambda *args, **kwargs: None)
    inspection_trial.start(product, PRICES, 5)
    said = inspection_trial.state(product)
    assert said["state"] == "failed" and "the Store is not on this server" in said["why"]


@pytest.mark.parametrize("method, key", [("get", ""), ("post", "somebody-elses")])
def test_only_the_owner_can_ask(tmp_path, monkeypatch, method, key):
    client = _client(monkeypatch, tmp_path)
    reply = getattr(client, method)("/v1/admin/inspection/s1", headers={"X-API-Key": key})
    assert reply.status_code in (401, 403)

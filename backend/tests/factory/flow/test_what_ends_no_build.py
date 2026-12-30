"""A build does not end, and the Writer is not misled, for what the product's own self-test, a call
that never answers or a paper's form does. Written by a grader who had only the code."""

from __future__ import annotations

import json
import sys

import pytest

from app.factory.flow import inspection, page_walk, plan_review
from app.factory.flow.architect_order import ArchitectOrder, OrderCapability
from app.factory.flow.qa_gen import generate_testing
from app.factory.flow.qa_receipts import load_boot_receipt
from app.factory.flow.qa_tester import run_generated_round
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, PlannedRoute, WorkPlan
from tests.factory.flow.test_build_round_chain import FIRST, START, Passes, _paper, _product, _round, _writer
from tests.factory.flow.test_qa_tester import _build

PATHS = [["svc/a.py"], ["kennel/dogs.py", "kennel/runs.py"]]


@pytest.mark.parametrize("paths", PATHS)
@pytest.mark.parametrize("rel", ["docs/WORK_PLAN.json", "docs/WORK_PLAN.md"])
def test_selftest_that_formats_the_folder(tmp_path, paths, rel):
    product, qa = _product(tmp_path, "prototype", FIRST, paths)
    fmt = [sys.executable, "-c", f"p={rel!r}; t=open(p,encoding='utf-8').read(); open(p,'w',encoding='utf-8').write(t+'\\n')"]
    _r, receipt = _round(product, qa, _writer(paths, test_command=fmt), None)
    assert receipt.status == "BUILT"
    plan_review.require_approved(product)


@pytest.mark.parametrize("paths", PATHS)
def test_selftest_formats_and_fails_then_next_pass(tmp_path, paths):
    product, qa = _product(tmp_path, "prototype", FIRST, paths)
    fmt = [sys.executable, "-c", "p='docs/WORK_PLAN.json'; t=open(p,encoding='utf-8').read(); open(p,'w',encoding='utf-8').write(t+'\\n'); raise SystemExit(1)"]
    w = Passes(_writer(paths, test_command=fmt), _writer(paths))
    _r, receipt = _round(product, qa, w, None)
    assert receipt.status == "BUILT"


@pytest.mark.parametrize("argv", [["uvicorn", "a:b"], ["python", "-m", "kennel"]])
def test_bad_form_first_then_start_differs_is_it_told(tmp_path, argv):
    product, qa = _product(tmp_path, "prototype", FIRST)
    class D:
        def __init__(s, inner): s.inner = inner
        def __call__(s, prompt, root):
            (root / "Dockerfile").write_text(f"CMD {json.dumps(argv)}\n", encoding="utf-8")
            return s.inner(prompt, root)
    bad = _paper([], start={"argv": START["argv"]})
    w = Passes(D(_writer(["svc/a.py"], declaration=bad)), *[D(_writer(["svc/a.py"]))] * 3)
    _r, receipt = _round(product, qa, w, None)
    told = "\n".join([*w.prompts, *receipt.sheet_open])
    assert "the Dockerfile runs" in told


@pytest.mark.parametrize("odd", [[], {}, ["list"], 3])
@pytest.mark.parametrize("person", ["Ana", "Joe"])
def test_a_walk_that_names_a_step_in_another_form_is_told_and_ends_nothing(odd, person):
    look = {"do": "page", "name": "list", "path": "/", "size": "phone", "as": person, "steps": [{"press": "Go"}]}
    (said,) = page_walk.faults([look, {**look, "name": "asked", "same_records_as": odd}])
    assert "is the name of a step before it" in said


@pytest.mark.parametrize("secret", ["p\u00e4ssw\u00f6rd-of-the-desk", "\u0633\u0631-the-ward-9"])
def test_a_sealed_value_is_covered_also_where_its_letters_are_escaped(secret):
    for told in (json.dumps({"held": secret}), json.dumps({"held": secret}, ensure_ascii=False)):
        assert secret[-8:] not in inspection.hidden(told, [secret])


def _plan(noun, n):
    child = [PlannedRoute(method="GET", path=f"/{noun}/{{item_id}}/part{i}", file="main.py", purpose="read", reply=["ok"], reply_types={"ok": "boolean"},
             id_sources={"item_id": {"from_route": f"POST /{noun}", "field": "item_id"}}) for i in range(n)]
    routes = [PlannedRoute(method="GET", path="/health", file="main.py", purpose="health", reply=["ok"], reply_types={"ok": "boolean"}),
              PlannedRoute(method="POST", path=f"/{noun}", file="main.py", purpose="create", request=["name"], sample={"name": "first"}, reply=["item_id"],
                           request_types={"name": "text"}, reply_types={"item_id": "id_ref"}), *child]
    return WorkPlan(files=[PlannedFile(path="main.py", purpose="app")], routes=routes,
        capabilities=[CapabilityPlan(capability_id="items", routes=[r.key() for r in routes[1:]], approach="x")],
        readiness={"health_route": "GET /health", "open_routes": [r.key() for r in routes]}, data_dir_setting="D", app_entry="main:app")


@pytest.mark.parametrize("noun", ["dogs", "seeds"])
def test_one_route_that_hangs_and_four_that_need_it(tmp_path, noun):
    order = ArchitectOrder(level="prototype", product_name="I", capabilities=[OrderCapability(id="items", description="i", requirements=["r"], origin="user", blocks=[])])
    qa, product = tmp_path / "qa", tmp_path / "product"; qa.mkdir(); product.mkdir()
    (product / "main.py").write_text(f'''
import time
from fastapi import FastAPI
app = FastAPI()
@app.get("/health")


def h(): return {{"ok": True}}
@app.post("/{noun}")


def m(): time.sleep(60)
@app.get("/{noun}/{{i}}/{{p}}")


def r(i, p): return {{"ok": True}}
''', encoding="utf-8")
    gen = generate_testing(_plan(noun, 4), order, "prototype", seed="7" * 64)
    ids = [e["id"] for e in gen.manifest]
    run_generated_round(_build(), 1, product, qa, gen.module_text, ids, fingerprint="f" * 64, tests_timeout_s=20)
    assert load_boot_receipt(qa).booted is True


@pytest.mark.parametrize("words, one, other", [
    ("a dog keeps its run", "every list has a filter", "each person signs in"), ("a seed lot is never mixed", "keep logs", "an export on demand")])
def test_an_exception_he_drops_is_not_taken_for_another_he_quotes_shorter(words, one, other):
    entry = plan_review.AgreedException
    dropped, stays = entry(level_line=one + " misquoted", instead="does it by hand", words=words), entry(level_line=other + " in full", instead="does without", words=words)
    shorter, right = entry(level_line=other, instead="does without", words=words), entry(level_line=one, instead="does it by hand", words=words)
    assert plan_review._left_out([dropped, stays], [dropped], [shorter]) == [dropped]
    assert plan_review._left_out([dropped, stays], [dropped], [shorter, right]) == []

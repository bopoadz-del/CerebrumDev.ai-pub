"""The stories are drawn from what the plan answers of the second time (``work_plan.second_time_answers``).

Two unlike products that really run: a desk for purchase orders (ASGI) and a ward's doses (WSGI).
On each a duplicate, an approval that outlives the value it was given for, and a judgment that
does the same are planted; every route's own test still passes. Both take one call at a time (``ONE``):
each numbers its records by counting them, and the Tester sends several calls at the same moment.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.factory.flow import qa_brief, qa_story, work_plan
from app.factory.flow.qa_story import Story
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, PlannedRecord, ReplyId, WorkPlan
from tests.factory.flow import audited_products as running
from tests.factory.flow.audited_products import NAMES
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted
from tests.factory.flow.test_flow_run_step6 import _reply

from .test_qa_gen import _Product, _name, _route, _run

ORDERS = '''
import threading
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
app, KEPT = FastAPI(), {}
ONE = threading.Lock()
def alone():
    with ONE:  # a number taken from a count is right only when nobody counts meanwhile
        yield
class New(BaseModel):
    ref: str
    amount: float
class Amount(BaseModel):
    amount: float
def _one(order_id):
    if order_id not in KEPT:
        raise HTTPException(status_code=404, detail="no order")
    return KEPT[order_id]
@app.get("/health")
def health():
    return {"ok": True}
@app.post("/orders", status_code=201, dependencies=[Depends(alone)])
def make(b: New):
    if any(o["ref"] == b.ref for o in KEPT.values()):
        raise HTTPException(status_code=409, detail="there is one")
    oid = "o%d" % (len(KEPT) + 1)
    KEPT[oid] = {"order_id": oid, "ref": b.ref, "amount": b.amount, "approved": False, "over": b.amount > 1000}
    return KEPT[oid]
@app.get("/orders")
def every():
    return {"orders": list(KEPT.values())}
@app.get("/orders/{order_id}")
def read(order_id: str):
    return _one(order_id)
@app.post("/orders/{order_id}/approve")
def approve(order_id: str):
    _one(order_id)["approved"] = True
    return _one(order_id)
@app.put("/orders/{order_id}/amount")
def correct(order_id: str, b: Amount):
    order = _one(order_id)
    order["amount"] = b.amount
    order["approved"] = False
    order["over"] = b.amount > 1000
    return order
'''

DOSES = '''
import json, threading
KEPT = {}
ONE = threading.Lock()
def _say(start, status, body):
    data = json.dumps(body).encode("utf-8")
    start(status, [("Content-Type", "application/json"), ("Content-Length", str(len(data)))])
    return [data]
def app(environ, start):
    method, parts = environ["REQUEST_METHOD"], environ.get("PATH_INFO", "").strip("/").split("/")
    try:
        sent = json.loads(environ["wsgi.input"].read(int(environ.get("CONTENT_LENGTH") or 0)) or b"{}")
        if (method, parts) == ("GET", ["alive"]):
            return _say(start, "200 OK", {"ok": True})
        if (method, parts) == ("GET", ["doses"]):
            return _say(start, "200 OK", {"doses": list(KEPT.values())})
        if (method, parts) == ("POST", ["doses"]):
            bed, milligrams = sent["bed"], float(sent["milligrams"])
            if bed in [d["bed"] for d in KEPT.values()]:
                return _say(start, "409 Conflict", {"detail": "this bed has one"})
            n = len(KEPT) + 1
            KEPT[n] = {"dose_id": n, "bed": bed, "milligrams": milligrams, "checked": False, "high": milligrams > 50}
            return _say(start, "201 Created", KEPT[n])
        if parts[0] != "doses" or not parts[1].isdigit() or int(parts[1]) not in KEPT:
            return _say(start, "404 Not Found", {"detail": "no dose"})
        dose = KEPT[int(parts[1])]
        if method == "POST" and parts[2:] == ["check"]:
            dose["checked"] = True
        elif method == "PUT" and parts[2:] == ["milligrams"]:
            dose["milligrams"] = float(sent["milligrams"])
            dose["checked"] = False
            dose["high"] = dose["milligrams"] > 50
        elif method != "GET" or parts[2:]:
            return _say(start, "404 Not Found", {"detail": "no route"})
        return _say(start, "200 OK", dose)
    except (KeyError, ValueError, TypeError):
        return _say(start, "422 Unprocessable Entity", {"detail": "bad values"})
def _in_turn(whole):
    def one_at_a_time(environ, start):
        with ONE:  # a number taken from a count is right only when nobody counts meanwhile
            return whole(environ, start)
    return one_at_a_time
app = _in_turn(app)
'''


def _plan(file, entry, thing, alike, alike_value, value, amount, approved, over, approve, health, rules):
    one, made = f"{thing}_id", f"POST /{thing}s"
    types = {one: "id_ref", alike: "text", value: "number", approved: "boolean", over: "boolean"}
    ids = {one: ReplyId(from_route=made, field=one)}
    whole = {"reply": list(types), "reply_types": types}
    routes = [
        _route("GET", health, file=file, reply=["ok"], reply_types={"ok": "boolean"}),
        _route("POST", f"/{thing}s", file=file, request=[alike, value], required=[alike, value], request_types={alike: "text", value: "number"},
               sample={alike: alike_value, value: amount}, **whole),
        _route("GET", f"/{thing}s", file=file, reply=[f"{thing}s"], reply_types={f"{thing}s": "list"}, needs_first=[made]),
        _route("GET", f"/{thing}s/{{{one}}}", file=file, id_sources=ids, **whole),
        _route("POST", f"/{thing}s/{{{one}}}/{approve}", file=file, id_sources=ids, **whole),
        _route("PUT", f"/{thing}s/{{{one}}}/{value}", file=file, request=[value], required=[value], request_types={value: "number"},
               sample={value: amount}, id_sources=ids, **whole),
    ]
    keys = [r.key() for r in routes]
    return WorkPlan(
        files=[PlannedFile(path=file, purpose="app")], routes=routes,
        capabilities=[CapabilityPlan(capability_id="desk", approach="x", routes=keys[1:])],
        readiness={"health_route": keys[0], "open_routes": keys}, data_dir_setting="KEPT_IN", app_entry=entry,
        records=[PlannedRecord.model_validate({"record": thing, "states": [{"name": "kept", "end": True}], "rules": rules})])


RULES = {
    "orders": second_time("order", corrected=[{"field": "amount", "changes": ["its approval is asked again", "over the limit or not is judged again"]}], time_field="made_at"),
    "doses": second_time("dose", corrected=[{"field": "milligrams", "changes": ["the check of it is asked again", "too high or not is judged again"]}]),
}


def _orders_plan():
    return _plan("desk.py", "desk:app", "order", "ref", "PO-7", "amount", 400.0, "approved", "over", "approve", "/health", RULES["orders"])


def _doses_plan():
    return _plan("ward.py", "ward:app", "dose", "bed", "4B", "milligrams", 20.0, "checked", "high", "check", "/alive", RULES["doses"])


DESKS = {"orders": _Product("orders", _orders_plan, {"desk.py": ORDERS}, ["desk"], "prototype"),
         "doses": _Product("doses", _doses_plan, {"ward.py": DOSES}, ["desk"], "prototype")}
#: product: the record's word, the value, the right one, which the judgment turns on, the approval, the judgment, the route that approves.
WORDS = {"orders": ("order", "amount", 1500.0, "approved", "over", "approve"), "doses": ("dose", "milligrams", 80.0, "checked", "high", "check")}
#: The line of the product that keeps each answer, and what stands there when it is forgotten.
PLANTED = {
    "a duplicate": {"orders": ("if any(o[\"ref\"] == b.ref for o in KEPT.values()):", "if False:"), "doses": ("if bed in [d[\"bed\"] for d in KEPT.values()]:", "if False:")},
    "a stale approval": {"orders": ("    order[\"approved\"] = False\n", ""), "doses": ("            dose[\"checked\"] = False\n", "")},
    "a stale judgment": {"orders": ("    order[\"over\"] = b.amount > 1000\n", ""), "doses": ("            dose[\"high\"] = dose[\"milligrams\"] > 50\n", "")},
}
CAUGHT_BY = {"a duplicate": "sent_twice", "a stale approval": "approved_then_corrected", "a stale judgment": "judged_again"}


def _stories(name):
    thing, value, other, approved, over, approve = WORDS[name]
    make, one = f"POST /{thing}s", f"/{thing}s/{{{thing}_id}}"
    first, right = {"name": "first", "call": make}, {"name": "right", "call": f"PUT {one}/{value}", "send": {value: other}}
    read = {"name": "read", "call": f"GET {one}"}
    raw = [
        {"id": "sent_twice", "tries": ["a1"], "steps": [first, {**first, "name": "again", "outcome": "either"},
                                                        {"name": "all", "call": f"GET /{thing}s", "expect": [{"field": f"{thing}s", "count": 1}]}]},
        {"id": "approved_then_corrected", "tries": ["a4"], "steps": [
            first, {"name": "approved", "call": f"POST {one}/{approve}", "expect": [{"field": approved, "equals": True}]}, right,
            {**read, "expect": [{"field": approved, "equals": False}, {"field": value, "equals": other}]}]},
        {"id": "judged_again", "tries": ["a5"], "steps": [first, right, {**read, "expect": [{"field": over, "equals": True}]}]},
    ]
    return [Story.model_validate({"covers": [{"capability_id": "desk", "requirement": 0}], **story}) for story in raw]


@pytest.mark.parametrize("name", list(DESKS))
def test_a_product_that_keeps_its_answers_passes_every_story(tmp_path, name):
    plan = DESKS[name].plan()
    assert qa_story.story_faults(_stories(name), plan) == []
    receipt = _run(tmp_path, DESKS[name], stories=_stories(name))
    assert receipt.status == "PASS" and receipt.notes == [], [(r.item_id, r.unmet) for r in receipt.results + receipt.notes if r.unmet]


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("fault", list(PLANTED))
def test_what_only_shows_the_second_time_is_caught(tmp_path, name, fault):
    ((file, text),) = DESKS[name].files.items()
    old, new = PLANTED[fault][name]
    assert text.count(old) == 1
    receipt = _run(tmp_path, DESKS[name], files={file: text.replace(old, new)}, stories=_stories(name))
    assert receipt.status == "PASS", "a route's own test sees nothing of it, and a story holds no build"
    assert [_name(note) for note in receipt.notes if note.ran] == [f"test_story_{CAUGHT_BY[fault]}"]


# ---- what the Architect is given, and what is told of it ----------------------


@pytest.mark.parametrize("name", list(DESKS))
def test_each_thing_a_story_can_try_has_an_id(name):
    thing, value, *_ = WORDS[name]
    rules = RULES[name]
    changes = rules["corrected"][0]["changes"]
    lines = [f"{thing}. Can there be two: {rules['can_there_be_two']}", f"{thing}. Two at the same moment: {rules['two_at_once']}",
             f"{thing}. Refused, then raised again: {rules['refused_then_raised_again']}", *(f"{thing}. When {value} is corrected: {c}" for c in changes)]
    if rules.get("time_field"):
        lines.append(f"{thing}. A rule about time goes by made_at: just before the time, at it and after it")
    lines += [f"{thing}. Must never happen: {' '.join(line.split())}" for line in rules["must_never_happen"]]
    plan = DESKS[name].plan()
    assert work_plan.second_time_answers(plan) == {f"a{n}": line for n, line in enumerate(lines, 1)}
    plan.records[0].rules = None  # a plan from before
    assert work_plan.second_time_answers(plan) == {}


def _root(tmp_path, monkeypatch, name, rules):
    product = running.PRODUCTS[name]
    record = PlannedRecord.model_validate({"record": "it", "states": [{"name": "kept", "end": True}], "rules": rules})
    told = product.plan().model_copy(update={"records": [record]})
    monkeypatch.setitem(running.PRODUCTS, name, SimpleNamespace(caps=product.caps, level=product.level, files=product.files, plan=lambda: told))
    root = running.product_with_a_plan(tmp_path / "product", name)
    reply, made = _reply(root), {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    reply["stories"][0]["steps"] = [{"name": "one", "call": made}, {"name": "two", "call": made, "outcome": "refused"}]
    return root, tmp_path / "qa", reply, work_plan.second_time_answers(told)


@pytest.mark.parametrize("name", NAMES)
def test_an_answer_no_story_tries_is_told_with_the_architects_reason(tmp_path, monkeypatch, name):
    root, qa, reply, answers = _root(tmp_path, monkeypatch, name, second_time(time_field="made_at"))
    reply["stories"][0]["tries"] = ["a1", "a99"]
    reply["not_tried"] = [{"answer": "a2", "why": "one desk\n does it", "kind": "does_not_apply"}, {"answer": "a1", "why": "it is tried all the same", "kind": "no_route"}]
    seat = Scripted([reply])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    system, user = (m["content"] for m in seat.prompts[0])
    assert all(user.count(f"- [{key}] {line}\n") == 1 for key, line in answers.items()) and len(answers) > 4
    assert "at most twelve" in " ".join(system.split()) and qa_story.MAX_STORIES == 12
    # a99 is no answer of the plan: the story that names it cannot stand and falls away, so a1 is left with his reason.
    left = [f"{answers['a1']} Not tried: it is tried all the same", f"{answers['a2']} Not tried: one desk does it",
            *(f"{answers[k]} Not tried: no reason was given" for k in answers if k not in ("a1", "a2"))]
    brief = qa_brief.load_qa_brief(qa)
    assert brief.answers_untried == left and "a99" not in " ".join(left) and brief.stories == []
    assert '"tries"' not in (qa / qa_brief.qa_gen.QA_TESTING_MODULE_NAME).read_text(encoding="utf-8")
    # The report stays when the lists are sealed again.
    qa_brief.seal_again(root, qa, [])
    assert qa_brief.load_qa_brief(qa).answers_untried == left


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("wrong, said", [
    ({"tries": ["a99"]}, "story tried_twice: tries 'a99', which is no answer or rule of the plan"),
    ({"tries": ["[r7] POST /x"]}, "story tried_twice: tries 'r7', which is no answer or rule of the plan"),
    ({"safety": ["a1", "a99"]}, "\"safety\" names 'a99', which is no answer or rule of the plan"),
    ({"safety": None}, "\"safety\" is missing: list the ids that guard people, money or somebody else's data, or [] when none does"),
], ids=["tries", "tries_a_door", "safety", "no_safety"])
def test_an_id_that_is_none_of_the_plan_or_no_safety_goes_back_to_the_architect(tmp_path, monkeypatch, name, wrong, said):
    root, qa, reply, answers = _root(tmp_path, monkeypatch, name, second_time())
    good = {**reply, "stories": [{**reply["stories"][0], "tries": ["a1", "[a2]"]}], "safety": ["a1", "[a2]"]}
    bad = {**good, "stories": [{**good["stories"][0], **{k: v for k, v in wrong.items() if k == "tries"}}]}
    bad.update({k: v for k, v in wrong.items() if k == "safety"})
    bad = {k: v for k, v in bad.items() if v is not None}
    seat = Scripted([bad, good])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert said in seat.prompts[1][-1]["content"] and "a1" in answers
    brief = qa_brief.load_qa_brief(qa)
    assert (brief.safety, brief.stories[0].tries) == (["a1", "a2"], ["a1", "a2"])


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("kind", ["does_not_apply", "no_route", "plan_contradicts", "no_room"])
def test_an_answer_no_story_tries_goes_back_until_he_says_why_in_one_word(tmp_path, monkeypatch, name, kind):
    root, qa, reply, _answers = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"] = [{**reply["stories"][0], "tries": ["a1"]}]
    bad = {**reply, "not_tried": [{"answer": "a2", "why": "the Architect's own reason"}]}
    good = {**reply, "not_tried": [{"answer": "a2", "why": "the Architect's own reason", "kind": kind}]}
    seat = Scripted([bad, good])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert "not_tried 'a2': \"kind\" says in one word why no story can try it" in seat.prompts[1][-1]["content"]
    assert [(e.answer, e.kind) for e in qa_brief.load_qa_brief(qa).not_tried if e.answer == "a2"] == [("a2", kind)]


@pytest.mark.parametrize("name", NAMES)
def test_a_story_that_falls_away_leaves_its_answers_untried(tmp_path, monkeypatch, name):
    root, qa, reply, answers = _root(tmp_path, monkeypatch, name, second_time())
    broken = json.loads(json.dumps({**reply["stories"][0], "id": "broken", "tries": ["a3"]}))
    broken["steps"][0]["call"] = "POST /nowhere"
    reply["stories"] = [{**reply["stories"][0], "tries": ["a1"]}, broken]
    reply["not_tried"] = [{"answer": "a2", "why": "no room", "kind": "no_room"}, {"answer": "a3"}]
    qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
    brief = qa_brief.load_qa_brief(qa)
    assert [s.id for s in brief.stories] == ["tried_twice"]
    assert brief.answers_untried == [
        f"{answers['a2']} Not tried: no room", *(f"{answers[k]} Not tried: no reason was given" for k in answers if k not in ("a1", "a2"))]

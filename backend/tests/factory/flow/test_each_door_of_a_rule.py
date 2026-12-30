"""Each way in to what a rule forbids is named in the plan (``work_plan.RuleDoors``).

Two unlike products throughout: a club whose holders give roles, and a store room whose
stock is counted.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from app.factory.flow import plan_review, qa_brief, qa_story, rules, work_plan
from tests.factory.flow import audited_products as running
from tests.factory.flow.audited_products import NAMES
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted, plan_text, verdict, write_inputs
from tests.factory.flow.test_one_extensive_plan import NOTHING, _order
from tests.factory.flow.test_flow_run_step6 import _reply


def _route(method, path, **more):
    ids = {name: {"from_route": made, "field": name} for name, made in more.pop("ids", {}).items()}
    return {"method": method, "path": path, "file": "app.py", "purpose": "does it", "id_sources": ids, **more}


def _made(path, name):
    return _route("POST", path, reply=[name, "state"], reply_types={name: "id_ref", "state": "text"})


#: product: its record, what makes one, the rule, the page action, its routes, and the route that belongs to no record.
CLUB = {"record": "member", "maker": "POST /members", "door": "POST /members/{member_id}/role", "rule": "only a holder gives this role",
        "page": "the role list on the member's page", "apart": "POST /notices",
        "routes": [_made("/members", "member_id"), _route("POST", "/members/{member_id}/role", ids={"member_id": "POST /members"}, reply=["state"], reply_types={"state": "text"}),
                   _route("DELETE", "/members/{member_id}", ids={"member_id": "POST /members"}),
                   _route("GET", "/members/{member_id}", ids={"member_id": "POST /members"}), _route("POST", "/notices")]}
STORE = {"record": "count", "maker": "POST /rooms/{room_id}/counts", "door": "PUT /rooms/{room_id}/counts/{count_id}", "rule": "a count is never below nothing",
         "page": "the correct button beside a count", "apart": "POST /rooms",
         "routes": [_made("/rooms", "room_id"),
                    _route("POST", "/rooms/{room_id}/counts", ids={"room_id": "POST /rooms"}, reply=["count_id", "state"], reply_types={"count_id": "id_ref", "state": "text"}),
                    _route("PUT", "/rooms/{room_id}/counts/{count_id}", ids={"room_id": "POST /rooms", "count_id": "POST /rooms/{room_id}/counts"},
                           reply=["state"], reply_types={"state": "text"}),
                    _route("DELETE", "/rooms/{room_id}/counts/{count_id}", ids={"room_id": "POST /rooms", "count_id": "POST /rooms/{room_id}/counts"}),
                    _route("GET", "/rooms")]}
PRODUCTS = {"club": CLUB, "store room": STORE}


def _keys(product):
    return [f"{r['method']} {r['path']}" for r in product["routes"]]


def _raw(name, routes=None, move=None, **door):
    product = PRODUCTS[name]
    doors = [{"rule": product["rule"], "routes": [product["door"]] if routes is None else routes, **door}] if routes != [] else []
    moves = [{"to": "gone", "by": "a person", "route": move}]
    return {"files": [{"path": "app.py", "purpose": "the app"}], "routes": copy.deepcopy(product["routes"]), "data_dir_setting": "HOME_DIR", "app_entry": "app:app",
            "capabilities": [{"capability_id": "one", "files": ["app.py"], "routes": _keys(product), "approach": "x"}],
            "records": [{"record": product["record"], "rules": second_time(product["record"], doors=doors),
                         "states": [{"name": "kept", "moves": moves}, {"name": "gone", "end": True}]}]}


def _told(name, raw):
    try:
        work_plan.check_plan(work_plan.parse_plan(raw), _order(PRODUCTS[name]["record"]), NOTHING)
    except work_plan.PlanError as err:
        return str(err)
    return ""


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_doors_stand_in_the_plan(name):
    product = PRODUCTS[name]
    raw = _raw(name, [product["maker"], product["door"]], page_actions=[product["page"]])
    assert _told(name, raw) == ""
    line = f"- {product['record']}. Rule: {product['rule']}. Kept on: `{product['maker']}`, `{product['door']}`"
    text = work_plan.render_plan(work_plan.parse_plan(raw), _order(product["record"]))
    assert text.splitlines().count(f"{line}; on the page: {product['page']}") == 1
    raw["records"][0]["rules"]["doors"][0]["page_actions"] = []
    assert line in work_plan.render_plan(work_plan.parse_plan(raw), _order(product["record"])).splitlines()


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("routes,door,said", [
    (["POST /nowhere"], {}, "these doors are no route of the plan: POST /nowhere"),
    (None, {"rule": " "}, 'has a rule or a page action in "doors" with no words'),
    (None, {"page_actions": ["the form", " "]}, 'has a rule or a page action in "doors" with no words'),
])
def test_a_door_that_is_none_comes_back(name, routes, door, said):
    told = _told(name, _raw(name, routes, **door))
    assert said in told and repr(PRODUCTS[name]["record"]) in told


# ---- a door the plan left out is shown to the Architect -----------------------


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_route_that_writes_and_is_no_door_is_named(name):
    product = PRODUCTS[name]
    plan = work_plan.parse_plan(_raw(name))
    of_it = [k for k in _keys(product) if k != product["apart"] and not k.startswith("GET ")]
    left = [k for k in of_it if k != product["door"]]
    assert product["maker"] in left
    assert work_plan.record_writes(plan) == [
        f"record {product['record']!r} is written to by {', '.join(of_it)}; no rule of it names as a door: {', '.join(left)}",
        f"these routes write and the plan links them to no record of the list: {product['apart']}"]
    whole = work_plan.parse_plan(_raw(name, of_it))
    assert work_plan.record_writes(whole)[0] == f"record {product['record']!r} is written to by {', '.join(of_it)}"


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_record_is_linked_by_its_moves_too_and_one_with_no_link_says_so(name):
    product = PRODUCTS[name]
    moved = work_plan.record_writes(work_plan.parse_plan(_raw(name, [], move=product["door"])))
    assert product["maker"] in moved[0] and product["door"] in moved[0].split("no rule of it names")[1]
    # By the route that makes it alone, the ones that work on what it made are found as well.
    by_maker = work_plan.record_writes(work_plan.parse_plan(_raw(name, [product["maker"]])))
    assert product["door"] in by_maker[0] and by_maker[1].endswith(f": {product['apart']}")
    raw = _raw(name, [])
    (alone, rest) = work_plan.record_writes(work_plan.parse_plan(raw))
    assert alone == f"record {product['record']!r} is written to by no route the plan links to it"
    assert rest.split(": ", 1)[1].split(", ") == [key for key in _keys(product) if not key.startswith("GET ")]
    raw["records"][0].pop("rules")  # a plan from before
    assert work_plan.record_writes(work_plan.parse_plan(raw))[0] == alone
    raw["records"] = []
    assert work_plan.record_writes(work_plan.parse_plan(raw)) == []


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_route_that_is_sent_the_records_id_is_shown_under_it(name):
    product, raw = PRODUCTS[name], _raw(name)
    apart = next(r for r in raw["routes"] if f"{r['method']} {r['path']}" == product["apart"])
    source = next(s for r in raw["routes"] for s in r.get("id_sources", {}).values() if s["from_route"] == product["maker"])
    apart["id_sources"] = {**apart.get("id_sources", {}), source["field"]: source}
    facts = work_plan.record_writes(work_plan.parse_plan(raw))
    assert len(facts) == 1 and f", and named in what is sent to {product['apart']}" in facts[0]
    assert product["apart"] in facts[0].split("names as a door: ")[1]


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_architect_sees_it_beside_the_plan(tmp_path, name):
    ids = ("cap_a", "cap_b")
    lines = "\n".join(f"- `{key}` -> `app/cap_a.py`: does it. Capability: cap_a" for key in _keys(PRODUCTS[name]))
    write_inputs(tmp_path, ids=ids, plan=plan_text(ids).replace("\n\n## Capability mapping", f"\n{lines}\n\n## Capability mapping"))
    target = tmp_path / work_plan.PLAN_JSON_RELPATH
    ours = _raw(name)
    raw = json.loads(target.read_text(encoding="utf-8"))
    ids_of = {(r["method"], r["path"]): r["id_sources"] for r in ours["routes"]}
    for route in raw["routes"]:
        route["id_sources"] = ids_of.get((route["method"], route["path"]), {})
    target.write_text(json.dumps({**raw, "records": ours["records"]}), encoding="utf-8")
    seat = Scripted([verdict("feedback"), verdict("pass")])
    done = plan_review.review_plan(tmp_path, build_id="b", reviewer=seat, writer_revise=lambda _said: None, reply_returns=0)
    facts = done.rounds[0].facts.record_writes
    assert PRODUCTS[name]["maker"] in facts[0].split("no rule of it names as a door: ")[1]
    assert all(json.dumps(fact, ensure_ascii=False) in seat.prompts[0][1]["content"] for fact in facts)


# ---- a named door no story tries is told --------------------------------------


def _story(*steps, tries=("r1",)):
    return qa_story.Story.model_validate({"id": "one", "covers": [{"level_item": 0}], "tries": list(tries), "steps": list(steps)})


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_named_door_that_no_story_tries_is_told(name):
    product = PRODUCTS[name]
    maker, door = product["maker"], product["door"]
    plan = work_plan.parse_plan(_raw(name, [maker, door, door]))
    told = {key: f"record {product['record']!r}, rule {product['rule']!r}: no story tries it on {key}" for key in (maker, door)}
    first, passing = {"name": "first", "call": maker}, {"name": "then", "call": door}
    assert qa_story.untried_doors([], plan) == [told[maker], told[door]]
    # Passing through a door on the way tries nothing.
    assert qa_story.untried_doors([_story(first, passing)], plan) == [told[maker], told[door]]
    for outcome in ("refused", "either"):
        assert qa_story.untried_doors([_story(first, {**passing, "outcome": outcome})], plan) == [told[maker]]
    looked = {**passing, "expect": [{"field": "state", "equals": "kept"}]}
    assert qa_story.untried_doors([_story(first, looked)], plan) == [told[maker]]
    # One that looks there at something else, and does not say it tries this rule, has not tried it.
    assert qa_story.untried_doors([_story(first, looked, tries=())], plan) == [told[maker], told[door]]
    # What a later step checks of an earlier one looks at the earlier one too.
    for form in ("same_as", "differs_from"):
        later = {**passing, "expect": [{"field": "state", form: {"step": "first", "field": "state"}}]}
        assert qa_story.untried_doors([_story(first, later)], plan) == []
    assert qa_story.untried_doors([], work_plan.parse_plan(_raw(name, []))) == []
    raw = _raw(name, [door])
    raw["records"][0]["rules"]["doors"][0]["page_actions"] = ["the form for many"]
    assert ["'the form for many'" in line for line in qa_story.untried_doors([], work_plan.parse_plan(raw))] == [False, True]


@pytest.mark.parametrize("name", NAMES)
def test_the_sealed_brief_holds_the_untried_doors_also_when_it_is_sealed_again(tmp_path, monkeypatch, name):
    """Two products that run: building sites and a shelf of papers."""
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    product = running.PRODUCTS[name]
    plan = product.plan()
    other = next(r.key() for r in plan.routes if r.key() not in (made, "GET /health"))
    doors = [{"rule": "never two alike", "routes": [made, other]}]
    record = work_plan.PlannedRecord.model_validate(
        {"record": "it", "states": [{"name": "kept", "end": True}], "rules": second_time(doors=doors)})
    told = plan.model_copy(update={"records": [record]})
    monkeypatch.setitem(running.PRODUCTS, name, SimpleNamespace(caps=product.caps, level=product.level, files=product.files, plan=lambda: told))
    root, qa = running.product_with_a_plan(tmp_path / "product", name), tmp_path / "qa"
    reply = _reply(root)
    reply["stories"][0]["steps"] = [{"name": "one", "call": made}, {"name": "two", "call": made, "outcome": "refused"}]
    reply["stories"][0]["tries"] = ["r1"]
    qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
    left = [f"record 'it', rule 'never two alike': no story tries it on {other}"]
    assert qa_brief.load_qa_brief(qa).doors_untried == left
    # The plan in force may have changed since: the report is of that plan.
    monkeypatch.setattr(qa_story, "untried_doors", lambda stories, plan: [f"{len(stories)} told again"])
    qa_brief.seal_again(root, qa, [])
    assert qa_brief.load_qa_brief(qa).doors_untried == ["1 told again"]


@pytest.mark.parametrize("seat,words", [
    (rules.PLAN_RULES, 'In "doors" name for each rule every way in to what it forbids'),
    (plan_review._TEACHING, "ask of each such route whether the rule could be broken there"),
])
def test_both_seats_are_told_what_a_door_is(seat, words):
    assert words in " ".join(seat.split())

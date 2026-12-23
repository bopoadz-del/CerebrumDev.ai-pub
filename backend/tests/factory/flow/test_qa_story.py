"""The stories of step 6 (``qa_story``): a user's work across several routes.

Run through the real Tester on the three invented products of ``test_qa_gen``.
Each fault planted here passes every test of a single route and is seen only by
a story; the correct product passes the same story.
"""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from app.factory.flow import qa_brief, qa_gen, qa_story
from app.factory.flow.qa_story import Story

from .test_qa_gen import PRODUCTS, SEED, _failed, _name, _not_run, _order, _run


def _step(name, call, **facts):
    return {"name": name, "call": call, **facts}


def _from(step, field):
    return {"step": step, "field": field}


COVER = {"capability_id": "sites", "requirement": 0}
CHIEF = {"email": "chief@example.org", "password": "chief-long-pass"}

# sites: a token per person. The sample person may not seal; the chief may.
SEALED_BY_THE_CHIEF = {"id": "sealed_by_the_chief", "covers": [COVER], "steps": [
    _step("chief_made", "POST /users", send=CHIEF),
    _step("chief_in", "POST /login", send=CHIEF, signs_in="chief"),
    _step("first", "POST /sites", send={"name": "North"}),
    _step("second", "POST /sites", send={"name": "South"}, expect=[{"field": "site_id", "differs_from": _from("first", "site_id")}]),
    _step("not_you", "POST /sites/{site_id}/seal", outcome="refused"),
    _step("sealed", "POST /sites/{site_id}/seal", person="chief", ids={"site_id": _from("first", "site_id")},
          expect=[{"field": "sealed", "equals": True}, {"field": "site_id", "same_as": _from("first", "site_id")}]),
    _step("listed", "GET /sites", expect=[{"field": "name", "equals": "North"}]),
]}
# tides: no sign-in. Two readings of one station are two readings.
TWO_READINGS = {"id": "two_readings", "covers": [{"capability_id": "log", "requirement": 0}], "steps": [
    _step("low", "POST /readings", send={"station": "pier-9", "metres": 1.5}),
    _step("high", "POST /readings", send={"station": "pier-9", "metres": 4.25}, expect=[{"field": "metres", "equals": 4.25}]),
    _step("found", "GET /search", send={"station": "pier-9"}, expect=[{"field": "matches", "count": 2}]),
]}
# shelf: the sign-in is a cookie. A number given to a removed paper is not given to another.
KEEPER_SHREDS = {"id": "keeper_shreds", "covers": [{"capability_id": "papers", "requirement": 0}], "steps": [
    _step("keeper_in", "POST /session", send={"name": "Keeper"}, signs_in="keeper"),
    _step("deed", "POST /papers"),
    _step("will", "POST /papers", send={"title": "Will"}),
    _step("not_you", "POST /papers/{paper_id}/shred", outcome="refused"),
    _step("shredded", "POST /papers/{paper_id}/shred", person="keeper", ids={"paper_id": _from("deed", "paper_id")},
          expect=[{"field": "shredded", "equals": True}]),
    _step("map", "POST /papers", send={"title": "Map"}),
    _step("still_there", "GET /papers/{paper_id}", ids={"paper_id": _from("will", "paper_id")}, expect=[{"field": "title", "equals": "Will"}]),
]}
_NUMBERED = ("shelf.py", '    pid = "paper-%d" % (len(PAPERS) + 1)\n', '    COUNT.append(1); pid = "paper-%d" % len(COUNT)\n')
_COUNTER = ("shelf.py", "PAPERS = {}\n", "PAPERS = {}\nCOUNT = []\n")


def _files(name, *changes):
    files = dict(PRODUCTS[name].files)
    for path, old, new in changes:
        assert files[path].count(old) == 1
        files[path] = files[path].replace(old, new)
    return files


def _story(raw, **changes):
    return Story.model_validate({**copy.deepcopy(raw), **changes})


CASES = {
    "sites": (SEALED_BY_THE_CHIEF, [], [("main.py", '!= "chief@example.org":', '!= "nobody":')], "/seal as chief answered 403"),
    "tides": (TWO_READINGS, [], [("app.py", "        rid = len(R) + 1\n", '        rid = R.setdefault(station, len(R) + 1) if False else 1\n')],
              "'matches' holds 1 records, not 2"),
    "shelf": (KEEPER_SHREDS, [_NUMBERED, _COUNTER], [], "'title' is 'Map', not 'Will'"),
}


@pytest.mark.parametrize("name", list(CASES))
def test_a_story_passes_on_a_correct_product_and_names_the_fault_no_route_test_sees(tmp_path, name):
    raw, right, wrong, said = CASES[name]
    story = _story(raw)
    assert qa_story.story_faults([story], PRODUCTS[name].plan()) == []
    (tmp_path / "right").mkdir(), (tmp_path / "wrong").mkdir()
    good = _run(tmp_path / "right", PRODUCTS[name], files=_files(name, *right), stories=[story])
    assert good.status == "PASS", [(r.item_id, r.unmet) for r in good.results if r.unmet]
    bad = _run(tmp_path / "wrong", PRODUCTS[name], files=_files(name, *wrong), stories=[story])
    assert _failed(bad) == {qa_story.test_name(story.id)} and not _not_run(bad)
    unmet = next(r.unmet for r in bad.results if _name(r) == qa_story.test_name(story.id))
    assert said in unmet[0] and "(after " in unmet[0]


@pytest.mark.parametrize("person,answer", [("chief", "PASS"), (None, "FAIL")])
def test_each_step_is_done_by_the_person_it_names(tmp_path, person, answer):
    steps = copy.deepcopy(SEALED_BY_THE_CHIEF["steps"])
    steps[5].pop("person")
    if person:
        steps[5]["person"] = person
    receipt = _run(tmp_path, PRODUCTS["sites"], stories=[_story(SEALED_BY_THE_CHIEF, steps=steps)])
    assert receipt.status == answer


@pytest.mark.parametrize("order,answer", [(("refused", "works"), "PASS"), (("works", "refused"), "FAIL")])
def test_what_must_come_first_is_done_for_a_step_that_works_and_never_for_one_that_must_be_refused(tmp_path, order, answer):
    """GET /sites needs POST /sites first in the plan. On a product that refuses
    the list while there is none, the refusal is seen, and then the list works.
    The other way round the site made for the first step is there for the second."""
    files = _files("sites", ("main.py", '    return list(store.load("sites").values())\n',
                             '    if not store.load("sites"):\n        raise HTTPException(status_code=409, detail="none")\n'
                             '    return list(store.load("sites").values())\n'))
    sample = next(r for r in PRODUCTS["sites"].plan().routes if r.key() == "POST /sites").sample
    shown = {"refused": {"outcome": "refused"}, "works": {"expect": [{"field": "floors", "equals": sample["floors"]}]}}
    story = _story(SEALED_BY_THE_CHIEF, id="none_and_one", steps=[
        _step(f"step_{n}", "GET /sites", **shown[kind]) for n, kind in enumerate(order)])
    assert _run(tmp_path, PRODUCTS["sites"], files=files, stories=[story]).status == answer


@pytest.mark.parametrize("call,made_by", [("GET /sites/{site_id}", "sites"), ("GET /sites/{site_id}/visits/{visit_id}", "visits")])
def test_a_story_whose_records_cannot_be_made_is_not_run_and_never_passed(tmp_path, call, made_by):
    line = {"sites": '    sid = "s%d" % (len(sites) + 1)\n', "visits": '    vid = "v%d" % (len(visits) + 1)\n'}[made_by]
    files = _files("sites", ("main.py", line, '    raise HTTPException(status_code=500, detail="no")\n'))
    story = _story(SEALED_BY_THE_CHIEF, id="read_it", steps=[
        _step("up", "GET /health", expect=[{"field": "ok", "equals": True}]), _step("read", call)])
    receipt = _run(tmp_path, PRODUCTS["sites"], files=files, stories=[story])
    assert qa_story.test_name("read_it") in _not_run(receipt) and receipt.status == "FAIL"


@pytest.mark.parametrize("reading,search_answers", [("422 Refused", True), ("422 Refused", False), ("500 Broken", True)])
def test_a_refused_first_route_stops_no_story_and_the_step_itself_is_judged(tmp_path, reading, search_answers):
    """GET /search needs POST /readings first in the plan. A product that
    refuses the reading may still answer the search. When it refuses the search
    too, the story fails there and says what was refused before it. A reading
    that breaks the product stops the story: it is not run, so never passed."""
    checked = "        if not 0 <= metres <= 15:\n"
    changes = [("app.py", checked, f'        return _answer(start_response, "{reading}", {{}})\n' + checked)]
    if not search_answers:
        changes.append(("app.py", "        if not station:\n", "        if not station or not R:\n"))
    story = _story(TWO_READINGS, id="search_only", steps=[
        _step("page", "GET /"), _step("found", "GET /search", expect=[{"field": "matches", "count": 0}])])
    receipt = _run(tmp_path, PRODUCTS["tides"], files=_files("tides", *changes), stories=[story])
    [told] = [r for r in receipt.results if _name(r) == qa_story.test_name("search_only")]
    assert told.ran is (reading != "500 Broken")
    assert bool(told.unmet) is not (told.ran and search_answers)
    if not search_answers:
        assert "GET /search answered 422" in told.unmet[0]
        assert "POST /readings, which must come first, answered 422" in told.unmet[0]


_KNOWN = "        rid = len(R) + 1\n"
_AGAIN = "        same = [r for r in R.values() if (r['station'], r['metres']) == (station, metres)]\n        if same:\n            return _answer(start_response, {}, same[0])\n" + _KNOWN


@pytest.mark.parametrize("answer,passes,said", [
    ('"200 OK"', True, ""), ('"409 Conflict"', True, ""), ('"500 Broken"', False, "POST /readings answered 500"), (None, False, "'matches' holds 2 records, not 1"),
])
def test_a_thing_sent_twice_may_be_refused_or_answered_again_and_must_count_once(tmp_path, answer, passes, said):
    """The second send is right when it is refused and right when it is answered
    as already done. It is wrong when it counts twice, or breaks the product."""
    twice = {"station": "pier-9", "metres": 1.5}
    story = _story(TWO_READINGS, id="sent_twice", steps=[
        _step("once", "POST /readings", send=twice), _step("again", "POST /readings", send=twice, outcome="either"),
        _step("found", "GET /search", send={"station": "pier-9"}, expect=[{"field": "matches", "count": 1}])])
    assert qa_story.story_faults([story], PRODUCTS["tides"].plan()) == []
    files = _files("tides", *([("app.py", _KNOWN, _AGAIN.format(answer))] if answer else []))
    receipt = _run(tmp_path, PRODUCTS["tides"], files=files, stories=[story])
    [told] = [r for r in receipt.results if _name(r) == qa_story.test_name("sent_twice")]
    assert told.ran and bool(told.unmet) is not passes
    assert passes or said in told.unmet[0]


# ---- the facts code checks about a story against the plan -------------------


def _changed(change):
    raw = copy.deepcopy(SEALED_BY_THE_CHIEF)
    change(raw["steps"])
    return Story.model_validate(raw)


@pytest.mark.parametrize("change,said", [
    (lambda s: s[2].update(call="POST /towers"), "calls 'POST /towers', which is not a route of the plan"),
    (lambda s: s[2].update(send={"colour": "red"}), "sends 'colour', which POST /sites does not take"),
    (lambda s: s[4].update(send={"site_id": "s1"}), "sends 'site_id'"),
    (lambda s: s[2].update(ids={"visit_id": _from("chief_made", "email")}), "gives an id for 'visit_id'"),
    (lambda s: s[5].update(ids={"site_id": _from("listed", "site_id")}), "from 'listed', which is not an earlier step"),
    (lambda s: s[5].update(ids={"site_id": _from("not_you", "site_id")}), "from step 'not_you', which is or may be refused"),
    (lambda s: s[5].update(ids={"site_id": _from("first", "visit_id")}), "whose route POST /sites does not reply with it"),
    (lambda s: s[2].update(person="chairman"), "is done by 'chairman', whom no earlier step signs in"),
    (lambda s: s[2].update(signs_in="builder"), "signs in 'builder' by POST /sites, which is not the plan's sign-in route"),
    (lambda s: s[1].update(outcome="refused"), "signs in 'chief' by a call that is or may be refused"),
    (lambda s: s[1].update(outcome="either"), "signs in 'chief' by a call that is or may be refused"),
    (lambda s: s[4].update(expect=[{"field": "sealed", "equals": True}]), "has outcome 'refused' and still expects"),
    (lambda s: s[3].update(outcome="either"), "has outcome 'either' and still expects"),
    (lambda s: (s[3].update(outcome="either", expect=[]), s[5].update(ids={"site_id": _from("second", "site_id")})), "from step 'second', which is or may be refused"),
    (lambda s: s[6].update(outcome="either", expect=[]), "may work or be refused, and no later step expects what must hold"),
    (lambda s: s[2].update(expect=[{"field": "owner", "equals": "me"}]), "expects 'owner', which POST /sites does not reply with"),
    (lambda s: s[2].update(expect=[{"field": "floors", "count": 2}]), "counts 'floors', which the plan does not type as a list"),
    (lambda s: s[2].update(expect=[{"field": "floors", "equals": "three"}]), "expects 'three' of 'floors', which the plan types as whole_number"),
    (lambda s: s[2].update(expect=[{"field": "floors", "equals": True}]), "expects True of 'floors'"),
    (lambda s: s[2].update(expect=[{"field": "name", "equals": 7}]), "expects 7 of 'name', which the plan types as text"),
    (lambda s: s[5].update(expect=[{"field": "sealed", "equals": "yes"}]), "expects 'yes' of 'sealed', which the plan types as boolean"),
    (lambda s: s[3].update(expect=[{"field": "name", "differs_from": _from("nowhere", "name")}]), "from 'nowhere', which is not an earlier step"),
    (lambda s: s[3].update(expect=[{"field": "name", "same_as": _from("first", "colour")}]), "takes 'colour' from step 'first'"),
])
def test_a_story_the_plan_cannot_carry_is_named_with_its_step(change, said):
    plan = PRODUCTS["sites"].plan()
    faults = qa_story.story_faults([_changed(change)], plan)
    assert [f for f in faults if said in f and f.startswith("story sealed_by_the_chief, step ")], faults
    assert qa_story.story_faults([_changed(lambda s: None)], plan) == []


@pytest.mark.parametrize("want", [
    {"field": "matches", "equals": "x"}, {"field": "matches", "same_as": _from("low", "station")},
    {"field": "matches", "differs_from": _from("low", "station")},
])
def test_a_list_is_counted_and_never_compared(want):
    raw, plan = copy.deepcopy(TWO_READINGS), PRODUCTS["tides"].plan()
    raw["steps"][2]["expect"] = [want]
    said = "compares 'matches', which the plan types as list"
    assert any(said in f for f in qa_story.story_faults([Story.model_validate(raw)], plan))
    assert qa_story.story_faults([_story(TWO_READINGS)], plan) == []


# The sealed module's own comparison, as it stands in the preamble.
_RUNNER: dict = {}
exec(qa_gen._PREAMBLE[qa_gen._PREAMBLE.index("def _same("):qa_gen._PREAMBLE.index("class _People:")], _RUNNER)


@pytest.mark.parametrize("kind,one,other,same", [
    ("text", "007", "7", False), ("text", "1000", "1e3", False), ("text", "5", " 5 ", False), ("text", "007", "007", True),
    ("id_ref", "7", 7, False), ("id_ref", 7, 7, True), ("date", "2026-01-01", "2026-01-01", True),
    ("number", 12.5, 12.5004, True), ("number", 12.5, 12.51, False), ("whole_number", 3, 3.0, True),
    ("number", "12.50", 12.5, False), ("number", True, 1, False), ("boolean", True, True, True), ("boolean", 1, True, False),
])
def test_a_value_is_compared_as_the_plan_types_it(kind, one, other, same):
    """A figure by its amount; a reference, a name or a date exactly as written:
    '007' is not '7'. A figure answered as text is not the figure."""
    assert _RUNNER["_same"](one, other, kind) is same
    types, replies = {"f": kind}, {"was": {"f": other}}
    ref = {"step": "was", "field": "f"}
    assert (_RUNNER["_unmet"]({"field": "f", "equals": other}, {"f": one}, replies, types) is None) is same
    assert (_RUNNER["_unmet"]({"field": "f", "same_as": ref}, {"f": one}, replies, types) is None) is same
    assert (_RUNNER["_unmet"]({"field": "f", "differs_from": ref}, {"f": one}, replies, types) is None) is not same


@pytest.mark.parametrize("name,raw,call", [("sites", SEALED_BY_THE_CHIEF, "GET /health"), ("tides", TWO_READINGS, "GET /")])
def test_stories_are_counted_named_once_and_each_shows_something(name, raw, call):
    plan = PRODUCTS[name].plan()
    mute = _story(raw, id="mute", steps=[_step("a", call), _step("b", call)])
    assert qa_story.story_faults([mute], plan) == ["story mute: no step expects anything, so it shows nothing"]
    same = _story(raw)
    assert qa_story.story_faults([same, same], plan) == [f"story {raw['id']}: the id is used twice"]
    many = [_story(raw, id=f"s{n}") for n in range(qa_story.MAX_STORIES + 1)]
    assert qa_story.story_faults(many, plan) == [f"{qa_story.MAX_STORIES + 1} stories; at most {qa_story.MAX_STORIES}"]
    assert qa_story.story_faults(many[1:], plan) == []


@pytest.mark.parametrize("raw", [
    {"field": "a"}, {"field": "a", "equals": 1, "count": 1}, {"field": "a", "count": -1}, {"field": "", "equals": 1},
])
def test_an_expectation_is_exactly_one_thing(raw):
    with pytest.raises(ValidationError):
        qa_story.Expected.model_validate(raw)
    assert qa_story.Expected.model_validate({"field": "a", "equals": False}).equals is False


@pytest.mark.parametrize("change", [
    lambda r: r["steps"][1].update(name="chief_made"), lambda r: r.update(steps=r["steps"][:1]),
    lambda r: r.update(covers=[]), lambda r: r.update(id="Not An Id"), lambda r: r["steps"][0].update(outcome="maybe"),
])
def test_a_story_out_of_shape_is_refused(change):
    raw = copy.deepcopy(SEALED_BY_THE_CHIEF)
    change(raw)
    with pytest.raises(ValidationError):
        Story.model_validate(raw)
    assert len(Story.model_validate(SEALED_BY_THE_CHIEF).steps) == 7


# ---- the Architect's reply and the sealed module ----------------------------


@pytest.mark.parametrize("name,raw", [("sites", SEALED_BY_THE_CHIEF), ("tides", TWO_READINGS)])
def test_the_sealed_list_holds_each_story_with_what_it_covers_and_changes_with_it(name, raw):
    product = PRODUCTS[name]
    order, plan = _order(product.name, product.caps), product.plan()
    told = qa_gen.generate_testing(plan, order, product.level, SEED, [_story(raw)])
    bare = qa_gen.generate_testing(plan, order, product.level, SEED)
    assert told.manifest == bare.manifest + [{"id": f"test_story_{raw['id']}", "covers": raw["covers"]}]
    assert f"def test_story_{raw['id']}(client):" in told.module_text and "def test_story_" not in bare.module_text
    prints = [qa_gen.generated_fingerprint(g.module_text, g.manifest) for g in (told, bare)]
    assert prints[0] != prints[1]


@pytest.mark.parametrize("stories,said", [
    ([], "no story is given"),
    ([{**SEALED_BY_THE_CHIEF, "covers": [{"capability_id": "sites", "requirement": 7}]}], "covers requirement:sites:7, which is not a target"),
    ([{**SEALED_BY_THE_CHIEF, "covers": [{"capability_id": "sites"}]}], "a cover is not in the form"),
    ([{**SEALED_BY_THE_CHIEF, "steps": SEALED_BY_THE_CHIEF["steps"][:4] + [_step("x", "GET /nowhere")]}], "calls 'GET /nowhere'"),
])
def test_a_reply_whose_stories_cannot_be_run_goes_back_with_the_reason(stories, said):
    product = PRODUCTS["sites"]
    order = _order(product.name, product.caps)
    targets = qa_brief.coverage_targets(order, "prototype")
    grading = [{"id": f"g{n}", "covers": [cover], "criterion": "c", "evidence": "e"} for n, cover in enumerate(
        [{"capability_id": c, "requirement": 0} for c in product.caps]
        + [{"level_item": int(t.key.split(":")[1])} for t in targets if t.key.startswith("level_item:")])]
    good = {"grading": grading, "stories": [SEALED_BY_THE_CHIEF]}
    with pytest.raises(qa_brief.QaError, match=said):
        qa_brief.check_qa_reply({**good, "stories": stories}, targets, None, frozenset(), product.plan())
    assert len(qa_brief.check_qa_reply(good, targets, None, frozenset(), product.plan()).stories) == 1

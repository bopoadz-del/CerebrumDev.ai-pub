"""What a product says it took of several calls at the same moment, it must have: by a test that
code writes for each route that makes a record, and by a story that counts what was taken.

Two unlike products that really run: a desk for purchase orders (ASGI) and a ward's doses (WSGI).
In the losing one two calls read the store, and each writes it back without the other's record.
Of ``qa_story`` this tries ``is_story_test``, ``is_twice``, ``_expected_faults`` and ``_one_form``.
"""

from __future__ import annotations

import json

import pytest

from app.factory.flow import fault_sorting, qa_brief, qa_story
from app.factory.flow.qa_gen import generate_testing
from app.factory.flow.qa_story import Story

from .test_qa_gen import PRODUCTS, SEED, _name, _order, _run
from .test_stories_of_the_second_time import DESKS, PLANTED, WORDS

ORDER_MADE = '''    global KEPT
    oid = "o" + uuid.uuid4().hex
    order = {"order_id": oid, "ref": b.ref, "amount": b.amount, "approved": False, "over": b.amount > 1000}
    with LOCK:
        before = dict(KEPT)
        MEET()
        KEPT = {**before, oid: order}
    return order
'''
DOSE_MADE = '''            n = next(NUMBERS)
            dose = {"dose_id": n, "bed": bed, "milligrams": milligrams, "checked": False, "high": milligrams > 50}
            with LOCK:
                before = dict(KEPT)
                MEET()
                KEPT.clear(); KEPT.update({**before, n: dose})
            return _say(start, "201 Created", dose)
'''
#: One writer at a time, slow enough that the others stand in the product meanwhile; or all four together.
SAFE = "LOCK, MEET = threading.Lock(), lambda: time.sleep(0.05)\n"
LOSING = '''LOCK, FOUR = contextlib.nullcontext(), threading.Barrier(4)
def MEET():
    try:
        FOUR.wait(2)
    except threading.BrokenBarrierError:
        FOUR.reset()
'''
#: What makes the two products take one call at a time.
ONE_AT_A_TIME = "threading.Lock()"
MADE = {"orders": "test_twice_post_orders", "doses": "test_twice_post_doses"}


def _several(name, store):
    """The product where two alike may be, with this store. The calls meet in it: only the store may hold them apart."""
    ((file, text),) = DESKS[name].files.items()
    assert text.count(ONE_AT_A_TIME) == 1
    text = text.replace(ONE_AT_A_TIME, "__import__('contextlib').nullcontext()")
    start, end = {"orders": ("    if any(o", '@app.get("/orders")'), "doses": ("            if bed in [", '        if parts[0] != "doses"')}[name]
    old = text[text.index(start):text.index(end)]
    text = text.replace(old, {"orders": ORDER_MADE, "doses": DOSE_MADE}[name])
    return {file: "import contextlib, itertools, threading, time, uuid\nNUMBERS = itertools.count(1)\n" + store + text}


def _story(name, **want):
    thing = WORDS[name][0]
    expect = {"field": f"{thing}s", "per_taken": {"step": "pressed"}, **want}
    return Story.model_validate({"id": "all_counted", "covers": [{"capability_id": "desk", "requirement": 0}], "steps": [
        {"name": "pressed", "call": f"POST /{thing}s", "outcome": "either", "at_once": 4},
        {"name": "all", "call": f"GET /{thing}s", "expect": [expect]}]})


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("store, lost", [(SAFE, False), (LOSING, True)], ids=["safe", "losing"])
def test_a_record_that_was_taken_and_lost_is_caught_twice_over(tmp_path, name, store, lost):
    receipt = _run(tmp_path, DESKS[name], files=_several(name, store), stories=[_story(name)])
    assert receipt.status == "PASS", [(r.item_id, r.unmet) for r in receipt.results if r.unmet]  # the route's own test sees nothing of it
    said = {_name(note): " ".join(note.unmet) for note in receipt.notes}
    assert set(said) == ({MADE[name], "test_story_all_counted"} if lost else set()), said
    if lost:  # each is told with what was called
        assert "A record it said it took is not there" in said[MADE[name]] and "answered 201, 201, 201, 201" in said[MADE[name]]
        assert "the product took 4 of the calls sent at once" in said["test_story_all_counted"]
        assert all(note.ran and note.calls for note in receipt.notes)


@pytest.mark.parametrize("name", list(DESKS))
def test_a_product_that_takes_one_of_them_is_right_too(tmp_path, name):
    ((file, text),) = DESKS[name].files.items()
    old = {"orders": "    if any(o", "doses": "            if bed in ["}[name]
    lock = {"orders": ("def make(b: New):\n", "def make(b: New):\n  with HELD:\n    time.sleep(0.05)\n"),
            "doses": ("def app(environ, start):\n", "def app(environ, start):\n  with HELD:\n    time.sleep(0.05)\n")}[name]
    assert text.count(old) == 1 and PLANTED["a duplicate"][name][0] in text
    held = "import threading, time\nHELD = threading.Lock()\n" + text.replace(*lock)
    receipt = _run(tmp_path, DESKS[name], files={file: held}, stories=[_story(name)])
    assert receipt.status == "PASS" and receipt.notes == [], [(r.item_id, r.unmet) for r in receipt.notes]


@pytest.mark.parametrize("name", list(DESKS))
def test_a_call_that_was_taken_is_not_made_once_more_by_the_story(tmp_path, name):
    """The plan says a record comes before the list. One was made by a call that might be refused."""
    story = _story(name)
    story.steps[0].at_once = 1
    story.steps[1].expect[0] = story.steps[1].expect[0].model_copy(update={"per_taken": None, "count": 1})
    receipt = _run(tmp_path, DESKS[name], files=_several(name, SAFE), stories=[story])
    assert receipt.notes == [], [(r.item_id, r.unmet) for r in receipt.notes]


@pytest.mark.parametrize("name", list(DESKS))
def test_a_try_that_showed_nothing_is_told_as_untried_and_as_no_fault(tmp_path, name):
    """The route refuses every call, as one whose sample is wrong does."""
    ((file, text),) = DESKS[name].files.items()
    start = {"orders": "    if any(o", "doses": "            if bed in ["}[name]
    refuse = {"orders": '    raise HTTPException(status_code=409, detail="closed today")\n', "doses": '            return _say(start, "409 Conflict", {"detail": "closed today"})\n'}[name]
    receipt = _run(tmp_path, DESKS[name], files={file: text.replace(start, refuse + start, 1)})
    assert receipt.not_shown == [MADE[name]] and receipt.notes == []


def _module(name):
    space = {"__name__": "generated"}
    exec(compile(generate_testing(DESKS[name].plan(), _order(name, ["desk"]), "prototype", SEED).module_text, "generated", "exec"), space)  # noqa: S102
    return space


class _Answer:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, json.dumps(body)

    def json(self):
        return self.body


@pytest.mark.parametrize("name, field", [("orders", "order_id"), ("doses", "dose_id")])
def test_calls_answered_with_one_and_the_same_record_count_once(name, field):
    space = _module(name)
    route = space["ROUTES"][f"POST /{WORDS[name][0]}s"]
    answers = [_Answer(201, {field: 1}), _Answer(200, {field: 1}), _Answer(201, {field: 2}), _Answer(409, {"detail": "no"})]
    assert space["_taken"](route, answers, {}) == 2
    assert space["_taken"]({**route, "id_field": None}, answers, {}) == 3
    # Sent to that one record by its id, each call that was taken did its work on it.
    assert space["_taken"](route, answers, {"it": 1}) == 3 and space["_taken"](route, answers, {"it": "2"}) == 2


@pytest.mark.parametrize("name, unique, number", [
    ("orders", ("    order = {", "    if any(o['ref'] == b.ref for o in KEPT.values()):\n        raise HTTPException(status_code=409, detail='there is one')\n    order = {"), None),
    ("doses", ("            dose = {", "            if any(d['bed'] == bed for d in KEPT.values()):\n                return _say(start, '409 Conflict', {'detail': 'there is one'})\n            dose = {"), None),
    ("orders", None, ('oid = "o" + uuid.uuid4().hex', 'oid = "o%d" % (len(KEPT) + 1)')),
    ("doses", None, ("n = next(NUMBERS)", "n = len(KEPT) + 1")),
], ids=["orders, one of a kind", "doses, one of a kind", "orders, one number", "doses, one number"])
def test_a_loss_that_calls_all_alike_cannot_show_is_seen_with_calls_that_differ(tmp_path, name, unique, number):
    """Two alike are refused, or two get one number: only records that differ show that one is gone."""
    for store in (SAFE, LOSING):
        ((file, text),) = _several(name, store).items()
        for old, new in filter(None, (unique, number)):
            assert text.count(old) == 1
            text = text.replace(old, new)
        if unique:  # the check and the write stand together in the right one
            first = {"orders": "def make(b: New):\n", "doses": "def app(environ, start):\n"}[name]
            text = "import threading\nHELD = threading.Lock()\n" + text.replace(first, first + "  with (HELD if %r else __import__('contextlib').nullcontext()):\n" % (store is SAFE))
        elif store is SAFE:
            continue  # a right product takes no number from a count
        (tmp_path / str(store is SAFE)).mkdir()
        receipt = _run(tmp_path / str(store is SAFE), DESKS[name], files={file: text})
        said = {_name(note): " ".join(note.unmet) for note in receipt.notes}
        assert set(said) == (set() if store is SAFE else {MADE[name]}) and receipt.not_shown == [], (said, receipt.not_shown)


@pytest.mark.parametrize("name, count, made", [
    ("orders", "(len(KEPT) + 1)", MADE["orders"]), ("doses", "len(KEPT) + 1", MADE["doses"]), ("tides", "len(R) + 1", "test_twice_post_readings")])
def test_the_products_that_number_by_counting_take_one_call_at_a_time(tmp_path, name, count, made):
    """Each stands still between its count and its write, so what luck hides on a quiet machine shows every time."""
    product = {**PRODUCTS, **DESKS}[name]
    ((file, text),) = product.files.items()
    assert text.count(count) == 1 and text.count(ONE_AT_A_TIME) == 1
    slow = text.replace(count, "(%s, __import__('time').sleep(0.05))[0]" % count)
    for held, seen in ((slow, set()), (slow.replace(ONE_AT_A_TIME, "__import__('contextlib').nullcontext()"), {made})):
        (tmp_path / str(len(seen))).mkdir()
        receipt = _run(tmp_path / str(len(seen)), product, files={file: held})
        assert {_name(note) for note in receipt.notes} == seen and receipt.not_shown == [], [(r.item_id, r.unmet) for r in receipt.notes]


@pytest.mark.parametrize("name", list(DESKS))
def test_calls_that_never_met_have_shown_nothing(monkeypatch, name):
    space = _module(name)
    monkeypatch.setitem(space, "_headers_for", lambda *_: {})
    monkeypatch.setitem(space, "_ids_for", lambda *_: {})
    monkeypatch.setitem(space, "_check_read_back", lambda *_: None)
    key = f"POST /{WORDS[name][0]}s"
    field = space["ROUTES"][key]["id_field"]
    for together in (1, 2):
        monkeypatch.setitem(space, "_send_at_once", lambda *_: ([_Answer(201, {field: n}) for n in range(4)], together))
        if together == 2:
            assert space["_twice"](None, key) is None
            continue
        with pytest.raises(pytest.skip.Exception, match="no two were inside the product together"):
            space["_twice"](None, key)


@pytest.mark.parametrize("each, start, taken, shown, right", [
    (-40, 100, 2, 20, True), (-40, 100, 2, 60, False), (1, 0, 3, [1, 2, 3], True), (1, 0, 3, [1], False), (12.5, 0, 0, 0, True), (1, 0, 1, None, False)])
def test_a_figure_moves_with_each_call_that_was_taken(each, start, taken, shown, right):
    space = _module("orders")
    want = {"field": "left", "per_taken": {"step": "paid", "each": each, "start": start}}
    said = space["_unmet"](want, {"left": shown}, {"paid": {space["TAKEN"]: taken}}, {"left": "number"})
    assert (said is None) is right and (right or f"the product took {taken}" in said)


@pytest.mark.parametrize("name", list(DESKS))
def test_only_what_code_can_count_may_be_expected(name):
    plan, thing = DESKS[name].plan(), WORDS[name][0]
    assert qa_story.story_faults([_story(name)], plan) == []
    alone = _story(name)
    alone.steps[0].at_once = 1
    assert any("not an earlier step sent at once" in fault for fault in qa_story.story_faults([alone], plan))
    text = _story(name)
    text.steps[1] = text.steps[1].model_copy(update={"call": f"GET /{thing}s/{{{thing}_id}}", "expect": [
        text.steps[1].expect[0].model_copy(update={"field": {"orders": "ref", "doses": "bed"}[name]})]})
    assert any("take a number or a list" in fault for fault in qa_story.story_faults([text], plan))


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("why", ["refused", "by message", "not read back"])
def test_a_route_that_shows_nothing_so_gets_no_such_test(name, why):
    plan, thing = DESKS[name].plan(), WORDS[name][0]
    made = next(r for r in plan.routes if r.key() == f"POST /{thing}s")
    if why == "refused":
        made.refuses_sample_person = True
    elif why == "by message":
        made.sent_to_person = [made.request[0]]
    else:
        plan.routes = [r for r in plan.routes if r.key() != f"GET /{thing}s/{{{thing}_id}}"]
    ids = [e["id"] for e in generate_testing(plan, _order(name, ["desk"]), "prototype", SEED).manifest]
    assert not any(i.startswith(qa_story.TWICE_LEAD) for i in ids)
    plain = [e["id"] for e in generate_testing(DESKS[name].plan(), _order(name, ["desk"]), "prototype", SEED).manifest]
    assert plain[-1] == MADE[name]


@pytest.mark.parametrize("name", list(MADE.values()))
def test_the_architect_is_told_what_kind_of_try_it_was(name):
    one = fault_sorting.Seen(kind="story", key="k", name=name, said="it is not there")
    assert "sent several times at the same moment" in fault_sorting._shown(1, one, {})[0]
    assert "per_taken" in qa_brief._TEACHING

"""The Writer's walk (``page_walk``): his product's main work done once on its pages when
the build has closed, and what a person met there, told as facts.

The two small products really run; where a page is opened, a stand-in gives what the
browser would give, so that every case here is tried on a machine that has none."""

from __future__ import annotations

import json
import logging

import pytest

from app.factory.flow import close_declaration, inspection, page_walk
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.inspection_steps import Hand
from app.factory.flow.live_page import BrowserFailed
from app.factory.flow.live_product import DidNotStart
from tests.factory.flow.small_products import BOTH, write_product
from tests.factory.flow.test_inspection import MAIL, _opener, _work
from tests.factory.flow.test_inspection_round import _plan, _receipt_of

PAGE = "GET /"
START = {"argv": ["python", "main.py", "--port", "8000"], "port": 8000, "health": "/health"}


def _root(tmp_path, small, *wrong, route=PAGE, walk=None, said=None):
    root = write_product(tmp_path / "product", small, *wrong)
    (root / "docs").mkdir(exist_ok=True)
    plan = _plan(small)
    plan = plan.model_copy(update={"readiness": {**plan.readiness, **({"page_route": route} if route else {})}})
    (root / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(), encoding="utf-8")
    if said is None:
        said = json.dumps({"start": START, "environment": [], "test_command": ["python", "-m", "pytest"], **({"walk": walk} if walk is not None else {})})
    if said:
        (root / close_declaration.CLOSE_DECLARATION_RELPATH).write_text(said, encoding="utf-8")
    return root


def _tree(root):
    """Every file under the build, with what it holds."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


class Page:
    """A product whose pages give what they are told to give; it keeps what was asked of it."""

    def __init__(self, *looks, start=None, fails=None):
        self.looks, self.start, self.fails, self.asked = list(looks), start, fails, []
        self.outside = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.asked.append("closed")

    def places(self):
        return {"address": "http://127.0.0.1:1"}

    def clean_start(self, settings=None):
        self.asked.append(("start", dict(settings or {})))
        if self.start:
            raise DidNotStart(self.start)
        return {"started": True}

    def page(self, person, size, path=None, *, steps=(), picture=False):
        self.asked.append(("page", person, size, path, list(steps)))
        if self.fails:
            raise self.fails
        return {"at": path or "/", "text": "", "buttons": [], "fields": [], "stopped": "", "errors": [], "refused_calls": [], **self.looks.pop(0)}


def _look(small, name="counter", **more):
    return {"do": "page", "name": name, "as": "Ana", "size": "phone", "path": "/", "steps": [{"fill": "Ref", "with": "R1"}, {"press": small.act}], **more}


def _met(page, steps, **more):
    return page_walk.met(Hand(page, {}, "."), steps, **more)


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_button_a_person_cannot_press_is_told_with_what_the_page_showed(small):
    stuck = {"stopped": f"step 2: nothing on the page says {small.act}", "text": f"Your {small.things}\nnothing yet", "buttons": ["Save", "Sign out"],
             "fields": [{"label": "Ref", "type": "text"}, {"label": "Day", "type": "date"}],
             "errors": ["TypeError: rows is undefined"], "refused_calls": [f"500 GET /{small.things}"]}
    page = Page({"text": "welcome"}, stuck)
    after = {"do": "shows", "step": "counter", "field": "text", "contains": "R1"}
    (fact,) = _met(page, [_look(small, "first"), _look(small), _look(small, "never"), after])
    assert fact.startswith("Step 2 (counter), as Ana, at the size of a phone, on /: step 2: nothing on the page says " + small.act)
    for part in (f'The page showed: "Your {small.things} nothing yet".', "Its buttons: Save, Sign out.", "Its fields: Ref (text), Day (date).",
                 "The page reported: TypeError: rows is undefined.", f"Calls of the page that were refused: 500 GET /{small.things}.", page_walk.LEFT_OUT):
        assert part in fact
    assert [asked[0] for asked in page.asked] == ["start", "page", "page"] and page.asked[1][1:4] == ("Ana", "phone", "/")
    assert page.asked[2][4] == [{"fill": "Ref", "with": "R1"}, {"press": small.act}]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_page_with_nothing_on_it_is_told_as_it_is(small):
    page = Page({"stopped": "step 1: no field is called Ref", "at": ""})
    (fact,) = _met(page, [_look(small, **{"as": "", "path": None})])
    assert "as nobody signed in, at the size of a phone, on the page: step 1: no field is called Ref." in fact
    assert 'The page showed: "". Its buttons: none. Its fields: none.' in fact and "reported" not in fact and "refused" not in fact


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_what_the_walk_says_and_is_not_so_is_told_and_the_walk_goes_on(small):
    page = Page({"text": f"1 {small.thing}"}, {"text": f"2 {small.things}"})
    right = {"do": "shows", "step": "one", "field": "text", "contains": small.thing}
    wrong = {"do": "shows", "step": "one", "field": "text", "contains": "paid"}
    later = {"do": "shows", "step": "two", "field": "text", "contains": "3 "}
    facts = _met(page, [{"do": "start", "name": "open", "settings": {"A": "1"}}, _look(small, "one"), right, wrong, _look(small, "two"), later])
    assert facts == [
        f"Step 4: what the walk says is not so on the running product: one: text is \"1 {small.thing}\".",
        f"Step 6: what the walk says is not so on the running product: two: text is \"2 {small.things}\".",
    ]
    assert [asked[0] for asked in page.asked] == ["start", "page", "page"] and page.asked[0] == ("start", {"A": "1"})


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_walk_that_holds_says_nothing(small):
    page = Page({"text": f"R1 {small.act}"})
    assert _met(page, [_look(small), {"do": "shows", "step": "counter", "field": "text", "contains": "R1"}]) == []
    assert page.asked[0] == ("start", {}) and len(page.asked) == 2


@pytest.mark.parametrize("printed", ["ModuleNotFoundError: no module named shop", "Address already in use"])
def test_a_product_that_does_not_start_is_told_and_nothing_else_is_tried(printed):
    page = Page(start=printed)
    (fact,) = _met(page, [_look(BOTH[0])])
    assert fact == f"The start put in front of the walk: the product did not start: {printed}. {page_walk.LEFT_OUT}" and len(page.asked) == 1
    own = Page(start=printed)
    assert _met(own, [{"do": "start", "name": "open"}, _look(BOTH[1])]) == [f"Step 1 (open): the product did not start: {printed}. {page_walk.LEFT_OUT}"]


@pytest.mark.parametrize("step,why", [
    ({"do": "dance", "name": "x"}, '"do" is one of'), ({"do": "page", "name": "look", "as": "Ben"}, 'a page step needs a "size"'),
    ("press Save", '"do" is one of'), ({"do": "shows", "step": "nobody", "field": "text", "contains": "x"}, "which was not done since the last start"),
])
def test_a_step_that_is_no_step_ends_the_walk_and_says_why(step, why):
    page = Page({"text": "x"})
    (fact,) = _met(page, [_look(BOTH[1], "one"), step, _look(BOTH[1], "never")])
    assert fact.startswith("Step 2") and "could not be done: " in fact and why in fact and fact.endswith(page_walk.LEFT_OUT)
    assert [asked[0] for asked in page.asked] == ["start", "page"]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_walk_that_takes_too_long_ends_and_says_where(small):
    ticks = iter([0.0, 1.0, 2.0, page_walk.TIME_S + 3])
    page = Page({"text": "x"}, {"text": "x"})
    (fact,) = _met(page, [_look(small, "one"), _look(small, "two")], clock=lambda: next(ticks))
    assert fact == f"Step 2 (two) was not begun: the walk had taken {page_walk.TIME_S:.0f} seconds. {page_walk.LEFT_OUT}"
    assert [asked[0] for asked in page.asked] == ["start", "page"]


@pytest.mark.parametrize("times,done", [(page_walk.MOST_TIMES, True), (page_walk.MOST_TIMES + 1, False), (500, False)])
def test_a_walk_does_one_step_only_so_often(tmp_path, times, done):
    small = BOTH[0]
    many = {"do": "send", "name": "many", "as": "Ana", "method": "POST", "path": f"/{small.things}", "json": {"ref": "R{{n}}"}, "times": times}
    root = _root(tmp_path, small, route="", walk=[*_work(small)[:2], many, {"do": "shows", "step": "many", "field": "times", "equals": times}])
    facts = page_walk.seen(root, _receipt_of(small, 1))
    assert facts == ([] if done else [f"Step 3 (many) cannot be done as it is written: a walk does one step at most {page_walk.MOST_TIMES} times.", "The walk was not begun."])


@pytest.mark.parametrize("more", [0, 1, 7])
def test_a_walk_with_more_steps_than_are_done_is_told_so(more):
    walk = [{"do": "start", "name": "begin"}, *(_look(BOTH[0], f"n{n}") for n in range(page_walk.MOST_STEPS + more - 1))]
    assert page_walk.faults(walk) == ([f"The walk has {page_walk.MOST_STEPS + more} steps, and at most {page_walk.MOST_STEPS} are done."] if more else [])


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_browser_that_does_not_answer_says_nothing_about_the_build(tmp_path, small, caplog):
    page = Page(fails=BrowserFailed("the browser gave no answer in 90 seconds"))
    with pytest.raises(page_walk.NoLook, match="gave no answer"):
        _met(page, [_look(small)])
    root, again = _root(tmp_path, small, walk=[_look(small)]), Page(fails=BrowserFailed("the browser gave no answer in 90 seconds"))
    with caplog.at_level(logging.WARNING):
        assert page_walk.seen(root, _receipt_of(small, 1), opener=lambda: again) == []
    assert "the walk was not done: NoLook" in caplog.text and again.asked[-1] == "closed"


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_plan_with_a_page_and_no_walk_is_told_and_a_plan_with_no_page_asks_for_none(tmp_path, small):
    receipt, never = _receipt_of(small, 1), lambda: pytest.fail("no product is started where there is nothing to walk")
    for at, said in enumerate(["", "not json", json.dumps(["a list"]), json.dumps({"walk": "press Save"}), json.dumps({"walk": []}), None]):
        root = _root(tmp_path / f"page{at}", small, said=said)
        assert page_walk.read_walk(root) is None
        assert page_walk.seen(root, receipt, opener=never) == [
            'The plan names a page (GET /) and the close declaration has no "walk": nobody has opened a page of this product.'
        ]
        bare = _root(tmp_path / f"bare{at}", small, route="", said=said)
        assert page_walk.page_route(bare) == "" and page_walk.seen(bare, receipt, opener=never) == [] and page_walk.instructions(bare) == []


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_walk_that_opens_no_page_is_told_where_the_plan_names_one(tmp_path, small):
    sends = _work(small)[:3]
    root = _root(tmp_path, small, walk=sends)
    assert page_walk.read_walk(root) == sends
    assert page_walk.seen(root, _receipt_of(small, 1), opener=lambda: pytest.fail("not started")) == [
        'The "walk" has no page step: no page of the product was opened (GET / is the page the plan names).'
    ]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_walk_is_done_on_the_product_as_it_was_built(tmp_path, small):
    """The product really runs, started by the walk's own settings and by nothing of the QA root."""
    listed = {"do": "shows", "step": "list", "field": "body.items", "count": 1}
    paid = {"do": "shows", "step": "twice", "field": "status", "equals": 409}
    good = _root(tmp_path / "good", small, route="", walk=[*_work(small), listed, paid])
    as_built = _tree(good)
    assert page_walk.seen(good, _receipt_of(small, 1)) == []
    assert _tree(good) == as_built  # the product ran in a copy: no file of the build was added, changed or taken away
    bad = _root(tmp_path / "bad", small, "twice", route="", walk=[*_work(small), listed, paid])
    as_built = _tree(bad)
    assert page_walk.seen(bad, _receipt_of(small, 1)) == ["Step 8: what the walk says is not so on the running product: twice: status is \"200\"."]
    assert page_walk.seen(bad, _receipt_of(small, 1), opener=_opener(bad, small)) == page_walk.seen(bad, _receipt_of(small, 1))
    assert _tree(bad) == as_built
    late = _root(tmp_path / "late", small, route="", walk=[step for step in _work(small)[1:] if step["name"] != "in"])
    as_built = _tree(late)
    (fact,) = page_walk.seen(late, _receipt_of(small, 1))
    assert _tree(late) == as_built
    assert fact.startswith("Step 2 (once) could not be done: ") and "{{make.body.id}} is not in what the step 'make' gave" in fact
    assert MAIL  # the settings of the walk's own start step are what the product was started with


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_writer_is_told_how_to_write_the_walk_in_the_inspectors_own_steps(tmp_path, small):
    first, steps = page_walk.instructions(_root(tmp_path, small))
    assert '"walk": [<step>, ...]' in first and "(GET / is the page the plan names)" in first and "in a real browser" in first
    said = inspection.teaching()
    assert steps.startswith(page_walk.STEPS_HEADER) and steps.endswith(said["values"])
    assert all(json.dumps(step["step"], ensure_ascii=False) in steps and step["what"] in steps for step in said["steps"])
    other = page_walk.instructions(_root(tmp_path / "other", small, route="GET /" + small.things))
    assert f"(GET /{small.things} is the page the plan names)" in other[0] and other[1] == steps


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_close_declaration_with_a_walk_is_read_as_before(tmp_path, small):
    root = _root(tmp_path, small, walk=[_look(small)])
    declared = close_declaration.read_close_declaration(root)
    assert declared.start.port == 8000 and declared.test_command == ["python", "-m", "pytest"]
    assert page_walk.read_walk(root) == [_look(small)]

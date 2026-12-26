"""The inspection of a running product (inspection, inspection_steps). No model is
called: the inspector's answers are written here, and everything they ask for is done on
two products that really run."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.factory.flow import inspection, level_checks, qa_brief
from app.factory.flow.architect_order import validate_order
from app.factory.flow.inspection_steps import COMPARES, STEPS, Hand, StepRefused, check_step, replay, take_out
from app.factory.flow.live_product import LiveProduct
from app.factory.flow.llm import CallStopped
from app.factory.flow.qa_receipts import LEVEL_KEY, InspectedItem, load_inspection_receipt
from app.factory.flow.work_plan import Credential
from tests.factory.flow.small_products import BAKERY, BOTH, LIBRARY, write_product

ONCE = {"orders": "an order is paid once", "loans": "a loan is returned once"}
SAID = {"orders": "the baker writes down each order by its day, 3 orders a day", "loans": "the librarian writes down each loan by its day, 3 loans a day"}
MAIL = {"MAIL_SERVER": "{{mail.host}}", "MAIL_PORT": "{{mail.port}}"}


def _order(small, level="prototype"):
    return validate_order({
        "level": level, "product_name": small.name, "summary": "s",
        "capabilities": [{"id": "book", "description": "keep them", "origin": "user", "requirements": [SAID[small.things]], "blocks": []}],
        "records": [{"record": small.thing, "once_only": [ONCE[small.things]]}],
    })


def _subject(small, targets=None):
    order = _order(small)
    keys = targets or ["requirement:book:0", f"record:{small.thing}:once_only:0"]
    listed = [t for t in inspection.coverage(order, order.level, frozenset(level_checks.Fact)) if t.key in keys]
    return inspection.Subject("b1", "f1", order, order.level, listed, {"README.md": "how to set the mail"}, routes=[{"path": "/"}])


def _opener(root, small):
    credential = Credential(reply_field="card", header="X-Reader", scheme="Card") if small.token else None
    return lambda: LiveProduct(root, small.start, data_dir_setting="DATA_DIR", sign_in_path="/sign-in", credential=credential)


class Model:
    """Gives the answers it was given, in turn; then settles nothing."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def __call__(self, messages):
        self.seen.append(messages)
        answer = self.answers.pop(0) if self.answers else {"thinking": "nothing more"}
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def told(self, turn):
        content = self.seen[turn][-1]["content"]
        return json.loads(content if isinstance(content, str) else content[0]["text"])


def _work(small, twice="twice"):
    things = f"/{small.things}"
    return [
        {"do": "start", "name": "begin", "settings": MAIL},
        {"do": "send", "name": "in", "as": "Ana", "method": "POST", "path": "/sign-in", "json": {"name": "ana"}},
        {"do": "send", "name": "make", "as": "Ana", "method": "POST", "path": things, "json": {"ref": "R1"}},
        {"do": "send", "name": "once", "as": "Ana", "method": "POST", "path": things + "/{{make.body.id}}/" + small.act},
        {"do": "send", "name": twice, "as": "Ana", "method": "POST", "path": things + "/{{make.body.id}}/" + small.act},
        {"do": "send", "name": "list", "as": "Ana", "method": "GET", "path": things},
    ]


def _run(tmp_path, small, model, *wrong, subject=None, **more):
    root = write_product(tmp_path / "product", small, *wrong)
    qa = tmp_path / "qa"
    done = inspection.inspect(subject or _subject(small), _opener(root, small), root, qa, model, **more)
    assert load_inspection_receipt(qa) == done.receipt
    return done


KEY = {s.things: f"record:{s.thing}:once_only:0" for s in BOTH}
HELD = {"key": "requirement:book:0", "status": "held", "steps": ["make", "list"], "seen": "it is on the list"}


def _twice(small, **more):
    return {
        "key": KEY[small.things], "status": "fault", "reason": "user_words", "whose_words": ONCE[small.things],
        "seen": "it was done twice and counts double", "expected": "the second is refused",
        "steps": ["in", "make", "once", "twice", "list", {"do": "shows", "step": "list", "field": "body.count", "equals": 2}], **more,
    }


# ---- the list


@pytest.mark.parametrize("small, level, facts", [(BAKERY, "prototype", ()), (LIBRARY, "pilot", tuple(level_checks.Fact))])
def test_the_list_holds_what_was_asked_each_rule_and_each_check_no_code_runs(small, level, facts):
    order = _order(small, level)
    listed = {t.key: t.text for t in inspection.coverage(order, level, frozenset(facts))}
    assert listed[KEY[small.things]] == ONCE[small.things] and listed["requirement:book:0"] == SAID[small.things]
    assert {t.key for t in qa_brief.coverage_targets(order, level)} <= set(listed)
    own = {k for k in listed if k.startswith(LEVEL_KEY)}
    assert own == {f"{LEVEL_KEY}{c.id}" for c in level_checks.checks_for(level, frozenset(facts)) if c.runner is None}
    assert bool(own) is bool(facts)


# ---- a product that is right, and one that is not


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_product_that_is_right_passes_when_everything_was_tried(tmp_path, small):
    held = {"key": KEY[small.things], "status": "held", "steps": ["make", "once", "twice", "list"], "seen": "the second was refused"}
    model = Model({"steps": _work(small)}, {"items": [HELD, held], "notes": ["the list has no dates"]})
    done = _run(tmp_path, small, model)
    assert done.receipt.status == "PASS" and {i.status for i in done.receipt.items} == {"held"} and done.receipt.notes == ["the list has no dates"]
    told = {r["name"]: r["gave"] for r in model.told(1)["results"]}
    assert '"status": 409' in told["twice"] and '"count": 1' in told["list"] and '"started": true' in told["begin"]
    assert model.told(1)["open_items"] == ["requirement:book:0", KEY[small.things]]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_fault_counts_once_code_made_it_happen_again(tmp_path, small):
    model = Model({"steps": _work(small)}, {"items": [HELD, _twice(small)]})
    receipt = _run(tmp_path, small, model, "twice").receipt
    fault = next(i for i in receipt.items if i.status == "fault")
    assert receipt.status == "FAIL" and fault.replayed and "list: body.count is 2" in fault.seen
    assert [s["do"] for s in fault.steps][0] == "start" and fault.steps[0]["settings"] == MAIL
    line = inspection.fault_line(fault, withheld=["R1"])
    assert "It should be: the second is refused" in line and ONCE[small.things] in line and '"R1"' not in line and inspection.REDACTED in line


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_what_does_not_happen_again_is_no_fault_and_no_pass(tmp_path, small):
    """The product is right: the report was the inspector's own mistake."""
    model = Model({"steps": _work(small)}, {"items": [HELD, _twice(small)]})
    receipt = _run(tmp_path, small, model).receipt
    assert model.told(2)["items"][1]["happened_again"] is False and "body.count is 1" in model.told(2)["items"][1]["why"]
    assert receipt.status == "NOT_RUN" and [i.key for i in receipt.items if i.status == "could_not_try"] == [KEY[small.things]]
    assert "seen once and not again" in receipt.not_tried[0]


@pytest.mark.parametrize("small, change, why", [
    (BAKERY, {"whose_words": "an order is never paid in the evening"}, "no exact quote"),
    (LIBRARY, {"reason": "untidy"}, "reason"),
    (BAKERY, {"steps": ["in", "make"]}, "shows step"),
    (LIBRARY, {"steps": ["in", "never done"]}, "no step called"),
    (BAKERY, {"expected": ""}, "what should have been"),
    (LIBRARY, {"reason": "level_rule"}, "no exact quote of a line of the level"),
    (BAKERY, {"reason": "cannot_do_main_work"}, "needs a measure"),
    (LIBRARY, {"key": "something else"}, "no item of the list"),
])
def test_a_report_that_does_not_stand_on_facts_goes_back(tmp_path, small, change, why):
    model = Model({"steps": _work(small)}, {"items": [HELD, _twice(small, **change)]})
    receipt = _run(tmp_path, small, model, "twice", most_turns=3).receipt
    assert why in model.told(2)["items"][1]["returned"] and receipt.status == "NOT_RUN"


@pytest.mark.parametrize("small, named, why", [(BAKERY, ["list"], "by breaking it"), (LIBRARY, [], "names the steps you did")])
def test_a_rule_is_not_held_by_looking_only(tmp_path, small, named, why):
    model = Model({"steps": _work(small)}, {"items": [HELD, {"key": KEY[small.things], "status": "held", "steps": named, "seen": "looks fine"}]})
    assert _run(tmp_path, small, model).receipt.status == "NOT_RUN" and why in model.told(2)["items"][1]["returned"]


# ---- the page, the mail


def _look(small, **more):
    quote = SAID[small.things]
    return {"key": "requirement:book:0", "status": "fault", "reason": "cannot_do_main_work", "whose_words": quote, "seen": "the day is typed as code",
            "expected": "the day is picked", **more}


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_that_a_person_cannot_do_the_main_work_is_measured_on_the_page(tmp_path, small):
    look = {"do": "page", "name": "look", "as": "Ana", "size": "phone", "path": "/"}
    fault = _look(small, steps=["look", {"do": "shows", "step": "look", "field": "fields.Day.type", "equals": "text"}])
    model = Model({"steps": [{"do": "start", "name": "begin"}, look]}, {"items": [fault]})
    receipt = _run(tmp_path, small, model, "code", subject=_subject(small, ["requirement:book:0"])).receipt
    assert receipt.status == "FAIL" and "look: fields.Day.type is text" in receipt.items[0].seen


@pytest.mark.parametrize("small, times, size, taken", [(BAKERY, 3, 3, None), (LIBRARY, 40, 3, "more than the 3"), (BAKERY, 3, None, "stated_size")])
def test_a_long_page_counts_only_at_the_size_the_user_stated(tmp_path, small, times, size, taken):
    many = {"do": "send", "name": "many", "as": "Ana", "method": "POST", "path": f"/{small.things}", "json": {"ref": "R{{n}}"}, "times": times}
    look = {"do": "page", "name": "look", "as": "Ana", "size": "phone", "path": "/"}
    fault = _look(small, stated_size=size, steps=["in", "many", "look", {"do": "shows", "step": "look", "field": "screens", "more_than": 0.9}])
    model = Model({"steps": [*_work(small)[:2], many, look]}, {"items": [fault]})
    receipt = _run(tmp_path, small, model, subject=_subject(small, ["requirement:book:0"]), most_turns=2).receipt
    assert '"201": %d' % times in model.told(1)["results"][2]["gave"]
    assert (receipt.status == "FAIL") is (taken is None)
    if taken:
        assert receipt.items[0].status == "could_not_try"


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_link_in_the_mail_and_a_service_that_is_gone_are_tried(tmp_path, small):
    ask = {"do": "send", "name": "ask", "as": "Ana", "method": "POST", "path": "/remind", "json": {"to": "ana@example.test"}, "headers": {"Host": "thief.example"}}
    steps = [*_work(small)[:2], ask, {"do": "mail", "name": "came"}, {"do": "service", "name": "gone", "mail": "refuses"}, {**ask, "name": "ask 2"}]
    fault = {"key": "other:reset link", "status": "fault", "reason": "loss", "seen": "the link goes to a thief", "expected": "it goes to the shop",
             "steps": ["in", "ask", "came", {"do": "shows", "step": "came", "field": "messages.0.links.0", "contains": "thief.example"}]}
    model = Model({"steps": steps}, {"items": [fault, HELD | {"steps": ["ask"]}]})
    receipt = _run(tmp_path, small, model, "link", subject=_subject(small, ["requirement:book:0"])).receipt
    assert receipt.status == "FAIL" and receipt.items[0].key == "other:reset link" and receipt.items[0].replayed
    assert '"sent": false' in model.told(1)["results"][5]["gave"]


# ---- what is not tried


@pytest.mark.parametrize("small, key, status", [(BAKERY, "level:used_from_the_page", "PASS"), (LIBRARY, "requirement:book:0", "NOT_RUN")])
def test_only_an_item_of_the_level_may_be_left_untried(tmp_path, small, key, status):
    left = {"key": key, "status": "could_not_try", "seen": "there is no way here"}
    model = Model({"items": [left]}, {"items": [left]})
    receipt = _run(tmp_path, small, model, subject=_subject(small, [key])).receipt
    assert receipt.status == status and "there is no way here" in receipt.not_tried[0]
    assert len(model.seen) == (1 if status == "PASS" else 2)


@pytest.mark.parametrize("small, broken", [(BAKERY, RuntimeError("the provider is away")), (LIBRARY, ValueError("no JSON"))])
def test_an_inspection_that_breaks_off_is_never_a_pass_and_is_taken_up_again(tmp_path, small, broken):
    first = _run(tmp_path, small, Model({"steps": _work(small)}, {"items": [HELD]}, broken, broken, broken))
    assert first.receipt.status == "NOT_RUN" and str(broken) in first.receipt.not_tried[0]
    held = {"key": KEY[small.things], "status": "held", "steps": ["twice"], "seen": "refused"}
    model = Model({"steps": _work(small)}, {"items": [held]})
    again = _run(tmp_path, small, model, held_before=first.receipt.items)
    assert again.receipt.status == "PASS" and KEY[small.things] in model.seen[0][-1]["content"].split("OPEN ITEMS")[1]


@pytest.mark.parametrize("small, broken", [(BAKERY, "print('shut'); raise SystemExit(1)\n"), (LIBRARY, "import nothing_like_it\n")])
def test_a_product_that_does_not_start_is_told_and_not_passed(tmp_path, small, broken):
    root = write_product(tmp_path / "product", small)
    (root / "main.py").write_text(broken, encoding="utf-8")
    model = Model({"steps": [{"do": "start", "name": "begin"}]})
    done = inspection.inspect(_subject(small), _opener(root, small), root, tmp_path / "qa", model)
    assert done.receipt.status == "NOT_RUN" and '"started": false' in model.told(1)["results"][0]["gave"]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_owners_stop_goes_through(tmp_path, small):
    with pytest.raises(CallStopped):
        _run(tmp_path, small, Model(CallStopped("stop")))


# ---- the steps and the teaching


@pytest.mark.parametrize("path, found", [("a.0.b", 1), ("a.[name=x y].b", 2), ("a.Day.type", "text"), ("a.-1.label", "Day")])
def test_a_value_is_found_by_place_by_what_it_says_and_by_its_label(path, found):
    assert take_out({"a": [{"b": 1}, {"name": "x y", "b": 2}, {"label": "Day", "type": "text"}]}, path) == found


@pytest.mark.parametrize("step, why", [
    ({"do": "run", "name": "x", "command": "ls"}, "\"do\" is one of"), ({"do": "send", "name": "x", "path": "/"}, "method"),
    ({"do": "send", "name": "x", "method": "GET", "path": "/", "times": 9999}, "times"), ({"do": "page", "name": "x", "size": "wall"}, "size"),
    ({"do": "together", "name": "x", "steps": [{"do": "restart", "name": "y"}] * 2}, "only send"), ({"do": "shows", "step": "x", "field": "y"}, "one of"),
    ({"do": "restart"}, "name"), ({"do": "mail", "name": "x", "at": 1}, "does not take at"),
])
def test_a_step_that_is_none_is_said_to_be_none(step, why):
    assert why in check_step(step)


def _all_steps(value):
    if isinstance(value, dict):
        if value.get("do") in STEPS:
            yield value
        for one in value.values():
            yield from _all_steps(one)
    elif isinstance(value, list):
        for one in value:
            yield from _all_steps(one)


@pytest.mark.parametrize("part", ["steps", "worked"])
def test_every_step_the_teaching_shows_is_one_that_code_can_do(part):
    shown = list(_all_steps(inspection.teaching()[part]))
    assert shown and [check_step(step) for step in shown] == [""] * len(shown)
    if part == "steps":
        assert {s["do"] for s in shown} == set(STEPS)
        assert all(word in json.dumps(inspection.teaching()[part]) for word in COMPARES)


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_two_at_once_and_a_restart_can_be_done_again(tmp_path, small):
    root = write_product(tmp_path / "product", small, "forgets")
    both = [{"do": "send", "name": n, "as": "Ana", "method": "POST", "path": f"/{small.things}", "json": {"ref": n}} for n in ("a", "b")]
    steps = [*_work(small)[:2], {"do": "together", "name": "both", "steps": both}, {"do": "restart", "name": "morning"},
             {"do": "send", "name": "list", "as": "Ana", "method": "GET", "path": f"/{small.things}"},
             {"do": "shows", "step": "both", "field": "statuses.201", "equals": 2}, {"do": "shows", "step": "list", "field": "body.items", "count": 0}]
    with _opener(root, small)() as live:
        hand = Hand(live, {}, root)
        assert replay(hand, steps) == (True, "", ["both: statuses.201 is 2", "list: body.items is []"])
        assert replay(hand, steps[:-1] + [{"do": "shows", "step": "list", "field": "body.items", "count": 2}])[0] is False


# ---- what needs no running product


class Outside:
    """What a product sent to the services outside it."""

    def __init__(self, *sent):
        self._sent = list(sent)

    def sent(self):
        return self._sent


def _hand(root, files=None, *sent):
    return Hand(SimpleNamespace(outside=Outside(*sent), places=dict), files or {}, root)


@pytest.mark.parametrize("value, compare, wanted, so", [
    (3, "more_than", 2, True), (2, "more_than", 2, False), ("2.5", "less_than", 3, True), (4, "less_than", 3, False),
    ("a word", "more_than", 0, False), (True, "less_than", 5, False), (None, "less_than", 5, False),
])
def test_more_and_less_are_told_of_numbers_only(tmp_path, value, compare, wanted, so):
    hand = _hand(tmp_path)
    hand.gave["made"] = {"number": value}
    assert hand.do({"do": "shows", "step": "made", "field": "number", compare: wanted})["so"] is so


@pytest.mark.parametrize("field", ["body.count", "elsewhere"])
def test_what_is_not_there_is_measured_as_nothing(tmp_path, field):
    hand = _hand(tmp_path)
    hand.gave["list"] = {"body": {}}
    assert hand.do({"do": "shows", "step": "list", "field": field, "there": False}) == {"so": True, "measured": f"list: {field} is nothing"}


@pytest.mark.parametrize("sent", [[], [{"path": "/charge", "json": {"amount": 5}}]])
def test_what_the_product_sent_outside_is_shown(tmp_path, sent):
    hand = _hand(tmp_path, None, *sent)
    assert hand.do({"do": "outside", "name": "sent"}) == {"sent": sent} == hand.gave["sent"]


@pytest.mark.parametrize("name, text", [("README.md", "as it was given"), ("docs/how to.md", "of the product")])
def test_a_file_is_read_as_given_or_from_the_product(tmp_path, name, text):
    root = tmp_path / "product"
    (root / "docs").mkdir(parents=True)
    (root / "README.md").write_text("another text", encoding="utf-8")
    (root / "docs" / "how to.md").write_text("of the product", encoding="utf-8")
    assert _hand(root, {"README.md": "as it was given"}).do({"do": "read", "name": "r", "file": name}) == {"text": text}


@pytest.mark.parametrize("name", ["../secret.txt", "docs", "not there.md", ""])
def test_no_file_outside_the_product_is_read(tmp_path, name):
    root = tmp_path / "product"
    (root / "docs").mkdir(parents=True)
    (tmp_path / "secret.txt").write_text("not of the product", encoding="utf-8")
    with pytest.raises(StepRefused, match="the product has no file"):
        _hand(root).do({"do": "read", "name": "r", "file": name})


@pytest.mark.parametrize("seen, expected", [("it was paid twice", "the second is refused"), ("the list is empty", "it holds the loan")])
def test_a_fault_is_told_to_the_user_with_what_should_have_been(seen, expected):
    item = InspectedItem(key="other:x", status="fault", reason="loss", steps=[{"do": "restart", "name": "again"}], seen=seen, expected=expected)
    assert inspection.fault_reason(item) == f"{inspection.FOUND_LEAD}{seen} It should be: {expected}"


@pytest.mark.parametrize("said, withheld, told", [("No mail came.", [], "No mail came."), ("sealed-41 was refused.", ["sealed-41"], f"{inspection.REDACTED} was refused.")])
def test_what_could_not_be_tried_is_told_to_the_writer_without_a_sealed_value(said, withheld, told):
    line = inspection.untried_line(said, withheld)
    assert line.startswith(told) and "If the product causes this, put it right" in line and not any(w in line for w in withheld)

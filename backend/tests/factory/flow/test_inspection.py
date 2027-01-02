"""The inspection of a running product (inspection, inspection_steps). No model is
called: the inspector's answers are written here, and everything they ask for is done on
two products that really run."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone

import pytest

from app.core.model_ladder import NOT_CONFIGURED, PAYMENT_REFUSED, RATE_LIMITED, UNAVAILABLE, ModelUnavailable
from app.factory.flow import inspection, level_checks, qa_brief
from app.factory.flow.architect_order import validate_order
from app.factory.flow.inspection_steps import COMPARES, STEPS, Hand, StepRefused, check_step, replay, take_out
from app.factory.flow.live_product import LiveProduct
from app.factory.flow.llm import CallStopped
from app.factory.flow.qa_receipts import LEVEL_KEY, PLAN_KEY, InspectedItem, InspectionReceipt, load_inspection_receipt, must_be_tried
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


FILE = {"orders": "A cake with cream is collected on the day it is baked.", "loans": "A map is read in the room and never taken home."}


def _file(small):
    return f"document:house rules.md:\n# Rules\n{FILE[small.things]}\nOpen from eight."


def _subject(small, targets=None, documents=""):
    order = _order(small).model_copy(update={"documents": documents})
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


NOT_HERE = {entry["check"] for entry in json.loads(inspection.PILOT_READY_PATH.read_text(encoding="utf-8"))["not_here"] if "check" in entry}


@pytest.mark.parametrize("small, level, facts", [
    (BAKERY, "prototype", ()), (LIBRARY, "pilot", tuple(level_checks.Fact)), (BAKERY, "production", tuple(level_checks.Fact)),
    (LIBRARY, "prototype", tuple(level_checks.Fact)),
])
def test_the_list_holds_what_was_asked_each_rule_and_each_check_this_server_can_try(small, level, facts):
    order = _order(small, level)
    listed = {t.key: t.text for t in inspection.coverage(order, level, frozenset(facts))}
    assert listed[KEY[small.things]] == ONCE[small.things] and listed["requirement:book:0"] == SAID[small.things]
    assert {t.key for t in qa_brief.coverage_targets(order, level)} <= set(listed)
    own = {k for k in listed if k.startswith(LEVEL_KEY)}
    checks = level_checks.checks_for(level, frozenset(facts))
    # A check that code runs is on his list too; only what this server cannot try at all is not.
    assert own == {f"{LEVEL_KEY}{c.id}" for c in checks if c.id not in NOT_HERE}
    assert bool(own) is bool(facts)
    assert not own & {f"{LEVEL_KEY}{c}" for c in NOT_HERE}
    run_by_code = {f"{LEVEL_KEY}{c.id}" for c in checks if c.runner is not None and c.id not in NOT_HERE}
    assert run_by_code <= own and bool(run_by_code) is bool(facts)


@pytest.mark.parametrize("small, given", [(BAKERY, True), (LIBRARY, True), (BAKERY, False), (LIBRARY, False)])
def test_the_inspector_is_given_the_users_own_files(small, given):
    subject = _subject(small, documents=_file(small) if given else "  ")
    said = inspection.opening(subject, datetime(2026, 1, 5, tzinfo=timezone.utc))[1]["content"]
    assert (inspection.GIVEN_FILES in said) is given and (FILE[small.things] in said) is given
    assert said.index(SAID[small.things]) < said.index("THE LEVEL:") and (said.count(_file(small)) == 1) is given


@pytest.mark.parametrize("small, given, taken", [(BAKERY, True, True), (LIBRARY, True, True), (BAKERY, False, False), (LIBRARY, False, False)])
def test_a_rule_that_stands_only_in_a_file_of_the_user_is_theirs(tmp_path, small, given, taken):
    subject = _subject(small, documents=_file(small) if given else "")
    model = Model({"steps": _work(small)}, {"items": [HELD, _twice(small, whose_words=FILE[small.things].upper())]})
    receipt = _run(tmp_path, small, model, "twice", subject=subject, most_turns=3).receipt
    back = str(model.told(2)["items"][1].get("returned")) if len(model.seen) > 2 else ""
    assert (receipt.status == "FAIL") is taken and ("no exact quote" in back) is not taken
    assert [FILE[small.things].upper() in inspection.fault_line(i) for i in receipt.items if i.status == "fault"] == [True] * taken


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


def _things(small, name, method="GET", **more):
    return {"do": "send", "name": name, "as": "Ana", "method": method, "path": f"/{small.things}", **more}


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
@pytest.mark.parametrize("steps, taken, why", [
    (lambda s: [_things(s, "again"), {"do": "shows", "step": "again", "field": "status", "equals": 200}], False, inspection.HELD_ON_DONE),
    (lambda s: ["list", _things(s, "more", "POST", json={"ref": "R2"})], False, inspection.HELD_ON_DONE),
    (lambda s: ["list", {"do": "shows", "step": "list", "field": "body.items", "count": 5}], False, "is not so: list: body.items is"),
    (lambda s: ["list", {"do": "shows", "step": "never", "field": "body.items", "count": 1}], False, inspection.HELD_ON_DONE),
    (lambda s: ["make", "list", {"do": "shows", "step": "list", "field": "body.items", "count": 1}], True, ""),
    (lambda s: ["make", "list"], True, ""),
    (lambda s: [{"do": "shows", "step": "list", "field": "body.items", "count": 1}], False, inspection.HELD_ON_DONE),
], ids=["only_written", "a_request_written", "shows_what_is_not", "shows_a_step_not_done", "shows_what_is", "names_only", "shows_alone"])
def test_held_rests_on_steps_that_were_done(tmp_path, small, steps, taken, why):
    held = {"key": "requirement:book:0", "status": "held", "steps": steps(small), "seen": "it is there"}
    model = Model({"steps": _work(small)}, {"items": [held]})
    receipt = _run(tmp_path, small, model, most_turns=3).receipt
    told = model.told(2)["items"][0]
    assert (told == {"key": "requirement:book:0", "taken": "held"}) is taken and (taken or why in told["returned"])
    assert any(i.key == "requirement:book:0" and i.status == "held" for i in receipt.items) is taken


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_fault_may_write_its_steps_whole_and_is_done_again(tmp_path, small):
    written = [{**step, "name": f"{step['name']}2"} for step in _work(small)[1:]]
    for step in written:
        step["path"] = step["path"].replace("{{make.body.id}}", "{{make2.body.id}}")
    fault = _twice(small, steps=[*written, {"do": "shows", "step": "list2", "field": "body.count", "equals": 2}])
    done = _run(tmp_path, small, Model({"steps": _work(small)}, {"items": [fault]}), "twice", most_turns=2)
    assert done.receipt.status == "FAIL" and [i.key for i in done.receipt.items if i.replayed] == [KEY[small.things]]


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


LEFT = {"orders": "an order that was paid is never paid again (no story showed it: no story tries it)",
        "loans": "a loan that was returned is never returned again (no story showed it: no story tries it)"}


def _said(tmp_path, turn):
    """What code said back to the inspector's answer of that turn, from the log of the work."""
    log = json.loads((tmp_path / "qa" / inspection.log_name(inspection.INSPECTION_FILE)).read_text(encoding="utf-8"))
    return log["work"][turn - 1]["said"]


def _with_plan(small):
    """The list with one rule of the plan that no story showed."""
    plain = _subject(small, ["requirement:book:0"])
    return dataclasses.replace(plain, targets=[*plain.targets, qa_brief.Target(key=f"{PLAN_KEY}a1", text=LEFT[small.things])])


@pytest.mark.parametrize("small, rest, status", [(BAKERY, True, "PASS"), (LIBRARY, True, "PASS"), (BAKERY, False, "NOT_RUN"), (LIBRARY, False, "NOT_RUN")])
def test_a_rule_of_the_plan_the_product_gives_no_way_to_try_is_taken_at_once_and_holds_nothing(tmp_path, small, rest, status):
    left = {"key": f"{PLAN_KEY}a1", "status": "could_not_try", "seen": "no call of the product reaches it"}
    rest_of_it = HELD if rest else {**HELD, "status": "could_not_try", "steps": [], "seen": "there is no way here"}
    model = Model({"steps": _work(small)}, {"items": [rest_of_it, left]}, {"items": [rest_of_it]})
    receipt = _run(tmp_path, small, model, subject=_with_plan(small)).receipt
    assert _said(tmp_path, 2)["items"][1] == {"key": f"{PLAN_KEY}a1", "taken": "could_not_try"}
    assert receipt.status == status and must_be_tried(receipt) == ([] if rest else [receipt.items[0]])
    assert any(LEFT[small.things] in line and "no call of the product reaches it" in line for line in receipt.not_tried)


@pytest.mark.parametrize("small, named, taken", [
    (BAKERY, ["list"], False), (LIBRARY, ["list"], False), (BAKERY, ["make", "once", "twice", "list"], True), (LIBRARY, ["make", "once", "twice", "list"], True),
])
def test_a_rule_of_the_plan_is_held_only_with_a_step_that_changes_something(tmp_path, small, named, taken):
    held = {"key": f"{PLAN_KEY}a1", "status": "held", "steps": named, "seen": "the second was refused"}
    model = Model({"steps": _work(small)}, {"items": [HELD, held]})
    receipt = _run(tmp_path, small, model, subject=_with_plan(small), most_turns=2).receipt
    told = _said(tmp_path, 2)["items"][1]
    item = next(i for i in receipt.items if i.key == f"{PLAN_KEY}a1")
    assert (told == {"key": f"{PLAN_KEY}a1", "taken": "held"}) is taken and item.status == ("held" if taken else "could_not_try")
    assert taken or "by breaking it" in told["returned"]


@pytest.mark.parametrize("small, broken", [(BAKERY, RuntimeError("the provider is away")), (LIBRARY, ValueError("no JSON"))])
def test_an_inspection_that_breaks_off_is_never_a_pass_and_is_taken_up_again(tmp_path, small, broken):
    waited = []
    first = _run(tmp_path, small, Model({"steps": _work(small)}, {"items": [HELD]}, broken, broken, broken), wait=waited.append)
    assert first.receipt.status == "NOT_RUN" and str(broken) in first.receipt.not_tried[0] and waited == list(inspection.CALL_WAITS_S)
    # What it never came to is the Factory's own: it is named, and it is owed by nobody.
    assert first.receipt.not_come_to == [KEY[small.things]] and str(broken) in first.receipt.ended_early and must_be_tried(first.receipt) == []
    assert f"The inspection ended early: {first.receipt.ended_early}" in first.receipt.notes
    held = {"key": KEY[small.things], "status": "held", "steps": ["twice"], "seen": "refused"}
    model = Model({"steps": _work(small)}, {"items": [held]})
    again = _run(tmp_path, small, model, held_before=first.receipt.items)
    assert again.receipt.status == "PASS" and KEY[small.things] in model.seen[0][-1]["content"].split("OPEN ITEMS")[1]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_fault_proven_before_the_inspection_broke_off_still_fails(tmp_path, small):
    away = RuntimeError("the provider is away")
    waited = []
    done = _run(tmp_path, small, Model({"steps": _work(small)}, {"items": [_twice(small)]}, away, away, away), "twice", wait=waited.append)
    assert waited == list(inspection.CALL_WAITS_S)
    assert done.receipt.status == "FAIL" and [i.key for i in done.receipt.items if i.replayed] == [KEY[small.things]]
    assert done.receipt.not_come_to == ["requirement:book:0"] and "the provider is away" in done.receipt.ended_early


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_what_was_seen_once_and_not_again_is_come_to_though_the_inspection_broke_off(tmp_path, small):
    away = RuntimeError("the provider is away")
    waited = []
    done = _run(tmp_path, small, Model({"steps": _work(small)}, {"items": [_twice(small)]}, away, away, away), wait=waited.append)
    assert waited == list(inspection.CALL_WAITS_S)
    assert done.receipt.status == "NOT_RUN" and done.receipt.not_come_to == ["requirement:book:0"]
    assert [(i.key, i.seen.startswith("seen once and not again")) for i in must_be_tried(done.receipt)] == [(KEY[small.things], True)]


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


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_step_the_product_cannot_be_asked_is_refused_with_its_reason_and_the_next_is_done(tmp_path, small):
    root = write_product(tmp_path / "product", small)
    things = f"/{small.things}"
    send = {"do": "send", "as": "Ana", "method": "POST", "path": things}
    wrong = [
        ({**send, "files": {"scan": "text"}}, "AttributeError"),
        ({"do": "mail", "at_least": "many"}, "ValueError"),
        ({"do": "start", "settings": [["MAIL_PORT", "1"]]}, "AttributeError"),
        ({**send, "headers": [["X-Note", "one"]]}, "AttributeError"),
        ({**send, "headers": {"X-Note": "caf\u00e9"}}, "UnicodeEncodeError"),
        ({**send, "path": things + "\nmore"}, "InvalidURL"),
        ({**send, "files": {"scan": {"filename": "a\x00b", "content": "x"}}}, "no request can carry"),
    ]
    with _opener(root, small)() as live:
        hand = Hand(live, {}, root)
        assert hand.do({"do": "start", "name": "begin", "settings": MAIL})["started"] is True
        for at, (step, why) in enumerate(wrong):
            with pytest.raises(StepRefused, match=why):
                hand.do({**step, "name": f"wrong{at}"})
            # What he wrote wrong ends nothing: the product still answers the next step.
            assert hand.do({"do": "send", "name": f"next{at}", "as": "Ana", "method": "GET", "path": things})["status"] is not None
        assert not any(name.startswith("wrong") for name in hand.gave)


class _Stopped:
    """A running product whose owner pressed stop while a step was being done."""

    def __init__(self, stopped):
        self.stopped = stopped

    def places(self):
        return {}

    def send(self, *_asked, **_more):
        raise self.stopped

    def clean_start(self, settings):
        raise self.stopped


@pytest.mark.parametrize("step", [
    {"do": "send", "name": "one", "as": "Ana", "method": "GET", "path": "/"},
    {"do": "start", "name": "begin"},
], ids=["send", "start"])
def test_the_owners_stop_goes_through_a_step(tmp_path, step):
    with pytest.raises(CallStopped):
        Hand(_Stopped(CallStopped("stopped")), {}, tmp_path).do(step)
    with pytest.raises(StepRefused, match="RuntimeError: it broke"):
        Hand(_Stopped(RuntimeError("it broke")), {}, tmp_path).do(step)


# ---- what needs no running product


class Outside:
    """What a product sent to the services outside it."""

    def __init__(self, *sent):
        self._sent = list(sent)

    def sent(self):
        return self._sent


class Live:
    """A running product that gives what it is told to give, and keeps what it was asked."""

    def __init__(self, *sent, gives=()):
        self.outside, self.asked, self.gives = Outside(*sent), [], list(gives)

    def places(self):
        return {"app.url": "http://here"}

    def _next(self, *asked):
        self.asked.append(asked)
        return dict(self.gives.pop(0)) if self.gives else {"status": 200}

    def send(self, who, method, path, **more):
        return self._next(who, method, path, more["body"])

    def page(self, who, size, path, *, steps, picture):
        return self._next(who, size, path, steps, picture)

    def clean_start(self, settings):
        return self._next("start", settings)


def _hand(root, files=None, *sent):
    return Hand(Live(*sent), files or {}, root)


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


@pytest.mark.parametrize("value, compare, wanted, so", [
    ("open", "equals", "open", True), ("open", "equals", "closed", False), ("2", "equals", 2, True),
    (["paid", "sent"], "contains", "paid", True), ([12, 3], "contains", "3", True), ([12, 4], "contains", 2, False), ("was paid", "contains", "paid", True),
])
def test_the_same_and_the_holding_are_told_of_words_numbers_and_lists(tmp_path, value, compare, wanted, so):
    hand = _hand(tmp_path)
    hand.gave["made"] = {"it": value}
    assert hand.do({"do": "shows", "step": "made", "field": "it", compare: wanted})["so"] is so


@pytest.mark.parametrize("step, why", [
    ({"do": "dance", "name": "x"}, "is one of"), ({"do": "send", "name": "x", "method": "GET"}, "needs a"),
    ({"do": "shows", "step": "never", "field": "a", "equals": 1}, "'never', which was not done"),
    ({"do": "send", "name": "x", "method": "GET", "path": "/{{never.id}}"}, "'never', which was not done"),
    ({"do": "send", "name": "x", "method": "GET", "path": "/{{made.name}}"}, "is not in what the step 'made' gave"),
])
def test_a_step_that_cannot_be_done_is_refused_before_the_product_is_asked(tmp_path, step, why):
    hand = _hand(tmp_path)
    hand.gave["made"] = {"id": 7}
    with pytest.raises(StepRefused, match=why):
        hand.do(step)
    assert hand.live.asked == []


@pytest.mark.parametrize("times, gave", [
    (1, {"status": 201}), (3, {"times": 3, "statuses": {"201": 2, "409": 1}, "all": [{"status": 201}, {"status": 201}, {"status": 409}], "status": 409}),
])
def test_what_is_sent_once_gives_its_answer_and_what_is_sent_often_is_counted(tmp_path, times, gave):
    hand = Hand(Live(gives=[{"status": 201}, {"status": 201}, {"status": 409}]), {}, tmp_path)
    assert hand.do({"do": "send", "name": "s", "as": "Ana", "method": "POST", "path": "/x", "json": {"ref": "R{{n}}"}, "times": times}) == gave
    assert [asked[3] for asked in hand.live.asked] == [{"ref": f"R{n}"} for n in range(1, times + 1)]


@pytest.mark.parametrize("size, picture", [("phone", True), ("computer", False)])
def test_a_page_is_opened_as_it_was_asked_for(tmp_path, size, picture):
    hand = Hand(Live(gives=[{"screens": 1.5}]), {}, tmp_path)
    hand.gave["made"] = {"id": 7}
    step = {"do": "page", "name": "look", "as": "Ana", "size": size, "path": "/x/{{made.id}}", "picture": picture}
    assert hand.do(step) == {"screens": 1.5} and hand.live.asked == [("Ana", size, "/x/7", [], picture)]


@pytest.mark.parametrize("gives, field, again", [
    ({"started": False, "why": "it has no key"}, None, False), ({"started": False, "why": "it has no key"}, "started", True), ({"started": True}, None, True),
])
def test_a_start_that_fails_ends_the_replay_unless_it_is_what_was_found(tmp_path, gives, field, again):
    steps = [{"do": "start", "name": "begin"}, {"do": "send", "name": "s", "method": "GET", "path": "/"}]
    if field:
        steps[1] = {"do": "shows", "step": "begin", "field": field, "equals": False}
    happened, why, _ = replay(Hand(Live(gives=[gives]), {}, tmp_path), steps)
    assert happened is again and ("it has no key" in why) is not again


@pytest.mark.parametrize("field, times, size, why", [
    ("fields.Day.type", 1, None, ""), ("body.count", 1, 3, "needs a measure of a page"), ("screens", 1, None, "stated_size"),
    ("screens", 40, 3, "more than the 3"), ("screens", 3, 3, ""),
])
def test_what_stops_a_person_is_a_measure_of_a_page(field, times, size, why):
    steps = [{"do": "send", "name": "many", "times": times}, {"do": "page", "name": "look"}]
    said = inspection._Work._no_measure({"stated_size": size}, steps, [{"do": "shows", "step": "look", "field": field}])
    assert why in said and bool(said) is bool(why)


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_inspector_is_told_the_teaching_and_the_whole_list(tmp_path, small):
    system, asked = inspection.opening(_subject(small), datetime(2031, 5, 6, 7, 8, tzinfo=timezone.utc))
    assert all(line in system["content"] for line in inspection.teaching()["teaching"]) and "THE STEPS YOU CAN ASK FOR" in system["content"]
    assert f"- {KEY[small.things]}: {ONCE[small.things]}" in asked["content"] and "2031-05-06 07:08" in asked["content"]


@pytest.mark.parametrize("files, there, named", [
    ({"a.md": "short"}, ["=== a.md ===\nshort"], []), ({"a.md": "short", "b.py": "x" * 60_001}, ["=== a.md ==="], ["b.py (60001 characters)"]),
])
def test_a_file_too_long_to_show_is_named(files, there, named):
    shown = inspection._shown_files(files)
    assert all(part in shown for part in [*there, *named]) and ("Not shown" in shown) is bool(named) and "x" * 100 not in shown


@pytest.mark.parametrize("item, why", [
    ({"key": 7, "status": "held"}, "a \"key\" and a \"status\""), ({"key": "requirement:book:0", "status": "fine"}, "a \"key\" and a \"status\""),
    ({"key": "requirement:book:0", "status": "held", "seen": " "}, "says what happened"),
])
def test_an_item_that_is_none_goes_back(tmp_path, item, why):
    work = inspection._Work(_subject(BAKERY), _hand(tmp_path), _hand(tmp_path))
    assert why in work.settle(item)["returned"] and work.settled == {}


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_product_that_cannot_be_opened_is_said_in_the_receipt_and_in_the_log(tmp_path, small):
    def gone():
        raise OSError("no room is left")

    done = inspection.inspect(_subject(small), gone, tmp_path, tmp_path / "qa", Model())
    log = json.loads((tmp_path / "qa" / "INSPECTION_LOG.json").read_text(encoding="utf-8"))
    assert done.receipt.status == "NOT_RUN" and "no room is left" in done.receipt.not_tried[0] and done.receipt.items == []
    assert done.receipt.ended_early == done.receipt.not_tried[0]
    assert (log["status"], log["turns"], log["work"]) == ("NOT_RUN", 0, [])


@pytest.mark.parametrize("breaks, answered, waits", [(1, True, [15.0]), (2, True, [15.0, 60.0]), (3, False, [15.0, 60.0])])
def test_a_model_that_does_not_answer_is_asked_three_times_and_waited_for_between(breaks, answered, waits):
    model, waited = Model(*[RuntimeError(f"away {n}") for n in range(breaks)], {"thinking": "here"}), []
    if answered:
        assert inspection._ask(model, [], waited.append) == {"thinking": "here"}
    else:
        with pytest.raises(RuntimeError, match="away 2"):
            inspection._ask(model, [], waited.append)
    assert len(model.seen) == min(breaks + 1, 3) and waited == waits


@pytest.mark.parametrize("kind, at_once", [(PAYMENT_REFUSED, True), (NOT_CONFIGURED, True), (RATE_LIMITED, False), (UNAVAILABLE, False)])
def test_a_model_that_waiting_cannot_bring_back_goes_up_at_once(kind, at_once):
    model, waited = Model(ModelUnavailable(kind, f"{kind} now"), {"thinking": "here"}), []
    if at_once:
        with pytest.raises(ModelUnavailable, match=f"{kind} now"):
            inspection._ask(model, [], waited.append)
    else:
        assert inspection._ask(model, [], waited.append) == {"thinking": "here"}
    assert (len(model.seen), waited) == ((1, []) if at_once else (2, [15.0]))


HELD_ITEM = {"key": "requirement:book:0", "status": "held", "steps": [{"do": "restart"}], "seen": "fine"}
LEFT_ITEM = {"key": "requirement:book:0", "status": "could_not_try", "seen": "no way"}


@pytest.mark.parametrize("item, why", [
    (HELD_ITEM | {"seen": " "}, "does not say what was seen"), (HELD_ITEM | {"steps": []}, "names no step"),
    (HELD_ITEM | {"replayed": True}, "only a fault is replayed"), (HELD_ITEM | {"status": "fault", "reason": "loss"}, "what should have been"),
])
def test_an_item_that_stands_on_nothing_is_no_item(item, why):
    with pytest.raises(ValueError, match=why):
        InspectedItem(**item)


@pytest.mark.parametrize("status, items, why", [
    ("PASS", [], "PASS needs every item"), ("PASS", [HELD_ITEM, LEFT_ITEM], "PASS needs every item"), ("FAIL", [HELD_ITEM], "FAIL is a fault"), ("NOT_RUN", [LEFT_ITEM], "NOT_RUN does not say"),
])
def test_a_receipt_says_no_more_than_its_items(status, items, why):
    with pytest.raises(ValueError, match=why):
        InspectionReceipt(build_id="b", fingerprint="f", status=status, items=items)


@pytest.mark.parametrize("key, must", [("requirement:book:0", True), (f"{LEVEL_KEY}used_from_the_page", False)])
def test_only_what_the_user_asked_for_must_be_tried(key, must):
    left = InspectedItem(**(LEFT_ITEM | {"key": key}))
    receipt = InspectionReceipt(build_id="b", fingerprint="f", status="NOT_RUN", items=[left], not_tried=["it"])
    assert must_be_tried(receipt) == ([left] if must else [])

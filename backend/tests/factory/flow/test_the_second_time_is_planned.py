"""What a record does the second time is said in the plan (``work_plan.RecordRules``).

Two unlike products throughout: a tool library with its loans and repairs, and a clinic with
its visits and referrals.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.factory.flow import plan_audit, plan_review, rules, work_plan
from tests.factory.flow.build_root import second_time
from tests.factory.flow.test_one_extensive_plan import NOTHING, PRODUCTS, _order

#: product: the record looked at, a field of it that is corrected, what rests on that, its timestamp.
SAID = {"tools": ("repair", "price", "the approval is asked again on POST /repairs/done", "handed_in_at"),
        "clinic": ("visit", "dose", "the doctor's judgment is taken back and asked again", "held_at")}


def _raw(name, **changes):
    raw = copy.deepcopy(PRODUCTS[name][1])
    record = next(r for r in raw["records"] if r["record"] == SAID[name][0])
    record["rules"] = second_time(record["record"], **changes)
    return raw


def _told(name, raw, **how):
    try:
        work_plan.check_plan(work_plan.parse_plan(raw), _order(PRODUCTS[name][0]), NOTHING, **how)
    except work_plan.PlanError as err:
        return str(err)
    return ""


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_answers_stand_in_the_plan_that_everybody_reads(name):
    record, field, rests, when = SAID[name]
    raw = _raw(name, time_field=when, two_at_once="Does not apply, because one desk does it.", corrected=[
        {"field": field, "changes": [rests, "the total is worked out again"]}, {"field": "note", "nothing_because": "nobody reads it"}])
    assert _told(name, raw) == ""
    plan = work_plan.parse_plan(raw)
    text = work_plan.render_plan(plan, _order(PRODUCTS[name][0]))
    shown = text.split(f"## {work_plan.STATES_SECTION}\n")[1].split("\n\n")[0].splitlines()
    for line in (f"- {record}. Two at the same moment: Does not apply, because one desk does it.",
                 f"- {record}. Must never happen: {record} is never counted twice",
                 f"- {record}. When `{field}` is corrected: {rests}; the total is worked out again",
                 f"- {record}. When `note` is corrected: nothing rests on it: nobody reads it",
                 f"- {record}. Every rule about time uses `{when}`"):
        assert shown.count(line) == 1, line
    assert sum(line.startswith(f"- {r['record']}. Can there be two: ") for r in raw["records"] for line in shown) == len(raw["records"])
    plan_review.read_work_plan(text)  # the review still reads its four sections beside them
    assert "about time" not in work_plan.render_plan(work_plan.parse_plan(_raw(name)), _order(PRODUCTS[name][0]))


FIELD = {"field": "price"}
SILENT = [
    ({"can_there_be_two": " "}, "gives no answer in \"rules\" to: can_there_be_two"),
    ({"two_at_once": "\n", "refused_then_raised_again": " "}, "to: two_at_once, refused_then_raised_again"),
    ({"must_never_happen": ["it is lost", " "]}, "to: must_never_happen"),
    ({"corrected": [FIELD]}, "corrected field 'price': say in"),
    ({"corrected": [{**FIELD, "changes": ["the total"], "nothing_because": "nobody looks"}]}, "corrected field 'price': say in"),
    ({"corrected": [{**FIELD, "changes": [" "], "nothing_because": "nobody looks"}]}, "corrected field 'price': say in"),
    ({"corrected": [{**FIELD, "changes": ["the total", ""]}]}, "corrected field 'price': say in"),
    ({"corrected": [{**FIELD, "changes": ["the total"]}, {**FIELD, "nothing_because": "x"}]}, "corrected fields more than once: price"),
]


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("changes,said", SILENT)
def test_a_silent_answer_comes_back_also_in_a_plan_that_was_approved(name, changes, said):
    for how in ({}, {"approved": True}):
        told = _told(name, _raw(name, **changes), **how)
        assert said in told and repr(SAID[name][0]) in told


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("left_out", ["can_there_be_two", "two_at_once", "refused_then_raised_again", "must_never_happen"])
def test_a_question_left_out_is_no_plan(name, left_out):
    raw = _raw(name)
    next(r for r in raw["records"] if r["record"] == SAID[name][0])["rules"].pop(left_out)
    with pytest.raises(work_plan.PlanError, match=rf"rules\.{left_out}: Field required"):
        work_plan.parse_plan(raw)


# ---- a plan from before ------------------------------------------------------


def _before(name):
    raw = copy.deepcopy(PRODUCTS[name][1])
    for record in raw["records"]:
        record.pop("rules")
    return raw


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_new_plan_without_rules_comes_back_and_an_old_one_opens(name):
    raw, order = _before(name), _order(PRODUCTS[name][0])
    said = 'these records have no "rules", which say what happens the second time: ' + ", ".join(r["record"] for r in raw["records"])
    assert said in _told(name, raw)
    plan = work_plan.parse_plan(json.dumps(raw))
    assert [r.rules for r in plan.records] == [None] * len(raw["records"])
    assert "Can there be two" not in work_plan.render_plan(plan, order)
    assert _told(name, raw, approved=True) == ""


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_an_old_plan_can_be_corrected_and_a_wrong_correction_of_it_is_still_told(name):
    """The audit and the sorting of a red test both correct an approved plan by ``corrected``."""
    plan, order = work_plan.parse_plan(_before(name)), _order(PRODUCTS[name][0])
    key = plan.routes[0].key()
    right = plan_audit.Correction.model_validate({"part": "route", "name": key, "weight": 1, "why": "said better", "set": {"purpose": "does it well"}})
    assert plan_audit.corrected(plan, right, order, NOTHING).routes[0].purpose == "does it well"
    # What only the tests' generator sees is told too: it is asked after the plan's own checks.
    for wrong, said in (({"needs_first": ["POST /nowhere"]}, "which is not a route"), ({"request": ["when"]}, "declares no type")):
        with pytest.raises(plan_audit.AuditFault, match=said):
            plan_audit.corrected(plan, right.model_copy(update={"values": wrong}), order, NOTHING)


@pytest.mark.parametrize("seat,words", [
    (rules.PLAN_RULES, "say of each of these records what happens the second time"),
    (rules.PLAN_RULES, '"nothing_because": "<only where nothing rests on it, and then alone: why>"'),
    (plan_review._TEACHING, "whether something that rests on it is missing"),
    (plan_review._TEACHING, "where the user's own words give two for one rule, settle which it is"),
])
def test_both_seats_are_told_what_the_answers_are_for(seat, words):
    assert words in " ".join(seat.split())
    assert "does not apply" in " ".join(seat.split()).lower()

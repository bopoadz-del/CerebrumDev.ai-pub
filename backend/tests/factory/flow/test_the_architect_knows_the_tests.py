"""The Architect reviews, audits and corrects a plan by the same words on the tests as the
Writer plans by, and he knows the day.

In two real runs he asked for what the tests do by themselves: the review had ids put in the
samples, and the audit took them out again. Two unlike products: building sites, and a shelf
of papers.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.factory.flow import moments, plan_audit, plan_review, red_sorting, rules, work_plan
from tests.factory.flow.audited_products import product_with_a_plan
from tests.factory.flow.test_qa_gen import PRODUCTS

CHAIRS = ["review", "audit", "reds"]


def _asked(chair, root):
    """What the Architect is sent of this product in one of his chairs."""
    order = plan_review.load_order(root)
    text = (root / plan_review.PLAN_RELPATH).read_text(encoding="utf-8")
    review = plan_review.load_review(root)
    if chair == "review":
        brief = (root / plan_review.BRIEF_RELPATH).read_text(encoding="utf-8")
        return plan_review.review_messages(order, 1, text, brief, None, "coder_trace: absent")[1]["content"]
    if chair == "audit":
        return plan_audit.audit_messages(root, text, [("route", "GET /health")], review)[1]["content"]
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    return red_sorting.messages(root, plan, [], [], review)[1]["content"]


@pytest.mark.parametrize("name", ["sites", "shelf"])
@pytest.mark.parametrize("chair", CHAIRS)
def test_each_chair_of_the_architect_has_the_writers_own_lines_on_the_tests_and_the_day(tmp_path, name, chair):
    asked = _asked(chair, product_with_a_plan(tmp_path / "product", name))
    assert asked.count(rules.PLAN_TESTS) == 1 and rules.PLAN_TESTS in rules.PLAN_RULES
    assert PRODUCTS[name].plan().routes[0].path in asked


@pytest.mark.parametrize("name, day", [("sites", datetime(2027, 2, 28, 23, 59, tzinfo=timezone.utc)), ("shelf", datetime(2031, 11, 5, tzinfo=timezone.utc))])
@pytest.mark.parametrize("chair", CHAIRS)
def test_the_day_he_is_told_is_the_day_he_is_asked(tmp_path, monkeypatch, name, day, chair):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return day.astimezone(tz)

    root = product_with_a_plan(tmp_path / "product", name)
    monkeypatch.setattr(moments, "datetime", Clock)
    assert f"Today is {day.date().isoformat()}." in _asked(chair, root)


@pytest.mark.parametrize("said", [
    'Leave out a field whose id comes from "id_sources": the test fills it.',
    "the tests set it to the values of that route's sample",
    "Who the tests sign in. One person",
    "The test of that route checks that a made-up value is refused",
    "Its test then checks that the route refuses that person",
])
def test_the_shared_lines_say_what_the_tests_do_by_themselves(said):
    assert said in " ".join(rules.PLAN_TESTS.split())

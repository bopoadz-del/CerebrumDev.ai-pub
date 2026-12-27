"""Each part of the user's documents is a thing that is graded, by the user's own words."""

from __future__ import annotations

import pytest

from app.factory.flow import grader, inspection, qa_brief
from tests.factory.flow.test_documents_reach_everyone import CASES, READS, READS_NOT, _order, _reply, _sorted


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_each_part_is_a_target_and_the_document_itself_is_not_shown(told, said, formula, kind):
    order = _sorted(told, said, kind)[0]
    targets = qa_brief.coverage_targets(order, READS)
    judged = qa_brief.qa_messages(order, "the plan", READS, "seed", targets)[1]["content"]
    assert "[document_part:the_sum]" in judged and "[document_part:the_rest]" in judged and judged.count(formula) == 1
    assert said.splitlines()[0] not in judged
    listed = {t.key for t in inspection.coverage(order, READS, frozenset())}
    assert {"document_part:the_sum", "document_part:the_rest"} <= listed


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_a_part_that_no_item_grades_is_named_and_the_grader_is_shown_its_words(told, said, formula, kind):
    targets = qa_brief.coverage_targets(_sorted(told, said, kind)[0], READS)
    parts = {t.key: t.text for t in targets if t.key.startswith("document_part:")}
    item = qa_brief.GradingItem(id="g1", covers=[{"document_part": "the_sum"}], criterion="the sum is right", evidence="read it")
    left = qa_brief.uncovered(qa_brief.QaReply(grading=[item]), targets)
    assert [t.key for t in left if t.key in parts] == ["document_part:the_rest"]
    told_words = grader.grading_messages(READS, [item], {"a.py": "x"}, parts)[1]["content"]
    assert formula in told_words and parts["document_part:the_rest"] not in told_words
    assert formula not in grader.grading_messages(READS, [item], {"a.py": "x"})[1]["content"]


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_with_no_part_of_a_document_none_is_a_target(told, said, formula, kind):
    for order, _seen in (_order(told, "", _reply(told)), _order(told, said, _reply(told, READS_NOT), level=READS_NOT)):
        targets = qa_brief.coverage_targets(order, order.level)
        judged = qa_brief.qa_messages(order, "the plan", order.level, "seed", targets)[1]["content"]
        assert formula not in judged and "[document_part:" not in judged

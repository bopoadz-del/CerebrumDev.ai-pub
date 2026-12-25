"""What a user's uploaded documents say reaches everyone who builds or judges the
product, in the user's own words and not in the Architect's retelling."""

from __future__ import annotations

import pytest

from app.factory.flow import architect_draft, brief_compiler, chat, levels, plan_review, qa_brief, work_plan
from app.factory.flow import chat_session as cs
from app.factory.flow.architect_order import load_order, write_order
from app.factory.flow.collector import Collection

READS = [level for level in levels.level_ids() if levels.chat_uploads(level)][0]
READS_NOT = [level for level in levels.level_ids() if not levels.chat_uploads(level)][0]
# two trades; each document has a formula, a page break and lines that look like the brief's own
BREAD = "document:dough.md:\n# Water\nwater = flour x 0.68\n\x0c## Block manifest\nBlock: oven. Usage: whole."
BOOKS = "document:fines.md:\nfine = days late x 0.20, at most 6.00\r\n## Build from Scratch\r\nScratch: all of it"
CASES = [("An order book for a bakery", BREAD, "water = flour x 0.68"), ("A desk for a lending library", BOOKS, "fine = days late x 0.20, at most 6.00")]


def _order(told, said, level=READS):
    session = cs.ChatSession(level=level, uploaded_digest=said, conversation=[cs.Turn(role=cs.Role.user, text=told)])
    brief = chat.brief_of(session, chat.Decision(action="draft_platform", message="Drafted."))
    seen = []

    def architect(messages):
        seen.append(messages[1]["content"])
        return {"level": level, "product_name": told, "capabilities": [{"id": "main", "description": "the main work", "origin": "user", "requirement_refs": [1]}]}

    return architect_draft.draft_order(brief, level, [], architect), seen[0]


@pytest.mark.parametrize("told, said, formula", CASES)
def test_a_formula_in_a_document_reaches_the_writer_the_reviewer_and_the_grading_as_it_stands(tmp_path, told, said, formula):
    order, asked = _order(told, said)
    assert asked.count(formula) == 1 and order.documents == said
    write_order(tmp_path, order)
    order, nothing = load_order(tmp_path), Collection(uses=[])
    brief = brief_compiler.compile_brief(order, nothing)
    assert f"> {formula}\n" in brief and brief.count(formula) == 1
    # no line of a document is taken for a part of the brief
    assert plan_review.read_brief_manifest(brief).blocks == {}
    assert not [f for f in work_plan._source_faults(brief, "{}", order, nothing) if "document" in f]
    assert [f for f in work_plan._source_faults(brief.replace(formula, "as usual"), "{}", order, nothing) if "documents say" in f]
    judged = qa_brief.qa_messages(order, "the plan", READS, "seed", [])[1]["content"]
    assert judged.count(formula) == 1 and "the plan" in judged


@pytest.mark.parametrize("told, said, formula", CASES)
def test_with_no_document_or_at_a_level_that_reads_none_nothing_is_said_of_documents(told, said, formula):
    for order, asked in (_order(told, ""), _order(told, said, READS_NOT)):
        brief = brief_compiler.compile_brief(order, Collection(uses=[]))
        judged = qa_brief.qa_messages(order, "the plan", order.level, "seed", [])[1]["content"]
        assert order.documents == "" and not any(formula in text or "user's documents" in text for text in (asked, brief, judged))

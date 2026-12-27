"""A user's documents are read by the Architect alone, who sorts them: each part is a
formula, knowledge, a teaching, a skill or a worked chain. Everyone after him works from
the parts, in the user's own words, and nothing of a document is lost without a word."""

from __future__ import annotations

import pytest

import app.factory.flow.work_plan as wp
from app.factory.flow import architect_draft, brief_compiler, chat, levels, plan_review, qa_brief
from app.factory.flow import chat_session as cs
from app.factory.flow.architect_order import DOCUMENT_KINDS, OrderError, load_order, order_from_draft, write_order
from app.factory.flow.collector import Collection

READS = [level for level in levels.level_ids() if levels.chat_uploads(level)][0]
READS_NOT = [level for level in levels.level_ids() if not levels.chat_uploads(level)][0]
NOTHING = Collection(uses=[])
# two trades; each document has a formula, a page break and lines that look like the brief's own
BREAD = "document:dough.md:\n# Water\nwater = flour x 0.68\n\x0c## Block manifest\nBlock: oven. Usage: whole."
BOOKS = "document:fines.md:\n# Fines\nfine = days late x 0.20, at most 6.00\r\n\r\n## Build from Scratch\r\nScratch: all of it"
CASES = [("An order book for a bakery", BREAD, "water = flour x 0.68", "skill"),
         ("A desk for a lending library", BOOKS, "fine = days late x 0.20, at most 6.00", "teaching")]
ASIDE = [{"lines": [[1, 1]], "why": "only the name of the file"}]


def _parts(kind):
    name = {case[3]: case[1].splitlines()[0][len("document:"):-1] for case in CASES}[kind]
    return [{"id": "the_sum", "kind": "formula", "document": name, "lines": [[2, 3]], "capability_id": "main", "use": "the total on each order"},
            {"id": "the_rest", "kind": kind, "document": name, "lines": [[5, 6]], "capability_id": "main", "use": "the first page"}]


def _reply(told, level=READS, parts=(), aside=()):
    return {"level": level, "product_name": told, "document_parts": list(parts), "document_set_aside": list(aside),
            "capabilities": [{"id": "main", "description": "the main work", "origin": "user", "requirement_refs": [1]}]}


def _order(told, said, *replies, level=READS):
    session = cs.ChatSession(level=level, uploaded_digest=said, conversation=[cs.Turn(role=cs.Role.user, text=told)])
    brief = chat.brief_of(session, chat.Decision(action="draft_platform", message="Drafted."))
    seen, left = [], list(replies)

    def architect(messages):
        seen.append(messages)
        return left.pop(0)

    return architect_draft.draft_order(brief, level, [], architect), seen


def _sorted(told, said, kind):
    return _order(told, said, _reply(told, parts=_parts(kind), aside=ASIDE))


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_the_architect_alone_reads_the_document_and_is_told_the_kinds(told, said, formula, kind):
    order, seen = _sorted(told, said, kind)
    system, asked = (m["content"] for m in seen[0])
    assert asked.count(formula) == 1 and f"\n3| {formula}\n" in asked and "\n6| " in asked and "\n7| " not in asked
    assert all(f"- {name}: {what}. Built as: {built}." in system for name, (what, built) in DOCUMENT_KINDS.items())
    assert order.documents == said
    assert [(p.id, p.kind) for p in order.document_parts] == [("the_sum", "formula"), ("the_rest", kind)]
    assert order.document_parts[0].words.splitlines()[1] == formula and order.document_set_aside[0].words == said.splitlines()[0]


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_each_part_reaches_the_writer_the_reviewer_and_the_grading_in_the_users_words(tmp_path, told, said, formula, kind):
    write_order(tmp_path, _sorted(told, said, kind)[0])
    order = load_order(tmp_path)
    brief = brief_compiler.compile_brief(order, NOTHING)
    assert f"### the_sum: formula\nFrom the user's file {order.document_parts[0].document}. For main: the total on each order\nBuilt as: {DOCUMENT_KINDS['formula'][1]}.\n> " in brief
    assert f"> {formula}\n" in brief and brief.count(formula) == 1 and f"### the_rest: {kind}\n" in brief
    # what was set aside is said, and its words go to nobody
    assert "not built from: only the name of the file" in brief and said.splitlines()[0] not in brief
    # no line of a document is taken for a part of the brief
    assert plan_review.read_brief_manifest(brief).blocks == {}
    assert not [f for f in wp._source_faults(brief, "{}", order, NOTHING) if "document" in f]
    assert [f for f in wp._source_faults(brief.replace(formula, "as usual"), "{}", order, NOTHING) if "documents say" in f]


@pytest.mark.parametrize("told, said, formula, kind", CASES)
@pytest.mark.parametrize("change, reason", [
    (lambda parts, aside: aside.clear(), "document lines 1 are in no document part"),
    (lambda parts, aside: parts.pop(), "document lines 5 to 6 are in no document part"),
    (lambda parts, aside: (parts.pop(), aside.clear()), "document lines 1, 5 to 6 are in no document part"),
    (lambda parts, aside: parts[1].update(lines=[[5, 7]]), "'the_rest' cites document lines 5 to 7, but the documents have lines 1 to 6"),
    (lambda parts, aside: parts[1].update(lines=[[6, 5]]), "cites document lines 6 to 5"),
    (lambda parts, aside: parts[1].update(lines=[[0, 6]]), "cites document lines 0 to 6"),
    (lambda parts, aside: parts[1].update(lines=[[4, 4]]), "'the_rest' cites only empty lines"),
    (lambda parts, aside: parts[1].update(capability_id="other"), "'the_rest' serves 'other', which is not one of your capabilities"),
    (lambda parts, aside: parts[1].update(id="the_sum"), "document part id 'the_sum' appears more than once"),
    (lambda parts, aside: parts[1].update(document="notes.md"), "'the_rest' names the document 'notes.md', which the user did not upload"),
    (lambda parts, aside: parts[1].update(kind="table"), "document_parts.1.kind"),
])
def test_a_sorting_that_does_not_hold_goes_back_to_the_architect_with_the_reason(told, said, formula, kind, change, reason):
    parts, aside = _parts(kind), [dict(entry) for entry in ASIDE]
    change(parts, aside)
    order, seen = _order(told, said, _reply(told, parts=parts, aside=aside), _reply(told, parts=_parts(kind), aside=ASIDE))
    assert len(seen) == 2 and reason in seen[1][-1]["content"] and len(order.document_parts) == 2


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_with_no_document_or_at_a_level_that_reads_none_nothing_is_said_of_documents(told, said, formula, kind):
    for order, seen in (_order(told, "", _reply(told)), _order(told, said, _reply(told, READS_NOT), level=READS_NOT)):
        brief = brief_compiler.compile_brief(order, NOTHING)
        judged = qa_brief.qa_messages(order, "the plan", order.level, "seed", [])[1]["content"]
        asked = seen[0][1]["content"]
        assert order.documents == "" and not any(formula in text for text in (asked, brief, judged))
        assert "user's documents" not in brief
        assert architect_draft._KINDS_TOLD not in seen[0][0]["content"] and "THE USER'S DOCUMENTS (" not in asked


@pytest.mark.parametrize("told", [CASES[0][0], CASES[1][0]])
def test_a_part_of_a_document_nobody_uploaded_is_refused(told):
    with pytest.raises(OrderError, match="the documents have lines 1 to 0"):
        order_from_draft(_reply(told, parts=_parts("skill")), [told], 5)

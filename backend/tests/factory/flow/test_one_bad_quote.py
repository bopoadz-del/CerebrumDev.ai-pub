"""One quote that is not found costs the one thing that rests on it: never the approved plan,
never the rounds before it, never the rest of a reading.

A real plan was passed and thrown away over one exception. The Architect had quoted his own
description of a feature, which his message gave him as the user's words. Two products
here: a tool library and a flower shop.
"""

from __future__ import annotations

import pytest

from app.factory.flow import architect_order, plan_review, qa_brief
from app.factory.flow.brief_compiler import KERNEL_RULE, level_kernel_lines
from app.factory.flow.llm import NoJsonObject

from .plan_review_fixtures import Reviser, plan_text, verdict, write_inputs
from .plan_review_fixtures import Scripted as Reviewer
from .test_build_round_chain import FIRST, _product, _round
from .test_flow_run_step6 import _reply
from .test_one_note_to_the_writer import Writer

LEVEL = "pilot"
LEVEL_LINES = [line[2:] for line in level_kernel_lines(LEVEL) if line.startswith("- ") and line != KERNEL_RULE]
#: The record, two rules of it, what the plan does, and the Architect's own description of the feature.
TOOLS = ("tool loan", "a loan stays with the tool it was made for", "a loan that is back is never opened again",
         "the day can be put right, the tool cannot", "Members borrow a tool; the tool on a loan is fixed once it is out")
FLOWERS = ("bouquet order", "an order is tied to the day it was promised for", "an order that is tied is never untied",
           "the card can be put right, the day cannot", "Customers order a bouquet; the promised day cannot be moved")


def _entry(row, words=None, line=0, instead=None):
    return {"level_line": LEVEL_LINES[line], "instead": instead or row[3], "words": words or row[1]}


def _inputs(root, row):
    write_inputs(root, LEVEL)
    order = architect_order.load_order(root)
    first = order.capabilities[0].model_copy(update={"description": row[4]})
    rule = architect_order.RecordRule(record=row[0], only_forward=[row[1], row[2]])
    architect_order.write_order(root, order.model_copy(update={"records": [rule], "capabilities": [first, *order.capabilities[1:]]}))
    return architect_order.load_order(root)


def _review(root, replies, returns=2, revised=2):
    reviewer = Reviewer(replies)
    reviser = Reviser(root, [plan_text(extra_files=[f"app/more{n}.py"]) for n in range(revised)])
    review = plan_review.review_plan(root, build_id="b1", reviewer=reviewer, writer_revise=reviser, reply_returns=returns)
    return review, reviewer, reviser


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
def test_what_may_be_quoted_stands_under_its_true_name_and_the_description_is_none_of_it(tmp_path, row):
    order = _inputs(tmp_path, row)
    told = plan_review.review_messages(order, 1, plan_text(), "", None, "coder_trace: absent")[1]["content"]
    described, listed = told.split(plan_review.QUOTABLE_HEADER)
    listed = listed.split("\n\n")[0]
    assert "it is not what the user said:" in described and row[4] in described and "user's own words" not in told
    assert row[4] not in listed and f'The rules of the records:\n- "{row[1]}"\n- "{row[2]}"\n' in listed
    assert all(f'- "{line}"' in listed for cap in order.capabilities for line in cap.requirements)
    assert '- "a line nobody carried"' in listed and "The words of the user's documents:\n- (none)" in listed
    # The check looks in that very list.
    assert plan_review._faults_of(plan_review.AgreedException(**_entry(row)), order) == []
    (fault,) = plan_review._faults_of(plan_review.AgreedException(**_entry(row, row[4])), order)
    assert "with no such words there is no exception" in fault


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("bad", ["his own description", "two lines in one", "no line of the level"])
def test_a_pass_with_one_bad_exception_goes_back_once_and_stays_a_pass_without_it(tmp_path, row, bad):
    _inputs(tmp_path, row)
    entry = {"his own description": _entry(row, row[4]), "two lines in one": _entry(row, f"{row[1]}; {row[2]}"),
             "no line of the level": {**_entry(row), "level_line": "anything goes"}}[bad]
    review, reviewer, reviser = _review(tmp_path, [verdict("feedback"), *[verdict("pass", exceptions=[entry])] * 2])
    assert review.decision == "approved" and [r.round for r in review.rounds] == [1, 2] and len(reviser.feedback) == 1
    assert len(reviewer.prompts) == 3  # returned once, though two returns were left
    back = reviewer.prompts[2][-1]["content"]
    assert "exception 1: " in back and plan_review.QUOTABLE_HEADER in back and f'- "{row[1]}"' in back and "falls away" in back
    assert plan_review.agreed_exceptions(review) == []
    stored = plan_review.load_review(tmp_path)
    (fell,) = plan_review.fallen_exceptions(stored)
    assert (fell.level_line, fell.instead, fell.words) == (entry["level_line"], entry["instead"], entry["words"]) and "exact words" in fell.why
    (line,) = plan_review.fault_lines(stored)
    assert line.startswith("A fault in the plan itself") and entry["level_line"] in line and entry["instead"] in line
    plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
def test_two_bad_and_one_good_keep_the_good_one(tmp_path, row):
    _inputs(tmp_path, row)
    three = [_entry(row, row[4], 1), _entry(row), _entry(row, "it is simpler", 2)]
    review, *_ = _review(tmp_path, [verdict("feedback"), *[verdict("pass", exceptions=three)] * 2])
    assert [e.words for e in plan_review.agreed_exceptions(review)] == [row[1]]
    assert [e.level_line for e in plan_review.fallen_exceptions(review)] == [LEVEL_LINES[1], LEVEL_LINES[2]]


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("second, agreed, fallen", [
    ("put right", 1, 0),  # he quotes the rule itself: nothing fell
    ("left out", 0, 1),  # the plan still does otherwise than the level: not in silence
    ("unreadable", 0, 1),  # the verdict that could be taken but for a quote is taken
    ("not allowed", 0, 1),
])
def test_what_he_does_with_the_returned_exception(tmp_path, row, second, agreed, fallen):
    _inputs(tmp_path, row)
    then = {"put right": verdict("pass", exceptions=[_entry(row)]), "left out": verdict("pass"), "unreadable": "no object",
            "not allowed": verdict("fail")}[second]
    replies = [verdict("feedback"), verdict("pass", exceptions=[_entry(row, row[4])]), then, then]
    review, reviewer, _ = _review(tmp_path, replies)
    assert review.decision == "approved" and len(review.rounds) == 2
    assert (len(plan_review.agreed_exceptions(review)), len(plan_review.fallen_exceptions(review))) == (agreed, fallen)
    assert len(reviewer.prompts) == (3 if second in ("put right", "left out") else 4)


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("case, fallen", [
    ("the line was misquoted", []), ("the line is quoted shorter", []), ("one of two misquoted lines", [2]), ("another one in its place", [0]),
    ("left out beside one with the same words", [0]),
])
def test_an_exception_that_was_put_right_is_no_fault_of_the_plan(tmp_path, row, case, fallen):
    _inputs(tmp_path, row)
    good, off = _entry(row, line=1, instead="kept as it is"), {**_entry(row), "level_line": "the level says so"}
    also = {**_entry(row, row[2], instead="in another way"), "level_line": "the level says more"}
    short = LEVEL_LINES[0][: len(LEVEL_LINES[0]) // 2]
    first, then = {
        "the line was misquoted": ([off, good], [_entry(row), good]),
        "the line is quoted shorter": ([_entry(row, row[4])], [{**_entry(row), "level_line": short, "instead": "said anew"}]),
        "one of two misquoted lines": ([off, good, also], [_entry(row), good]),
        "another one in its place": ([off], [_entry(row, row[2], 2, "a thing of its own")]),
        "left out beside one with the same words": ([off, good], [good]),
    }[case]
    review, *_ = _review(tmp_path, [verdict("feedback"), verdict("pass", exceptions=first), verdict("pass", exceptions=then)])
    fell = plan_review.fallen_exceptions(review)
    if case == "the line is quoted shorter":
        # Whether half a line is a line of the level is the check's to say; it is told once, not twice.
        assert len(fell) + len(plan_review.agreed_exceptions(review)) == 1
    else:
        assert [e.level_line for e in fell] == [first[n]["level_line"] for n in fallen] and len(plan_review.agreed_exceptions(review)) == len(then)
    assert len(plan_review.fault_lines(review)) == len(fell)


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
def test_what_fell_away_in_one_round_is_shown_in_the_next(tmp_path, row):
    _inputs(tmp_path, row)
    bad = verdict("feedback", exceptions=[_entry(row, row[4])])
    review, reviewer, _ = _review(tmp_path, [verdict("feedback"), bad, bad, verdict("pass", exceptions=[_entry(row)])])
    told = reviewer.prompts[3][1]["content"]
    assert "- fell away (words are not the exact words" in told and row[3] in told
    assert review.rounds[1].fell_away and plan_review.fallen_exceptions(review) == []  # only the passing round's count


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("done", [1, 2])
@pytest.mark.parametrize("revised", [True, False])
def test_a_review_that_is_refused_goes_on_in_the_round_it_was_refused_in(tmp_path, row, done, revised):
    _inputs(tmp_path, row)
    said = [verdict("feedback", feedback_to_writer=f"{row[0]}: point {n}") for n in range(1, done + 1)]

    class Reviser2(Reviser):
        def __call__(self, feedback):
            if not revised and len(self.feedback) == done - 1:
                raise NoJsonObject("the Writer's model is away")
            super().__call__(feedback)

    texts = [plan_text(extra_files=[f"app/more{n}.py"]) for n in range(3)]
    with pytest.raises(plan_review.ReviewRefused if revised else NoJsonObject):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=Reviewer([*said, "no object"]), writer_revise=Reviser2(tmp_path, texts), reply_returns=0)
    assert not (tmp_path / plan_review.REVIEW_RELPATH).exists() and (tmp_path / plan_review.ROUNDS_RELPATH).is_file()
    again, reviser = Reviewer([verdict("pass")]), Reviser(tmp_path, texts[done - 1:])
    review = plan_review.review_plan(tmp_path, build_id="b1", reviewer=again, writer_revise=reviser, reply_returns=0)
    told = again.prompts[0][1]["content"]
    assert told.startswith(f"Round {done + 1} of 3.") and f"{row[0]}: point {done}" in told
    # The Writer is asked again only for a revision he had not made.
    assert reviser.feedback == ([] if revised else [f"{row[0]}: point {done}"])
    assert review.decision == "approved" and [r.round for r in review.rounds] == list(range(1, done + 2))
    assert not (tmp_path / plan_review.ROUNDS_RELPATH).exists()


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("other", ["build", "order", "brief", "unreadable"])
def test_rounds_of_something_else_are_not_gone_on_with(tmp_path, row, other):
    order = _inputs(tmp_path, row)
    with pytest.raises(plan_review.ReviewRefused):
        _review(tmp_path, [verdict("feedback"), "no object"], returns=0)
    if other == "order":
        architect_order.write_order(tmp_path, order.model_copy(update={"product_name": "another"}))
    elif other == "brief":
        brief = tmp_path / plan_review.BRIEF_RELPATH
        brief.write_text(brief.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    elif other == "unreadable":
        (tmp_path / plan_review.ROUNDS_RELPATH).write_text("{", encoding="utf-8")
    reviewer = Reviewer([verdict("feedback"), verdict("pass")])
    plan_review.review_plan(tmp_path, build_id="b2" if other == "build" else "b1", reviewer=reviewer,
                            writer_revise=Reviser(tmp_path, [plan_text()]), reply_returns=0)
    assert reviewer.prompts[0][1]["content"].startswith("Round 1 of 3.")


# ---- the reading of the Grading List ---------------------------------------------


class Seat:
    def __init__(self, reply, readings):
        self.reply, self.readings, self.read, self.asked = reply, list(readings), [], []

    def __call__(self, messages):
        if not any(m["content"] == qa_brief._READING for m in messages):
            self.asked.append(messages)
            return self.reply
        self.read.append(messages)
        return self.readings.pop(0)


def _right(item, plan_says, says="put right to the plan"):
    return {"item_id": item, "plan_says": plan_says, "criterion": says, "evidence": "app/one.py"}


def _sealed(tmp_path, row, readings, entry=None, returns=2):
    root = tmp_path / "product"
    _inputs(root, row)
    _review(root, [verdict("feedback"), *[verdict("pass", exceptions=[entry or _entry(row)])] * 2])
    reply = _reply(root)
    reply["grading"].append({**reply["grading"][0], "id": "second"})
    seat = Seat(reply, readings)
    qa_brief.write_qa_brief(root, tmp_path / "qa", seat, build_id="b1", reply_returns=returns)
    return qa_brief.load_qa_brief(tmp_path / "qa"), seat, reply


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("bad, why", [
    ([_right("second", "People: roles and permissions")], "not the exact words"),
    ([_right("g999", "delivers cap_a")], "no item of the Grading List"),
    ([_right("second", "delivers cap_a"), _right("second", "delivers cap_b")], "put right more than once"),
])
def test_only_the_correction_with_the_bad_quote_falls_away(tmp_path, row, bad, why):
    good = _right("g0", row[3])
    brief, seat, reply = _sealed(tmp_path, row, [{"corrections": [good, *bad]}] * 2)
    assert len(seat.read) == 2 and why in seat.read[1][-1]["content"] and "Copy one line as it stands" in seat.read[1][-1]["content"]
    assert [c.item_id for c in brief.plan_reading.corrections] == ["g0"]
    assert [(f.item_id, why in f.why) for f in brief.plan_reading_fell] == [(bad[0]["item_id"], True)]
    assert brief.grading[0].criterion == "put right to the plan"
    assert [g.criterion for g in brief.grading[1:]] == [g["criterion"] for g in reply["grading"][1:]]


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("then, kept, fell", [
    ({"corrections": [_right("g0", "delivers cap_a"), _right("second", "delivers cap_b")]}, ["g0", "second"], []),
    ({"corrections": [_right("g0", "delivers cap_a")]}, ["g0"], ["second"]),
    ("no object", ["g0"], ["second"]),
])
def test_what_he_does_with_the_returned_correction(tmp_path, row, then, kept, fell):
    first = {"corrections": [_right("g0", "delivers cap_a"), _right("second", "the level says so")]}
    brief, *_ = _sealed(tmp_path, row, [first, then, then])
    assert [c.item_id for c in brief.plan_reading.corrections] == kept
    assert [f.item_id for f in brief.plan_reading_fell] == fell


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
def test_a_name_without_its_ticks_is_the_same_words(tmp_path, row):
    brief, seat, _ = _sealed(tmp_path, row, [{"corrections": [_right("g0", "app/cap_a.py: serves cap_a.")]}])
    assert len(seat.read) == 1 and brief.plan_reading_fell == [] and brief.grading[0].criterion == "put right to the plan"


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
def test_an_exception_that_fell_away_does_not_fail_a_product_built_to_the_plan(tmp_path, row):
    """The seat that writes the list is told of it, puts the item right with the plan's words, and
    what the exception itself said is no words of the plan."""
    fallen = _entry(row, row[4])
    brief, seat, _ = _sealed(tmp_path, row, [{"corrections": [_right("g0", "delivers cap_a"), _right("second", row[3])]}] * 2, entry=fallen)
    told = seat.asked[0][1]["content"]
    assert "Exceptions that fell away" in told and fallen["level_line"] in told and row[3] in told
    assert "(none: every line of the level holds whole)" in told
    assert brief.grading[0].criterion == "put right to the plan" and [f.item_id for f in brief.plan_reading_fell] == ["second"]


# ---- the finished build ----------------------------------------------------------


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
@pytest.mark.parametrize("fell", [True, False])
def test_the_line_stands_on_the_finished_build(tmp_path, row, fell):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=["app.py"])
    review = plan_review.load_review(product)
    entry = plan_review.FallenException(**_entry(row, row[4]), why="not found")
    last = plan_review.RoundRecord(round=2, plan_sha256="0" * 64, verdict=plan_review.ReviewVerdict(decision="pass"), fell_away=[entry] if fell else [])
    plan_review.write_review(product, review.model_copy(update={"rounds": [*review.rounds, last]}))
    _record, receipt = _round(product, qa, Writer(["app.py"]), None)
    assert receipt.status == "BUILT"
    said = [line for line in receipt.sheet_open if line.startswith("A fault in the plan itself")]
    assert len(said) == (1 if fell else 0) and all(row[3] in line for line in said)


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=lambda row: row[0])
def test_with_nothing_fallen_the_seat_is_told_nothing_of_it(tmp_path, row):
    _brief, seat, _ = _sealed(tmp_path, row, [{"corrections": []}])
    assert "fell away" not in seat.asked[0][1]["content"]
    entry = plan_review.AgreedException(**_entry(row, row[4]))
    verdict_ = plan_review.ReviewVerdict(decision="pass", exceptions=[entry])
    assert plan_review._settled(verdict_, None, []) == (verdict_, [])  # with no order there is nothing to look in

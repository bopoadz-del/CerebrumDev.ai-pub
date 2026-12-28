"""The list a product is graded on agrees with the plan its Writer was given.

The Architect once accepted, in his plan review, that one value of a record cannot be
corrected, because the order ties the record to it. His sealed list, written later from
the level's line alone, asked that every value can be. The Writer kept to the plan and the
build was held. Two products here: a lending desk whose order rules one correction out,
and an oven log whose order rules nothing out.
"""

from __future__ import annotations

import json

import pytest

import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order
from app.factory.flow.brief_compiler import KERNEL_RULE, level_kernel_lines
from app.factory.flow.llm import NoJsonObject

from .plan_review_fixtures import Reviser, plan_text, verdict, write_inputs
from .plan_review_fixtures import Scripted as Reviewer
from .test_flow_run_step6 import _reply

LEVEL = "pilot"
QUOTE = "each value entered has a way to correct it, at the stage where it was entered and at every later one"
#: One product per row: the record, the rule of the order that rules a correction out, and what the plan does.
LOAN = ("loan", "a loan stays with the book it was made for; it is never moved to another book",
        "the due day can be corrected, the book cannot")
DELIVERY = ("delivery", "a delivery is tied to the shop that ordered it and never goes to another shop",
            "the hour can be corrected, the shop cannot")


def _exception(row, **other):
    return {"level_line": QUOTE, "instead": row[2], "words": row[1], **other}


def _order(root, row):
    write_inputs(root, LEVEL)
    order = architect_order.load_order(root)
    rule = architect_order.RecordRule(record=row[0], only_forward=[row[1]])
    architect_order.write_order(root, order.model_copy(update={"records": [rule]}))


def _told(root, review):
    """What step 6 is told of a plan that changes records: the level's line whole, and the review."""
    order = architect_order.load_order(root)
    line = next(line[2:] for line in level_kernel_lines(LEVEL) if QUOTE in line)
    system, user = qa_brief.qa_messages(
        order, "the plan", LEVEL, "seed", qa_brief.coverage_targets(order, LEVEL), frozenset(), [line], review)
    assert line in system["content"]
    return user["content"]


def _approved(root, row, *verdicts):
    _order(root, row)
    reviewer = Reviewer(list(verdicts))
    review = plan_review.review_plan(
        root, build_id="b1", reviewer=reviewer, writer_revise=Reviser(root, [plan_text()] * 2), reply_returns=1
    )
    return review, reviewer


@pytest.mark.parametrize("row", [LOAN, DELIVERY], ids=lambda row: row[0])
def test_an_exception_the_architect_agrees_is_kept_with_its_words_and_shown_to_the_seat_that_writes_the_list(tmp_path, row):
    root, qa = tmp_path / "product", tmp_path / "qa"
    review, reviewer = _approved(
        root, row, verdict("feedback", exceptions=[_exception(row)]),
        verdict("pass", exceptions=[_exception(row)], findings=[{"check": "level", "section": "Route map", "says": "say who may correct it"}]),
    )
    # Round 2 is shown what round 1 agreed, so that it can be given again.
    assert "Your round 1 exceptions:" in reviewer.prompts[1][1]["content"] and row[2] in reviewer.prompts[1][1]["content"]
    assert [entry.words for entry in plan_review.agreed_exceptions(review)] == [row[1]]
    seat = Seat([_reply(root)])
    qa_brief.write_qa_brief(root, qa, seat, build_id="b1", reply_returns=1)
    told = seat.seen[0][1]["content"]
    assert QUOTE in told and row[1] in told and row[2] in told and "say who may correct it" in told
    # The level's line itself is still told whole: it holds for all the exception does not name.
    assert row[2] in _told(root, review) and "every line of the level holds whole" not in _told(root, review)


@pytest.mark.parametrize("row", [LOAN, DELIVERY], ids=lambda row: row[0])
def test_with_no_exception_the_line_of_the_level_holds_whole(tmp_path, row):
    root, qa = tmp_path / "product", tmp_path / "qa"
    # Agreed in round 1 and not given again: the plan that was passed does not need it.
    review, _ = _approved(root, row, verdict("feedback", exceptions=[_exception(row)]), verdict("pass"))
    assert plan_review.agreed_exceptions(review) == []
    seat, reply = Seat([_reply(root)]), _reply(root)
    qa_brief.write_qa_brief(root, qa, seat, build_id="b1", reply_returns=1)
    assert "every line of the level holds whole" in seat.seen[0][1]["content"] and row[2] not in seat.seen[0][1]["content"]
    assert "every line of the level holds whole" in _told(root, review) and row[2] not in _told(root, review)
    assert [item.criterion for item in qa_brief.load_grading_list(qa)] == [item["criterion"] for item in reply["grading"]]


@pytest.mark.parametrize("row", [LOAN, DELIVERY], ids=lambda row: row[0])
@pytest.mark.parametrize(
    "other, reason",
    [
        ({"words": "it is simpler this way"}, "with no such words there is no exception"),
        ({"level_line": "everything may be left as it is"}, "level_line is not the exact words"),
        ({"words": KERNEL_RULE}, "with no such words there is no exception"),
    ],
)
def test_an_exception_without_the_words_it_rests_on_goes_back(tmp_path, row, other, reason):
    review, reviewer = _approved(
        tmp_path, row, verdict("feedback"), verdict("pass", exceptions=[_exception(row, **other)]), verdict("pass", exceptions=[_exception(row)])
    )
    assert len(review.rounds) == 2 and reason in reviewer.prompts[2][-1]["content"]
    assert [entry.words for entry in plan_review.agreed_exceptions(review)] == [row[1]]


@pytest.mark.parametrize("where", ["requirements", "unassigned", "record", "document"])
def test_the_words_may_stand_anywhere_the_user_or_the_order_says_them(tmp_path, where):
    _order(tmp_path, LOAN)
    order = architect_order.load_order(tmp_path)
    words = {"requirements": order.capabilities[1].requirements[0], "unassigned": order.unassigned_requirements[0],
             "record": LOAN[1], "document": "the book on the\n  card stays"}[where]
    part = architect_order.DocumentPart(id="d1", kind="knowledge", document="card.txt", capability_id="cap_a", use="u", words="Rule 4: the book on the card stays.")
    order = order.model_copy(update={"document_parts": [part]})
    entry = plan_review.AgreedException(level_line=QUOTE, instead="x", words=words)
    assert plan_review._exception_faults([entry], order) == []
    assert plan_review._exception_faults([entry], order.model_copy(update={
        "capabilities": [], "unassigned_requirements": [], "records": [], "document_parts": []})) != []


class Seat:
    """The Architect of step 6: his lists, then what he says when he reads them against the plan."""

    def __init__(self, replies, readings=()):
        self.replies, self.readings = list(replies), list(readings)
        self.seen, self.read = [], []

    def __call__(self, messages):
        reading = any(m["content"] == qa_brief._READING for m in messages)
        (self.read if reading else self.seen).append(messages)
        if not reading:
            return self.replies.pop(0)
        said = self.readings.pop(0) if self.readings else {"corrections": []}
        if isinstance(said, Exception):
            raise said
        return said


def _correction(plan_says, item="g0", **other):
    return {"item_id": item, "plan_says": plan_says, "criterion": "each value but the tied one can be put right", "evidence": "app/one.py", **other}


def _ready(tmp_path, row, exceptions=True):
    root = tmp_path / "product"
    given = {"exceptions": [_exception(row)]} if exceptions else {}
    _approved(root, row, verdict("feedback"), verdict("pass", **given))
    return root, tmp_path / "qa"


@pytest.mark.parametrize("row", [LOAN, DELIVERY], ids=lambda row: row[0])
@pytest.mark.parametrize("from_plan", [True, False])
def test_an_item_the_plan_decides_otherwise_is_put_right_before_the_list_is_sealed(tmp_path, row, from_plan):
    root, qa = _ready(tmp_path, row)
    plan = (root / plan_review.PLAN_RELPATH).read_text(encoding="utf-8")
    plan_says = next(line for line in plan.splitlines() if line.startswith("- `")) if from_plan else row[2]
    seat = Seat([_reply(root)], [{"corrections": [_correction(plan_says)]}])
    before = _reply(root)["grading"]
    qa_brief.write_qa_brief(root, qa, seat, build_id="b1", reply_returns=1)
    brief = qa_brief.load_qa_brief(qa)  # sealed over the list as it was put right
    assert (brief.grading[0].criterion, brief.grading[0].evidence) == ("each value but the tied one can be put right", "app/one.py")
    assert [qa_brief.cover_key(c) for c in brief.grading[0].covers] == [qa_brief.cover_key(qa_brief.Cover(**c)) for c in before[0]["covers"]]
    assert [item.criterion for item in brief.grading[1:]] == [item["criterion"] for item in before[1:]]
    assert brief.plan_reading.corrections[0].plan_says == plan_says
    # Asked once, after his own list, with the plan and the exceptions still before him.
    (asked,) = seat.read
    assert json.loads(asked[-2]["content"])["grading"] == before and row[2] in asked[1]["content"]


@pytest.mark.parametrize("row", [LOAN, DELIVERY], ids=lambda row: row[0])
@pytest.mark.parametrize(
    "bad, reason",
    [
        ({"corrections": [_correction("the plan does not say this")]}, "g0: plan_says is not the exact words"),
        ({"corrections": [_correction("it says", item="g999")]}, "g999: no item of the Grading List"),
        ({"corrections": [_correction("x"), _correction("x")]}, "g0: put right more than once"),
        ({"corrections": [{"item_id": "g0"}]}, "plan_says"),
        ("no object", "Your reply was returned"),
        (NoJsonObject("the reply is empty"), "the reply is empty"),
    ],
)
def test_a_reading_that_cannot_be_taken_goes_back_and_alone_never_loses_the_list(tmp_path, row, bad, reason):
    root, qa = _ready(tmp_path, row)
    seat = Seat([_reply(root)], [bad, {"corrections": [_correction(row[2])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id="b1", reply_returns=1)
    assert reason in seat.read[1][-1]["content"]
    # He is shown his own refused reply before the reason; one that could not be read is not there to show.
    shown = seat.read[1][len(seat.read[0]):-1]
    assert [m["content"] for m in shown] == ([] if isinstance(bad, Exception) else [bad if isinstance(bad, str) else json.dumps(bad)])
    assert qa_brief.load_grading_list(qa)[0].criterion == "each value but the tied one can be put right"
    seat = Seat([_reply(root)], [bad, bad])
    qa_brief.write_qa_brief(root, tmp_path / "again", seat, build_id="b1", reply_returns=1)
    brief = qa_brief.load_qa_brief(tmp_path / "again")
    assert len(seat.read) == 2 and brief.plan_reading is None
    assert [item.criterion for item in brief.grading] == [item["criterion"] for item in _reply(root)["grading"]]

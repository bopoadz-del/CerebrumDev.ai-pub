"""A story that did not hold through its own fault is written again, once in a build (``story_again``).

On the two invented products of ``test_whose_is_the_red``, with their real tests run: the story of
each expects a value the product never gives, which is the story's own fault. Written again it
holds, and what it tries counts as tried; what is not the story's own is never written again.
"""

from __future__ import annotations

import pytest

from app.factory.flow import own_files, qa_brief, qa_story, quality_report, story_again
from app.factory.flow.llm import CallStopped, NoJsonObject
from app.factory.flow.qa_receipts import ProbeResult, TesterReceipt
from tests.factory.flow.audited_products import BUILD
from tests.factory.flow.test_quality_report import DESKS, _stories
from tests.factory.flow.test_whose_is_the_red import SHELF, SITES, _step8
from tests.factory.flow.test_whose_is_the_story import Seat, _next_round, _story_fails

ROWS = pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
ITS_OWN = {"whose": "story"}


def _right(row, **more):
    """The story as it should have been written: the second reading says what the first said."""
    again = {"field": row["field"], "same_as": {"step": "one", "field": row["field"]}}
    return {"id": "tried_twice", "steps": [{"name": "one", "call": row["fault_call"]}, {"name": "two", "call": row["fault_call"], "expect": [again]}], **more}


def _sealed(qa):
    (story,) = qa_brief.load_qa_brief(qa).stories
    return story


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_story_of_its_own_fault_is_written_again_and_then_holds(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    seat = Seat(lambda line: ITS_OWN, again=[{"stories": [_right(row, tries=list(first.tries))]}])
    _record, outcome = _step8(root, qa, row, seat)
    # He judged it once, wrote it once, and the tests that were judged held it: nothing is left to judge.
    assert seat.order == ["stories", "again"] and outcome.status == "PASS" and not outcome.tester.notes and not outcome.tester.judged
    new = _sealed(qa)
    assert new.steps[1].expect[0].same_as is not None and (new.id, new.covers, new.tries) == (first.id, first.covers, first.tries)
    assert quality_report.load(qa, BUILD)["stories"] == {"held": 1, "failed": 0, "not_run": 0}
    kept = story_again.load(qa, BUILD)
    assert (kept.asked, kept.written) == (["tried_twice"], ["tried_twice"])
    # What he was given: the story, what was called and answered, and his own reason for it.
    told = seat.written[0][1]["content"]
    assert story_again.LEAD in told and "test_story_tried_twice" in told and row["fault_call"] in told and "- test_story_tried_twice: because" in told


@ROWS
@pytest.mark.parametrize("said", [{"whose": "plan"}, {"whose": "factory"}, {"whose": "product", "rule": {"from": "none", "words": ""}}], ids=["plan", "factory", "silence"])
def test_what_is_not_the_storys_own_is_never_written_again(tmp_path, monkeypatch, row, said):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    seat = Seat(lambda line: said, again=[{"stories": [_right(row, tries=list(first.tries))]}])
    _record, outcome = _step8(root, qa, row, seat)
    assert seat.order == ["stories"] and _sealed(qa) == first and len(outcome.tester.judged) == 1
    assert story_again.load(qa, BUILD).asked == []


def _unknown_call(row, first):
    return {**_right(row, tries=list(first.tries)), "steps": [{"name": "one", "call": "GET /nowhere"}, {"name": "two", "call": row["fault_call"], "expect": [{"field": row["field"], "equals": row["never"]}]}]}


@ROWS
@pytest.mark.parametrize("wrong, told", [
    (lambda row, first: _unknown_call(row, first), "calls 'GET /nowhere', which is not a route of the plan"),
    (lambda row, first: _right(row, tries=[*first.tries, "a99"]), "tries a99, which it did not try before"),
    (lambda row, first: {**_right(row, tries=list(first.tries)), "id": "another"}, "story 'another' is not one of those you were given"),
], ids=["a route of no plan", "tries more", "another id"])
def test_a_new_story_that_cannot_stand_goes_back_once_and_the_old_one_stays(tmp_path, monkeypatch, row, wrong, told):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    bad = {"stories": [wrong(row, first)]}
    seat = Seat(lambda line: ITS_OWN, again=[bad, bad])
    record, outcome = _step8(root, qa, row, seat)
    assert seat.order == ["stories", "again", "again"] and told in seat.written[1][-1]["content"]
    assert _sealed(qa) == first and outcome.status == "PASS" and len(outcome.tester.judged) == 1
    (left,) = [one for one in quality_report.load(qa, BUILD)["faults"] if one["whose"] == "story"]
    assert left["name"] == "test_story_tried_twice"
    # In a build a story is given to him once: the next round asks nothing of it.
    _next_round(root, qa, record, 2)
    _step8(root, qa, row, seat)
    assert seat.order == ["stories", "again", "again"]


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_the_first_reply_stands_when_the_second_is_worse(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    good = _right(row, tries=list(first.tries))
    seat = Seat(lambda line: ITS_OWN, again=[{"stories": [good, {**good, "id": "another"}]}, RuntimeError("gone")])
    _record, outcome = _step8(root, qa, row, seat)
    assert seat.order == ["stories", "again", "again"] and _sealed(qa).steps[1].expect[0].same_as is not None and not outcome.tester.notes


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_story_written_again_that_still_does_not_hold_is_judged_and_left(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    still = {**_right(row, tries=list(first.tries))}
    still["steps"] = [still["steps"][0], {"name": "two", "call": row["fault_call"], "expect": [{"field": row["field"], "differs_from": {"step": "one", "field": row["field"]}}]}]
    seat = Seat(lambda line: ITS_OWN, again=[{"stories": [still]}])
    _record, outcome = _step8(root, qa, row, seat)
    # It is judged again, for it says something else now, and it is not written a second time.
    assert seat.order == ["stories", "again", "stories"] and outcome.status == "PASS" and len(outcome.tester.judged) == 1
    assert _sealed(qa).steps[1].expect[0].differs_from is not None


@ROWS
@pytest.mark.parametrize("gone, asked", [
    (RuntimeError("gone"), []), (NoJsonObject("the reply is empty"), []), ({"stories": "none"}, []), ({"stories": []}, ["tried_twice"]),
], ids=["no answer", "unreadable", "no form", "none written"])
def test_when_nothing_comes_of_it_the_lists_stay_as_they_were(tmp_path, monkeypatch, row, gone, asked):
    """A story is kept as asked only once an answer in the form came: one he never answered on is asked again."""
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first, sealed = _sealed(qa), qa_brief.load_qa_brief(qa).fingerprint
    seat = Seat(lambda line: ITS_OWN, again=[gone, gone])
    _record, outcome = _step8(root, qa, row, seat)
    assert _sealed(qa) == first and qa_brief.load_qa_brief(qa).fingerprint == sealed
    assert outcome.status == "PASS" and len(outcome.tester.judged) == 1 and seat.order.count("stories") == 1
    assert story_again.load(qa, BUILD).asked == asked


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_an_unreadable_first_answer_is_asked_again_and_the_second_is_used(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    seat = Seat(lambda line: ITS_OWN, again=[NoJsonObject("the reply holds no JSON object"), {"stories": [_right(row, tries=list(first.tries))]}])
    _record, outcome = _step8(root, qa, row, seat)
    assert seat.order == ["stories", "again", "again"] and outcome.status == "PASS" and not outcome.tester.notes
    assert "Your reply was returned: the reply holds no JSON object" in seat.written[1][-1]["content"]
    assert seat.written[1][-2]["role"] != "assistant" and _sealed(qa).steps[1].expect[0].same_as is not None
    assert story_again.load(qa, BUILD).asked == ["tried_twice"]


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_the_owners_stop_is_heard_while_he_writes(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    with pytest.raises(CallStopped):
        _step8(root, qa, row, Seat(lambda line: ITS_OWN, again=[CallStopped("stopped")]))
    assert _sealed(qa) == first


def _run(story, failed):
    """A run of the tests in which nothing failed, or in which ``story`` failed as it did before."""
    notes = [ProbeResult(item_id=f"t.py::{qa_story.test_name(story.id)}", ran=True, observation="", unmet=["step 'two' is not so"])]
    return TesterReceipt(build_id=BUILD, fingerprint="f", status="PASS",  # a story that did not hold is a note
                         results=[ProbeResult(item_id="t", ran=True, observation="")], notes=notes if failed else [])


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("asked_before", [False, True], ids=["nothing failed", "given to him before"])
def test_where_no_story_is_left_to_write_again_he_is_not_asked_and_nothing_is_kept(tmp_path, monkeypatch, row, asked_before):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    first = _sealed(qa)
    if asked_before:  # in a build a story is given to him once
        own_files.replace_text(qa / story_again.RECORD, story_again.Again(build_id=BUILD, asked=[first.id]).model_dump_json())
    kept = story_again.load(qa, BUILD)
    seat = Seat(lambda line: ITS_OWN, again=[{"stories": [_right(row, tries=list(first.tries))]}])
    assert story_again.write_again(root, qa, _run(first, asked_before), llm=seat) is False
    assert seat.order == [] and story_again.load(qa, BUILD) == kept and _sealed(qa) == first


@pytest.mark.parametrize("name", list(DESKS))
def test_what_he_says_no_call_can_try_stands_with_his_reason_and_what_a_story_tries_does_not(name):
    stories = _stories(name)  # they try a1, a4 and a5
    less = [stories[0], stories[1].model_copy(update={"tries": []}), stories[2]]  # written again, the second no longer tries a4
    before = [qa_brief.NotTried(answer="a2", why="one desk does it"), qa_brief.NotTried(answer="a5", why="said before a story tried it")]
    said = [qa_brief.NotTried(answer="[a4]", why="no call reads it")]
    assert [(one.answer, one.why) for one in story_again.not_tried_now(before, said, less)] == [("a2", "one desk does it"), ("a4", "no call reads it")]
    assert [one.answer for one in story_again.not_tried_now(before, said, stories)] == ["a2"]

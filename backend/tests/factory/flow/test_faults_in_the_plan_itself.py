"""A plan the Architect passes is gone through once more for faults in the plan itself.

The Writer builds the approved plan's files, routes, fields and states and adds none, so a plan
that speaks against itself is built as it stands: in a real build three such faults, each named
by the Architect while the product was already being built, became three faults of the product.
Here the question is asked before anything is built (``plan_review.ask_faults``): the first time
he names a fault the plan goes back to the Writer, once; what he still names after that is kept
with the approval and told on the finished build. The reviewer is a scripted callable.
"""

from __future__ import annotations

import json

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.work_plan as work_plan
from app.factory import flow_adapter
from app.factory.flow.llm import CallStopped

from .plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs

NO_ROUTE = "the order promises a code from an app at sign-in and no route sets one up: add the route that does, and the field to the sign-in"
NO_MOVE = "POST /things/{thing_id}/revise is listed and the states of a thing give no move out of waiting: add the move"


def _named(*faults):
    return json.dumps({"faults": list(faults)})


def _run(root, replies, revisions, **more):
    reviewer, reviser = Scripted(replies), Reviser(root, revisions)
    review = plan_review.review_plan(root, build_id="b1", reviewer=reviewer, writer_revise=reviser, reply_returns=1, plan_faults=True, **more)
    return review, reviewer, reviser


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_a_plan_with_no_fault_is_approved_as_it_was_passed(tmp_path, level):
    write_inputs(tmp_path, level)
    review, reviewer, reviser = _run(tmp_path, [verdict("feedback"), verdict("pass"), _named()], [plan_text()])
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2] and review.rounds[-1].plan_faults == []
    # He was asked once, after he had passed it, with all the round was given and the question in place of the review's teaching.
    asked = reviewer.prompts[-1]
    assert asked[0]["content"] == plan_review._FAULTS_TEACHING and asked[1:] == reviewer.prompts[-2][1:]
    assert len(reviser.feedback) == 1 and plan_review.fault_lines(review) == []


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_the_first_time_he_names_a_fault_the_plan_goes_back_and_is_reviewed_again(tmp_path, fault):
    write_inputs(tmp_path, "pilot")
    replies = [verdict("feedback"), verdict("pass"), _named(fault, " "), verdict("pass"), _named()]
    review, reviewer, reviser = _run(tmp_path, replies, [plan_text(), plan_text(extra_files=["app/more.py"])])
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2, 3]
    assert [done.plan_faults for done in review.rounds] == [[], [fault], []]
    # The Writer got the fault as it was named, and the next round was told what the plan went back for.
    assert reviser.feedback[1] == plan_review.FAULTS_LEAD + f"\n- {fault}"
    third = reviewer.prompts[3][1]["content"]
    assert third.startswith("Round 3 of 3.") and "You passed the plan in round 2 and then named these faults in the plan itself." in third and f"- {fault}" in third
    # The plan that is approved is the one the Writer made of it.
    assert review.approved_plan_sha256 == review.rounds[-1].plan_sha256 != review.rounds[1].plan_sha256
    assert plan_review.require_approved(tmp_path).decision == "approved" and plan_review.fault_lines(review) == []


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_a_plan_passed_in_the_last_round_goes_back_too_and_what_is_still_named_is_told(tmp_path, fault):
    write_inputs(tmp_path, "pilot")
    replies = [verdict("feedback"), verdict("feedback"), verdict("pass"), _named(fault), verdict("pass"), _named(fault)]
    review, reviewer, reviser = _run(tmp_path, replies, [plan_text(), plan_text(), plan_text(extra_files=["app/more.py"])])
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2, 3, 4]
    fourth = reviewer.prompts[4][1]["content"]
    assert fourth.startswith("Round 4 of 4. Allowed decisions: pass, fail, off_track") and f"- {fault}" in fourth
    # It goes back once only: named again, the fault is kept with the approval and told on the finished build.
    assert len(reviser.feedback) == 3 and review.rounds[-1].plan_faults == [fault]
    assert plan_review.fault_lines(plan_review.load_review(tmp_path)) == [
        f"A fault in the plan itself, seen when it was approved and still there after it went back once: {fault}"]


def _as_passed(root, review):
    """Whether the plan on disk is the one the last round passed, and the gate takes it."""
    passed = review.rounds[-1]
    on_disk = plan_review.sha256_of(root / plan_review.PLAN_RELPATH)
    return passed.verdict.decision == "pass" and on_disk == passed.plan_sha256 == review.approved_plan_sha256 and plan_review.require_approved(root).decision == "approved"


class Refused(Reviser):
    """A Writer whose plan of the faults in the plan itself fails its checks; any other feedback he revises."""

    def __call__(self, feedback):
        if feedback.startswith(plan_review.FAULTS_LEAD):
            raise work_plan.PlanRefused(3, work_plan.PlanError("a route names a file the plan does not list"))
        super().__call__(feedback)


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_a_plan_he_passed_stands_when_the_plan_made_of_its_faults_is_failed(tmp_path, fault):
    write_inputs(tmp_path, "pilot")
    replies = [verdict("feedback"), verdict("feedback"), verdict("pass"), _named(fault), verdict("fail")]
    review, reviewer, reviser = _run(tmp_path, replies, [plan_text(), plan_text(), plan_text(extra_files=["app/more.py"])])
    # The round that failed the Writer's plan is no round of this review: the plan is the one passed in round 3.
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2, 3] and len(reviewer.prompts) == 5
    assert _as_passed(tmp_path, review) and "app/more.py" not in (tmp_path / plan_review.PLAN_RELPATH).read_text(encoding="utf-8")
    assert review.rounds[-1].plan_faults == [fault] and review.rounds[-1].revision_fell.startswith("the plan the Writer made of them was failed in round 4: ")
    assert plan_review.fault_lines(plan_review.load_review(tmp_path)) == [
        f"A fault in the plan itself, seen when it was approved and still there after it went back once: {fault}"]
    assert len(reviser.feedback) == 3 and not (tmp_path / plan_review.ROUNDS_RELPATH).exists()


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_a_plan_that_left_the_users_ask_after_it_went_back_is_blocked_as_in_any_round(tmp_path, fault):
    write_inputs(tmp_path, "pilot")
    replies = [verdict("feedback"), verdict("feedback"), verdict("pass"), _named(fault), verdict("off_track")]
    review, _reviewer, _reviser = _run(tmp_path, replies, [plan_text(), plan_text(), plan_text()])
    assert (review.decision, review.blocked_reason) == ("plan_blocked", "off_track") and review.restart_suggestion
    assert [done.round for done in review.rounds] == [1, 2, 3, 4]
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_a_plan_he_passed_stands_when_the_writers_plan_of_its_faults_fails_its_checks(tmp_path, fault):
    write_inputs(tmp_path, "pilot")
    reviewer, reviser = Scripted([verdict("feedback"), verdict("pass"), _named(fault)]), Refused(tmp_path, [plan_text()])
    review = plan_review.review_plan(tmp_path, build_id="b1", reviewer=reviewer, writer_revise=reviser, reply_returns=1, plan_faults=True)
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2] and len(reviewer.prompts) == 3
    assert _as_passed(tmp_path, review) and review.rounds[-1].plan_faults == [fault]
    assert review.rounds[-1].revision_fell == "the Writer's plan of them failed its checks: a route names a file the plan does not list"
    assert plan_review.fault_lines(review) == [f"A fault in the plan itself, seen when it was approved and still there after it went back once: {fault}"]
    assert not (tmp_path / plan_review.ROUNDS_RELPATH).exists()


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_a_refused_plan_of_ordinary_feedback_still_ends_the_review(tmp_path, level):
    write_inputs(tmp_path, level)

    class Fails(Reviser):
        def __call__(self, feedback):
            raise work_plan.PlanRefused(3, work_plan.PlanError("a route names a file the plan does not list"))

    with pytest.raises(work_plan.PlanRefused):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=Scripted([verdict("feedback")]), writer_revise=Fails(tmp_path, []),
                                reply_returns=1, plan_faults=True)
    assert not (tmp_path / plan_review.REVIEW_RELPATH).exists()


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_a_review_taken_up_again_lets_the_passed_plan_stand_when_the_writers_is_refused(tmp_path, fault):
    write_inputs(tmp_path, "pilot")

    class Breaks(Reviser):
        def __call__(self, feedback):
            if feedback.startswith(plan_review.FAULTS_LEAD):
                raise OSError("the Writer could not be reached")
            super().__call__(feedback)

    with pytest.raises(OSError):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=Scripted([verdict("feedback"), verdict("pass"), _named(fault)]),
                                writer_revise=Breaks(tmp_path, [plan_text()]), reply_returns=1, plan_faults=True)
    # The plan he passed was kept with the rounds, so the run that goes on has it to fall back on.
    assert json.loads((tmp_path / plan_review.ROUNDS_RELPATH).read_text(encoding="utf-8"))["passed_plan"].keys() == {plan_review.PLAN_RELPATH, plan_review.PLAN_JSON_RELPATH}
    reviewer = Scripted([])
    review = plan_review.review_plan(tmp_path, build_id="b1", reviewer=reviewer, writer_revise=Refused(tmp_path, []), reply_returns=1, plan_faults=True)
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2] and reviewer.prompts == []
    assert _as_passed(tmp_path, review) and review.rounds[-1].revision_fell.startswith("the Writer's plan of them failed its checks: ")


@pytest.mark.parametrize("said", ["he has no words for it", json.dumps({"faults": "none"}), json.dumps({"decision": "pass"}), RuntimeError("gone")],
                         ids=["no json", "no list", "another form", "no answer"])
def test_when_he_gives_no_list_the_plan_stands_as_he_passed_it(tmp_path, said):
    write_inputs(tmp_path, "pilot")

    class Gone(Scripted):
        def __call__(self, messages):
            reply = super().__call__(messages)
            if isinstance(reply, BaseException):
                raise reply
            return reply

    reviewer, reviser = Gone([verdict("feedback"), verdict("pass"), said]), Reviser(tmp_path, [plan_text()])
    review = plan_review.review_plan(tmp_path, build_id="b1", reviewer=reviewer, writer_revise=reviser, reply_returns=1, plan_faults=True)
    assert review.decision == "approved" and len(review.rounds) == 2 and review.rounds[-1].plan_faults == [] and len(reviser.feedback) == 1


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_the_owners_stop_is_heard_while_he_looks(tmp_path, level):
    write_inputs(tmp_path, level)

    def reviewer(messages):
        if messages[0]["content"] == plan_review._FAULTS_TEACHING:
            raise CallStopped("stopped")
        return verdict("feedback") if "Round 1 of" in messages[1]["content"] else verdict("pass")

    with pytest.raises(CallStopped):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=reviewer, writer_revise=Reviser(tmp_path, [plan_text()]), reply_returns=1, plan_faults=True)
    assert not (tmp_path / plan_review.REVIEW_RELPATH).exists()


@pytest.mark.parametrize("fault", [NO_ROUTE, NO_MOVE], ids=["no route", "no move"])
def test_a_review_broken_off_before_the_writer_had_the_faults_gives_them_to_him_and_goes_on(tmp_path, fault):
    write_inputs(tmp_path, "pilot")

    class Breaks(Reviser):
        def __call__(self, feedback):
            if feedback.startswith(plan_review.FAULTS_LEAD):
                raise OSError("the Writer could not be reached")
            super().__call__(feedback)

    with pytest.raises(OSError):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=Scripted([verdict("feedback"), verdict("pass"), _named(fault)]),
                                writer_revise=Breaks(tmp_path, [plan_text()]), reply_returns=1, plan_faults=True)
    reviser = Reviser(tmp_path, [plan_text(extra_files=["app/more.py"])])
    review = plan_review.review_plan(tmp_path, build_id="b1", reviewer=Scripted([verdict("pass"), _named()]), writer_revise=reviser, reply_returns=1, plan_faults=True)
    assert reviser.feedback == [plan_review.FAULTS_LEAD + f"\n- {fault}"]
    assert review.decision == "approved" and [done.round for done in review.rounds] == [1, 2, 3] and review.rounds[1].plan_faults == [fault]


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_nobody_is_asked_where_the_run_does_not_ask_for_it(tmp_path, level):
    write_inputs(tmp_path, level)
    reviewer = Scripted([verdict("feedback"), verdict("pass")])
    review = plan_review.review_plan(tmp_path, build_id="b1", reviewer=reviewer, writer_revise=Reviser(tmp_path, [plan_text()]), reply_returns=1)
    assert review.decision == "approved" and len(reviewer.prompts) == 2


@pytest.mark.parametrize("asked", [True, False])
def test_a_build_asks_for_it_and_step_5_passes_it_on(tmp_path, monkeypatch, asked):
    assert flow_adapter.flow_config_defaults()["plan_faults"] is True
    write_inputs(tmp_path, "pilot")
    flow_run.start_run(tmp_path)
    flow_run.record_planned(tmp_path)
    reviewer = Scripted([verdict("feedback"), verdict("pass"), _named()])
    record = flow_run.run_step5(tmp_path, reviewer=reviewer, writer_revise=Reviser(tmp_path, [plan_text()]), plan_faults=asked)
    assert record["steps"][-1]["status"] == "approved" and len(reviewer.prompts) == (3 if asked else 2)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_a_review_taken_up_again_after_ordinary_feedback_has_no_passed_plan_to_fall_back_on(tmp_path, level):
    write_inputs(tmp_path, level)

    class Breaks(Reviser):
        def __call__(self, feedback):
            raise OSError("the Writer could not be reached")

    class Fails(Reviser):
        def __call__(self, feedback):
            raise work_plan.PlanRefused(3, work_plan.PlanError("a route names a file the plan does not list"))

    with pytest.raises(OSError):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=Scripted([verdict("feedback")]), writer_revise=Breaks(tmp_path, []),
                                reply_returns=1, plan_faults=True)
    assert json.loads((tmp_path / plan_review.ROUNDS_RELPATH).read_text(encoding="utf-8"))["passed_plan"] == {}
    # No plan was passed, so a refused plan ends the review as it always did: nothing is approved.
    with pytest.raises(work_plan.PlanRefused):
        plan_review.review_plan(tmp_path, build_id="b1", reviewer=Scripted([]), writer_revise=Fails(tmp_path, []), reply_returns=1, plan_faults=True)
    assert not (tmp_path / plan_review.REVIEW_RELPATH).exists()

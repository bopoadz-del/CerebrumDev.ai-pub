"""Chain test of the run through step 5: the real step-5 input files in,
docs/PLAN_REVIEW.json and docs/FLOW_RUN.json out, the gate read back."""
from __future__ import annotations

import json

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review

from .plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs

BAD = "this is not a verdict"


def _run(root, replies, revised):
    flow_run.start_run(root)
    flow_run.record_planned(root)
    return flow_run.run_step5(root, reviewer=Scripted(replies), writer_revise=Reviser(root, revised))


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_approved_plan_keeps_the_run_going_under_one_build_id(tmp_path, level):
    write_inputs(tmp_path, level)
    # two refused replies in round 1: only a run that passes reply_returns=2 reaches the verdict
    record = _run(tmp_path, [BAD, BAD, verdict("feedback"), verdict("pass")], [plan_text()])
    assert record["outcome"] == "running"
    review_path = tmp_path / "docs" / "PLAN_REVIEW.json"
    assert record["steps"][3:] == [{
        "step": 5, "status": "approved", "files": [{"file": "docs/PLAN_REVIEW.json",
                                             "sha256": plan_review.sha256_of(review_path)}],
    }]
    assert flow_run.load_flow_run(tmp_path) == record
    gate = plan_review.require_approved(tmp_path)
    assert gate.build_id == record["build_id"] and gate.level == level
    assert json.loads(review_path.read_text(encoding="utf-8"))["build_id"] == record["build_id"]


@pytest.mark.parametrize("last,reason", [("fail", "round2_fail"), ("off_track", "off_track")])
def test_blocked_plan_ends_the_run_and_step5_does_not_run_again(tmp_path, last, reason):
    write_inputs(tmp_path)
    record = _run(tmp_path, [verdict("feedback"), verdict("feedback"), verdict(last)], [plan_text()] * 2)
    assert record["outcome"] == "plan_blocked"
    assert [(e["step"], e["status"]) for e in record["steps"]] == [(2, "written"), (3, "written"), (4, "written"),
                                                                   (5, "plan_blocked")]
    assert plan_review.load_review(tmp_path).blocked_reason == reason
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)
    with pytest.raises(flow_run.FlowRunInvalid, match="step 5 does not run"):
        flow_run.run_step5(tmp_path, reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                           writer_revise=Reviser(tmp_path, [plan_text()]))
    assert flow_run.load_flow_run(tmp_path) == record


@pytest.mark.parametrize("reviewer,error", [
    (None, plan_review.ReviewerUnavailable),
    (Scripted([BAD, BAD, BAD]), plan_review.ReviewRefused),
])
def test_step5_writing_nothing_leaves_the_record_as_it_was(tmp_path, reviewer, error):
    write_inputs(tmp_path)
    flow_run.start_run(tmp_path)
    started = flow_run.record_planned(tmp_path)
    with pytest.raises(error):
        flow_run.run_step5(tmp_path, reviewer=reviewer, writer_revise=Reviser(tmp_path, [plan_text()]))
    assert flow_run.load_flow_run(tmp_path) == started
    assert (started["outcome"], [e["step"] for e in started["steps"]]) == ("running", [2, 3, 4])
    assert not (tmp_path / "docs" / "PLAN_REVIEW.json").exists()


def test_step5_without_a_started_run_is_refused(tmp_path):
    write_inputs(tmp_path)
    with pytest.raises(flow_run.FlowRunNotFound):
        flow_run.run_step5(tmp_path, reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                           writer_revise=Reviser(tmp_path, [plan_text()]))
    assert not (tmp_path / "docs" / "PLAN_REVIEW.json").exists()


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_steps_2_to_4_are_recorded_from_the_files_they_wrote(tmp_path, level):
    write_inputs(tmp_path, level)
    started = flow_run.start_run(tmp_path)
    record = flow_run.record_planned(tmp_path)
    docs = tmp_path / "docs"
    assert record == flow_run.load_flow_run(tmp_path)
    assert (record["build_id"], record["outcome"]) == (started["build_id"], "running")
    assert record["steps"] == [
        {"step": n, "status": "written", "files": [{"file": f"docs/{name}", "sha256": plan_review.sha256_of(docs / name)}]}
        for n, name in [(2, "ARCHITECT_ORDER.json"), (3, "BUILD_BRIEF.md"), (4, "WORK_PLAN.md")]
    ]
    with pytest.raises(flow_run.FlowRunInvalid, match="step 2 cannot follow step 4"):
        flow_run.record_planned(tmp_path)
    assert flow_run.load_flow_run(tmp_path) == record


@pytest.mark.parametrize("step,name", [(2, "ARCHITECT_ORDER.json"), (3, "BUILD_BRIEF.md"), (4, "WORK_PLAN.md")])
def test_a_planned_step_with_no_file_records_none_of_steps_2_to_4(tmp_path, step, name):
    write_inputs(tmp_path)
    started = flow_run.start_run(tmp_path)
    (tmp_path / "docs" / name).unlink()
    with pytest.raises(flow_run.StepOutOfTurn, match=f"step {step} wrote no docs/{name}"):
        flow_run.record_planned(tmp_path)
    assert flow_run.load_flow_run(tmp_path) == started
    with pytest.raises(flow_run.FlowRunInvalid, match="step 5 cannot follow step 1"):
        flow_run.run_step5(tmp_path, reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                           writer_revise=Reviser(tmp_path, [plan_text()]))

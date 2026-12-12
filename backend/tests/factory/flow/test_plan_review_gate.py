"""The step-5 gate: require_approved is the only approval; load_review and
write_review are its store."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.plan_review as plan_review

from .plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs


def approve(root):
    return plan_review.review_plan(
        root, build_id="b9", reviewer=Scripted([verdict("feedback"), verdict("pass")]),
        writer_revise=Reviser(root, [plan_text()]), reply_returns=1,
    )


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_approved_and_unchanged_passes(tmp_path, level):
    write_inputs(tmp_path, level)
    review = approve(tmp_path)
    got = plan_review.require_approved(tmp_path)
    assert got.build_id == "b9" and got.level == level
    assert got.approved_plan_sha256 == review.approved_plan_sha256 == plan_review.sha256_of(tmp_path / "docs" / "WORK_PLAN.md")
    assert plan_review.load_review(tmp_path).decision == "approved"


def test_an_edit_after_approval_is_refused(tmp_path):
    write_inputs(tmp_path)
    approve(tmp_path)
    plan = tmp_path / "docs" / "WORK_PLAN.md"
    plan.write_text(plan.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.require_approved(tmp_path)
    assert "not the one that was approved" in str(err.value)
    plan.unlink()
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("decision,reason", [("fail", "round2_fail"), ("off_track", "off_track")])
def test_a_blocked_plan_is_refused(tmp_path, decision, reason):
    write_inputs(tmp_path)
    plan_review.review_plan(
        tmp_path, build_id="b", reviewer=Scripted([verdict("feedback"), verdict(decision)]),
        writer_revise=Reviser(tmp_path, [plan_text()]), reply_returns=1,
    )
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.require_approved(tmp_path)
    assert f"plan_blocked ({reason})" in str(err.value)


def test_no_review_and_a_damaged_review_are_not_approved(tmp_path):
    write_inputs(tmp_path)
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.load_review(tmp_path)
    assert "no plan review" in str(err.value)
    (tmp_path / "docs" / "PLAN_REVIEW.json").write_text(json.dumps({"schema": "plan_review.v1"}), encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.require_approved(tmp_path)
    assert "not a plan_review.v1 file" in str(err.value)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_write_review_round_trips(tmp_path, level):
    write_inputs(tmp_path, level)
    review = approve(tmp_path)
    path = plan_review.write_review(tmp_path, review)
    assert path == tmp_path / "docs" / "PLAN_REVIEW.json"
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == "plan_review.v1"
    assert plan_review.load_review(tmp_path) == review


def test_an_order_changed_after_approval_is_refused(tmp_path):
    write_inputs(tmp_path, "pilot")
    approve(tmp_path)
    path = tmp_path / "docs" / "ARCHITECT_ORDER.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["level"] = "prototype"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.require_approved(tmp_path)
    assert "ARCHITECT_ORDER.json" in str(err.value)


def test_a_brief_changed_after_approval_is_refused(tmp_path):
    write_inputs(tmp_path)
    approve(tmp_path)
    brief = tmp_path / "docs" / "BUILD_BRIEF.md"
    brief.write_text(brief.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.require_approved(tmp_path)
    assert "BUILD_BRIEF.md" in str(err.value)


@pytest.mark.parametrize("lost", ["docs/BUILD_BRIEF.md", "docs/ARCHITECT_ORDER.json"])
def test_a_rerun_that_cannot_read_its_inputs_leaves_no_approval(tmp_path, lost):
    write_inputs(tmp_path)
    approve(tmp_path)
    if lost.endswith("json"):
        (tmp_path / lost).unlink()
    else:
        (tmp_path / lost).write_text("## Block manifest" + chr(10) + "Block: x. Usage: sometimes." + chr(10), encoding="utf-8")
    with pytest.raises(Exception):
        plan_review.review_plan(tmp_path, build_id="b9", reviewer=Scripted([]), writer_revise=Reviser(tmp_path, []), reply_returns=1)
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)

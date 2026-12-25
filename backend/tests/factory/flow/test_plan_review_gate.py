"""The step-5 gate: require_approved is the only approval; load_review and
write_review are its store."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.plan_review as plan_review

from .plan_review_fixtures import Reviser, Scripted, json_plan, plan_text, verdict, write_inputs, write_json_plan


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
        tmp_path, build_id="b", reviewer=Scripted([verdict("feedback"), verdict("feedback"), verdict(decision)]),
        writer_revise=Reviser(tmp_path, [plan_text()] * 2), reply_returns=1,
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


# ---- the plan gate over the one kernel (level_checks), through the door -------
#
# Every test here goes through review_plan, the one door a plan is approved by.
# The reviewer is scripted to say "pass": what stops the plan is the counted
# fact, never the reviewer's own doubt.


def _door(root, level, change=None, leave_out=()):
    """Round 1 returns feedback; the Writer revises to a plan whose JSON plan
    *change* has altered (or that leaves *leave_out* unprovided); from round 2 the
    reviewer says pass, and sends the plan back, or fails it, only when its pass is sent back."""
    write_inputs(root, level)

    def revise(feedback):
        (root / "docs" / "WORK_PLAN.md").write_text(plan_text(), encoding="utf-8")
        raw = json_plan(plan_text(), level, leave_out)
        if change is not None:
            change(raw)
        (root / "docs" / "WORK_PLAN.json").write_text(json.dumps(raw), encoding="utf-8")

    reviewer = Scripted([verdict("feedback"), verdict("pass"), verdict("feedback"), verdict("pass"), verdict("fail")])
    review = plan_review.review_plan(root, build_id="b9", reviewer=reviewer, writer_revise=revise, reply_returns=2)
    return review, reviewer


def _to(item, provider):
    return lambda raw: raw["readiness"].__setitem__(item, provider)


@pytest.mark.parametrize(
    "level, leave_out, change, fact",
    [
        ("prototype", ("ci_file",), None, "ci_file (file"),
        ("prototype", ("dockerfile",), None, "dockerfile (file"),
        ("prototype", ("health_route",), None, "health_route (route"),
        ("pilot", ("open_routes",), None, "open_routes (routes"),
        # every name typed, and nothing planned behind it
        ("prototype", (), _to("ci_file", ".github/workflows/ci.yml"), "'ci_file' the file '.github/workflows/ci.yml', which is not in files"),
        ("prototype", (), _to("dockerfile", "Dockerfile"), "'dockerfile' the file 'Dockerfile', which is not in files"),
        ("pilot", (), _to("health_route", "GET /health"), "'health_route' the route 'GET /health', which is not in routes"),
        ("prototype", (), _to("open_routes", ["GET /cap_a", "GET /nowhere"]), "route(s) that are not in routes: GET /nowhere"),
        ("prototype", (), _to("open_routes", "GET /cap_a"), "'open_routes' one route"),
        ("prototype", (), _to("ci_file", ["app/cap_a.py"]), "'ci_file' a list"),
        ("prototype", (), _to("no_such_item", "app/cap_a.py"), "'no_such_item', which is not an item of the close declaration"),
        ("prototype", (), _to("test_command", "app/cap_a.py"), "'test_command', which is a value given when the product is closed"),
    ],
)
def test_a_plan_that_does_not_provide_what_a_level_check_needs_is_not_approved(tmp_path, level, leave_out, change, fact):
    review, reviewer = _door(tmp_path, level, change, leave_out)
    assert len(reviewer.prompts) == 5, "the reviewer's pass was not sent back"
    assert fact in reviewer.prompts[1][-1]["content"], "the reviewer was not shown the gap"
    assert "contradicts these facts" in reviewer.prompts[2][-1]["content"] and fact in reviewer.prompts[2][-1]["content"]
    assert review.decision == "plan_blocked" and review.blocked_reason == "round2_fail"
    assert any(fact in line for line in review.rounds[-1].facts.readiness_gap)
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_a_plan_that_provides_every_needed_file_and_route_is_approved(tmp_path, level):
    review, reviewer = _door(tmp_path, level)
    assert len(reviewer.prompts) == 2 and review.decision == "approved"
    assert review.rounds[-1].facts.readiness_gap == []
    provided = json.loads((tmp_path / "docs" / "WORK_PLAN.json").read_text(encoding="utf-8"))["readiness"]
    assert {"ci_file", "dockerfile", "health_route", "open_routes"} <= set(provided)
    assert plan_review.require_approved(tmp_path).approved_plan_json_sha256 == plan_review.sha256_of(tmp_path / "docs" / "WORK_PLAN.json")


def _absent(path):
    path.unlink()


def _not_json(path):
    path.write_text("not a plan at all", encoding="utf-8")


def _wrong_shape(path):
    path.write_text(json.dumps({"files": "app/main.py", "capabilities": []}), encoding="utf-8")


def _other_files(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["files"].append({"path": "app/unreviewed.py", "purpose": "a file WORK_PLAN.md does not show"})
    path.write_text(json.dumps(raw), encoding="utf-8")


def _other_routes(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["routes"] = raw["routes"][:1]
    path.write_text(json.dumps(raw), encoding="utf-8")


DAMAGE = [
    (_absent, "cannot be read (FileNotFoundError)"),
    (_not_json, "is not a plan: the plan is not valid JSON"),
    (_wrong_shape, "is not a plan: the plan does not match the plan shape"),
    (_other_files, "do not name the same files and routes"),
    (_other_routes, "do not name the same files and routes"),
]


@pytest.mark.parametrize("damage, reason", DAMAGE)
def test_a_json_plan_the_gate_cannot_read_costs_a_round_and_the_writer_gets_the_reason(tmp_path, damage, reason):
    write_inputs(tmp_path)
    damage(tmp_path / "docs" / "WORK_PLAN.json")
    reviewer, reviser = Scripted([verdict("pass")]), Reviser(tmp_path, [plan_text()])
    review = plan_review.review_plan(tmp_path, build_id="b9", reviewer=reviewer, writer_revise=reviser, reply_returns=1)
    assert "docs/WORK_PLAN.json" in reviser.feedback[0] and reason in reviser.feedback[0]
    assert review.rounds[0].malformed == reviser.feedback[0] and review.rounds[0].facts is None
    assert len(reviewer.prompts) == 1, "round 1 of an unreadable plan asks no reviewer"
    assert review.decision == "approved" and len(review.rounds) == 2


@pytest.mark.parametrize("damage, reason", DAMAGE)
def test_a_json_plan_still_unreadable_in_the_last_round_is_never_approved(tmp_path, damage, reason):
    write_inputs(tmp_path)
    damage(tmp_path / "docs" / "WORK_PLAN.json")

    def revise(feedback):
        write_json_plan(tmp_path)
        damage(tmp_path / "docs" / "WORK_PLAN.json")

    reviewer = Scripted([verdict("pass"), verdict("fail")])
    review = plan_review.review_plan(tmp_path, build_id="b9", reviewer=reviewer, writer_revise=revise, reply_returns=1)
    assert reason in reviewer.prompts[0][1]["content"]
    assert "not allowed in round 3" in reviewer.prompts[1][-1]["content"], "a pass on an unreadable plan was accepted"
    assert review.decision == "plan_blocked" and review.rounds[-1].malformed is not None
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("damage", [_absent, _not_json, _other_files])
def test_a_json_plan_changed_after_approval_is_refused(tmp_path, damage):
    write_inputs(tmp_path)
    approve(tmp_path)
    assert plan_review.require_approved(tmp_path).decision == "approved"
    damage(tmp_path / "docs" / "WORK_PLAN.json")
    with pytest.raises(plan_review.PlanNotApproved) as err:
        plan_review.require_approved(tmp_path)
    assert "docs/WORK_PLAN.json is not the one that was approved" in str(err.value)


@pytest.mark.parametrize("name", ["PLAN_JSON_RELPATH", "PLAN_RELPATH"])
def test_the_gate_reads_the_plan_files_step_4_writes(name):
    import app.factory.flow.work_plan as wp

    assert getattr(plan_review, name) == getattr(wp, name).as_posix()

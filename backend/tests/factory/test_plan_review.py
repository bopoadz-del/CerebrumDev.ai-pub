"""Contract 4, plan_review.v1: app.factory.build.plan_review.

The review is the Architect LLM's judgment; these tests pin only what code
does with it: read the reply whole, refuse a reply that contradicts itself,
and keep the gate's order (one revision, then approved or PLAN_BLOCKED).
"""

from __future__ import annotations

import pytest

import app.factory.build.plan_review as plan_review


def _raw(verdict, *, ok=(True, True, True), feedback="", note="the reason"):
    out = {"schema": plan_review.SCHEMA, "verdict": verdict, "feedback": feedback}
    for name, flag in zip(plan_review.CHECKS, ok):
        out[name] = {"ok": flag, "note": f"{note} for {name}"}
    return out


def _review(verdict, **kw):
    return plan_review.parse_review(_raw(verdict, **kw))


@pytest.mark.parametrize(
    "raw_kw",
    [
        {"verdict": "approved"},
        {"verdict": "revise", "ok": (True, False, True), "feedback": "use the fetched block for intake"},
        {"verdict": "hold", "ok": (True, True, False), "feedback": "the plan builds a different product"},
    ],
)
def test_parse_review_round_trips_each_verdict(raw_kw):
    verdict = raw_kw.pop("verdict")
    raw = _raw(verdict, **raw_kw)
    review = plan_review.parse_review(raw)
    assert review.verdict == verdict
    assert review.to_json() == raw


@pytest.mark.parametrize("failed_ix", [0, 1, 2])
def test_parse_review_refuses_approval_that_contradicts_its_own_check(failed_ix):
    ok = [True, True, True]
    ok[failed_ix] = False
    with pytest.raises(plan_review.PlanReviewError, match=plan_review.CHECKS[failed_ix]):
        plan_review.parse_review(_raw("approved", ok=tuple(ok)))


@pytest.mark.parametrize("verdict", ["revise", "hold"])
@pytest.mark.parametrize("feedback", ["", "   "])
def test_parse_review_refuses_revise_or_hold_with_no_feedback(verdict, feedback):
    with pytest.raises(plan_review.PlanReviewError, match="no feedback"):
        plan_review.parse_review(_raw(verdict, feedback=feedback))


@pytest.mark.parametrize(
    "mutate, where",
    [
        (lambda r: r.update(verdict="approve"), "verdict"),
        (lambda r: r.update(verdict=None), "verdict"),
        (lambda r: r.update(schema="plan_review.v0"), "schema"),
        (lambda r: r.pop("block_usage"), "block_usage"),
        (lambda r: r.update(level_adherence={"ok": "yes", "note": "x"}), "level_adherence.ok"),
        (lambda r: r.update(solves_request={"ok": True, "note": " "}), "solves_request.note"),
        (lambda r: r.update(feedback=["a list"]), "feedback"),
    ],
)
def test_parse_review_refuses_a_reply_that_is_not_whole(mutate, where):
    raw = _raw("revise", feedback="change the route map")
    mutate(raw)
    with pytest.raises(plan_review.PlanReviewError, match=where):
        plan_review.parse_review(raw)


@pytest.mark.parametrize("raw", [None, ["approved"], "approved"])
def test_parse_review_refuses_a_non_object(raw):
    with pytest.raises(plan_review.PlanReviewError, match="object"):
        plan_review.parse_review(raw)


@pytest.mark.parametrize("with_schema", [True, False])
def test_parse_review_reads_a_reply_without_the_schema_key(with_schema):
    raw = _raw("approved")
    if not with_schema:
        raw.pop("schema")
    assert plan_review.parse_review(raw).verdict == "approved"


@pytest.mark.parametrize(
    "verdicts, outcome",
    [
        (["approved"], plan_review.OUTCOME_APPROVED),
        (["hold"], plan_review.OUTCOME_PLAN_BLOCKED),
        (["revise"], plan_review.OUTCOME_REVISE),
        (["revise", "approved"], plan_review.OUTCOME_APPROVED),
        (["revise", "hold"], plan_review.OUTCOME_PLAN_BLOCKED),
        (["revise", "revise"], plan_review.OUTCOME_PLAN_BLOCKED),
    ],
)
def test_decide_gives_one_revision_then_a_real_end(verdicts, outcome):
    reviews = [_review(v, ok=(v == "approved",) * 3, feedback="" if v == "approved" else "f") for v in verdicts]
    assert plan_review.decide(reviews) == outcome


@pytest.mark.parametrize("closed", ["approved", "hold"])
def test_decide_refuses_a_round_after_the_gate_closed(closed):
    first = _review(closed, feedback="" if closed == "approved" else "off track")
    second = _review("revise", feedback="again")
    with pytest.raises(plan_review.PlanReviewError, match=closed):
        plan_review.decide([first, second])


@pytest.mark.parametrize("empty", [[], ()])
def test_decide_never_opens_without_a_review(empty):
    with pytest.raises(plan_review.PlanReviewError, match="no plan review"):
        plan_review.decide(empty)


@pytest.mark.parametrize("feedback", ["split intake from billing", "line one\nline two"])
def test_feedback_for_writer_is_verbatim_under_the_header(feedback):
    text = plan_review.feedback_for_writer(_review("revise", feedback=feedback))
    assert text == f"{plan_review.FEEDBACK_HEADER}\n{feedback}"


@pytest.mark.parametrize("verdict", ["approved", "hold"])
def test_feedback_for_writer_refuses_a_verdict_that_is_not_revise(verdict):
    review = _review(verdict, feedback="" if verdict == "approved" else "reason")
    with pytest.raises(plan_review.PlanReviewError, match=verdict):
        plan_review.feedback_for_writer(review)


@pytest.mark.parametrize("a, b", [("# Plan\nA", "# Plan\nB"), ("x", "x ")])
def test_plan_hash_differs_when_one_byte_differs(a, b):
    assert plan_review.plan_hash(a) != plan_review.plan_hash(b)
    assert plan_review.plan_hash(a) == plan_review.plan_hash(a)
    assert plan_review.plan_hash(a).startswith("sha256:")


@pytest.mark.parametrize("text", ["", "  \n"])
def test_plan_hash_refuses_an_empty_plan(text):
    with pytest.raises(plan_review.PlanReviewError, match="empty"):
        plan_review.plan_hash(text)


# Ruling 6.32 Q32: a plan that is not whole goes back to the Writer once with
# the reader's exact fault, apart from the Architect's one revision.


@pytest.mark.parametrize(
    "faults, outcome",
    [
        (["File manifest: missing section"], plan_review.OUTCOME_REPAIR_FORM),
        (["line 4: no capability id"], plan_review.OUTCOME_REPAIR_FORM),
        (["File manifest: missing section", "line 4: no capability id"], plan_review.OUTCOME_PLAN_BLOCKED),
        (["a", "b", "c"], plan_review.OUTCOME_PLAN_BLOCKED),
    ],
)
def test_decide_form_gives_one_repair_then_plan_blocked(faults, outcome):
    assert plan_review.decide_form(faults) == outcome


@pytest.mark.parametrize("empty", [[], ()])
def test_decide_form_refuses_with_no_reader_fault(empty):
    with pytest.raises(plan_review.PlanReviewError, match="no reader fault"):
        plan_review.decide_form(empty)


@pytest.mark.parametrize("faults", [[""], ["first fault", "  "], [None]])
def test_decide_form_refuses_a_blank_fault(faults):
    with pytest.raises(plan_review.PlanReviewError, match="reader fault"):
        plan_review.decide_form(faults)


@pytest.mark.parametrize("review_verdicts", [["revise"], ["revise", "approved"]])
def test_a_form_repair_does_not_spend_the_architects_revision(review_verdicts):
    # The build used its one form repair; the Architect's revision is still whole.
    assert plan_review.decide_form(["Route map: missing section"]) == plan_review.OUTCOME_REPAIR_FORM
    reviews = [_review(v, ok=(v == "approved",) * 3, feedback="" if v == "approved" else "f") for v in review_verdicts]
    expected = plan_review.OUTCOME_REVISE if review_verdicts == ["revise"] else plan_review.OUTCOME_APPROVED
    assert plan_review.decide(reviews) == expected


@pytest.mark.parametrize(
    "plan_text",
    [
        "# Plan\n## File manifest\n- app/main.py: entry\n",
        "# Plan\n## Route map\n- GET /: intake\n",
    ],
)
def test_form_fault_for_writer_hands_the_readers_exact_fault(plan_text):
    import app.factory.build.work_plan as work_plan

    with pytest.raises(work_plan.WorkPlanError) as refused:
        work_plan.parse_work_plan(plan_text)
    fault = str(refused.value)
    assert plan_review.form_fault_for_writer(fault) == f"{plan_review.FORM_FAULT_HEADER}\n{fault}"


@pytest.mark.parametrize("fault", ["", "   "])
def test_form_fault_for_writer_refuses_an_empty_fault(fault):
    with pytest.raises(plan_review.PlanReviewError, match="reader fault"):
        plan_review.form_fault_for_writer(fault)

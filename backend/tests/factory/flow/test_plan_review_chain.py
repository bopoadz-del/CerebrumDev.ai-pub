"""Step 5 chain tests: real input files in a product root -> review_plan ->
docs/PLAN_REVIEW.json read back from disk. The reviewer is a scripted callable;
no model is called."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import app.factory.flow.plan_review as plan_review
from app.factory.flow import level_checks, levels
from app.factory.flow.architect_order import load_order
from app.factory.flow.ledger import Ledger, StepEvent
from app.factory.flow.llm import NoJsonObject

from .plan_review_fixtures import BRIEF, USER_LINES, Reviser, Scripted, plan_text, verdict, write_inputs


def run(root: Path, replies, revisions, reply_returns=2):
    reviewer = Scripted(replies)
    reviser = Reviser(root, revisions)
    review = plan_review.review_plan(
        root, build_id="b1", reviewer=reviewer, writer_revise=reviser, reply_returns=reply_returns
    )
    return review, reviewer, reviser, json.loads((root / "docs" / "PLAN_REVIEW.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_feedback_then_pass_is_approved(tmp_path, level):
    write_inputs(tmp_path, level)
    revised = plan_text(extra_files=["app/more.py"])
    review, reviewer, reviser, disk = run(tmp_path, [verdict("feedback"), verdict("pass")], [revised])
    assert disk["schema"] == "plan_review.v1"
    assert disk["decision"] == "approved" and disk["blocked_reason"] is None
    assert disk["build_id"] == "b1" and disk["level"] == level
    assert [r["round"] for r in disk["rounds"]] == [1, 2]
    assert reviser.feedback == ["fix the capability mapping"]
    approved = hashlib.sha256((tmp_path / "docs" / "WORK_PLAN.md").read_bytes()).hexdigest()
    assert disk["approved_plan_sha256"] == approved == disk["rounds"][1]["plan_sha256"]
    assert disk["rounds"][0]["plan_sha256"] != approved
    assert disk["coder_trace"] == "absent"
    first = reviewer.prompts[0][1]["content"]
    for line in [*USER_LINES.values(), "a line nobody carried", *levels.not_at_this_level(level)]:
        assert line in first
    assert str(levels.max_capabilities(level)) in first
    assert "coder_trace: absent" in first
    assert plan_review.require_approved(tmp_path).approved_plan_sha256 == approved


@pytest.mark.parametrize("level", ["prototype", "production"])
def test_feedback_then_fail_blocks_with_the_llms_restart(tmp_path, level):
    write_inputs(tmp_path, level)
    _, reviewer, _, disk = run(tmp_path, [verdict("feedback"), verdict("feedback"), verdict("fail")], [plan_text()] * 2)
    assert disk["decision"] == "plan_blocked" and disk["blocked_reason"] == "round2_fail"
    assert disk["restart_suggestion"] == "start again with a smaller scope"
    assert disk["approved_plan_sha256"] is None
    assert len(reviewer.prompts) == 3 and len(disk["rounds"]) == 3
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("replies,rounds", [([verdict("off_track")], 1), ([verdict("feedback"), verdict("off_track")], 2),
                                            ([verdict("feedback"), verdict("feedback"), verdict("off_track")], 3)])
def test_off_track_blocks_at_any_round(tmp_path, replies, rounds):
    write_inputs(tmp_path)
    _, reviewer, reviser, disk = run(tmp_path, replies, [plan_text()] * 2)
    assert disk["decision"] == "plan_blocked" and disk["blocked_reason"] == "off_track"
    assert len(disk["rounds"]) == rounds and len(reviewer.prompts) == rounds
    assert len(reviser.feedback) == rounds - 1


@pytest.mark.parametrize("early", ["pass", "fail"])
def test_round_one_cannot_pass_or_fail_and_the_reason_goes_back(tmp_path, early):
    write_inputs(tmp_path)
    _, reviewer, reviser, disk = run(tmp_path, [verdict(early), verdict("feedback"), verdict("pass")], [plan_text()])
    assert "not allowed in round 1" in reviewer.prompts[1][-1]["content"]
    assert disk["decision"] == "approved" and len(disk["rounds"]) == 2


@pytest.mark.parametrize("asked", ["the way back in has no route", "a closed record cannot be found again"])
def test_round_two_sends_the_plan_back_once_more_and_round_three_judges_that_plan(tmp_path, asked):
    write_inputs(tmp_path)
    again = verdict("feedback", feedback_to_writer=asked,
                    findings=[{"check": "writer_rules", "section": "Route map", "says": asked}])
    last = plan_text(extra_files=["app/last.py"])
    review, reviewer, reviser, disk = run(
        tmp_path, [verdict("feedback"), again, verdict("pass")],
        [plan_text(extra_files=["app/first.py"]), last],
    )
    assert reviser.feedback == ["fix the capability mapping", asked] and len(disk["rounds"]) == plan_review.MAX_ROUNDS == 3
    third = reviewer.prompts[2][1]["content"]
    assert "Round 3 of 3. Allowed decisions: pass, fail, off_track" in third
    assert f"Round 2 feedback sent to the Writer: {asked}" in third and "app/last.py" in third and "app/first.py" not in third
    assert disk["decision"] == "approved" and disk["approved_plan_sha256"] == hashlib.sha256(last.encode()).hexdigest()
    assert plan_review.open_points(review) == [], "a point the last round no longer finds is settled"


@pytest.mark.parametrize(
    "bad_plan,fact",
    [
        (plan_text(ids=("cap_a",)), "capabilities with no Capability mapping line: cap_b"),
        (plan_text(extra_files=["vendor/blocks/blk_one/core.py"]), "inside a fetched block's folder"),
    ],
)
def test_a_pass_against_a_hard_fact_goes_back_and_the_llm_decides_again(tmp_path, bad_plan, fact):
    write_inputs(tmp_path)
    replies = [verdict("feedback"), verdict("pass"), verdict("feedback"), verdict("pass"), verdict("fail")]
    _, reviewer, _, disk = run(tmp_path, replies, [bad_plan] * 2)
    assert fact in reviewer.prompts[2][-1]["content"] and fact in reviewer.prompts[4][-1]["content"]
    assert disk["decision"] == "plan_blocked" and disk["blocked_reason"] == "round2_fail"
    assert len(reviewer.prompts) == 5


@pytest.mark.parametrize("section", ["Route map", "Block execution"])
def test_a_malformed_plan_costs_a_round_and_the_writer_gets_the_reason(tmp_path, section):
    write_inputs(tmp_path, plan=plan_text(drop=section))
    _, reviewer, reviser, disk = run(tmp_path, [verdict("pass")], [plan_text()])
    assert section in reviser.feedback[0]
    assert len(reviewer.prompts) == 1
    assert disk["rounds"][0]["malformed"] == reviser.feedback[0] and disk["rounds"][0]["facts"] is None
    assert disk["decision"] == "approved" and len(disk["rounds"]) == 2


@pytest.mark.parametrize("bad", ["pass", "feedback"])
def test_a_plan_malformed_to_the_last_round_asks_the_llm_for_the_restart(tmp_path, bad):
    write_inputs(tmp_path, plan=plan_text(drop="Route map"))
    broken = plan_text(drop="Capability mapping")
    _, reviewer, _, disk = run(tmp_path, [verdict(bad), verdict("fail")], [broken] * 2)
    assert "could not be read" in reviewer.prompts[0][1]["content"]
    assert "not allowed in round 3" in reviewer.prompts[1][-1]["content"]
    assert disk["decision"] == "plan_blocked" and disk["blocked_reason"] == "round2_fail"
    assert "Capability mapping" in disk["rounds"][1]["malformed"] and "Capability mapping" in disk["rounds"][2]["malformed"]
    assert disk["restart_suggestion"] == "start again with a smaller scope"


def test_a_malformed_brief_raises_and_writes_nothing(tmp_path):
    write_inputs(tmp_path)
    (tmp_path / "docs" / "BUILD_BRIEF.md").write_text("## Block manifest\nBlock: x. Usage: sometimes.\n", encoding="utf-8")
    with pytest.raises(plan_review.BriefMalformed):
        plan_review.review_plan(tmp_path, build_id="b", reviewer=Scripted([]), writer_revise=Reviser(tmp_path, []), reply_returns=1)
    assert not (tmp_path / "docs" / "PLAN_REVIEW.json").exists()


def test_no_reviewer_writes_nothing_and_clears_an_old_approval(tmp_path):
    write_inputs(tmp_path)
    run(tmp_path, [verdict("feedback"), verdict("pass")], [plan_text()])
    assert (tmp_path / "docs" / "PLAN_REVIEW.json").exists()
    with pytest.raises(plan_review.ReviewerUnavailable):
        plan_review.review_plan(tmp_path, build_id="b", reviewer=None, writer_revise=Reviser(tmp_path, []), reply_returns=1)
    assert not (tmp_path / "docs" / "PLAN_REVIEW.json").exists()
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(tmp_path)


@pytest.mark.parametrize("returns", [0, 2])
def test_a_reviewer_that_never_gives_a_valid_verdict_is_refused(tmp_path, returns):
    write_inputs(tmp_path)
    reviewer = Scripted(["not json at all"] * 5)
    with pytest.raises(plan_review.ReviewRefused):
        plan_review.review_plan(
            tmp_path, build_id="b", reviewer=reviewer, writer_revise=Reviser(tmp_path, []), reply_returns=returns
        )
    assert len(reviewer.prompts) == returns + 1
    assert not (tmp_path / "docs" / "PLAN_REVIEW.json").exists()


class _Unread(Scripted):
    """A reviewer whose named calls come back as nothing that can be read."""

    def __init__(self, replies, unread):
        super().__init__(replies)
        self.unread = unread

    def __call__(self, messages):
        reply = super().__call__(messages)
        if len(self.prompts) in self.unread:
            raise NoJsonObject(reply)
        return reply


@pytest.mark.parametrize("unread, why", [(1, "the reply is empty"), (2, "the JSON object in the reply is unbalanced")])
def test_a_reply_that_cannot_be_read_is_asked_for_again_and_the_rounds_before_it_stand(tmp_path, unread, why):
    write_inputs(tmp_path)
    replies = [verdict("feedback"), verdict("pass")]
    replies.insert(unread - 1, why)
    reviewer, reviser = _Unread(replies, {unread}), Reviser(tmp_path, [plan_text(extra_files=["app/more.py"])])
    review = plan_review.review_plan(
        tmp_path, build_id="b1", reviewer=reviewer, writer_revise=reviser, reply_returns=2
    )
    assert review.decision == "approved" and [r.round for r in review.rounds] == [1, 2]
    assert len(reviewer.prompts) == 3 and len(reviser.feedback) == 1
    asked, again = reviewer.prompts[unread - 1], reviewer.prompts[unread]
    assert again[: len(asked)] == asked and len(again) == len(asked) + 1
    assert why in again[-1]["content"]


@pytest.mark.parametrize("returns", [0, 2])
def test_a_reviewer_that_is_never_readable_is_refused_with_the_reason(tmp_path, returns):
    write_inputs(tmp_path)
    reviewer = _Unread(["the reply is empty"] * 5, {1, 2, 3, 4, 5})
    with pytest.raises(plan_review.ReviewRefused, match="the reply is empty"):
        plan_review.review_plan(
            tmp_path, build_id="b", reviewer=reviewer, writer_revise=Reviser(tmp_path, []), reply_returns=returns
        )
    assert len(reviewer.prompts) == returns + 1
    assert not (tmp_path / "docs" / "PLAN_REVIEW.json").exists()


@pytest.mark.parametrize("steps,present", [([], "absent"), ([(2, StepEvent.done, "order written")], "present")])
def test_the_coder_trace_reaches_the_reviewer_as_text(tmp_path, steps, present):
    write_inputs(tmp_path)
    for step, event, detail in steps:
        Ledger(tmp_path).append(step, event, detail)
    _, reviewer, _, disk = run(tmp_path, [verdict("off_track")], [])
    assert disk["coder_trace"] == present
    assert f"coder_trace: {present}" in reviewer.prompts[0][1]["content"]
    assert plan_review.coder_trace_text(tmp_path).startswith(f"coder_trace: {present}")


# ---- direct tests of each reader and check ----------------------------------------------------


@pytest.mark.parametrize("ids", [("cap_a", "cap_b", "cap_c"), ("cap_a", "cap_z")])
def test_read_work_plan_reads_every_section(tmp_path, ids):
    plan = plan_review.read_work_plan(plan_text(ids=ids))
    assert [f.path for f in plan.files] == [f"app/{i}.py" for i in ids]
    assert [r.key for r in plan.routes] == [f"GET /{i}" for i in ids] and plan.routes[0].file == "app/cap_a.py"
    assert [m.id for m in plan.mapping] == list(ids)
    assert plan.mapping[1].files == [f"app/{ids[1]}.py"] and plan.mapping[1].routes == [f"GET /{ids[1]}"]
    assert [(b.kind, b.name, b.usage, b.adapter) for b in plan.blocks] == [
        ("block", "blk_one", "whole", "app/adapter.py"),
        ("scratch", "new_piece", None, None),
    ]
    assert plan.blocks[1].capabilities == ["cap_a"]
    two = plan_review.read_work_plan(plan_text(ids=("cap_a",), adapter="x").replace("`x`", "none"))
    assert two.blocks[0].adapter is None


@pytest.mark.parametrize(
    "text,reason",
    [
        (plan_text(drop="File manifest"), "missing section(s): '## File manifest'"),
        (plan_text() + "## Route map\n", "appears twice"),
        (plan_text().replace("serves cap_a. Capability: cap_a", "serves cap_a"), "section 'File manifest', line 4"),
        (plan_text().replace("Usage: whole", "Usage: some"), "section 'Block execution'"),
    ],
)
def test_read_work_plan_refuses_with_section_and_line(text, reason):
    with pytest.raises(plan_review.PlanMalformed) as err:
        plan_review.read_work_plan(text)
    assert reason in str(err.value)


@pytest.mark.parametrize(
    "gone,left",
    [
        ("- Scratch: new_piece. Capability: cap_a. Plan: build it", ["blk_one"]),
        ("- Block: blk_one. Usage: whole. Plan: wrap it. Adapter: `app/adapter.py`", ["new_piece"]),
    ],
)
def test_read_work_plan_takes_the_none_rows(gone, left):
    text = plan_text().replace(gone, "- (none)")
    assert [b.name for b in plan_review.read_work_plan(text).blocks] == left


@pytest.mark.parametrize(
    "text,blocks,scratch",
    [
        (
            "## Build from Scratch\nScratch: p. Capability: c. Reason: r.\n- (none)\n## Block manifest\n"
            "Block: b1. Usage: partial. Suggestion: s\nBlock: b2. Usage: none. Suggestion: t\n",
            {"b1": "partial", "b2": "none"},
            ["p"],
        ),
        ("## Build from Scratch\n- (none)\n## Block manifest\n(no block was suggested)\n", {}, []),
    ],
)
def test_read_brief_manifest_reads_blocks_and_scratch(text, blocks, scratch):
    manifest = plan_review.read_brief_manifest(text)
    assert manifest.blocks == blocks and manifest.scratch == scratch


@pytest.mark.parametrize(
    "text",
    [
        "## Build from Scratch\n- (none)\n",
        "## Build from Scratch\nScratch: p.\n## Block manifest\nBlock: b. Usage: whole. Suggestion: s\n",
        "## Build from Scratch\n- (none)\n## Block manifest\nBlock: b. Usage: all. Suggestion: s\n",
    ],
)
def test_read_brief_manifest_refuses_an_unreadable_form(text):
    with pytest.raises(plan_review.BriefMalformed):
        plan_review.read_brief_manifest(text)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_plan_facts_and_hard_facts(tmp_path, level):
    write_inputs(tmp_path, level, ids=("cap_a", "cap_b"))
    order = load_order(tmp_path)
    manifest = plan_review.read_brief_manifest((tmp_path / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8"))
    clean = plan_review.plan_facts(plan_review.read_work_plan(plan_text()), manifest, order)
    assert clean.capabilities_unmapped == [] and clean.blocks_unknown == [] and clean.blocks_unplanned == []
    assert clean.capability_count == 2 and clean.max_capabilities == levels.max_capabilities(level)
    assert clean.unassigned_requirements == ["a line nobody carried"]
    assert clean.usage_differs == [] and plan_review.hard_facts(clean) == []
    odd = plan_text(ids=("cap_a", "cap_x"), extra_files=["vendor/blocks/blk_one/a.py"], usage="partial")
    odd = odd.replace("- Scratch: new_piece", "- Scratch: stray").replace("Capability: cap_a. Plan: build", "Capability: cap_a. Plan: build")
    odd = odd.replace("`app/adapter.py`", "`vendor/blocks/blk_one/adapt.py`") + ""
    facts = plan_review.plan_facts(plan_review.read_work_plan(odd), manifest, order)
    assert facts.capabilities_unmapped == ["cap_b"] and facts.mapping_unknown_capability == ["cap_x"]
    assert facts.blocks_unknown == ["stray"] and facts.blocks_unplanned == ["new_piece"]
    assert facts.usage_differs == [{"block": "blk_one", "suggested": "whole", "planned": "partial"}]
    assert facts.paths_inside_block_folder == ["vendor/blocks/blk_one/a.py", "vendor/blocks/blk_one/adapt.py"]
    sentences = " | ".join(plan_review.hard_facts(facts))
    for part in ["no Capability mapping line: cap_b", "capability the order lacks: cap_x", "neither manifests nor lists to build: stray", "inside a fetched block's folder"]:
        assert part in sentences
    dup = plan_review.read_work_plan(plan_text() + "")
    dup.mapping.append(dup.mapping[0])
    assert plan_review.plan_facts(dup, manifest, order).duplicate_work_items == ["cap_a"]
    assert "capabilities mapped more than once: cap_a" in plan_review.hard_facts(plan_review.plan_facts(dup, manifest, order))
    over = clean.model_copy(update={"capability_count": clean.max_capabilities + 1})
    assert f"{clean.max_capabilities + 1} capabilities against the level's limit of {clean.max_capabilities}" in plan_review.hard_facts(over)
    loose = plan_review.read_work_plan(plan_text().replace("Capability: cap_b", "Capability: none"))
    lf = plan_review.plan_facts(loose, manifest, order)
    assert lf.files_without_capability == ["app/cap_b.py"] and lf.routes_without_capability == ["GET /cap_b"]


@pytest.mark.parametrize(
    "path,inside",
    [("vendor/blocks/b/x.py", True), ("vendor/blocks/b", False), ("app/vendor/blocks/b/x.py", False), ("vendor/other/x.py", False)],
)
def test_a_path_inside_a_block_folder(path, inside):
    assert plan_review._inside_vendor(path) is inside


@pytest.mark.parametrize(
    "raw,round_no,reason",
    [
        ("no json here", 2, "no JSON verdict"),
        ({"decision": "maybe"}, 2, "verdict shape"),
        ({"decision": "pass", "extra": 1}, 2, "verdict shape"),
        ({"decision": "pass"}, 1, "not allowed in round 1"),
        ({"decision": "feedback", "feedback_to_writer": "x"}, 3, "not allowed in round 3"),
        ({"decision": "fail", "restart_suggestion": "x"}, 2, "not allowed in round 2"),
        ({"decision": "feedback", "feedback_to_writer": "  "}, 1, "needs feedback_to_writer"),
        ({"decision": "fail"}, 3, "needs restart_suggestion"),
        ({"decision": "off_track"}, 1, "needs restart_suggestion"),
        ({"decision": "pass", "findings": [{"check": "level", "section": "Nowhere", "says": "x"}]}, 2, "verdict shape"),
    ],
)
def test_validate_verdict_refuses_with_a_reason(raw, round_no, reason):
    with pytest.raises(plan_review.VerdictError) as err:
        plan_review.validate_verdict(raw, round_no, None if False else _clean_facts())
    assert reason in str(err.value)


def _clean_facts():
    return plan_review.PlanFacts(
        capabilities_unmapped=[], mapping_unknown_capability=[], duplicate_work_items=[], blocks_unknown=[],
        blocks_unplanned=[], usage_differs=[], files_without_capability=[], routes_without_capability=[],
        paths_inside_block_folder=[], capability_count=1, max_capabilities=10, unassigned_requirements=[],
    )


@pytest.mark.parametrize(
    "raw,round_no,decision",
    [
        (verdict("feedback"), 1, "feedback"),
        (verdict("pass"), 2, "pass"),
        (verdict("feedback"), 2, "feedback"),
        (verdict("pass"), 3, "pass"),
        ("```json\n" + verdict("fail") + "\n```", 3, "fail"),
        ({"decision": "off_track", "restart_suggestion": "r"}, 1, "off_track"),
    ],
)
def test_validate_verdict_accepts_the_round_forms(raw, round_no, decision):
    assert plan_review.validate_verdict(raw, round_no, _clean_facts()).decision == decision


@pytest.mark.parametrize("decision", ["fail", "off_track"])
def test_validate_verdict_with_unreadable_plan_allows_only_fail_or_off_track(decision):
    assert plan_review.validate_verdict(verdict(decision), 2, None).decision == decision
    with pytest.raises(plan_review.VerdictError):
        plan_review.validate_verdict(verdict("pass"), 2, None)


@pytest.mark.parametrize("count", [11, 50])
def test_a_pass_against_a_count_over_the_limit_is_refused(count):
    over = _clean_facts().model_copy(update={"capability_count": count})
    with pytest.raises(plan_review.VerdictError) as err:
        plan_review.validate_verdict(verdict("pass"), 2, over)
    assert f"{count} capabilities against the level's limit of 10" in str(err.value)
    assert plan_review.validate_verdict(verdict("fail"), 3, over).decision == "fail"


@pytest.mark.parametrize("garbage", ["garbage", "[1, 2]"])
def test_ask_reviewer_returns_the_reason_then_takes_the_next_reply(garbage):
    reviewer = Scripted([garbage, verdict("pass")])
    got = plan_review.ask_reviewer([{"role": "user", "content": "q"}], 2, _clean_facts(), reviewer, 1)
    assert got.verdict.decision == "pass" and got.fell == [] and len(reviewer.prompts) == 2
    assert "Your reply was returned" in reviewer.prompts[1][-1]["content"]
    assert reviewer.prompts[1][-2] == {"role": "assistant", "content": garbage}
    with pytest.raises(plan_review.ReviewerUnavailable):
        plan_review.ask_reviewer([], 2, _clean_facts(), None, 1)
    with pytest.raises(plan_review.ReviewRefused):
        plan_review.ask_reviewer([], 2, _clean_facts(), Scripted(["x", "y"]), 1)


# ---- the small readers, directly --------------------------------------------------------------


@pytest.mark.parametrize(
    "text,wanted,expected",
    [
        ("# t\n## A\nx\n\ny\n## B\n", ("A", "B"), {"A": [(3, "x"), (5, "y")], "B": []}),
        ("## A\nq\n", ("A",), {"A": [(2, "q")]}),
    ],
)
def test_sections_maps_headings_to_numbered_lines(text, wanted, expected):
    assert plan_review._sections(text, wanted, plan_review.PlanMalformed) == expected


@pytest.mark.parametrize(
    "text,error,reason",
    [
        ("## A\n## A\n", plan_review.PlanMalformed, "appears twice (line 2)"),
        ("## A\n", plan_review.BriefMalformed, "missing section(s): '## B'"),
    ],
)
def test_sections_refuses_with_the_error_class_it_was_given(text, error, reason):
    with pytest.raises(error) as err:
        plan_review._sections(text, ("A", "B"), error)
    assert reason in str(err.value)


@pytest.mark.parametrize("text,names", [("none", []), ("a, b", ["a", "b"]), ("solo", ["solo"])])
def test_names_splits_a_capability_list(text, names):
    assert plan_review._names(text) == names


@pytest.mark.parametrize("text,items", [("none", []), ("`a`, `b/c`", ["a", "b/c"]), ("`only`", ["only"])])
def test_ticked_takes_the_backticked_items(text, items):
    assert plan_review._ticked(text) == items


@pytest.mark.parametrize(
    "rows,bad_line,names",
    [
        ([(2, "- one"), (3, plan_review.NONE_ROW), (4, "- two")], 7, ["one", "two"]),
        ([(5, plan_review.NONE_ROW), (6, "- z")], 9, ["z"]),
    ],
)
def test_rows_skips_none_rows_and_names_the_bad_line(rows, bad_line, names):
    import re

    pattern = re.compile(r"^- (?P<x>\w+)$")
    assert [m["x"] for m in plan_review._rows("S", rows, [pattern])] == names
    with pytest.raises(plan_review.PlanMalformed) as err:
        plan_review._rows("S", [(bad_line, "nope")], [pattern])
    assert f"section 'S', line {bad_line}" in str(err.value)


@pytest.mark.parametrize("text,filled", [("x", True), ("  ", False), ("", False), (None, False)])
def test_filled_means_text_with_something_in_it(text, filled):
    assert plan_review._filled(text) is filled


@pytest.mark.parametrize("decision,reason", [("fail", "round2_fail"), ("off_track", "off_track")])
def test_blocked_carries_the_llms_restart(decision, reason):
    v = plan_review.ReviewVerdict(decision=decision, restart_suggestion="go again")
    assert plan_review._blocked(reason, v) == {
        "decision": "plan_blocked", "blocked_reason": reason, "restart_suggestion": "go again",
    }


@pytest.mark.parametrize("body", [b"abc", b"abd\r\n"])
def test_sha256_of_hashes_the_bytes_on_disk(tmp_path, body):
    (tmp_path / "f").write_bytes(body)
    assert plan_review.sha256_of(tmp_path / "f") == hashlib.sha256(body).hexdigest()


# ---- seat calibration points 12, 13 and 9 (seat run of 12 Dec) ----------------------

SEAT_BRIEF = """# BUILD BRIEF: neutral product

## Build from Scratch
Scratch: new_piece. Capability: cap_a. Reason: the Store holds no such block.
Scratch: {cap}. Capability: {cap}. Reason: no block fits this capability.

## Block manifest
Block: blk_one. Usage: whole. Suggestion: use it as it is
Block: blk_off. Usage: none. Suggestion: not needed at this level
"""


@pytest.mark.parametrize("cap", ["cap_a", "cap_b"])
def test_plan_facts_blocks_unplanned_counts_only_what_the_writer_calls_a_block(tmp_path, cap):
    """Point 12. Right move: the plan decides blk_one and new_piece only; a line named
    by a capability and a block suggested as none are owed no block decision.
    Wrong move: the plan drops a real block, which is still counted."""
    write_inputs(tmp_path)
    order = load_order(tmp_path)
    manifest = plan_review.read_brief_manifest(SEAT_BRIEF.format(cap=cap))
    assert set(manifest.scratch) == {"new_piece", cap} and manifest.blocks["blk_off"] == "none"
    right = plan_review.plan_facts(plan_review.read_work_plan(plan_text()), manifest, order)
    assert right.blocks_unplanned == [] and right.blocks_unknown == []
    no_scratch = plan_text().replace("- Scratch: new_piece. Capability: cap_a. Plan: build it\n", "")
    wrong = plan_review.plan_facts(plan_review.read_work_plan(no_scratch), manifest, order)
    assert wrong.blocks_unplanned == ["new_piece"]
    no_block = plan_text().replace("- Block: blk_one. Usage: whole. Plan: wrap it. Adapter: `app/adapter.py`\n", "")
    assert plan_review.plan_facts(plan_review.read_work_plan(no_block), manifest, order).blocks_unplanned == ["blk_one"]


@pytest.mark.parametrize(
    "feedback,says",
    [("add the missing route for cap_b", "cap_b has no route"), ("drop the stray file", "a file maps to nothing")],
)
def test_review_messages_round_two_carries_the_round_one_feedback_and_findings(tmp_path, feedback, says):
    """Point 13. The round-2 reviewer sees what it asked in round 1; round 1 sees no earlier round."""
    write_inputs(tmp_path)
    first = verdict(
        "feedback",
        feedback_to_writer=feedback,
        findings=[{"check": "user_ask", "section": "Route map", "says": says}],
    )
    reviewer = Scripted([first, verdict("pass")])
    plan_review.review_plan(tmp_path, build_id="b1", reviewer=reviewer, writer_revise=Reviser(tmp_path, [plan_text()]), reply_returns=0)
    round1, round2 = reviewer.prompts[0][1]["content"], reviewer.prompts[1][1]["content"]
    assert f"Round 1 feedback sent to the Writer: {feedback}" in round2
    assert f"- [user_ask] Route map: {says}" in round2
    assert feedback not in round1 and says not in round1 and "Round 0" not in round1
    no_findings = plan_review.review_messages(
        load_order(tmp_path), 2, plan_text(), BRIEF, None, "coder_trace: absent",
        earlier=plan_review.ReviewVerdict(decision="feedback", feedback_to_writer=feedback),
    )[1]["content"]
    assert "Your round 1 findings:\n- (none)" in no_findings


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_review_messages_teach_the_writers_rule_and_show_environment_readiness(tmp_path, level):
    """Point 9. Check 4 is taught, the level's Environment readiness list is in the input,
    and a finding under check 4 is a valid verdict; an unknown check is still refused."""
    write_inputs(tmp_path, level)
    messages = plan_review.review_messages(load_order(tmp_path), 1, plan_text(), BRIEF, None, "coder_trace: absent")
    system, user = messages[0]["content"], messages[1]["content"]
    assert "4. the Writer's own rule: no placeholder, stub or \"later\"" in system and "four checks" in system
    items = levels.environment_for(level)
    assert items and all(f"- {item}" in user for item in items)
    # The Architect sees the lines the Writer was told, and walks the plan against them.
    held = [check.requirement for check in level_checks.checks_for(level, frozenset(level_checks.Fact))]
    assert held and all(f"- {line}" in user for line in held) and "walk the plan against WHAT THE PRODUCT MUST MEET" in " ".join(system.split())
    ok = verdict("feedback", findings=[{"check": "writer_rules", "section": "File manifest", "says": "a stub"}])
    assert plan_review.validate_verdict(ok, 1, _clean_facts()).findings[0].check == "writer_rules"
    with pytest.raises(plan_review.VerdictError):
        plan_review.validate_verdict(ok.replace("writer_rules", "style"), 1, _clean_facts())


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_round_one_names_every_hard_fact_including_a_path_inside_a_fetched_block(tmp_path, level):
    """A hard fact is raised in round-1 feedback, not left to round 2."""
    write_inputs(tmp_path, level)
    facts = _clean_facts().model_copy(update={"paths_inside_block_folder": ["vendor/blocks/alpha/glue.py"]})
    messages = plan_review.review_messages(load_order(tmp_path), 1, plan_text(), BRIEF, facts, "coder_trace: absent")
    user = messages[1]["content"]
    assert "Hard facts the plan contradicts" in user
    assert "paths inside a fetched block's folder" in user and "vendor/blocks/alpha/glue.py" in user
    round_two = plan_review.review_messages(load_order(tmp_path), 2, plan_text(), BRIEF, facts, "coder_trace: absent")
    assert "Hard facts the plan contradicts" not in round_two[1]["content"]

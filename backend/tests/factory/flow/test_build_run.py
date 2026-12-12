"""Chain: product root files -> dispatches and fails saved -> the Writer's next
prompt -> close_build (self-test run inside) -> BUILD_RECEIPT.json read back.

Modules: app.factory.flow.build_run, build_referee, build_receipt.
"""

from __future__ import annotations

import sys

import pytest

from app.factory.flow.brief_compiler import two_fails_alert
from app.factory.flow.build_receipt import load_receipt
from app.factory.flow.build_referee import DispatchRefused
from app.factory.flow.build_run import close_build, open_ledger, writer_prompt
from tests.factory.flow.build_root import make_root

START = {"argv": ["run"], "port": 8000, "health": "/health"}
GREEN = [sys.executable, "-c", "print('ok')"]


@pytest.mark.parametrize(
    "paths,failing,agents",
    [
        (["svc/a.py", "svc/b.py"], ["svc/a.py"], ("one", "two")),
        (["pkg/x.py", "pkg/y.py"], ["pkg/y.py", "pkg/x.py"], ("red", "blue")),
    ],
)
def test_two_fails_reach_the_prompt_and_the_receipt(tmp_path, paths, failing, agents):
    make_root(tmp_path, paths)
    assert two_fails_alert(agents[-1]) not in writer_prompt(tmp_path, facts=[])
    ledger = open_ledger(tmp_path)
    for agent in agents:
        ledger.check_dispatch(failing, agent)
        ledger.record(failing, agent, accepted=False)
    ledger.save(tmp_path)
    with pytest.raises(DispatchRefused):
        open_ledger(tmp_path).check_dispatch(failing, "late")

    prompt = writer_prompt(tmp_path, facts=["the form rejects empty input"])
    assert two_fails_alert(agents[-1]) in prompt
    assert two_fails_alert(agents[0]) not in prompt
    assert "- the form rejects empty input" in prompt

    receipt = close_build(tmp_path, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=30)
    got = load_receipt(tmp_path)
    assert got == receipt and got.status == "BUILT"
    assert got.selftest.exit_code == 0
    assert [t.agent for t in got.takeovers] == [agents[-1]]
    assert [d.outcome for d in got.dispatches] == ["failed", "failed"]


@pytest.mark.parametrize("scratch,missing", [(["blk-new"], "scratch_blocks/blk-new/block.json"),
                                             (["other"], "scratch_blocks/other/block.json")])
def test_close_refuses_done_when_a_scratch_block_json_is_missing(tmp_path, scratch, missing):
    make_root(tmp_path, ["a/b.py"], scratch=scratch)
    (tmp_path / missing).unlink()
    receipt = close_build(tmp_path, build_id="b2", round=2, start=START, selftest_argv=GREEN, timeout_s=30)
    assert receipt.status == "NOT_BUILT"
    assert receipt.manifest_missing == [missing]
    assert load_receipt(tmp_path).round == 2


@pytest.mark.parametrize("code", [3, 7])
def test_close_runs_the_selftest_itself(tmp_path, code):
    make_root(tmp_path, ["a/b.py"])
    argv = [sys.executable, "-c", f"raise SystemExit({code})"]
    receipt = close_build(tmp_path, build_id="b3", round=1, start=START, selftest_argv=argv, timeout_s=30)
    assert receipt.status == "NOT_BUILT" and receipt.selftest.exit_code == code


def _approve(root, *, decision="approved"):
    from app.factory.flow import plan_review as pr

    ok = decision == "approved"
    pr.write_review(root, pr.PlanReview(
        build_id="b1", level="prototype", decision=decision,
        blocked_reason=None if ok else "off_track",
        approved_plan_sha256=pr.sha256_of(root / pr.PLAN_RELPATH) if ok else None,
        approved_order_sha256=pr.sha256_of(root / pr.ORDER_RELPATH) if ok else None,
        approved_brief_sha256=pr.sha256_of(root / pr.BRIEF_RELPATH) if ok else None,
        coder_trace="absent", rounds=[]))


@pytest.mark.parametrize("facts", [[], ["a fact"]])
def test_run_build_needs_the_approved_plan(tmp_path, facts):
    from app.factory.flow.build_run import run_build
    from app.factory.flow.plan_review import PlanNotApproved

    make_root(tmp_path, ["svc/a.py"])
    with pytest.raises(PlanNotApproved):
        run_build(tmp_path, facts=facts)
    _approve(tmp_path, decision="plan_blocked")
    with pytest.raises(PlanNotApproved):
        run_build(tmp_path, facts=facts)
    _approve(tmp_path)
    assert run_build(tmp_path, facts=facts) == writer_prompt(tmp_path, facts=facts)
    (tmp_path / "docs" / "BUILD_BRIEF.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(PlanNotApproved):
        run_build(tmp_path, facts=facts)

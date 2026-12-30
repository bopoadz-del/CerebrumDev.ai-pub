"""Chain: product root files -> dispatches and fails saved -> the Writer's next
prompt -> close_build (self-test run inside) -> BUILD_RECEIPT.json read back.

Modules: app.factory.flow.build_run, build_referee, build_receipt.
"""

from __future__ import annotations

import json
import sys

import pytest

from app.factory.flow.brief_compiler import two_fails_alert
from app.factory.flow.build_receipt import load_receipt
from app.factory.flow.build_referee import DispatchRefused, work_item_id
from app.factory.flow.build_run import OPEN_POINTS_HEADER, close_build, execution_handoff, level_check_lines, open_ledger
from tests.factory.flow.build_root import PULLED, make_root

START = {"argv": ["run"], "port": 8000, "health": "/health"}
GREEN = [sys.executable, "-c", "print('ok')"]


def _approve(root, *, decision="approved", level="prototype", rounds=()):
    from app.factory.flow import plan_review as pr

    ok = decision == "approved"
    pr.write_review(root, pr.PlanReview(
        build_id="b1", level=level, decision=decision,
        blocked_reason=None if ok else "off_track",
        approved_plan_sha256=pr.sha256_of(root / pr.PLAN_RELPATH) if ok else None,
        approved_plan_json_sha256=pr.sha256_of(root / pr.PLAN_JSON_RELPATH) if ok else None,
        approved_order_sha256=pr.sha256_of(root / pr.ORDER_RELPATH) if ok else None,
        approved_brief_sha256=pr.sha256_of(root / pr.BRIEF_RELPATH) if ok else None,
        coder_trace="absent", rounds=list(rounds)))


@pytest.mark.parametrize("says,advice", [("a closed record is not in its list", "put each check in one transaction"),
                                         ("the way back in is not shown on the page", None)])
def test_what_the_approving_round_still_found_reaches_the_writer_and_what_was_settled_does_not(tmp_path, says, advice):
    from app.factory.flow import plan_review as pr

    make_root(tmp_path, ["svc/a.py"])
    _approve(tmp_path)
    assert OPEN_POINTS_HEADER not in execution_handoff(tmp_path, facts=[])
    found = {"check": "writer_rules", "section": "Route map"}
    rounds = [
        pr.RoundRecord(round=1, plan_sha256="0" * 64, verdict=pr.ReviewVerdict(
            decision="feedback", feedback_to_writer="revise", findings=[{**found, "says": "settled long ago"}])),
        pr.RoundRecord(round=2, plan_sha256="1" * 64, verdict=pr.ReviewVerdict(
            decision="pass", findings=[{**found, "says": says}], advice_on_coder=advice)),
    ]
    _approve(tmp_path, rounds=rounds)
    prompt = execution_handoff(tmp_path, facts=["the form rejects empty input"])
    told = prompt.split(OPEN_POINTS_HEADER, 1)[1].split("## Facts", 1)[0]
    assert f"- [Route map] {says}" in told and (advice is None or f"- {advice}" in told)
    assert "settled long ago" not in prompt and "None" not in told


@pytest.mark.parametrize(
    "paths,failing,agents",
    [
        (["svc/a.py", "svc/b.py"], ["svc/a.py"], ("one", "two")),
        (["pkg/x.py", "pkg/y.py"], ["pkg/y.py", "pkg/x.py"], ("red", "blue")),
    ],
)
def test_two_fails_reach_the_prompt_and_the_receipt(tmp_path, paths, failing, agents):
    make_root(tmp_path, paths)
    _approve(tmp_path)
    wid = work_item_id(failing)
    assert two_fails_alert(agents[-1], wid) not in execution_handoff(tmp_path, facts=[])
    ledger = open_ledger(tmp_path)
    for agent in agents:
        ledger.check_dispatch(failing, agent)
        ledger.record(failing, agent, accepted=False, reason="the delivery's own test is red")
    ledger.save(tmp_path)
    with pytest.raises(DispatchRefused):
        open_ledger(tmp_path).check_dispatch(failing, "late")

    prompt = execution_handoff(tmp_path, facts=["the form rejects empty input"])
    assert two_fails_alert(agents[-1], wid) in prompt
    assert two_fails_alert(agents[0], wid) not in prompt
    assert f"on work item {wid}" in prompt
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
    _approve(tmp_path)
    receipt = close_build(tmp_path, build_id="b2", round=2, start=START, selftest_argv=GREEN, timeout_s=30)
    assert receipt.status == "NOT_BUILT"
    assert receipt.manifest_missing == [missing]
    assert load_receipt(tmp_path).round == 2


@pytest.mark.parametrize("code", [3, 7])
def test_close_runs_the_selftest_itself(tmp_path, code):
    make_root(tmp_path, ["a/b.py"])
    argv = [sys.executable, "-c", f"raise SystemExit({code})"]
    _approve(tmp_path)
    receipt = close_build(tmp_path, build_id="b3", round=1, start=START, selftest_argv=argv, timeout_s=30)
    assert receipt.status == "NOT_BUILT" and receipt.selftest.exit_code == code


@pytest.mark.parametrize("facts", [[], ["a fact"]])
def test_run_build_needs_the_approved_plan(tmp_path, facts):
    from app.factory.flow.plan_review import PlanNotApproved

    make_root(tmp_path, ["svc/a.py"])
    with pytest.raises(PlanNotApproved):
        execution_handoff(tmp_path, facts=facts)
    _approve(tmp_path, decision="plan_blocked")
    with pytest.raises(PlanNotApproved):
        execution_handoff(tmp_path, facts=facts)
    _approve(tmp_path)
    assert execution_handoff(tmp_path, facts=facts)
    (tmp_path / "docs" / "BUILD_BRIEF.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(PlanNotApproved):
        execution_handoff(tmp_path, facts=facts)


@pytest.mark.parametrize("brief_edit", [None, "changed after approval\n"])
def test_close_build_needs_the_approved_plan_and_writes_no_receipt(tmp_path, brief_edit):
    from app.factory.flow.build_receipt import RECEIPT_RELPATH
    from app.factory.flow.plan_review import PlanNotApproved

    make_root(tmp_path, ["svc/a.py"])
    if brief_edit is not None:
        _approve(tmp_path)
        (tmp_path / "docs" / "BUILD_BRIEF.md").write_text(brief_edit, encoding="utf-8")
    with pytest.raises(PlanNotApproved):
        close_build(tmp_path, build_id="b4", round=1, start=START, selftest_argv=GREEN, timeout_s=30)
    assert not (tmp_path / RECEIPT_RELPATH).exists()
    _approve(tmp_path, decision="plan_blocked")
    with pytest.raises(PlanNotApproved):
        close_build(tmp_path, build_id="b4", round=1, start=START, selftest_argv=GREEN, timeout_s=30)
    assert not (tmp_path / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize(
    "level,ids",
    [("pilot", ["deploy_scripts", "env_settings"]), ("production", ["env_settings", "deploy_scripts"])],
)
def test_close_build_environment_is_declared_per_level_item(tmp_path, level, ids):
    paths = ["svc/a.py", "ops/deploy.sh", "ops/app.env"]
    make_root(tmp_path, paths, level=level)
    _approve(tmp_path, level=level)
    where = {"deploy_scripts": "ops/deploy.sh", "env_settings": "ops/app.env"}
    declared = [{"id": i, "paths": [where[i]]} for i in ids]
    receipt = close_build(tmp_path, build_id="e1", round=1, start=START, environment=declared,
                          selftest_argv=GREEN, timeout_s=30)
    assert receipt.status == "BUILT" and receipt.environment_missing == []
    assert [e.id for e in load_receipt(tmp_path).environment] == ids


def _env(**over):
    base = {"deploy_scripts": ["ops/deploy.sh"], "env_settings": ["ops/app.env"]}
    base.update(over)
    return [{"id": k, "paths": v} for k, v in base.items() if v is not None]


@pytest.mark.parametrize(
    "environment,missing",
    [
        (None, ["deploy_scripts", "env_settings"]),
        ([], ["deploy_scripts", "env_settings"]),
        (_env(env_settings=None), ["env_settings"]),
        (_env(deploy_scripts=[]), ["deploy_scripts"]),
        (_env(deploy_scripts=["ops/gone.sh"]), ["deploy_scripts"]),
        (_env(env_settings=["svc/extra.py"]), ["env_settings"]),
        (_env(env_settings=["../outside.env"]), ["env_settings"]),
        (_env(env_settings=["/abs/app.env"]), ["env_settings"]),
        (_env() + [{"id": "docker_boot", "paths": ["ops/deploy.sh"]}], ["docker_boot"]),
        (_env() + [{"id": "deploy_scripts", "paths": ["ops/deploy.sh"]}], ["deploy_scripts"]),
    ],
)
def test_a_pilot_build_is_not_built_without_a_good_environment_declaration(tmp_path, environment, missing):
    make_root(tmp_path, ["svc/a.py", "ops/deploy.sh", "ops/app.env"], level="pilot")
    (tmp_path / "svc" / "extra.py").write_text("x = 1\n", encoding="utf-8")
    _approve(tmp_path, level="pilot")
    try:
        receipt = close_build(tmp_path, build_id="e2", round=1, start=START, environment=environment,
                              selftest_argv=GREEN, timeout_s=30)
    except ValueError as exc:  # a path that leaves the root is refused by the receipt's own shape rule
        assert "inside the product root" in str(exc)
        return
    assert receipt.status == "NOT_BUILT" and receipt.environment_missing == missing


@pytest.mark.parametrize("environment", [None, _env()])
def test_a_prototype_build_asks_for_no_declaration_beyond_the_boot_item(tmp_path, environment):
    make_root(tmp_path, ["svc/a.py", "ops/deploy.sh", "ops/app.env"])
    _approve(tmp_path)
    receipt = close_build(tmp_path, build_id="e3", round=1, start=START, environment=environment,
                          selftest_argv=GREEN, timeout_s=30)
    if environment is None:
        assert receipt.status == "BUILT" and receipt.environment_missing == []
    else:
        assert receipt.status == "NOT_BUILT" and receipt.environment_missing == ["deploy_scripts", "env_settings"]


@pytest.mark.parametrize("gone,item", [("ops/deploy.sh", "deploy_scripts"), ("ops/app.env", "env_settings")])
def test_a_declared_environment_file_in_the_manifest_but_off_disk_is_not_present(tmp_path, gone, item):
    make_root(tmp_path, ["svc/a.py", "ops/deploy.sh", "ops/app.env"], level="pilot")
    (tmp_path / gone).unlink()
    _approve(tmp_path, level="pilot")
    receipt = close_build(tmp_path, build_id="e4", round=1, start=START, environment=_env(),
                          selftest_argv=GREEN, timeout_s=30)
    assert receipt.status == "NOT_BUILT" and receipt.environment_missing == [item]


@pytest.mark.parametrize("brief_edit", [None, "changed after approval\n"])
def test_writer_prompt_needs_the_approved_plan(tmp_path, brief_edit):
    from app.factory.flow.plan_review import PlanNotApproved

    make_root(tmp_path, ["svc/a.py", "svc/b.py"])
    if brief_edit is not None:
        _approve(tmp_path)
        (tmp_path / "docs" / "BUILD_BRIEF.md").write_text(
            (tmp_path / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8") + "\n" + brief_edit,
            encoding="utf-8",
        )
    with pytest.raises(PlanNotApproved):
        execution_handoff(tmp_path, facts=["a fact"])
    _approve(tmp_path, decision="plan_blocked")
    with pytest.raises(PlanNotApproved):
        execution_handoff(tmp_path, facts=["a fact"])
    _approve(tmp_path)
    brief = (tmp_path / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8")
    prompt = execution_handoff(tmp_path, facts=["a fact"])
    assert brief.strip() in prompt and "- a fact" in prompt


@pytest.mark.parametrize(
    "items,wanted",
    [
        ([{"id": "env_a", "text": "A ready.", "proof": "boot_receipt"}, {"id": "env_b", "text": "B ready."}],
         ["env_b"]),
        ([{"id": "env_a", "text": "A ready."}, {"id": "env_b", "text": "B ready.", "proof": "boot_receipt"}],
         ["env_a"]),
        ([{"id": "env_a", "text": "A ready."}, {"id": "env_b", "text": "B ready.", "proof": "other_fact"}],
         ["env_a", "env_b"]),
    ],
)
def test_the_item_the_boot_receipt_proves_is_read_from_its_proof_not_its_id(tmp_path, monkeypatch, items, wanted):
    from app.factory.flow import levels

    make_root(tmp_path, ["svc/a.py", "ops/a.cfg", "ops/b.cfg"], level="pilot")
    _approve(tmp_path, level="pilot")
    monkeypatch.setattr(levels, "environment_items", lambda level_id: [dict(i) for i in items])
    where = {"env_a": "ops/a.cfg", "env_b": "ops/b.cfg"}
    none = close_build(tmp_path, build_id="p1", round=1, start=START, environment=[],
                       selftest_argv=GREEN, timeout_s=30)
    assert none.status == "NOT_BUILT" and none.environment_missing == wanted
    every = [{"id": i["id"], "paths": [where[i["id"]]]} for i in items]
    stray = [i["id"] for i in items if i["id"] not in wanted]
    both = close_build(tmp_path, build_id="p2", round=1, start=START, environment=every,
                       selftest_argv=GREEN, timeout_s=30)
    assert both.environment_missing == stray and both.status == ("NOT_BUILT" if stray else "BUILT")
    good = close_build(tmp_path, build_id="p3", round=1, start=START,
                       environment=[{"id": i, "paths": [where[i]]} for i in wanted],
                       selftest_argv=GREEN, timeout_s=30)
    assert good.status == "BUILT" and good.environment_missing == []


@pytest.mark.parametrize("paths", [["svc/a.py"], ["pkg/x.py", "pkg/y.py"]])
def test_approved_plan_section_is_the_approved_work_plan(tmp_path, paths):
    """Seat point 14: build_run.approved_plan_section gives the header, the approved sha,
    the rule and WORK_PLAN.md as written; writer_prompt carries it after the brief."""
    from app.factory.flow import plan_review as pr
    from app.factory.flow.build_run import APPROVED_PLAN_HEADER, APPROVED_PLAN_RULE, approved_plan_section

    make_root(tmp_path, paths)
    _approve(tmp_path)
    review = pr.require_approved(tmp_path)
    section = approved_plan_section(tmp_path, review)
    plan = (tmp_path / pr.PLAN_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    assert section.splitlines()[:3] == [
        APPROVED_PLAN_HEADER, f"(docs/WORK_PLAN.md, sha256 {review.approved_plan_sha256})", APPROVED_PLAN_RULE]
    assert section.endswith(plan) and all(p in section for p in paths)
    prompt = execution_handoff(tmp_path, facts=[])
    brief = (tmp_path / pr.BRIEF_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    assert prompt.index(brief) < prompt.index(section)
    _approve(tmp_path, decision="plan_blocked")
    with pytest.raises(pr.PlanNotApproved):
        execution_handoff(tmp_path, facts=[])


@pytest.mark.parametrize("paths", [["svc/a.py"], ["svc/a.py", "svc/b.py"]])
def test_the_handoff_is_the_step_four_source_under_the_build_envelope_plus_the_approval_block(tmp_path, paths):
    """The step-7 prompt is the stage-4 prompt builder's output under the build
    envelope + the approval block: no second teaching bundle, no brief re-inline
    beyond step 4's own, and no plan-pass instruction (a real coder handed
    "write only the plan / Return ONLY a JSON object" returned a plan and wrote
    no code: whole-run seat test, 19 Dec 2026)."""
    from app.factory.flow import rules
    from app.factory.flow import architect_order as ao
    from app.factory.flow import collector as col
    from app.factory.flow import plan_review as pr
    from app.factory.flow import moments, plan_size
    from app.factory.flow import work_plan as wp
    from app.factory.flow.build_run import APPROVED_PLAN_HEADER, APPROVED_PLAN_RULE, approved_plan_section, sheet_section
    from app.factory.flow.factory_stamp import writer_lines

    make_root(tmp_path, paths)
    _approve(tmp_path)
    order = ao.load_order(tmp_path)
    collection = col.load_collection(tmp_path)
    brief = (tmp_path / "docs" / "BUILD_BRIEF.md").read_text(encoding="utf-8")
    blocks = (tmp_path / "docs" / "BLOCKS_COLLECTED.json").read_text(encoding="utf-8")
    system, user = wp.plan_messages(
        brief, blocks, order, collection, order.level, factory_files=writer_lines(tmp_path), rules=rules.BUILD_RULES_BLOCK
    )
    plan_system, plan_user = wp.plan_messages(
        brief, blocks, order, collection, order.level, factory_files=writer_lines(tmp_path)
    )
    review = pr.require_approved(tmp_path)
    expected = system["content"] + "\n\n" + user["content"] + "\n\n" + approved_plan_section(tmp_path, review) + "\n\n" + sheet_section(tmp_path) + "\n"
    handoff = execution_handoff(tmp_path, facts=[])
    assert handoff == expected
    assert handoff.count(brief.rstrip("\n")) == 1
    # Same single source and same level/Factory-files text as step 4; only the pass rules
    # differ, and step 3's list is named as the file it is.
    assert plan_user["content"].replace(col.shown(blocks).rstrip("\n"), wp.BLOCKS_IN_THE_FILE) == user["content"] != plan_user["content"]
    assert system["content"].startswith(rules.BUILD_RULES_BLOCK)
    assert plan_system["content"].startswith(rules.RULES_BLOCK)
    # The plan pass alone is told what its own form asks and how large the plan is meant to be: the plan is written by then.
    aim = "\n\n" + moments.today_line() + "\n\n" + "\n".join(wp.readiness_item_lines(order.level)) + "\n\n" + "\n".join(plan_size.aim_lines(order.level, len(order.capabilities)))
    assert aim.strip() and system["content"][len(rules.BUILD_RULES_BLOCK):] + aim == plan_system["content"][len(rules.RULES_BLOCK):]
    assert handoff.count(rules.BUILD_PASS_RULES) == 1
    assert handoff.count("You are the Writer of a software Factory") == 1
    for plan_pass_text in ("Return ONLY a JSON object", "You write only the plan now",
                           "Write no production code", "no production code is written in this pass"):
        assert plan_pass_text in plan_system["content"]
        assert plan_pass_text not in handoff
    for build_rule in (rules.WRITER_TEACHING, rules.PASS_RULES, rules.PROCESS_RULES, rules.HELPER_BRIEFING, rules.OWN_TESTS_RULES,
                       rules.BLIND_SENTENCE):
        assert handoff.count(build_rule) == 1
    assert APPROVED_PLAN_HEADER in handoff and APPROVED_PLAN_RULE in handoff
    assert handoff.index(brief.rstrip("\n")) < handoff.index(APPROVED_PLAN_HEADER)


@pytest.mark.parametrize("card,told", [({"capability_class": "conversation"}, True), ({"capability_class": "records"}, False),
                                       ({}, False), (None, False)])
@pytest.mark.parametrize("path", ["svc/a.py", "desk/main.py"])
def test_the_writer_is_told_of_the_question_route_when_a_block_it_uses_is_an_assistant(tmp_path, path, card, told):
    """``None`` is a product step 3 left no list for: it holds no block."""
    from app.factory.flow.collector import COLLECTION_RELPATH, CollectError

    make_root(tmp_path, [path], level="production")
    listed = tmp_path / COLLECTION_RELPATH
    if card is None:
        listed.unlink()
    else:
        data = json.loads(listed.read_text(encoding="utf-8"))
        data["pulled"][PULLED]["block"].update(card)
        listed.write_text(json.dumps(data), encoding="utf-8")
    lines = level_check_lines(tmp_path, "production")
    assert any(line.startswith("While no AI model is connected, the route that takes a question") for line in lines) is told
    assert any("The assistant is the Store's conversation block" in line for line in lines)
    listed.write_text("not a list", encoding="utf-8")
    with pytest.raises(CollectError):
        level_check_lines(tmp_path, "production")


@pytest.mark.parametrize("paths, said", [(["a/b.py"], "no such package"), (["svc/c.py", "svc/d.py"], "two versions asked for")])
@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_product_whose_requirements_do_not_install_is_not_tested(tmp_path, monkeypatch, paths, said, exit_code):
    """close_build: a failed install is the red result, and the self-test is not run on it."""
    from app.factory.flow import build_run
    from app.factory.flow.build_selftest import SelfTestResult

    make_root(tmp_path, paths)
    _approve(tmp_path)
    installed = SelfTestResult(argv=["install"], exit_code=exit_code, timed_out=False, seconds=0.1, output_tail=said)
    monkeypatch.setattr(build_run, "install_requirements", lambda root, timeout_s: installed)
    ran = [sys.executable, "-c", "open('ran', 'w').close()"]
    receipt = close_build(tmp_path, build_id="b5", round=1, start=START, selftest_argv=ran, timeout_s=30)
    assert (tmp_path / "ran").is_file() is (exit_code == 0)
    assert (receipt.status == "BUILT") is (exit_code == 0) and (said in receipt.selftest.output_tail) is (exit_code == 1)

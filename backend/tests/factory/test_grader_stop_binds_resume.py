"""FG-8(1): a grader stop binds the resume.

The WRITER's own gate passes before the grader reads its tree. A grader
verdict that ends the run must become WRITER's terminal verdict, so a resume
re-enters WRITER (seeded with the grader's findings) on the tree the grader
refused -- never TESTER. A run whose grader CERTIFIED and whose TESTER then
failed still resumes at TESTER without another writer pass.

Every capability id, file and message below is invented.
"""

from __future__ import annotations

import pytest

from tests.factory.test_a_grader import _fake_pass, _fake_pass_harness, smoke_blueprint  # noqa: F401


def _recording_writer(captured: list):
    def writer(ctx):
        captured.append(tuple(str(i) for i in ctx.work_list))
        return _fake_pass(ctx)

    return writer


def _writer_terminal(ledger):
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import TERMINAL_KINDS

    last = None
    for event in ledger.events():
        if event.role is BuildRole.WRITER and event.kind in TERMINAL_KINDS:
            last = event
    return last


def _not_certified(item: str):
    from app.factory.build import grader as grader_mod

    return grader_mod.GraderVerdict(
        tier=grader_mod.NOT_CERTIFIED, items=(item,), writer_items=(item,)
    )


def _error(item: str):
    from app.factory.build import grader as grader_mod

    return grader_mod.GraderVerdict(tier=grader_mod.ERROR, items=(item,))


def _ungraded_only(item: str):
    from app.factory.build import grader as grader_mod

    return grader_mod.GraderVerdict(
        tier=grader_mod.NOT_CERTIFIED, items=(item,), ungraded=(item,)
    )


STOPS = [
    (_not_certified, "function grade FAIL: zorblat_check", "grader_not_certified"),
    (_not_certified, "function grade FAIL: plinket_check", "grader_not_certified"),
    (_error, "grader crashed: quuxbar outage", "grader_error"),
    (_error, "grader crashed: frobnic timeout", "grader_error"),
    (_ungraded_only, "function ungraded: zorblat_total: no route answered", "grader_factory_fault"),
    (_ungraded_only, "UI step not run: plinket_count (blocked by sign_in)", "grader_factory_fault"),
]


@pytest.mark.parametrize("make, item, reason", STOPS)
def test_a_grader_stop_is_the_writers_terminal_verdict_and_resume_re_enters_writer(
    smoke_blueprint, tmp_path, monkeypatch, make, item, reason  # noqa: F811
):
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    monkeypatch.setattr(grader_mod, "run_grader", lambda **kwargs: make(item))
    roles = _fake_pass_harness(monkeypatch)
    first: list = []
    roles[BuildRole.WRITER] = _recording_writer(first)
    out = tmp_path / "build"
    runner = RoleRunner(smoke_blueprint, out, roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()
    assert not outcome.ok
    assert runner.ledger.terminal_event().kind is EventKind.RUN_FAILED

    terminal = _writer_terminal(runner.ledger)
    assert terminal.kind is EventKind.GATE_FAILED
    assert terminal.payload["gate"] == grader_mod.GRADER_GATE
    assert terminal.payload["reason"] == reason
    assert terminal.payload["grader_tier"] == make(item).tier
    assert terminal.payload["findings"] == [item]
    assert BuildRole.WRITER not in runner.ledger.completed_roles()
    assert runner.ledger.resume_point() is BuildRole.WRITER

    # Resume on the same workspace: the WRITER runs again first, handed what
    # the grader refused, and the grader reads the tree before TESTER.
    graded: list = []

    def certified(**kwargs):
        graded.append(True)
        return grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)

    monkeypatch.setattr(grader_mod, "run_grader", certified)
    resumed: list = []
    roles[BuildRole.WRITER] = _recording_writer(resumed)
    again = RoleRunner(smoke_blueprint, out, roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    result = again.run()
    assert result.ok, result.detail
    assert len(resumed) == 1
    assert any(item in entry for entry in resumed[0])
    assert graded == [True]


@pytest.mark.parametrize("message", ["tester broke on zorblat", "tester broke on plinket"])
def test_certified_then_a_tester_failure_still_resumes_at_tester(
    smoke_blueprint, tmp_path, monkeypatch, message  # noqa: F811
):
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind
    from app.factory.build.roles import RoleError
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    monkeypatch.setattr(
        grader_mod, "run_grader", lambda **kwargs: grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)
    )
    roles = _fake_pass_harness(monkeypatch)

    def broken_tester(ctx):
        raise RoleError(message)

    roles[BuildRole.TESTER] = broken_tester
    out = tmp_path / "build"
    runner = RoleRunner(smoke_blueprint, out, roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()
    assert not outcome.ok
    assert _writer_terminal(runner.ledger).kind is EventKind.GATE_PASSED
    assert BuildRole.WRITER in runner.ledger.completed_roles()
    assert runner.ledger.resume_point() is BuildRole.TESTER

    resumed: list = []
    roles[BuildRole.WRITER] = _recording_writer(resumed)
    roles[BuildRole.TESTER] = _fake_pass
    again = RoleRunner(smoke_blueprint, out, roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    result = again.run()
    assert result.ok, result.detail
    assert resumed == []


@pytest.mark.parametrize("source_value", [1, 2])
def test_a_resume_after_a_grader_stop_reads_the_runs_memory_and_the_fresh_grade_stands(
    smoke_blueprint, tmp_path, monkeypatch, source_value  # noqa: F811
):
    """The run registry holds the stopped run's open finding; the resume
    reads it (it is injected for the grader) AND the fresh CERTIFIED grade
    of the re-entered writer's tree stands on its own -- the stopped run's
    record is never this run's stabilization baseline."""
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.runner import RoleRunner
    from tests.factory.test_a_grader import _fake_pass, _fake_pass_harness
    from tests.factory.test_run_memory import _grade, _registry, _write_product

    brief = '{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}'
    bp = grader_mod._as_mapping(smoke_blueprint)
    cid = str(bp["capabilities"][0]["id"])
    out = tmp_path / "build"
    _write_product(out, bp, marker=f"return {{'value': {source_value}}}")
    item = f"function grade FAIL: {cid} -- why: observed failure"
    key = grader_mod._writer_finding_key("function", cid)
    refused = grader_mod.GraderVerdict(
        tier=grader_mod.NOT_CERTIFIED,
        items=(item,),
        writer_items=(item,),
        writer_keys=(key,),
        grade=_grade(bp, failing=(cid,)),
    )
    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    monkeypatch.setattr(grader_mod, "run_grader", lambda **kwargs: refused)
    roles = _fake_pass_harness(monkeypatch)
    roles[BuildRole.WRITER] = _fake_pass
    runner = RoleRunner(smoke_blueprint, out, roles=roles, brief=brief)
    assert not runner.run().ok
    records = _registry(out, bp).read()
    assert [r["finding_key"] for r in records] == [key]
    assert records[0]["status"] == "open"

    certified = grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED, grade=_grade(bp))
    graded: list = []
    monkeypatch.setattr(
        grader_mod, "run_grader", lambda **kw: graded.append(kw) or certified
    )
    again = RoleRunner(smoke_blueprint, out, roles=roles, brief=brief)
    result = again.run()
    assert result.ok, result.detail
    # The stopped run's record was read on the resume and handed to the
    # grader, yet the fresh grade passed on its first round.
    assert graded and cid in str(graded[0].get("run_memory") or "")
    assert len(graded) == 1

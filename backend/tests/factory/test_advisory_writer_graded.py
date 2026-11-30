"""G0: an advisory-only WRITER verdict is still graded.

A WRITER gate whose every failure is a check the brief never defined goes
advisory (decide(): no writer round, WRITER done). Before this change the
grader ran only on ``verdict.ok``, so such a build left WRITER ungraded. The
runner now computes the brief split once before the grader block and lets an
advisory-only WRITER verdict reach the same ``_writer_grader()`` call.

The runner itself runs: the real ``decide`` and the real brief split classify
the verdict; only the WRITER gate's first verdict and the grader's grading
(``run_grader``) are replaced. Every check id and message is invented.
"""

from __future__ import annotations

import pytest

from tests.factory.test_a_grader import _fake_pass, _fake_pass_harness, smoke_blueprint  # noqa: F401

BRIEF = '{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}'


def _run(smoke_blueprint, tmp_path, monkeypatch, gate_verdict, grade):  # noqa: F811
    """Run the runner with the WRITER gate's first verdict ``gate_verdict``
    and the grader returning ``grade``. Returns the runner, the outcome, the
    work list of every writer pass, and the number of writer passes made
    before each grader call."""
    from app.factory.build import grader as grader_mod
    from app.factory.build import runner as runner_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    writes: list = []
    graded_after: list = []

    def run_grader(**kwargs):
        graded_after.append(len(writes))
        return grade

    monkeypatch.setattr(grader_mod, "run_grader", run_grader)
    roles = _fake_pass_harness(monkeypatch)
    green = runner_mod.gate_for
    calls = {"writer": 0}

    def gate_for(role):
        gate = green(role)
        if BuildRole(role) is not BuildRole.WRITER:
            return gate

        def writer_gate(ctx):
            calls["writer"] += 1
            return gate_verdict if calls["writer"] == 1 else gate(ctx)

        return writer_gate

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)

    def writer(ctx):
        writes.append(tuple(str(i) for i in ctx.work_list))
        return _fake_pass(ctx)

    roles[BuildRole.WRITER] = writer
    runner = RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief=BRIEF)
    return runner, runner.run(), writes, graded_after


def _invented(check, finding):
    from app.factory.build.gates import GateResult

    return GateResult(
        ok=False,
        gate=check,
        reason="invented_failed",
        detail="a check no brief asked for",
        findings=[finding],
        payload={"check": check},
    )


def _advisory_notes(runner):
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind

    return [
        e
        for e in runner.ledger.events()
        if e.kind is EventKind.NOTE
        and e.role is BuildRole.WRITER
        and (e.payload or {}).get("gate_advisory")
    ]


@pytest.mark.parametrize(
    "check, finding",
    [
        ("zorblat_writer_check", "the factory's own idea of done"),
        ("plinket_writer_check", "a quux the brief never asked for"),
    ],
)
def test_writer_grader_runs_on_an_advisory_only_writer_verdict_and_certified_keeps_the_advisory(
    smoke_blueprint, tmp_path, monkeypatch, check, finding  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    certified = grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)
    runner, outcome, writes, graded_after = _run(
        smoke_blueprint, tmp_path, monkeypatch, _invented(check, finding), certified
    )

    assert outcome.ok, outcome.detail
    assert graded_after == [1], "the advisory-only WRITER pass was graded, once"
    assert len(writes) == 1, "no writer round on an advisory check"
    (note,) = _advisory_notes(runner)
    assert [a["check"] for a in note.payload["gate_advisory"]] == [check]
    assert note.payload["gate_advisory"][0]["findings"] == [finding]


@pytest.mark.parametrize(
    "check, row",
    [
        ("zorblat_writer_check", "function grade FAIL: frobnic_check"),
        ("plinket_writer_check", "function grade FAIL: vex_check"),
    ],
)
def test_writer_grader_not_certified_on_an_advisory_only_writer_verdict_opens_the_grader_round(
    smoke_blueprint, tmp_path, monkeypatch, check, row  # noqa: F811
):
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind

    verdict = grader_mod.GraderVerdict(tier=grader_mod.NOT_CERTIFIED, items=(row,), writer_items=(row,))
    runner, outcome, writes, graded_after = _run(
        smoke_blueprint, tmp_path, monkeypatch, _invented(check, "invented finding"), verdict
    )

    assert graded_after[0] == 1, "graded straight after the advisory-only first pass"
    assert len(writes) >= 2
    assert row in writes[1], "the grader's writer item is the second pass's work"
    first = next(
        e
        for e in runner.ledger.events()
        if e.kind is EventKind.REWORK and (e.payload or {}).get("gate") == grader_mod.GRADER_GATE
    )
    assert first.role is BuildRole.WRITER
    assert first.payload["round"] == 1
    assert first.payload["failure_names"] == [row]


@pytest.mark.parametrize(
    "check, outage",
    [
        ("zorblat_writer_check", "grader crashed: zorblat outage"),
        ("plinket_writer_check", "Layer 2 did not run: plinket refused"),
    ],
)
def test_writer_grader_error_on_an_advisory_only_writer_verdict_ends_the_run_owned_by_the_factory(
    smoke_blueprint, tmp_path, monkeypatch, check, outage  # noqa: F811
):
    from app.factory.build import grader as grader_mod
    from tests.factory.test_grader_error_owner_factory import _factory_notes

    verdict = grader_mod.GraderVerdict(tier=grader_mod.ERROR, items=(outage,))
    runner, outcome, writes, graded_after = _run(
        smoke_blueprint, tmp_path, monkeypatch, _invented(check, "invented finding"), verdict
    )

    assert not outcome.ok
    assert graded_after == [1]
    assert len(writes) == 1, "no writer round on a grader ERROR"
    (note,) = _factory_notes(runner.ledger)
    assert note.payload["writer_dispatched"] is False
    assert outcome.detail.startswith(
        f"GRADER: {grader_mod.ERROR} -- FACTORY_FAULT (no writer round): {outage}"
    )


@pytest.mark.parametrize(
    "extra_invented",
    [(), (("zorblat_writer_check", "the factory's own idea of done"),)],
)
@pytest.mark.parametrize(
    "defined_finding",
    ["quillfeather: answered ok over a failed block (F1)", "frobnic: persisted a row after a failed handler (F1)"],
)
def test_writer_grader_does_not_run_on_a_writer_verdict_carrying_a_brief_defined_failure(
    smoke_blueprint, tmp_path, monkeypatch, extra_invented, defined_finding  # noqa: F811
):
    """Must NOT fire: a WRITER verdict with any brief-defined failure (alone,
    or next to an invented one) is a writer round, never graded first."""
    from app.factory.build import brief_gates
    from app.factory.build import grader as grader_mod
    from app.factory.build.gates import GateResult

    checks = [brief_gates.WRITER_BEHAVIOUR_CHECK] + [c for c, _ in extra_invented]
    findings = [defined_finding] + [f for _, f in extra_invented]
    gate_verdict = GateResult(
        ok=False,
        gate=brief_gates.WRITER_BEHAVIOUR_CHECK,
        reason="writer_behaviour_failed",
        detail="writer behaviour failed",
        findings=findings,
        payload={"finding_checks": checks},
    )
    certified = grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)
    runner, outcome, writes, graded_after = _run(
        smoke_blueprint, tmp_path, monkeypatch, gate_verdict, certified
    )

    assert outcome.ok, outcome.detail
    assert graded_after == [2], "graded only after the writer's rework pass"
    assert any(defined_finding in entry for entry in writes[1])


@pytest.mark.parametrize(
    "check",
    ["zorblat_tester_check", "plinket_tester_check"],
)
def test_writer_grader_does_not_run_on_an_advisory_only_tester_verdict(
    smoke_blueprint, tmp_path, monkeypatch, check  # noqa: F811
):
    """Must NOT fire: the grader grades the WRITER's tree; an advisory-only
    TESTER verdict is not graded a second time."""
    from app.factory.build import grader as grader_mod
    from app.factory.build import runner as runner_mod
    from app.factory.build.authority import BuildRole

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    graded: list = []
    monkeypatch.setattr(
        grader_mod, "run_grader", lambda **kw: graded.append(1) or grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)
    )
    roles = _fake_pass_harness(monkeypatch)
    green = runner_mod.gate_for
    calls = {"tester": 0}

    def gate_for(role):
        gate = green(role)
        if BuildRole(role) is not BuildRole.TESTER:
            return gate

        def tester_gate(ctx):
            calls["tester"] += 1
            return _invented(check, "invented finding") if calls["tester"] == 1 else gate(ctx)

        return tester_gate

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)
    runner = runner_mod.RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief=BRIEF)
    outcome = runner.run()

    assert outcome.ok, outcome.detail
    assert graded == [1], "graded once, after the WRITER pass only"


@pytest.mark.parametrize(
    "check",
    ["zorblat_tester_check", "plinket_tester_check"],
)
def test_split_by_brief_is_never_called_on_an_ok_verdict_and_once_per_failed_tester_round(
    smoke_blueprint, tmp_path, monkeypatch, check  # noqa: F811
):
    """Must NOT fire: the brief split before the grader block is computed only
    for a failed verdict, and decide() reuses it. With the brief uncompilable,
    every split writes one "brief checks unavailable" note, so a passing
    WRITER adds none and a failed TESTER round adds exactly one."""
    from app.factory.build import brief_gates
    from app.factory.build import runner as runner_mod
    from app.factory.build.authority import BuildRole

    def uncompilable(*args, **kwargs):
        raise ValueError(f"no brief for {check}")

    monkeypatch.setattr(brief_gates, "brief_defined_checks", uncompilable)
    roles = _fake_pass_harness(monkeypatch)
    green = runner_mod.gate_for
    calls = {"tester": 0}

    def gate_for(role):
        gate = green(role)
        if BuildRole(role) is not BuildRole.TESTER:
            return gate

        def tester_gate(ctx):
            calls["tester"] += 1
            return _invented(check, "invented finding") if calls["tester"] == 1 else gate(ctx)

        return tester_gate

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)
    runner = runner_mod.RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief=BRIEF)
    outcome = runner.run()

    assert outcome.ok, outcome.detail
    unavailable = [
        e for e in runner.ledger.events() if (e.payload or {}).get("brief_checks_unavailable")
    ]
    assert [e.payload["brief_checks_unavailable"] for e in unavailable] == [f"ValueError: no brief for {check}"]


@pytest.mark.parametrize(
    "checks",
    [("zorblat_writer_check",), ("zorblat_writer_check", "plinket_writer_check")],
)
def test_split_by_brief_is_computed_once_per_failed_writer_verdict(
    smoke_blueprint, tmp_path, monkeypatch, checks  # noqa: F811
):
    """``RoleRunner._split_by_brief``: the grader block and decide() read the
    same split of one WRITER verdict, so an uncompilable brief is noted once
    per failed round -- and a new verdict in the next round is split anew."""
    from app.factory.build import brief_gates
    from app.factory.build import runner as runner_mod
    from app.factory.build.authority import BuildRole

    def uncompilable(*args, **kwargs):
        raise ValueError("no brief")

    monkeypatch.setattr(brief_gates, "brief_defined_checks", uncompilable)
    roles = _fake_pass_harness(monkeypatch)
    green = runner_mod.gate_for
    calls = {"writer": 0}

    def gate_for(role):
        gate = green(role)
        if BuildRole(role) is not BuildRole.WRITER:
            return gate

        def writer_gate(ctx):
            calls["writer"] += 1
            if calls["writer"] <= len(checks):
                return _invented(checks[calls["writer"] - 1], "invented finding")
            return gate(ctx)

        return writer_gate

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)
    runner = runner_mod.RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief=BRIEF)
    runner.run()

    unavailable = [
        e for e in runner.ledger.events() if (e.payload or {}).get("brief_checks_unavailable")
    ]
    assert len(unavailable) == len(checks)

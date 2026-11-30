"""G1: a grader ERROR (the grader could not grade) is the Factory's fault.

The run ends through FG-1's own record: one NOTE naming ``owner: FACTORY``
with ``writer_dispatched: False``, no writer round, and the outcome names the
tier the grader actually issued. A NOT_CERTIFIED verdict with writer rows
still hands them back (the rule must not fire there).

The runner's own grader branch runs on real ``GraderVerdict`` objects; only
the grader's grading (``run_grader``) is replaced. Every message is invented.
"""

from __future__ import annotations

import pytest

from tests.factory.test_a_grader import _fake_pass, _fake_pass_harness, smoke_blueprint  # noqa: F401

BRIEF = '{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}'


def _run(smoke_blueprint, tmp_path, monkeypatch, verdict):  # noqa: F811
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    monkeypatch.setattr(grader_mod, "run_grader", lambda **kwargs: verdict)
    roles = _fake_pass_harness(monkeypatch)
    writes: list = []

    def writer(ctx):
        writes.append(tuple(str(i) for i in ctx.work_list))
        return _fake_pass(ctx)

    roles[BuildRole.WRITER] = writer
    runner = RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief=BRIEF)
    return runner, runner.run(), writes


def _factory_notes(ledger):
    from app.factory.build import failure_owner
    from app.factory.build.grader import GRADER_GATE
    from app.factory.build.ledger import EventKind

    return [
        e
        for e in ledger.events()
        if e.kind is EventKind.NOTE
        and (e.payload or {}).get("grader_gate") == GRADER_GATE
        and (e.payload or {}).get("owner") == failure_owner.FACTORY
    ]


@pytest.mark.parametrize(
    "outage, ungraded",
    [
        ("grader crashed: zorblat outage", ()),
        ("Layer 2 did not run: plinket refused", ("layer 3 not run: quux toolchain missing",)),
    ],
)
def test_a_grader_error_ends_the_run_owned_by_the_factory(
    smoke_blueprint, tmp_path, monkeypatch, outage, ungraded  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    verdict = grader_mod.GraderVerdict(tier=grader_mod.ERROR, items=(outage,), ungraded=ungraded)
    runner, outcome, writes = _run(smoke_blueprint, tmp_path, monkeypatch, verdict)

    assert not outcome.ok
    assert len(writes) == 1  # no writer round was spent on the error
    notes = _factory_notes(runner.ledger)
    assert len(notes) == 1
    payload = notes[0].payload
    assert payload["grader_tier"] == grader_mod.ERROR
    assert payload["writer_dispatched"] is False
    assert payload["grader_ungraded"] == list(ungraded)
    # The outage itself is what is quoted, never only the unrun layers.
    assert outage in notes[0].detail
    assert notes[0].detail.startswith(f"GRADER: {grader_mod.ERROR} -- FACTORY_FAULT: ")
    assert outcome.detail.startswith(f"GRADER: {grader_mod.ERROR} -- FACTORY_FAULT (no writer round): {outage}")
    stop = [e for e in runner.ledger.events() if (e.payload or {}).get("gate") == grader_mod.GRADER_GATE]
    assert [e.payload["reason"] for e in stop] == ["grader_error"]


@pytest.mark.parametrize(
    "outage, row",
    [
        ("grader crashed: frobnic timeout", "function grade FAIL: zorblat_check"),
        ("grader crashed: vex outage", "function grade FAIL: plinket_check"),
    ],
)
def test_an_error_carrying_writer_rows_still_opens_no_writer_round(
    smoke_blueprint, tmp_path, monkeypatch, outage, row  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    verdict = grader_mod.GraderVerdict(tier=grader_mod.ERROR, items=(outage, row), writer_items=(row,))
    runner, outcome, writes = _run(smoke_blueprint, tmp_path, monkeypatch, verdict)

    assert not outcome.ok
    assert len(writes) == 1
    assert len(_factory_notes(runner.ledger)) == 1
    assert outcome.detail.startswith(f"GRADER: {grader_mod.ERROR} -- FACTORY_FAULT")


@pytest.mark.parametrize(
    "row",
    ["function grade FAIL: zorblat_check", "function grade FAIL: plinket_check"],
)
def test_not_certified_with_writer_rows_is_handed_back_not_owned_by_the_factory(
    smoke_blueprint, tmp_path, monkeypatch, row  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    verdict = grader_mod.GraderVerdict(tier=grader_mod.NOT_CERTIFIED, items=(row,), writer_items=(row,))
    runner, outcome, writes = _run(smoke_blueprint, tmp_path, monkeypatch, verdict)

    assert not outcome.ok
    assert _factory_notes(runner.ledger) == []
    assert len(writes) >= 2
    assert any(row in entry for entry in writes[1])
    assert "FACTORY_FAULT" not in outcome.detail


@pytest.mark.parametrize(
    "owed",
    [
        "FACTORY owes baked literals in zorblat/stamped.py: ['Qux']",
        "FACTORY owes baked literals in plinket/vendored.py: ['Vex']",
    ],
)
def test_a_factory_owed_verdict_keeps_its_own_tier_and_reason(
    smoke_blueprint, tmp_path, monkeypatch, owed  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    verdict = grader_mod.GraderVerdict(tier=grader_mod.NOT_CERTIFIED, items=(owed,), factory_owed=(owed,))
    runner, outcome, writes = _run(smoke_blueprint, tmp_path, monkeypatch, verdict)

    assert len(writes) == 1
    notes = _factory_notes(runner.ledger)
    assert [n.payload["grader_tier"] for n in notes] == [grader_mod.NOT_CERTIFIED]
    assert outcome.detail.startswith(f"GRADER: {grader_mod.NOT_CERTIFIED} -- FACTORY_FAULT (no writer round): {owed}")
    stop = [e for e in runner.ledger.events() if (e.payload or {}).get("gate") == grader_mod.GRADER_GATE]
    assert [e.payload["reason"] for e in stop] == ["grader_factory_fault"]

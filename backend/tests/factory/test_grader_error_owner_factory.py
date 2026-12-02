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
        "function ungraded: zorblat_total: no route answered",
        "UI step not run: plinket_count (blocked by sign_in)",
    ],
)
def test_a_verdict_with_only_ungraded_rows_keeps_its_own_tier_and_reason(
    smoke_blueprint, tmp_path, monkeypatch, owed  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    verdict = grader_mod.GraderVerdict(tier=grader_mod.NOT_CERTIFIED, items=(owed,), ungraded=(owed,))
    runner, outcome, writes = _run(smoke_blueprint, tmp_path, monkeypatch, verdict)

    assert len(writes) == 1
    notes = _factory_notes(runner.ledger)
    assert [n.payload["grader_tier"] for n in notes] == [grader_mod.NOT_CERTIFIED]
    assert outcome.detail.startswith(f"GRADER: {grader_mod.NOT_CERTIFIED} -- FACTORY_FAULT (no writer round): {owed}")
    stop = [e for e in runner.ledger.events() if (e.payload or {}).get("gate") == grader_mod.GRADER_GATE]
    assert [e.payload["reason"] for e in stop] == ["grader_factory_fault"]


@pytest.mark.parametrize(
    "items, ungraded, named",
    [
        # The grader's refusal shape: the refusal is the one item, the gaps
        # it left are the ungraded list. The fault names the gaps.
        (
            ("writer identity refused: zorblat-model",),
            ("function ungraded: plinket_count: no route answered", "writer identity refused: zorblat-model"),
            "function ungraded: plinket_count: no route answered; writer identity refused: zorblat-model",
        ),
        (
            ("writer identity refused: quux-model",),
            ("UI step not run: zorblat_board (blocked by sign_in)", "writer identity refused: quux-model"),
            "UI step not run: zorblat_board (blocked by sign_in); writer identity refused: quux-model",
        ),
        # Nothing ungraded: the fault falls back to the verdict's items.
        (("Layer 2 refused: plinket",), (), "Layer 2 refused: plinket"),
        (("Layer 2 refused: zorblat",), (), "Layer 2 refused: zorblat"),
    ],
)
def test_the_factory_fault_names_the_ungraded_rows_before_the_items(
    smoke_blueprint, tmp_path, monkeypatch, items, ungraded, named  # noqa: F811
):
    from app.factory.build import grader as grader_mod

    verdict = grader_mod.GraderVerdict(tier=grader_mod.NOT_CERTIFIED, items=items, ungraded=ungraded)
    runner, outcome, writes = _run(smoke_blueprint, tmp_path, monkeypatch, verdict)

    assert len(writes) == 1
    assert outcome.detail == f"GRADER: {grader_mod.NOT_CERTIFIED} -- FACTORY_FAULT (no writer round): {named}"
    (note,) = _factory_notes(runner.ledger)
    assert note.detail == f"GRADER: {grader_mod.NOT_CERTIFIED} -- FACTORY_FAULT: {named}"
    assert note.payload["grader_ungraded"] == list(ungraded)
    assert "factory_owed" not in note.payload

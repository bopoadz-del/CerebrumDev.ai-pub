"""Two different WRITER-gate failures are two failures, not one failure twice.

Live (cycle 4 smoke B, sess_f47605b0e22b4828, 55d91d62): round 1 of the WRITER
gate failed ``writer_contract`` with reason ``writer_authored_factory_file``;
the writer was reworked for that. Round 2 failed ``writer_contract`` with a
different reason, ``locked_block_loaded_elsewhere`` -- and the runner stopped
the build on SAME_FAILURE_TWICE, because a verdict that declares no
``finding_shape`` was keyed ``writer_contract:failed`` whatever its reason.
The writer never heard the second finding.

The key is check + finding shape; a gate's typed reason IS its finding shape
when it declares none (gates.GateResult already types each finding that way).

The capability ids and reasons below are made up for this file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.blueprint import load_blueprint
from app.factory.build import brief_gates, failure_owner
from app.factory.build import runner as runner_mod
from app.factory.build.authority import BuildRole
from app.factory.build.findings import Finding
from app.factory.build.gates import GateResult, _one_list
from app.factory.build.ledger import EventKind
from app.factory.build.roles import ROLE_IMPLEMENTATIONS
from app.factory.build.runner import REWORK_BUDGET, Outcome, RoleRunner, _failure_keys

ROOT = Path(__file__).resolve().parents[3]
SMOKE = ROOT / "blueprints/examples/runner_smoke.yaml"


def _verdict(reason: str, finding: str, **payload) -> GateResult:
    return GateResult(
        ok=False,
        gate=brief_gates.WRITER_CONTRACT_CHECK,
        reason=reason,
        detail=f"{reason}: {finding}",
        findings=[finding],
        payload=dict(payload),
    )


FIRST = _verdict("zorblat_first_reason", "quillfeather: the first thing wrong")
SECOND = _verdict("zorblat_second_reason", "quillfeather: a different thing wrong")


def test_two_reasons_of_one_check_are_two_keys():
    assert set(_failure_keys(FIRST)).isdisjoint(_failure_keys(SECOND))


def test_one_reason_twice_is_one_key():
    again = _verdict("zorblat_first_reason", "quillfeather: worded differently this round")
    assert _failure_keys(FIRST) == _failure_keys(again)


def test_a_declared_finding_shape_still_wins_over_the_reason():
    a = _verdict("zorblat_first_reason", "x", finding_shape="zorblat_shape")
    b = _verdict("zorblat_second_reason", "y", finding_shape="zorblat_shape")
    assert _failure_keys(a) == _failure_keys(b)


@pytest.fixture(autouse=True)
def _no_paid_calls(monkeypatch):
    monkeypatch.setenv("FACTORY_CODER_ENABLED", "0")


def _writer_gate_sequence(monkeypatch, verdicts):
    """The real gates, except the WRITER answers ``verdicts`` in order first."""
    real = runner_mod.gate_for
    queue = list(verdicts)

    def gate_for(role):
        gate = real(role)
        if BuildRole(role) is not BuildRole.WRITER:
            return gate

        def writer_gate(ctx):
            return queue.pop(0) if queue else gate(ctx)

        return writer_gate

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)


def _recording_writer(captured):
    real = ROLE_IMPLEMENTATIONS[BuildRole.WRITER]

    def writer(ctx):
        captured.append(tuple(ctx.work_list))
        return real(ctx)

    roles = dict(ROLE_IMPLEMENTATIONS)
    roles[BuildRole.WRITER] = writer
    return roles


def test_a_different_second_failure_gets_its_own_rework_round(tmp_path, stub_coder, monkeypatch):
    """Each DIFFERENT failure gets its own rework round, up to REWORK_BUDGET
    per gate; the failure after the last round stops with ITS finding named --
    never a SAME_FAILURE_TWICE that hides what the writer must hear next."""
    distinct = [FIRST, SECOND] + [
        _verdict(f"zorblat_extra_reason_{n}", f"quillfeather: extra thing wrong number {n}")
        for n in range(REWORK_BUDGET - 1)
    ]
    _writer_gate_sequence(monkeypatch, distinct)
    captured: list = []
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer(captured), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()

    assert "SAME_FAILURE_TWICE" not in (outcome.detail or ""), outcome.detail
    reworks = [e for e in runner.ledger.events() if e.kind is EventKind.REWORK]
    assert len(reworks) == REWORK_BUDGET, [e.detail for e in reworks]
    # Round 1 handed the writer the FIRST finding, round 2 the SECOND...
    assert any("the first thing wrong" in item for item in captured[1]), captured
    assert any("a different thing wrong" in item for item in captured[2]), captured
    # ...and the stop names the failure after the last round, so the next build hears it.
    last = distinct[-1].findings[0].split(": ", 1)[1]
    assert last in (outcome.detail or ""), outcome.detail
    assert outcome.outcome is Outcome.FAILED_BUDGET_SPENT


def test_the_same_failure_twice_still_stops(tmp_path, stub_coder, monkeypatch):
    again = _verdict("zorblat_first_reason", "quillfeather: the first thing wrong")
    _writer_gate_sequence(monkeypatch, [FIRST, again])
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer([]), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()

    assert not outcome.ok
    assert outcome.outcome is Outcome.FAILED_GATE
    assert "SAME_FAILURE_TWICE" in outcome.detail, outcome.detail


# ---- One verdict folded from several failing checks (gates._one_list) ----
#
# The fold's reason is only its first check's. Keying every check on it made
# two rounds with no failure in common "the same failure twice": round 1 a
# missing route for one capability plus a money literal, round 2 a missing
# route for ANOTHER capability plus a block loaded from the wrong path.


def _route(cap: str) -> GateResult:
    return GateResult(
        ok=False,
        gate="ui_end_to_end",
        reason="ui_not_wired_end_to_end",
        detail=f"ui_not_wired_end_to_end: the console calls /api/{cap} and no route answers it",
        findings=[
            Finding(
                f"the console calls /api/{cap} and no route answers it",
                gate="ui_end_to_end",
                check_id="ui_end_to_end",
                capability_id=cap,
                finding_shape="missing_route",
            )
        ],
    )


def _contract(reason: str, line: str) -> GateResult:
    return GateResult(
        ok=False,
        gate=brief_gates.WRITER_CONTRACT_CHECK,
        reason=reason,
        detail=f"{reason}: {line}",
        findings=[line],
    )


@pytest.mark.parametrize(
    "cap1, other1, cap2, other2",
    [
        ("zorb_quote", ("money_assumed", "app/a.py:3: 0.2"), "zorb_invoice", ("locked_block_loaded_elsewhere", "vendor/x")),
        ("quill_order", ("image_missing_runtime_path", "image missing vendor/"), "quill_ship", ("writer_formula_unresolved", "f1 unlabelled")),
    ],
)
def test_two_folded_rounds_with_nothing_in_common_share_no_key(cap1, other1, cap2, other2):
    first = _one_list([_route(cap1), _contract(*other1)])
    second = _one_list([_route(cap2), _contract(*other2)])

    assert first.reason == second.reason == "ui_not_wired_end_to_end"
    keys1, keys2 = _failure_keys(first), _failure_keys(second)
    assert failure_owner.repeated(keys1, keys2) == [], (keys1, keys2)
    # Each finding keyed on its own check and shape, the route on its capability.
    assert f"ui_end_to_end:missing_route:{cap1}" in keys1
    assert f"{brief_gates.WRITER_CONTRACT_CHECK}:{other1[0]}" in keys1
    assert f"{brief_gates.WRITER_CONTRACT_CHECK}:{other2[0]}" in keys2


@pytest.mark.parametrize(
    "cap1, cap2, other",
    [
        ("zorb_quote", "zorb_invoice", ("money_assumed", "app/a.py:3: 0.2")),
        ("quill_order", "quill_ship", ("image_missing_runtime_path", "image missing vendor/")),
    ],
)
def test_a_folded_check_that_fails_the_same_way_again_is_still_the_same_failure(cap1, cap2, other):
    """Must fire: the non-route failure repeats (worded differently), so it is
    the same failure twice even though the missing route moved."""
    first = _one_list([_route(cap1), _contract(other[0], other[1])])
    second = _one_list([_route(cap2), _contract(other[0], other[1] + " (again, reworded)")])

    assert failure_owner.repeated(_failure_keys(first), _failure_keys(second)) == [
        f"{brief_gates.WRITER_CONTRACT_CHECK}:{other[0]}"
    ]


@pytest.mark.parametrize("cap", ["zorb_quote", "quill_order"])
def test_one_failing_check_is_not_a_fold_and_keys_as_before(cap):
    """Must NOT fire: a single verdict (one failed check) keeps its old keys."""
    single = _route(cap)
    assert _one_list([single]) is single
    assert _failure_keys(single) == [f"ui_end_to_end:missing_route:{cap}"]
    plain = _contract("money_assumed", f"app/{cap}.py:3: 0.2")
    assert _failure_keys(plain) == [f"{brief_gates.WRITER_CONTRACT_CHECK}:money_assumed"]
    # A single verdict whose finding types its own shape still keys on the
    # verdict's shape, as it always did: only a fold keys per finding.
    own_shape = GateResult(
        ok=False,
        gate="ui_end_to_end",
        reason="ui_not_wired_end_to_end",
        detail="ui_not_wired_end_to_end: x",
        findings=[Finding(f"{cap} is not wired", gate="ui_end_to_end", check_id="ui_end_to_end", finding_shape=f"{cap}_kind")],
    )
    assert _failure_keys(own_shape) == ["ui_end_to_end:ui_not_wired_end_to_end"]


@pytest.mark.parametrize(
    "rounds",
    [
        [("zorb_quote", ("money_assumed", "app/a.py:3: 0.2")), ("zorb_invoice", ("locked_block_loaded_elsewhere", "vendor/x"))],
        [("quill_order", ("image_missing_runtime_path", "image missing vendor/")), ("quill_ship", ("writer_formula_unresolved", "f1"))],
    ],
)
def test_two_folded_rounds_with_nothing_in_common_each_get_a_rework_round(tmp_path, stub_coder, monkeypatch, rounds):
    verdicts = [_one_list([_route(cap), _contract(*other)]) for cap, other in rounds]
    _writer_gate_sequence(monkeypatch, verdicts)
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer([]), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()

    assert "SAME_FAILURE_TWICE" not in (outcome.detail or ""), outcome.detail
    reworks = [e for e in runner.ledger.events() if e.kind is EventKind.REWORK]
    assert len(reworks) == 2, [e.detail for e in reworks]
    assert outcome.ok, outcome.detail


def test_a_folded_failure_that_repeats_still_stops_the_runner(tmp_path, stub_coder, monkeypatch):
    for cap1, cap2, other in [("zorb_quote", "zorb_invoice", ("money_assumed", "app/a.py:3: 0.2")), ("quill_order", "quill_ship", ("image_missing_runtime_path", "image missing vendor/"))]:
        verdicts = [_one_list([_route(cap1), _contract(*other)]), _one_list([_route(cap2), _contract(*other)])]
        _writer_gate_sequence(monkeypatch, verdicts)
        runner = RoleRunner(load_blueprint(SMOKE), tmp_path / f"build_{cap1}", roles=_recording_writer([]), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
        outcome = runner.run()

        assert outcome.outcome is Outcome.FAILED_GATE, outcome.detail
        assert f"SAME_FAILURE_TWICE: {brief_gates.WRITER_CONTRACT_CHECK}:{other[0]}" in outcome.detail, outcome.detail

"""Two different WRITER-gate failures are two failures, not one failure twice.

Live (cycle 4 smoke B, sess_f47605b0e22b4828, 55d91d62): round 1 of the WRITER
gate failed ``writer_contract`` with reason ``writer_authored_factory_file``;
the writer was reworked for that. Round 2 failed ``writer_contract`` with a
different reason, ``locked_block_loaded_elsewhere`` -- and the runner stopped
the build on SAME_FAILURE_TWICE, because a verdict that declares no
``finding_shape`` was keyed ``writer_contract:failed`` whatever its reason.
The writer never heard the second finding.

The key is check + finding shape + the finding itself; a gate's typed reason
IS its finding shape when it declares none (gates.GateResult already types each
finding that way). Two findings of one check and one reason (another line,
another kind) are two failures; only the same finding handed back unchanged
is the same failure twice.

The capability ids and reasons below are made up for this file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.blueprint import load_blueprint
from app.factory.build import brief_gates
from app.factory.build import runner as runner_mod
from app.factory.build.authority import BuildRole
from app.factory.build.gates import GateResult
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


@pytest.mark.parametrize(
    "finding",
    ["quillfeather: the first thing wrong", "app/zorblat.py:7: a different finding of its own"],
)
def test_the_same_finding_twice_is_one_key(finding):
    a = _verdict("zorblat_first_reason", finding)
    b = _verdict("zorblat_first_reason", finding)
    assert _failure_keys(a) == _failure_keys(b)


@pytest.mark.parametrize(
    "first, second",
    [
        # the same rule found on ANOTHER line
        ("app/zorblat.py:12: the rule broken here", "app/zorblat.py:40: the rule broken here"),
        # another kind of halt under the same reason word
        ("quillfeather: a halt of one kind", "quillfeather: a halt of another kind"),
    ],
)
def test_two_findings_of_one_check_and_reason_are_two_keys(first, second):
    a = _verdict("zorblat_first_reason", first)
    b = _verdict("zorblat_first_reason", second)
    assert set(_failure_keys(a)).isdisjoint(_failure_keys(b))


@pytest.mark.parametrize("line_a, line_b", [(12, 40), (3, 4)])
def test_a_typed_finding_on_another_line_is_another_key(line_a, line_b):
    from app.factory.build.findings import Finding

    def at(line):
        typed = Finding("the rule broken", check_id=brief_gates.WRITER_CONTRACT_CHECK, file="app/zorblat.py", line=line)
        return _verdict("zorblat_first_reason", typed)

    assert set(_failure_keys(at(line_a))).isdisjoint(_failure_keys(at(line_b)))
    assert _failure_keys(at(line_a)) == _failure_keys(at(line_a))


@pytest.mark.parametrize("detail_a, detail_b", [("one thing", "another thing"), ("app/zorblat.py:3: y", "app/zorblat.py:4: y")])
def test_a_verdict_with_no_findings_keys_on_its_detail(detail_a, detail_b):
    a = GateResult(ok=False, gate=brief_gates.WRITER_CONTRACT_CHECK, reason="zorblat_r", detail=detail_a)
    b = GateResult(ok=False, gate=brief_gates.WRITER_CONTRACT_CHECK, reason="zorblat_r", detail=detail_b)
    assert set(_failure_keys(a)).isdisjoint(_failure_keys(b))
    assert _failure_keys(a) == _failure_keys(
        GateResult(ok=False, gate=brief_gates.WRITER_CONTRACT_CHECK, reason="zorblat_r", detail=detail_a)
    )


@pytest.mark.parametrize("reason", ["zorblat_no_output", "quillfeather_empty"])
def test_a_finding_that_is_only_its_reason_adds_nothing_to_the_key(reason):
    """The finding repeats its reason word and nothing else: the key stays
    ``check:reason``, the same string the key had before findings were in it."""
    check = brief_gates.WRITER_CONTRACT_CHECK
    assert _failure_keys(_verdict(reason, reason)) == [f"{check}:{reason}"]


@pytest.mark.parametrize("reason", ["zorblat_no_output", "quillfeather_empty"])
def test_a_finding_that_says_more_than_its_reason_keeps_its_own_key(reason):
    from app.factory.build.findings import Finding

    check = brief_gates.WRITER_CONTRACT_CHECK
    longer = f"{reason}: app/zorblat.py:3"
    assert _failure_keys(_verdict(reason, longer)) == [f"{check}:{reason}:{longer}"]
    # the same words at a file and line say where: not the bare reason
    typed = Finding(reason, check_id=check, file="app/zorblat.py", line=3)
    assert _failure_keys(_verdict(reason, typed)) == [f"{check}:{reason}:app/zorblat.py:3:{reason}"]


@pytest.mark.parametrize("finding", ["x", "app/zorblat.py:3: y"])
def test_a_declared_finding_shape_still_wins_over_the_reason(finding):
    a = _verdict("zorblat_first_reason", finding, finding_shape="zorblat_shape")
    b = _verdict("zorblat_second_reason", finding, finding_shape="zorblat_shape")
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


# --- several failing checks of one pass: each part keyed on its own ----------


def _parts(*verdicts: GateResult) -> GateResult:
    from app.factory.build.gates import _together

    return _together(list(verdicts), [])


def _first_rework_keys(runner):
    reworks = [e for e in runner.ledger.events() if e.kind is EventKind.REWORK]
    return list((reworks[0].payload or {}).get("failure_names") or [])


@pytest.mark.parametrize(
    "a, b",
    [
        (_verdict("zorblat_money_reason", "m"), _verdict("zorblat_image_reason", "i")),
        (_verdict("zorblat_ui_reason", "u", finding_shape="zorblat_ui_shape"), _verdict("zorblat_block_reason", "b")),
    ],
)
def test_a_round_with_several_failures_keys_each_part(tmp_path, stub_coder, monkeypatch, a, b):
    """The REWORK round is opened for every part's own key -- never the
    first part's reason stamped on every check."""
    _writer_gate_sequence(monkeypatch, [_parts(a, b)])
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer([]), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    runner.run()

    assert _first_rework_keys(runner) == sorted(set(_failure_keys(a)) | set(_failure_keys(b)))


@pytest.mark.parametrize("second", ["zorblat_image_reason", "zorblat_route_reason"])
def test_two_rounds_with_no_failure_in_common_are_not_the_same_failure(tmp_path, stub_coder, monkeypatch, second):
    r1 = _parts(_verdict("zorblat_money_reason", "m1"), _verdict("zorblat_ui_reason", "u1"))
    r2 = _parts(_verdict(second, "i2"), _verdict("zorblat_block_reason", "b2"))
    _writer_gate_sequence(monkeypatch, [r1, r2])
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer([]), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()

    assert "SAME_FAILURE_TWICE" not in (outcome.detail or ""), outcome.detail
    reworks = [e for e in runner.ledger.events() if e.kind is EventKind.REWORK]
    assert len(reworks) >= 2, [e.detail for e in reworks]


@pytest.mark.parametrize("repeat_first", [True, False])
def test_one_part_repeating_is_the_same_failure_twice(tmp_path, stub_coder, monkeypatch, repeat_first):
    money = _verdict("zorblat_money_reason", "m1")
    r1 = _parts(money, _verdict("zorblat_ui_reason", "u1"))
    again = _verdict("zorblat_money_reason", "m1")
    fresh = _verdict("zorblat_image_reason", "i2")
    r2 = _parts(again, fresh) if repeat_first else _parts(fresh, again)
    _writer_gate_sequence(monkeypatch, [r1, r2])
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer([]), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()

    assert outcome.outcome is Outcome.FAILED_GATE
    assert "SAME_FAILURE_TWICE" in outcome.detail, outcome.detail
    assert "zorblat_money_reason" in outcome.detail, outcome.detail


@pytest.mark.parametrize("lines", [(12, 40, 77), (5, 6, 7)])
def test_another_finding_of_the_same_check_and_reason_uses_a_round(tmp_path, stub_coder, monkeypatch, lines):
    """One check, one reason word, a different finding each round: every
    round is spent (REWORK_BUDGET), never a SAME_FAILURE_TWICE after one."""
    rounds = [
        _verdict("zorblat_money_reason", f"app/zorblat.py:{n}: a value scaled by a literal")
        for n in lines + (lines[-1] + 1,)
    ]
    _writer_gate_sequence(monkeypatch, rounds)
    captured: list = []
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=_recording_writer(captured), brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()

    assert "SAME_FAILURE_TWICE" not in (outcome.detail or ""), outcome.detail
    reworks = [e for e in runner.ledger.events() if e.kind is EventKind.REWORK]
    assert len(reworks) == REWORK_BUDGET, [e.detail for e in reworks]
    assert outcome.outcome is Outcome.FAILED_BUDGET_SPENT
    assert any(f"app/zorblat.py:{lines[1]}" in item for item in captured[2]), captured

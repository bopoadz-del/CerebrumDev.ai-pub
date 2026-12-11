"""record_round_fails: one gate round's typed findings -> fails of agent items."""

from __future__ import annotations

import pytest

import app.factory.build.task_fails as task_fails
from app.factory.build.findings import Finding
from app.factory.build.ledger import BuildLedger, EventKind


def _ledger(tmp_path):
    return BuildLedger(tmp_path / "build_ledger.jsonl")


def _f(cap, check, text="red"):
    return Finding(text, gate="g", check_id=check, capability_id=cap)


KEY = dict(build_id="b1", plan_version="p1")


def _round(ledger, n, findings, dispatched):
    return task_fails.record_round_fails(
        ledger, round_no=n, findings=findings, dispatched=dispatched, **KEY
    )


def _fails(ledger):
    return [e for e in ledger.events() if e.kind is EventKind.TASK_FAILED]


@pytest.mark.parametrize("taken,kept", [("item-a", "item-b"), ("item-b", "item-a")])
def test_two_items_one_taken_over_one_passes_on_feedback(tmp_path, taken, kept):
    led = _ledger(tmp_path)
    agents = {taken: f"coder:{taken}", kept: f"coder:{kept}"}
    assert _round(led, 1, [_f(taken, "c1"), _f(kept, "c2")], agents) == {
        taken: task_fails.STATE_FAILED_ONCE,
        kept: task_fails.STATE_FAILED_ONCE,
    }
    # Round 2: only one item is red again; the other passed on its feedback.
    assert _round(led, 2, [_f(taken, "c1")], agents) == {taken: task_fails.STATE_TAKEN_OVER}
    ids, take_overs = task_fails.split_dispatchable(led, work_item_ids=[taken, kept], **KEY)
    assert ids == [kept]
    assert [t.work_item_id for t in take_overs] == [taken]
    assert take_overs[0].agent_name == f"coder:{taken}"
    with pytest.raises(task_fails.TaskRefused):
        task_fails.assert_dispatchable(led, work_item_id=taken, **KEY)
    task_fails.assert_dispatchable(led, work_item_id=kept, **KEY)


@pytest.mark.parametrize(
    "checks,joined", [(["c2", "c1", "c2"], "c1,c2"), (["probe-z", "boot", "http"], "boot,http,probe-z")]
)
def test_many_checks_on_one_item_in_one_round_are_one_fail(tmp_path, checks, joined):
    led = _ledger(tmp_path)
    agents = {"item-a": "coder:item-a"}
    states = _round(led, 1, [_f("item-a", c) for c in checks], agents)
    assert states == {"item-a": task_fails.STATE_FAILED_ONCE}
    fails = _fails(led)
    assert len(fails) == 1
    assert fails[0].payload["check"] == joined


@pytest.mark.parametrize("first,replay", [(["c1", "c2"], ["c2", "c1"]), (["a", "b", "c"], ["c", "a", "b", "a"])])
def test_replayed_round_counts_once_in_any_finding_order(tmp_path, first, replay):
    led = _ledger(tmp_path)
    agents = {"item-a": "coder:item-a"}
    _round(led, 1, [_f("item-a", c) for c in first], agents)
    assert _round(led, 1, [_f("item-a", c) for c in replay], agents) == {
        "item-a": task_fails.STATE_FAILED_ONCE
    }
    assert len(_fails(led)) == 1


@pytest.mark.parametrize(
    "finding",
    [
        Finding("infra down", gate="g", check_id="c1", capability_id=None),
        Finding("not dispatched", gate="g", check_id="c1", capability_id="item-z"),
        "an untyped line",
    ],
)
def test_finding_that_names_no_dispatched_item_is_nobodys_fail(tmp_path, finding):
    led = _ledger(tmp_path)
    assert _round(led, 1, [finding], {"item-a": "coder:item-a"}) == {}
    assert _fails(led) == []


@pytest.mark.parametrize("dispatched", [{}, {"item-b": "coder:item-b"}])
def test_item_the_writer_kept_is_not_an_agent_fail(tmp_path, dispatched):
    led = _ledger(tmp_path)
    assert _round(led, 1, [_f("item-a", "c1")], dispatched) == {}
    assert _round(led, 2, [_f("item-a", "c1")], dispatched) == {}
    assert task_fails.state_of(led, work_item_id="item-a", **KEY) == task_fails.STATE_OPEN


@pytest.mark.parametrize("check,gate", [("", ""), ("  ", "")])
def test_finding_with_no_check_is_refused_and_nothing_written(tmp_path, check, gate):
    # A round with one malformed finding is refused whole: the valid sibling
    # finding (on an item sorted first) is not recorded either.
    led = _ledger(tmp_path)
    good = _f("item-a", "c1")
    bad = Finding("red", gate=gate, check_id=check, capability_id="item-b")
    with pytest.raises(ValueError):
        _round(led, 1, [good, bad], {"item-a": "coder:item-a", "item-b": "coder:item-b"})
    assert _fails(led) == []


@pytest.mark.parametrize("gate", ["boot", "http-probe"])
def test_check_is_the_findings_own_check_id_filled_from_its_gate(tmp_path, gate):
    led = _ledger(tmp_path)
    f = Finding("red", gate=gate, check_id="", capability_id="item-a")
    _round(led, 1, [f], {"item-a": "coder:item-a"})
    assert _fails(led)[0].payload["check"] == gate

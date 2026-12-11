"""The Writer's two-fails referee: app.factory.build.task_fails.

Each test drives the real ledger on disk (no stand-in) with two different
work items or keys, and the negative case of the thing it is about.
"""

from __future__ import annotations

import pytest

import app.factory.build.task_fails as task_fails
from app.factory.build.ledger import BuildLedger, EventKind


def _ledger(tmp_path):
    return BuildLedger(tmp_path / "build_ledger.jsonl")


def _fail(ledger, item, round_no, *, check="probe-1", agent="agent-a", plan="v1", build="b1"):
    return task_fails.record_fail(
        ledger,
        build_id=build,
        plan_version=plan,
        work_item_id=item,
        agent_name=agent,
        round_no=round_no,
        check=check,
        reason=f"{check} red in round {round_no}",
    )


def _key(item, plan="v1", build="b1"):
    return {"build_id": build, "plan_version": plan, "work_item_id": item}


def test_record_fail_two_fails_take_over_one_fail_stays_with_the_agent(tmp_path):
    ledger = _ledger(tmp_path)
    # Item A fails twice -> taken over; item B fails once, then passes on feedback.
    assert _fail(ledger, "item-a", 1) == task_fails.STATE_FAILED_ONCE
    assert _fail(ledger, "item-b", 1) == task_fails.STATE_FAILED_ONCE
    assert _fail(ledger, "item-a", 2) == task_fails.STATE_TAKEN_OVER

    assert task_fails.state_of(ledger, **_key("item-a")) == task_fails.STATE_TAKEN_OVER
    assert task_fails.state_of(ledger, **_key("item-b")) == task_fails.STATE_FAILED_ONCE
    assert task_fails.state_of(ledger, **_key("item-c")) == task_fails.STATE_OPEN

    kinds = [e.kind for e in ledger.events()]
    assert kinds.count(EventKind.TASK_FAILED) == 3
    taken = [e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]
    assert len(taken) == 1
    assert taken[0].payload["work_item_id"] == "item-a"
    assert [f["fail_no"] for f in taken[0].payload["fails"]] == [1, 2]


def test_split_dispatchable_refuses_only_the_twice_failed_item(tmp_path):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1)
    _fail(ledger, "item-a", 2, agent="agent-b")
    _fail(ledger, "item-b", 1)

    ids, take_overs = task_fails.split_dispatchable(
        ledger, build_id="b1", plan_version="v1", work_item_ids=["item-a", "item-b", "item-c", "item-b"]
    )
    assert ids == ["item-b", "item-c"]
    assert [t.work_item_id for t in take_overs] == ["item-a"]
    t = take_overs[0]
    # The agent named is the one that failed second; the count is not keyed on it.
    assert t.agent_name == "agent-b"
    assert t.plan_version == "v1"
    assert [(f.fail_no, f.check) for f in t.fails] == [(1, "probe-1"), (2, "probe-1")]
    assert t.fails[0].ledger_seq < t.fails[1].ledger_seq
    assert t.to_json()["fails"][1]["reason"] == "probe-1 red in round 2"


def test_assert_dispatchable_third_dispatch_refused(tmp_path):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1)
    task_fails.assert_dispatchable(ledger, **_key("item-a"))  # one fail: allowed
    _fail(ledger, "item-a", 2)
    with pytest.raises(task_fails.TaskRefused) as info:
        task_fails.assert_dispatchable(ledger, **_key("item-a"))
    assert info.value.take_over.work_item_id == "item-a"
    # A different item, and the same item under another plan version, stay open.
    task_fails.assert_dispatchable(ledger, **_key("item-b"))
    task_fails.assert_dispatchable(ledger, **_key("item-a", plan="v2"))


def test_count_is_not_reset_by_changing_the_agent(tmp_path):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1, agent="agent-a")
    assert _fail(ledger, "item-a", 2, agent="agent-z") == task_fails.STATE_TAKEN_OVER
    assert task_fails.fail_count(ledger, **_key("item-a")) == 2


def test_count_is_keyed_on_build_and_plan_version(tmp_path):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1, build="b1")
    _fail(ledger, "item-a", 2, build="b2")
    _fail(ledger, "item-a", 3, plan="v2")
    assert task_fails.fail_count(ledger, **_key("item-a")) == 1
    assert task_fails.fail_count(ledger, **_key("item-a", build="b2")) == 1
    assert task_fails.fail_count(ledger, **_key("item-a", plan="v2")) == 1
    assert not [e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]


def test_record_fail_replayed_verdict_counts_once(tmp_path):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1, check="probe-1")
    _fail(ledger, "item-a", 1, check="probe-1")
    assert task_fails.fail_count(ledger, **_key("item-a")) == 1
    # Same round, a different check, is a second fact.
    _fail(ledger, "item-a", 1, check="probe-2")
    assert task_fails.fail_count(ledger, **_key("item-a")) == 2


def test_writers_own_fail_after_take_over_is_recorded_as_failed(tmp_path):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1)
    _fail(ledger, "item-a", 2)
    assert _fail(ledger, "item-a", 3, agent="writer") == task_fails.STATE_FAILED
    last = [e for e in ledger.events() if e.kind is EventKind.TASK_FAILED][-1]
    assert last.payload["by"] == "writer"
    first = [e for e in ledger.events() if e.kind is EventKind.TASK_FAILED][0]
    assert first.payload["by"] == "agent"
    # The take-over fact keeps the two agent fails only.
    t = task_fails.take_over_of(ledger, **_key("item-a"))
    assert [f.fail_no for f in t.fails] == [1, 2]
    assert len([e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]) == 1


def test_count_survives_a_fresh_ledger_reader(tmp_path):
    _fail(_ledger(tmp_path), "item-a", 1)
    _fail(_ledger(tmp_path), "item-a", 2)
    assert task_fails.state_of(_ledger(tmp_path), **_key("item-a")) == task_fails.STATE_TAKEN_OVER


@pytest.mark.parametrize(
    "field,value",
    [
        ("build_id", ""),
        ("plan_version", "  "),
        ("work_item_id", None),
        ("agent_name", ""),
        ("check", " "),
        ("round_no", 0),
        ("round_no", -1),
        ("round_no", True),
        ("round_no", "2"),
    ],
)
def test_record_fail_refuses_a_fact_with_a_missing_part(tmp_path, field, value):
    ledger = _ledger(tmp_path)
    kwargs = dict(
        build_id="b1",
        plan_version="v1",
        work_item_id="item-a",
        agent_name="agent-a",
        round_no=1,
        check="probe-1",
        reason="red",
    )
    kwargs[field] = value
    with pytest.raises(ValueError):
        task_fails.record_fail(ledger, **kwargs)
    assert not ledger.exists() or not ledger.events()


def test_take_overs_json_shape(tmp_path):
    ledger = _ledger(tmp_path)
    assert task_fails.take_overs_json([]) == []
    _fail(ledger, "item-a", 1)
    _fail(ledger, "item-a", 2)
    _, take_overs = task_fails.split_dispatchable(
        ledger, build_id="b1", plan_version="v1", work_item_ids=["item-a"]
    )
    (row,) = task_fails.take_overs_json(take_overs)
    assert set(row) == {"work_item_id", "agent_name", "plan_version", "fails"}
    assert set(row["fails"][0]) == {"fail_no", "check", "reason", "ledger_seq"}

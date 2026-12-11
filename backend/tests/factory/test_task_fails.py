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


@pytest.mark.parametrize("taken,kept,fresh", [("item-a", "item-b", "item-c"), ("item-c", "item-a", "item-b")])
def test_record_fail_two_fails_take_over_one_fail_stays_with_the_agent(tmp_path, taken, kept, fresh):
    ledger = _ledger(tmp_path)
    # One item fails twice -> taken over; another fails once, then passes on feedback.
    assert _fail(ledger, taken, 1) == task_fails.STATE_FAILED_ONCE
    assert _fail(ledger, kept, 1) == task_fails.STATE_FAILED_ONCE
    assert _fail(ledger, taken, 2) == task_fails.STATE_TAKEN_OVER

    assert task_fails.state_of(ledger, **_key(taken)) == task_fails.STATE_TAKEN_OVER
    assert task_fails.state_of(ledger, **_key(kept)) == task_fails.STATE_FAILED_ONCE
    assert task_fails.state_of(ledger, **_key(fresh)) == task_fails.STATE_OPEN

    kinds = [e.kind for e in ledger.events()]
    assert kinds.count(EventKind.TASK_FAILED) == 3
    taken_events = [e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]
    assert len(taken_events) == 1
    assert taken_events[0].payload["work_item_id"] == taken
    assert [f["fail_no"] for f in taken_events[0].payload["fails"]] == [1, 2]


@pytest.mark.parametrize(
    "taken,kept,fresh,second_agent",
    [("item-a", "item-b", "item-c", "agent-b"), ("item-c", "item-a", "item-b", "coder:item-c")],
)
def test_split_dispatchable_refuses_only_the_twice_failed_item(tmp_path, taken, kept, fresh, second_agent):
    ledger = _ledger(tmp_path)
    _fail(ledger, taken, 1)
    _fail(ledger, taken, 2, agent=second_agent)
    _fail(ledger, kept, 1)

    ids, take_overs = task_fails.split_dispatchable(
        ledger, build_id="b1", plan_version="v1", work_item_ids=[taken, kept, fresh, kept]
    )
    assert ids == [kept, fresh]
    assert [t.work_item_id for t in take_overs] == [taken]
    t = take_overs[0]
    # The agent named is the one that failed second; the count is not keyed on it.
    assert t.agent_name == second_agent
    assert t.plan_version == "v1"
    assert [(f.fail_no, f.check) for f in t.fails] == [(1, "probe-1"), (2, "probe-1")]
    assert t.fails[0].ledger_seq < t.fails[1].ledger_seq
    assert t.to_json()["fails"][1]["reason"] == "probe-1 red in round 2"


@pytest.mark.parametrize("item,other,other_plan", [("item-a", "item-b", "v2"), ("item-b", "item-a", "v9")])
def test_assert_dispatchable_third_dispatch_refused(tmp_path, item, other, other_plan):
    ledger = _ledger(tmp_path)
    _fail(ledger, item, 1)
    task_fails.assert_dispatchable(ledger, **_key(item))  # one fail: allowed
    _fail(ledger, item, 2)
    with pytest.raises(task_fails.TaskRefused) as info:
        task_fails.assert_dispatchable(ledger, **_key(item))
    assert info.value.take_over.work_item_id == item
    # A different item, and the same item under another plan version, stay open.
    task_fails.assert_dispatchable(ledger, **_key(other))
    task_fails.assert_dispatchable(ledger, **_key(item, plan=other_plan))


@pytest.mark.parametrize("first_agent,second_agent", [("agent-a", "agent-z"), ("coder:item-a", "coder:retry")])
def test_count_is_not_reset_by_changing_the_agent(tmp_path, first_agent, second_agent):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1, agent=first_agent)
    assert _fail(ledger, "item-a", 2, agent=second_agent) == task_fails.STATE_TAKEN_OVER
    assert task_fails.fail_count(ledger, **_key("item-a")) == 2


@pytest.mark.parametrize("part,other", [("build", "b2"), ("plan", "v2")])
def test_count_is_keyed_on_build_and_plan_version(tmp_path, part, other):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1)
    # The second fail differs only in one part of the key: it is another item's count.
    _fail(ledger, "item-a", 2, **{part: other})
    assert task_fails.fail_count(ledger, **_key("item-a")) == 1
    assert task_fails.fail_count(ledger, **_key("item-a", **{part: other})) == 1
    assert not [e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]


@pytest.mark.parametrize("check,other_check", [("probe-1", "probe-2"), ("boot", "http-get")])
def test_record_fail_replayed_verdict_counts_once(tmp_path, check, other_check):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1, check=check)
    _fail(ledger, "item-a", 1, check=check)
    assert task_fails.fail_count(ledger, **_key("item-a")) == 1
    # Same round naming another check is the same round's fail, not a second one.
    _fail(ledger, "item-a", 1, check=other_check)
    assert task_fails.fail_count(ledger, **_key("item-a")) == 1
    assert not [e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]
    # The next round is the second fail.
    _fail(ledger, "item-a", 2, check=other_check)
    assert task_fails.fail_count(ledger, **_key("item-a")) == 2


@pytest.mark.parametrize(
    "full,subset", [(("boot", "probe-1", "probe-2"), ("probe-2",)), (("a", "b"), ("a",))]
)
def test_record_round_fails_replay_with_fewer_checks_is_not_a_second_fail(
    tmp_path, full, subset
):
    # #376 grade note: a round replayed with only some of its checks once
    # counted as a second fail, because the joined check string differed.
    from types import SimpleNamespace

    ledger = _ledger(tmp_path)

    def _round(checks):
        return task_fails.record_round_fails(
            ledger,
            build_id="b1",
            plan_version="v1",
            round_no=1,
            findings=[SimpleNamespace(capability_id="item-a", check_id=c) for c in checks],
            dispatched={"item-a": "agent-a"},
        )

    assert _round(full) == {"item-a": task_fails.STATE_FAILED_ONCE}
    assert _round(subset) == {"item-a": task_fails.STATE_FAILED_ONCE}
    assert task_fails.fail_count(ledger, **_key("item-a")) == 1


@pytest.mark.parametrize("round_no", [2, 3])
def test_take_over_unwritten_is_its_own_fact_in_a_round(tmp_path, round_no):
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1)
    _fail(ledger, "item-a", round_no)
    assert task_fails.fail_count(ledger, **_key("item-a")) == 2
    # The Writer's own fail in the same round is recorded, never swallowed.
    _fail(ledger, "item-a", round_no, check=task_fails.TAKE_OVER_UNWRITTEN)
    assert task_fails.fail_count(ledger, **_key("item-a")) == 3
    assert task_fails.state_of(ledger, **_key("item-a")) == task_fails.STATE_FAILED
    _fail(ledger, "item-a", round_no, check=task_fails.TAKE_OVER_UNWRITTEN)
    assert task_fails.fail_count(ledger, **_key("item-a")) == 3


@pytest.mark.parametrize("third_label", ["writer", "agent-a"])
def test_writers_own_fail_after_take_over_is_recorded_as_failed(tmp_path, third_label):
    # "by" comes from the fail number, never from the label handed in.
    ledger = _ledger(tmp_path)
    _fail(ledger, "item-a", 1)
    _fail(ledger, "item-a", 2)
    assert _fail(ledger, "item-a", 3, agent=third_label) == task_fails.STATE_FAILED
    # The two fails up to the take-over are the agent's; only the third is the Writer's.
    by = [e.payload["by"] for e in ledger.events() if e.kind is EventKind.TASK_FAILED]
    assert by == ["agent", "agent", "writer"]
    # The take-over fact keeps the two agent fails only.
    t = task_fails.take_over_of(ledger, **_key("item-a"))
    assert [f.fail_no for f in t.fails] == [1, 2]
    assert len([e for e in ledger.events() if e.kind is EventKind.TASK_TAKEN_OVER]) == 1


@pytest.mark.parametrize("item,rounds", [("item-a", (1, 2)), ("item-b", (3, 7))])
def test_count_survives_a_fresh_ledger_reader(tmp_path, item, rounds):
    _fail(_ledger(tmp_path), item, rounds[0])
    assert task_fails.state_of(_ledger(tmp_path), **_key(item)) == task_fails.STATE_FAILED_ONCE
    _fail(_ledger(tmp_path), item, rounds[1])
    assert task_fails.state_of(_ledger(tmp_path), **_key(item)) == task_fails.STATE_TAKEN_OVER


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


@pytest.mark.parametrize("taken", [["item-a"], ["item-a", "item-b"]])
def test_take_overs_json_shape(tmp_path, taken):
    ledger = _ledger(tmp_path)
    assert task_fails.take_overs_json([]) == []
    for item in taken:
        _fail(ledger, item, 1)
        _fail(ledger, item, 2)
    _, take_overs = task_fails.split_dispatchable(
        ledger, build_id="b1", plan_version="v1", work_item_ids=[*taken, "item-open"]
    )
    rows = task_fails.take_overs_json(take_overs)
    assert [r["work_item_id"] for r in rows] == taken
    for row in rows:
        assert set(row) == {"work_item_id", "agent_name", "plan_version", "fails"}
        assert set(row["fails"][0]) == {"fail_no", "check", "reason", "ledger_seq"}

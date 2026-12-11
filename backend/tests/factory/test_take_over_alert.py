"""The two-fails alert reaches the Writer only through the brief compiler.

The take-over facts are made by the real referee (``task_fails``) on a real
ledger on disk; the compiler only renders them. Every test runs on two inputs.
"""

from __future__ import annotations

import pytest

import app.factory.build.brief_compiler as brief_compiler
import app.factory.build.task_fails as task_fails
from app.factory.build.ledger import BuildLedger

OWNER_LINE = (
    "[SYSTEM ALERT: Sub-agent {} has failed twice. "
    "Take over and write this code yourself. Do not delegate again.]"
)


def _take_overs(tmp_path, fails):
    """Record ``fails`` = [(work_item_id, agent_name, round_no)] and split."""
    ledger = BuildLedger(tmp_path / "build_ledger.jsonl")
    items = []
    for work_item_id, agent_name, round_no in fails:
        task_fails.record_fail(
            ledger,
            build_id="b1",
            plan_version="v1",
            work_item_id=work_item_id,
            agent_name=agent_name,
            round_no=round_no,
            check="probe-1",
            reason=f"red in round {round_no}",
        )
        if work_item_id not in items:
            items.append(work_item_id)
    _, take_overs = task_fails.split_dispatchable(
        ledger, build_id="b1", plan_version="v1", work_item_ids=items
    )
    return take_overs


@pytest.mark.parametrize(
    "agent_name,work_item_id",
    [("coder:item-1", "item-1"), ("agent-b", "item-7")],
)
def test_second_fail_renders_the_owners_line_word_for_word(tmp_path, agent_name, work_item_id):
    take_overs = _take_overs(
        tmp_path, [(work_item_id, agent_name, 1), (work_item_id, agent_name, 2)]
    )
    text = brief_compiler.render_take_over_alerts(take_overs)
    assert text.splitlines() == [OWNER_LINE.format(agent_name), f"Work item: {work_item_id}."]


@pytest.mark.parametrize(
    "first,second",
    [(("agent-a", "item-a"), ("agent-b", "item-b")), (("coder:x", "x"), ("coder:y", "y"))],
)
def test_two_take_overs_render_two_alerts_in_order(tmp_path, first, second):
    (a_agent, a_item), (b_agent, b_item) = first, second
    take_overs = _take_overs(
        tmp_path,
        [(a_item, a_agent, 1), (b_item, b_agent, 1), (a_item, a_agent, 2), (b_item, b_agent, 2)],
    )
    text = brief_compiler.render_take_over_alerts(take_overs)
    assert text.split("\n\n") == [
        OWNER_LINE.format(a_agent) + f"\nWork item: {a_item}.",
        OWNER_LINE.format(b_agent) + f"\nWork item: {b_item}.",
    ]


@pytest.mark.parametrize(
    "fails",
    [[], [("item-a", "agent-a", 1), ("item-b", "agent-b", 1)]],
)
def test_no_take_over_carries_no_alert(tmp_path, fails):
    take_overs = _take_overs(tmp_path, fails)
    assert take_overs == []
    assert brief_compiler.render_take_over_alerts(take_overs) == ""


@pytest.mark.parametrize(
    "agent_name,work_item_id",
    [("", "item-a"), ("   ", "item-b"), ("agent-a", "  ")],
)
def test_a_fact_without_a_name_or_item_is_refused(agent_name, work_item_id):
    bad = task_fails.TakeOver(work_item_id=work_item_id, agent_name=agent_name, plan_version="v1")
    with pytest.raises(ValueError):
        brief_compiler.render_take_over_alerts([bad])

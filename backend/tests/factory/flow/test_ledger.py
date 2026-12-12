"""The flow's step ledger: append, then read back."""

from __future__ import annotations

import pytest

from app.factory.flow.ledger import LEDGER_RELPATH, Ledger, LedgerError, StepEvent


@pytest.mark.parametrize(
    "events",
    [
        [(2, StepEvent.started, ""), (2, StepEvent.done, "docs/ARCHITECT_ORDER.json")],
        [(3, StepEvent.started, ""), (3, StepEvent.refused, "OrderError: x")],
    ],
)
def test_events_read_back_in_order(tmp_path, events):
    ledger = Ledger(tmp_path, clock=lambda: 5.0)
    for step, event, detail in events:
        ledger.append(step, event, detail)
    got = [(r["step"], r["event"], r["detail"], r["at"]) for r in ledger.read()]
    assert got == [(s, e.value, d, 5.0) for s, e, d in events]


@pytest.mark.parametrize("folder", ["fresh", "other"])
def test_a_workspace_without_a_ledger_reads_empty(tmp_path, folder):
    assert Ledger(tmp_path / folder).read() == []


@pytest.mark.parametrize("line, reason", [("not json", "not JSON"), ('{"event": "OTHER"}', "not a step event"), ("[1]", "not a step event")])
def test_a_line_that_is_not_a_step_event_is_refused(tmp_path, line, reason):
    path = tmp_path / LEDGER_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(LedgerError, match=reason):
        Ledger(tmp_path).read()

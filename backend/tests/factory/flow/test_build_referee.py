"""build_referee: the two-fails counter keyed by work_item_id.

Functions covered (module app.factory.flow.build_referee): work_item_id,
FailLedger.resolve, FailLedger.check_dispatch, FailLedger.record,
FailLedger.takeovers, FailLedger.save, FailLedger.load, Dispatch (the reason a
fail or a refusal must carry). Synthetic ids only.
"""

from __future__ import annotations

import json

import pytest

from app.factory.flow import build_referee as ref
from app.factory.flow.build_referee import (
    DispatchRefused,
    FailLedger,
    LedgerInvalid,
    LedgerNotFound,
    UnknownWorkItem,
    work_item_id,
)

MANIFEST_A = ["src/m1.py", "src/m2.py", "web/v1.tsx"]
MANIFEST_B = ["lib/q9.py", "lib/q8.py"]


@pytest.mark.parametrize(
    "paths,expected",
    [
        (["b.py", "a.py", "a.py"], "a.py|b.py"),
        (["z/one.py"], "z/one.py"),
    ],
)
def test_work_item_id_is_the_sorted_set(paths, expected):
    assert work_item_id(paths) == expected


def test_work_item_id_refuses_an_empty_set():
    with pytest.raises(UnknownWorkItem):
        work_item_id([])


@pytest.mark.parametrize(
    "manifest,paths", [(MANIFEST_A, ["src/m1.py", "nope.py"]), (MANIFEST_B, ["other/x.py"])]
)
def test_paths_outside_the_manifest_are_refused(manifest, paths):
    ledger = FailLedger(manifest)
    with pytest.raises(UnknownWorkItem):
        ledger.check_dispatch(paths, "agent-x")
    with pytest.raises(UnknownWorkItem):
        ledger.record(paths, "agent-x", accepted=True)
    assert ledger.dispatches == []


@pytest.mark.parametrize(
    "manifest,paths,first,second",
    [
        (MANIFEST_A, ["src/m1.py"], "alpha", "beta"),
        (MANIFEST_B, ["lib/q9.py", "lib/q8.py"], "gamma", "delta"),
    ],
)
def test_two_fails_close_the_work_item_whatever_the_agent_name(manifest, paths, first, second):
    ledger = FailLedger(manifest)
    wid = ledger.check_dispatch(paths, first)
    ledger.record(paths, first, accepted=False, reason="the delivery's own test is red")
    assert ledger.takeovers() == []
    ledger.check_dispatch(paths, second)  # one fail: still open
    ledger.record(paths, second, accepted=False, reason="the delivery's own test is red")
    assert ledger.takeovers() == [{"work_item_id": wid, "agent": second}]
    with pytest.raises(DispatchRefused):
        ledger.check_dispatch(paths, "a-third-agent")
    assert [d.outcome for d in ledger.dispatches] == ["failed", "failed", "refused"]


@pytest.mark.parametrize(
    "manifest,one,other",
    [(MANIFEST_A, "src/m1.py", "src/m2.py"), (MANIFEST_B, "lib/q9.py", "lib/q8.py")],
)
def test_an_accepted_delivery_is_not_a_fail_and_other_items_stay_open(manifest, one, other):
    ledger = FailLedger(manifest)
    ledger.record([one], "alpha", accepted=False, reason="the delivery's own test is red")
    ledger.record([one], "alpha", accepted=True)
    ledger.record([other], "alpha", accepted=False, reason="the delivery's own test is red")
    assert ledger.takeovers() == []
    ledger.record([one], "beta", accepted=False, reason="the delivery's own test is red")
    assert [t["work_item_id"] for t in ledger.takeovers()] == [one]
    ledger.check_dispatch([other], "beta")  # a different work item is open


@pytest.mark.parametrize(
    "manifest,paths", [(MANIFEST_A, ["web/v1.tsx"]), (MANIFEST_B, ["lib/q8.py"])]
)
def test_ledger_file_round_trip_keeps_the_count(tmp_path, manifest, paths):
    ledger = FailLedger(manifest)
    ledger.record(paths, "one", accepted=False, reason="the delivery's own test is red")
    ledger.record(paths, "two", accepted=False, reason="the delivery's own test is red")
    path = ledger.save(tmp_path)
    assert path == tmp_path / ref.LEDGER_RELPATH
    again = FailLedger.load(tmp_path, manifest)
    assert again.takeovers() == ledger.takeovers()
    with pytest.raises(DispatchRefused):
        again.check_dispatch(paths, "three")


def test_load_without_a_file_says_so(tmp_path):
    with pytest.raises(LedgerNotFound):
        FailLedger.load(tmp_path, MANIFEST_A)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"schema": "other.v9", "items": {}, "dispatches": []}),
        json.dumps({"schema": "build_ledger.v1", "items": {"x": {"fails": -1}}}),
    ],
)
def test_load_refuses_a_bad_file(tmp_path, text):
    (tmp_path / "docs").mkdir()
    (tmp_path / ref.LEDGER_RELPATH).write_text(text, encoding="utf-8")
    with pytest.raises(LedgerInvalid):
        FailLedger.load(tmp_path, MANIFEST_A)


@pytest.mark.parametrize(
    "manifest,paths,blank", [(MANIFEST_A, ["src/m1.py"], ""), (MANIFEST_B, ["lib/q9.py"], " \t")]
)
def test_record_refuses_a_reject_with_no_reason_and_counts_nothing(manifest, paths, blank):
    ledger = FailLedger(manifest)
    with pytest.raises(ref.MissingReason) as err:
        ledger.record(paths, "agent-x", accepted=False, reason=blank)
    assert "agent-x" in str(err.value)
    assert ledger.dispatches == []
    assert ledger.items == {}
    assert ledger.takeovers() == []


@pytest.mark.parametrize(
    "manifest,paths,why_reject,why_accept",
    [
        (MANIFEST_A, ["src/m1.py"], "the route returns 500", ""),
        (MANIFEST_B, ["lib/q8.py"], "the import fails", "the self-test is green"),
    ],
)
def test_record_keeps_the_writers_reason_through_the_ledger_file(
    tmp_path, manifest, paths, why_reject, why_accept
):
    ledger = FailLedger(manifest)
    ledger.record(paths, "one", accepted=False, reason=why_reject)
    ledger.record(paths, "two", accepted=True, reason=why_accept)
    ledger.save(tmp_path)
    reread = FailLedger.load(tmp_path, manifest)
    assert [(d.outcome, d.reason) for d in reread.dispatches] == [
        ("failed", why_reject),
        ("accepted", why_accept),
    ]


@pytest.mark.parametrize(
    "manifest,paths", [(MANIFEST_A, ["src/m2.py"]), (MANIFEST_B, ["lib/q9.py"])]
)
def test_check_dispatch_records_the_refusal_with_its_reason(manifest, paths):
    ledger = FailLedger(manifest)
    for agent in ("one", "two"):
        ledger.record(paths, agent, accepted=False, reason=f"{agent} red")
    with pytest.raises(DispatchRefused) as err:
        ledger.check_dispatch(paths, "three")
    refused = ledger.dispatches[-1]
    assert refused.outcome == "refused"
    assert refused.reason == str(err.value)


@pytest.mark.parametrize("outcome", ["failed", "refused"])
def test_a_stored_fail_with_no_reason_is_an_invalid_ledger(tmp_path, outcome):
    path = tmp_path / ref.LEDGER_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema": ref.LEDGER_SCHEMA,
                "items": {},
                "dispatches": [{"work_item_id": "src/m1.py", "agent": "a", "outcome": outcome}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ref.LedgerInvalid):
        FailLedger.load(tmp_path, MANIFEST_A)

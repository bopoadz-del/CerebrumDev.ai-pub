"""build_referee: the two-fails counter keyed by work_item_id.

Functions covered (module app.factory.flow.build_referee): work_item_id,
FailLedger.resolve, FailLedger.check_dispatch, FailLedger.record,
FailLedger.takeovers, FailLedger.save, FailLedger.load. Synthetic ids only.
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


@pytest.mark.parametrize("manifest,paths", [(MANIFEST_A, ["src/m1.py", "nope.py"]), (MANIFEST_B, ["other/x.py"])])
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
    ledger.record(paths, first, accepted=False)
    assert ledger.takeovers() == []
    ledger.check_dispatch(paths, second)  # one fail: still open
    ledger.record(paths, second, accepted=False)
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
    ledger.record([one], "alpha", accepted=False)
    ledger.record([one], "alpha", accepted=True)
    ledger.record([other], "alpha", accepted=False)
    assert ledger.takeovers() == []
    ledger.record([one], "beta", accepted=False)
    assert [t["work_item_id"] for t in ledger.takeovers()] == [one]
    ledger.check_dispatch([other], "beta")  # a different work item is open


@pytest.mark.parametrize("manifest,paths", [(MANIFEST_A, ["web/v1.tsx"]), (MANIFEST_B, ["lib/q8.py"])])
def test_ledger_file_round_trip_keeps_the_count(tmp_path, manifest, paths):
    ledger = FailLedger(manifest)
    ledger.record(paths, "one", accepted=False)
    ledger.record(paths, "two", accepted=False)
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
    ["not json", json.dumps({"schema": "other.v9", "items": {}, "dispatches": []}), json.dumps({"schema": "build_ledger.v1", "items": {"x": {"fails": -1}}})],
)
def test_load_refuses_a_bad_file(tmp_path, text):
    (tmp_path / "docs").mkdir()
    (tmp_path / ref.LEDGER_RELPATH).write_text(text, encoding="utf-8")
    with pytest.raises(LedgerInvalid):
        FailLedger.load(tmp_path, MANIFEST_A)

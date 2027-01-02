"""Chain tests for the flow build's status facts (``app.factory.flow_status_facts``),
read through ``flow_adapter.flow_build_status`` and the ``flow-status`` route on
real engine files: ``flow_run.start_run`` / ``write_flow_run``, a real
``Ledger``, a real Architect order, plan review, build receipt and QA receipts.

Every value test is parametrized with two or more distinct inputs (CI-M-b).
Functions named here: ``in_progress_step``, ``retry_rounds``, ``step_started_at``,
``last_event_time``, ``activity_lines``, ``qa_findings``, ``plan_review_facts``,
``stop_record``, ``not_built_reasons``, ``server_actions``, ``status_facts``, ``iso``, ``_epoch``,
``_mtime``, ``_read_json``, ``_load``, ``_ledger_events``, and
``qa_round.hold_reasons``.
"""

from __future__ import annotations

import ast
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Response

import app.factory.flow_status_facts as facts
import app.routers.flow_build as flow_build_router
from app.factory.flow import architect_order, build_round, flow_run, levels, plan_review, qa_receipts, qa_round, runner
from app.factory.flow import store_gate
from app.factory.flow.build_receipt import NOT_BUILT, RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow.ledger import Ledger, StepEvent
from app.factory.flow import chat as flow_chat
from app.factory.flow.chat_session import BuildState, ChatSession
from app.factory.flow_adapter import flow_build_status, flow_chat_turn, qa_root_for, read_build_state

REPO = Path(__file__).resolve().parents[4]
FLOW_NAMES = REPO / "frontend" / "src" / "flowStepNames.json"
LEVEL = levels.level_ids()[0]
BUILD_ID = "b" * 32


def _entry(step: int, status: str) -> dict:
    return {"step": step, "status": status, "files": [{"file": "f", "sha256": f"{step:064x}"}]}


PLANNED = [(2, "written"), (3, "written"), (4, "written")]


def _workspace(tmp_path: Path, name: str = "flow_ws") -> Path:
    ws = tmp_path / name
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "CHAT_BRIEF.json").write_text(json.dumps({"level": LEVEL, "features": []}), encoding="utf-8")
    return ws


def _record(ws: Path, outcome: str, ran: list) -> dict:
    record = {"build_id": BUILD_ID, "outcome": outcome, "steps": [_entry(s, st) for s, st in ran]}
    flow_run.write_flow_run(ws, record)
    return flow_run.load_flow_run(ws)


def _order(ws: Path, name: str) -> None:
    architect_order.write_order(
        ws,
        architect_order.ArchitectOrder.model_validate(
            {
                "level": LEVEL,
                "product_name": name,
                "summary": f"{name} summary",
                "capabilities": [
                    {"id": "cap1", "description": "first", "requirements": ["r1"], "origin": "user"},
                    {"id": "cap2", "description": "second", "origin": "architect",
                     "blocks": [{"block_id": "blk", "usage": "partial"}]},
                ],
            }
        ),
    )


def _review(ws: Path, decision: str, blocked_reason, rounds: list) -> None:
    records = [
        plan_review.RoundRecord(
            round=i + 1,
            plan_sha256="a" * 64,
            verdict=plan_review.ReviewVerdict(
                decision=d,
                findings=[plan_review.Finding(check="level", section="Route map", says=says)],
                restart_suggestion="say it again" if d in ("fail", "off_track") else None,
            ),
        )
        for i, (d, says) in enumerate(rounds)
    ]
    plan_review.write_review(
        ws,
        plan_review.PlanReview(
            build_id=BUILD_ID, level=LEVEL, decision=decision, blocked_reason=blocked_reason,
            restart_suggestion="say it again" if blocked_reason else None, coder_trace="absent", rounds=records,
        ),
    )


def _receipts(qa: Path, unmet: list, not_met: list, breaches: list = ()) -> None:
    qa.mkdir(parents=True, exist_ok=True)
    results = [qa_receipts.ProbeResult(item_id=f"p{i}", ran=True, observation=f"obs{i}", unmet=[u])
               for i, u in enumerate(unmet)] or [qa_receipts.ProbeResult(item_id="p0", ran=True, observation="ok")]
    qa_receipts.write_tester_receipt(qa, qa_receipts.TesterReceipt(
        build_id=BUILD_ID, fingerprint="fp", status="FAIL" if unmet else "PASS", results=results,
        reason="probes failed" if unmet else ""))
    verdicts = [qa_receipts.ItemVerdict(item_id=f"g{i}", verdict="not_met", why=w) for i, w in enumerate(not_met)]
    verdicts.append(qa_receipts.ItemVerdict(item_id="gok", verdict="met", evidence="seen", why="fine"))
    failed = bool(not_met or breaches)
    qa_receipts.write_grader_receipt(qa, qa_receipts.GraderReceipt(
        build_id=BUILD_ID, fingerprint="fp", level=LEVEL, status="FAIL" if failed else "PASS",
        verdicts=verdicts, level_breaches=list(breaches), reason="items not met" if failed else ""))
    qa_receipts.write_boot_receipt(qa, qa_receipts.BootReceipt(
        build_id=BUILD_ID, booted=True, host=qa_receipts.PLAIN_PROCESS, start_argv=["x"], health="ok", output_tail="up"))


def _gate(ws: Path, failed: list) -> None:
    checks = [{"check": c, "state": store_gate.FAILED if c in failed else store_gate.PASSED, "reasons": [], "advisory": []}
              for c in ("qa_receipts", "block_certificate", "store_recommendations", "environment")]
    (ws / store_gate.GATE_RELPATH).write_text(json.dumps({
        "schema": store_gate.GATE_SCHEMA, "build_id": BUILD_ID, "level": LEVEL,
        "status": "NOT_READY" if failed else "STORE_GREEN", "checks": checks}), encoding="utf-8")


def _build_receipt(ws: Path, status: str, files: list) -> None:
    receipt = BuildReceipt(
        build_id=BUILD_ID, round=1, status=status, level=LEVEL, work_plan_sha256="a" * 64,
        build_brief_sha256="c" * 64, files_written=files, manifest_missing=[],
        selftest=SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1),
        start={"argv": ["python", "app.py"], "port": 8000, "health": "/health"} if status == "BUILT" else None)
    (ws / RECEIPT_RELPATH).write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")


def _not_built_receipt(ws: Path, round_: int, **over) -> BuildReceipt:
    """A round that spent its passes without closing, as step 7 writes it."""
    fields = dict(
        build_id=BUILD_ID, round=round_, status=NOT_BUILT, level=LEVEL, work_plan_sha256="a" * 64,
        build_brief_sha256="c" * 64, files_written=["app.py"], manifest_missing=[], start=None,
        selftest=SelfTestResult(argv=["pytest"], exit_code=0, timed_out=False, output_tail="", seconds=0.1),
    )
    receipt = BuildReceipt(**{**fields, **over})
    (ws / RECEIPT_RELPATH).write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")
    return receipt


#: Runs that ended not_built: the steps after step 6, the receipt's facts, what
#: the facts must say, and the step-8 retries before the last round.
NOT_BUILT_RUNS = [
    (
        [(7, NOT_BUILT)],
        {"selftest": SelfTestResult(argv=["pytest", "-q"], exit_code=4, timed_out=False,
                                    output_tail="collected 0 items\n", seconds=1.5)},
        ["ended with exit 4", "collected 0 items"],
        0,
    ),
    (
        [(7, "BUILT"), (8, "RETRY"), (7, NOT_BUILT)],
        {"manifest_missing": ["app/main.py", "app/db.py"]},
        ["app/main.py, app/db.py"],
        1,
    ),
]


# ---- small readers -----------------------------------------------------------


@pytest.mark.parametrize("ts", [0.0, 1_700_000_000.5])
def test_iso_is_utc_and_none_stays_none(ts: float) -> None:
    assert facts.iso(None) is None
    assert datetime.fromisoformat(facts.iso(ts)).timestamp() == ts
    assert datetime.fromisoformat(facts.iso(ts)).tzinfo == timezone.utc


@pytest.mark.parametrize("text,expected", [("2026-12-19T10:00:00+00:00", 1797674400.0), (12, None), ("not a time", None)])
def test_epoch_reads_only_iso_text(text, expected) -> None:
    assert facts._epoch(text) == expected


@pytest.mark.parametrize("when", [1_000_000.0, 2_000_000.0])
def test_mtime_of_a_file_and_of_none(tmp_path: Path, when: float) -> None:
    path = tmp_path / "f.json"
    assert facts._mtime(path) is None
    path.write_text("{}", encoding="utf-8")
    os.utime(path, (when, when))
    assert facts._mtime(path) == when


@pytest.mark.parametrize("body,expected,bad", [('{"a": 1}', {"a": 1}, []), ("not json", None, ["x.json"]), ("[1]", None, [])])
def test_read_json_names_a_refused_file(tmp_path: Path, body: str, expected, bad: list) -> None:
    unreadable: list = []
    assert facts._read_json(tmp_path / "x.json", unreadable) is None
    (tmp_path / "x.json").write_text(body, encoding="utf-8")
    assert facts._read_json(tmp_path / "x.json", unreadable) == expected
    assert unreadable == bad


@pytest.mark.parametrize("body,named", [("{not json", ["ARCHITECT_ORDER.json"]), ('{"level": "x"}', ["ARCHITECT_ORDER.json"])])
def test_load_names_a_refused_file_and_skips_a_missing_one(tmp_path: Path, body: str, named: list) -> None:
    unreadable: list = []
    loader = architect_order.load_order
    errors = (architect_order.OrderError,)
    assert facts._load(loader, tmp_path, architect_order.ORDER_RELPATH, errors, unreadable) is None
    assert unreadable == []
    (tmp_path / "docs").mkdir()
    (tmp_path / architect_order.ORDER_RELPATH).write_text(body, encoding="utf-8")
    assert facts._load(loader, tmp_path, architect_order.ORDER_RELPATH, errors, unreadable) is None
    assert unreadable == named


@pytest.mark.parametrize("lines,count,bad", [(["STEP_STARTED"], 1, []), (["NOT_AN_EVENT"], 0, ["FLOW_LEDGER.jsonl"])])
def test_ledger_events_read_or_named(tmp_path: Path, lines: list, count: int, bad: list) -> None:
    path = Ledger(tmp_path).path
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps({"at": 1.0, "step": 2, "event": e, "detail": ""}) + "\n" for e in lines), encoding="utf-8")
    unreadable: list = []
    assert len(facts._ledger_events(tmp_path, unreadable)) == count
    assert unreadable == bad


# ---- which step runs ---------------------------------------------------------


@pytest.mark.parametrize(
    "ran,done_in_ledger,expected",
    [
        ([], [], 2),
        ([], [2], 3),
        ([], [2, 3], 4),
        (PLANNED + [(5, "approved"), (6, "written")], [2, 3, 4], 7),
        (PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY")], [], 7),
        (PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")], [], 9),
    ],
)
def test_in_progress_step_follows_the_record_and_the_ledger(tmp_path: Path, ran, done_in_ledger, expected) -> None:
    ws = _workspace(tmp_path)
    record = _record(ws, "running", ran)
    ledger = Ledger(ws, clock=lambda: 5.0)
    for step in done_in_ledger:
        ledger.append(step, StepEvent.started)
        ledger.append(step, StepEvent.done, "x")
    assert facts.in_progress_step(record, ledger.read()) == expected


@pytest.mark.parametrize(
    "ran,expected",
    [
        (PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY"), (7, "BUILT")], 1),
        (PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")], 0),
    ],
)
def test_retry_rounds_counts_step8_sending_back(tmp_path: Path, ran, expected) -> None:
    assert facts.retry_rounds(_record(_workspace(tmp_path), "running", ran)) == expected


@pytest.mark.parametrize("ledger_steps,expected_step,started", [([2], 2, 100.0), ([2, 3], 3, 200.0)])
def test_running_steps_2_to_4_come_from_the_ledger(tmp_path: Path, ledger_steps, expected_step, started) -> None:
    """A real started run (``start_run``) with the runner's ledger: the step that
    started and has not ended is running, timed from its own STEP_STARTED."""
    ws = _workspace(tmp_path)
    flow_run.start_run(ws)
    for i, step in enumerate(ledger_steps):
        at = 100.0 * (i + 1)
        Ledger(ws, clock=lambda at=at: at).append(step, StepEvent.started)
        if step != ledger_steps[-1]:
            Ledger(ws, clock=lambda at=at: at + 50).append(step, StepEvent.done, "docs/x")
    status = flow_build_status(ws, qa_root_for(ws))
    assert status["running_step"] == expected_step
    assert status["steps_done"] == expected_step - 1
    assert status["step_started_at"] == facts.iso(started)
    assert status["deadline"] is None
    assert status["stop"] is None
    assert status["current_step"] is None


@pytest.mark.parametrize("timeout,age", [(3600.0, 600.0), (1800.0, 300.0)])
def test_step7_running_after_a_retry_has_a_deadline(tmp_path: Path, monkeypatch, timeout: float, age: float) -> None:
    monkeypatch.setenv("FACTORY_FLOW_TIMEOUT_S", str(timeout))
    ws = _workspace(tmp_path)
    _record(ws, "running", PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY")])
    run_file = ws / flow_run.FLOW_RUN_RELPATH
    now = run_file.stat().st_mtime + age
    status = facts.status_facts(ws, qa_root_for(ws), flow_run.load_flow_run(ws), level=None,
                                step_timeout_s=timeout, now=now)
    assert status["running_step"] == 7
    assert status["steps_done"] == 6
    assert status["deadline"]["ceiling_s"] == timeout
    assert status["deadline"]["deadline_in_s"] == pytest.approx(timeout - age)
    assert flow_build_status(ws, qa_root_for(ws))["deadline"]["ceiling_s"] == timeout


@pytest.mark.parametrize("with_record", [False, True])
def test_step_started_at_ledger_or_record(tmp_path: Path, with_record: bool) -> None:
    ws = _workspace(tmp_path)
    record = _record(ws, "running", PLANNED if with_record else [])
    events = [{"at": 42.0, "step": 2, "event": StepEvent.started.value, "detail": ""}]
    expected = (ws / flow_run.FLOW_RUN_RELPATH).stat().st_mtime if with_record else 42.0
    assert facts.step_started_at(record, events, 5 if with_record else 2, ws) == expected


@pytest.mark.parametrize("with_qa", [False, True])
def test_last_event_time_is_the_newest_engine_write(tmp_path: Path, with_qa: bool) -> None:
    ws = _workspace(tmp_path)
    os.utime(ws / "docs" / "CHAT_BRIEF.json", (1000.0, 1000.0))
    qa = qa_root_for(ws)
    _receipts(qa, ["bad"], [])
    for name in (qa_receipts.TESTER_FILE, qa_receipts.GRADER_FILE, qa_receipts.BOOT_FILE):
        os.utime(qa / name, (5000.0, 5000.0))
    events = [{"at": 2000.0, "step": 2, "event": "STEP_STARTED"}]
    got = facts.last_event_time(ws, qa if with_qa else None, events)
    assert got == (5000.0 if with_qa else 2000.0)


# ---- how the run ended -------------------------------------------------------


@pytest.mark.parametrize("reason,feedback", [("round2_fail", 1), ("off_track", 0)])
def test_plan_blocked_reads_as_stopped_at_step5(tmp_path: Path, reason: str, feedback: int) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "plan_blocked", PLANNED + [(5, "plan_blocked")])
    rounds = [("feedback", "too broad"), ("fail", "still broad")] if feedback else [("off_track", "not the bakery")]
    _review(ws, "plan_blocked", reason, rounds)
    status = flow_build_status(ws, qa_root_for(ws))
    stop = status["stop"]
    assert (stop["kind"], stop["step"], stop["steps_done"], stop["fix_rounds"]) == ("plan_blocked", "5", 4, feedback)
    assert stop["blocked_reason"] == reason
    assert stop["technical"]["reason_chain"] == ["plan_blocked", reason]
    assert status["running_step"] is None
    assert status["plan_review"]["budget"] == plan_review.MAX_ROUNDS
    assert [f["says"] for f in status["plan_review"]["findings"]] == [s for _, s in rounds]
    assert status["actions"] == ["check_again", "try_again", "start_over"]


@pytest.mark.parametrize(
    "unmet,not_met,breaches",
    [(["the page did not load"], ["no login"], []), ([], ["no audit trail", "no export"], ["uses a pilot feature"])],
)
def test_held_qa_carries_the_shared_hold_reasons_and_rows(tmp_path: Path, unmet, not_met, breaches) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "held_qa", PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY"), (7, "BUILT"), (8, "HOLD")])
    qa = qa_root_for(ws)
    _receipts(qa, unmet, not_met, breaches)
    status = flow_build_status(ws, qa)
    tester, grader = qa_receipts.load_receipts(qa)
    assert status["hold_reasons"] == qa_round.hold_reasons(tester, grader)
    assert status["stop"]["kind"] == "held_qa"
    assert (status["stop"]["step"], status["stop"]["fix_rounds"]) == ("8", 1)
    assert [r["text"] for r in status["qa_findings"]["rows"]] == unmet + not_met + breaches
    assert status["qa_budget"] == 2 * flow_run.MAX_ROUNDS  # held after two, and two more when the user goes on
    assert status["boot"]["booted"] is True
    assert status["receipts"]["tester"] == qa_receipts.TESTER_FILE


@pytest.mark.parametrize("failed", [["environment"], ["qa_receipts", "block_certificate"]])
def test_not_ready_names_each_failed_gate_check(tmp_path: Path, failed: list) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "not_ready", PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS"), (9, "NOT_READY")])
    _gate(ws, failed)
    stop = flow_build_status(ws, qa_root_for(ws))["stop"]
    assert (stop["kind"], stop["step"], stop["failed_checks"]) == ("not_ready", "9", failed)
    assert stop["technical"]["reason_chain"] == ["not_ready", *failed]


@pytest.mark.parametrize(
    "ran,ledger_done,step,error",
    [([], [2], 3, "CollectError"), (PLANNED + [(5, "approved"), (6, "written")], [], 7, "StepOutOfTurn")],
)
def test_a_flow_error_reads_as_stopped_and_ends_the_run(tmp_path: Path, ran, ledger_done, step, error) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "running", ran)
    for s in ledger_done:
        Ledger(ws).append(s, StepEvent.started)
        Ledger(ws).append(s, StepEvent.done)
    Ledger(ws).append(step, StepEvent.started)
    (ws / "docs" / "FLOW_ERROR.json").write_text(json.dumps({"error": error, "message": "it broke"}), encoding="utf-8")
    status = flow_build_status(ws, qa_root_for(ws))
    stop = status["stop"]
    assert (stop["kind"], stop["step"], stop["steps_done"], stop["error_class"]) == ("run_error", str(step), step - 1, error)
    assert stop["technical"]["message"] == "it broke"
    assert status["running_step"] is None
    # A step that raised is picked up again by Try again (flow_run.reopen).
    assert status["actions"] == ["check_again", "try_again", "start_over"]


@pytest.mark.parametrize(
    "kind,ran,step,by,action",
    [
        ("owner_stopped", [(2, "written"), (3, "written")], 4, "user_a", "stop"),
        ("interrupted", PLANNED + [(5, "approved"), (6, "written")], 7, None, "run"),
    ],
)
def test_a_stopped_run_reads_its_stop_step_and_offers_try_again(tmp_path: Path, kind, ran, step, by, action) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "running", ran)
    flow_run.end_run(ws, kind)
    flow_run.write_flow_stop(ws, kind=kind, step=step, by=by, at=1_700_000_000.0)
    (ws / "docs" / "coder_control.json").write_text(json.dumps({"action": action, "by": by}), encoding="utf-8")
    status = flow_build_status(ws, qa_root_for(ws))
    stop = status["stop"]
    assert (stop["kind"], stop["step_index"], stop["steps_done"]) == (kind, step, step - 1)
    assert status["stopped"] == {"build_id": BUILD_ID, "kind": kind, "step": step, "by": by, "at": 1_700_000_000.0}
    assert status["control"] == action
    assert status["running_step"] is None
    assert status["actions"] == ["check_again", "try_again", "start_over"]


@pytest.mark.parametrize("built, stop_kind, expected", [
    (True, "held_qa", ["check_again", "try_again", "download_copy"]),
    (False, "plan_blocked", ["check_again", "try_again"]),
    (True, None, ["check_again"]),
])
def test_a_copy_is_offered_once_something_is_built_and_the_run_has_stopped(built, stop_kind, expected) -> None:
    assert facts.server_actions(False, None, stop_kind, built=built) == expected
    assert "download_copy" not in facts.server_actions(True, None, stop_kind, built=built)


@pytest.mark.parametrize("text,named", [("not json", True), ("[1, 2]", False)])
def test_an_unreadable_stop_file_is_named_not_hidden(tmp_path: Path, text: str, named: bool) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "running", PLANNED)
    (ws / "docs" / "FLOW_STOP.json").write_text(text, encoding="utf-8")
    status = flow_build_status(ws, qa_root_for(ws))
    assert status["stopped"] is None
    assert ("FLOW_STOP.json" in status["unreadable"]) is named


@pytest.mark.parametrize("outcome,expected", [("store_green", 9), ("running", 7)])
def test_store_green_has_no_stop_and_every_step_done(tmp_path: Path, outcome: str, expected: int) -> None:
    ws = _workspace(tmp_path)
    ran = PLANNED + [(5, "approved"), (6, "written")]
    if outcome == "store_green":
        ran += [(7, "BUILT"), (8, "PASS"), (9, "STORE_GREEN")]
        _gate(ws, [])
    _record(ws, outcome, ran)
    status = flow_build_status(ws, qa_root_for(ws))
    assert status["stop"] is None
    assert status["steps_done"] == expected - (outcome == "running")
    assert status["actions"] == (["check_again", "download_platform", "start_over"] if outcome == "store_green" else ["check_again", "stop"])


@pytest.mark.parametrize("ran,over,said,retries", NOT_BUILT_RUNS, ids=["red_selftest", "files_missing"])
def test_not_built_stops_at_step7_with_the_round_facts(tmp_path: Path, ran, over, said, retries) -> None:
    """A round spent its passes without closing: the stop is ``not_built`` at
    step 7, the stop and the status carry the facts ``build_round.not_built_facts``
    makes from the round's receipt, and the restart offer is the server's."""
    ws = _workspace(tmp_path)
    _record(ws, "not_built", PLANNED + [(5, "approved"), (6, "written")] + ran)
    receipt = _not_built_receipt(ws, retries + 1, **over)
    status = flow_build_status(ws, qa_root_for(ws))
    stop = status["stop"]
    reasons = build_round.not_built_facts(receipt)
    assert (stop["kind"], stop["step"], stop["step_index"], stop["steps_done"]) == ("not_built", "7", 7, 6)
    assert stop["fix_rounds"] == retries
    assert reasons and stop["build_reasons"] == reasons == status["build_reasons"]
    assert all(any(s in line for line in reasons) for s in said)
    assert stop["technical"]["reason_chain"] == ["not_built"]
    assert status["restart_suggestion"] == build_round.not_built_restart()
    assert str(build_round.CLOSE_PASSES) in status["restart_suggestion"]
    assert status["running_step"] is None and status["steps_done"] == 6
    assert status["unreadable"] == []


@pytest.mark.parametrize("outcome,expected", [("held_qa", False), ("running", False), ("not_built", True)])
def test_not_built_reasons_only_for_a_not_built_run(tmp_path: Path, outcome, expected) -> None:
    ws = _workspace(tmp_path)
    record = _record(ws, outcome, PLANNED + [(5, "approved"), (6, "written"), (7, NOT_BUILT)])
    receipt = _not_built_receipt(ws, 1, manifest_missing=["x/y.py"])
    got = facts.not_built_reasons(record, receipt)
    assert got == (build_round.not_built_facts(receipt) if expected else [])
    assert bool(got) == expected
    assert facts.not_built_reasons(record, None) == []
    assert flow_build_status(ws, qa_root_for(ws))["build_reasons"] == got


@pytest.mark.parametrize(
    "outcome,error,expected",
    [("running", None, None), ("store_green", None, None), ("running", {"error": "E"}, "run_error"),
     ("held_qa", {"error": "E"}, "held_qa"), ("not_built", None, "not_built")],
)
def test_stop_record_kinds_are_the_closed_set(outcome, error, expected) -> None:
    record = {"outcome": outcome, "steps": [_entry(2, "written")]}
    stop = facts.stop_record(record, 3, error, None, None, ["a fact"])
    assert (stop or {}).get("kind") == expected
    assert expected is None or expected in facts.STOP_KINDS
    assert (stop or {}).get("build_reasons", []) == (["a fact"] if expected == "not_built" else [])


@pytest.mark.parametrize(
    "in_flight,brief,kind,expected",
    [
        (True, {"level": "x"}, None, ["check_again", "stop"]),
        (True, None, None, ["check_again", "stop"]),
        (False, {"level": "x"}, None, ["check_again", "start_over"]),
        (False, None, None, ["check_again"]),
        (False, {"level": "x"}, "owner_stopped", ["check_again", "try_again", "start_over"]),
        (False, None, "interrupted", ["check_again", "try_again"]),
        (False, None, "run_error", ["check_again", "try_again"]),
        (False, {"level": "x"}, "held_qa", ["check_again", "try_again", "start_over"]),
        (False, None, "plan_blocked", ["check_again", "try_again"]),
        (False, None, "not_ready", ["check_again", "try_again"]),
        (False, None, "not_built", ["check_again", "try_again"]),
    ],
)
def test_server_actions_list_only_routes_that_exist(in_flight, brief, kind, expected) -> None:
    assert facts.server_actions(in_flight, brief, kind) == expected


BUILD_FACTS = [
    ("running", PLANNED, False, "Build: running (step 5 of 9)."),
    ("running", PLANNED + [(5, "approved"), (6, "written")], False, "Build: running (step 7 of 9)."),
    ("running", PLANNED, True, "Build: failed (step 5 of 9)."),
    ("held_qa", PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "HOLD")], False, "Build: failed (step 8 of 9)."),
    ("store_green", PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS"), (9, "STORE_GREEN")], False,
     "Build: finished (step 9 of 9)."),
]


@pytest.mark.parametrize("outcome,ran,errored,line", BUILD_FACTS)
def test_the_chat_is_told_where_the_build_stands_on_every_turn(tmp_path: Path, monkeypatch, outcome, ran, errored, line) -> None:
    """The chat was told "Build: none." while a build ran: nothing set the fact.
    The model's own request, for the turn the user just said, carries the state
    the run record holds; a session with no flow build still reads none."""
    monkeypatch.setattr(flow_chat, "chat_enabled", lambda: True)
    ws = _workspace(tmp_path)
    _record(ws, outcome, ran)
    if errored:
        (ws / "docs" / "FLOW_ERROR.json").write_text(json.dumps({"error": "X", "message": "raised"}), encoding="utf-8")
    seen: list = []

    def model(messages):
        seen.append(messages[1]["content"])
        return {"action": "reply", "message": "ok"}

    for generation, said in (
        ({"engine": "flow", "output_dir": str(ws)}, line),
        ({"engine": "runner", "output_dir": str(ws)}, "Build: none."),
        ({"engine": "flow", "output_dir": str(tmp_path / "gone")}, "Build: none."),
        (None, "Build: none."),
    ):
        state = SimpleNamespace(chat_history=[], product_design=SimpleNamespace(build_level=None, generation=generation))
        assert flow_chat_turn(state, ChatSession(), "how is my build?", model).message == "ok"
        assert said in seen[-1].splitlines()


@pytest.mark.parametrize("text", ["not json", '{"build_id": "b", "outcome": "no such outcome", "steps": []}'])
def test_a_run_record_that_cannot_be_read_does_not_stop_the_chat(tmp_path: Path, text: str) -> None:
    ws = _workspace(tmp_path)
    (ws / flow_run.FLOW_RUN_RELPATH).write_text(text, encoding="utf-8")
    state = SimpleNamespace(product_design=SimpleNamespace(generation={"engine": "flow", "output_dir": str(ws)}))
    assert read_build_state(state) == (BuildState.none, "")


# ---- what the screen reads ---------------------------------------------------


@pytest.mark.parametrize("name", ["Bakery Orders", "Site Diary"])
def test_order_product_name_and_level_before_step5(tmp_path: Path, name: str) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "running", [])
    Ledger(ws).append(2, StepEvent.started)
    Ledger(ws).append(2, StepEvent.done, architect_order.ORDER_RELPATH)
    _order(ws, name)
    status = flow_build_status(ws, qa_root_for(ws))
    assert status["product_name"] == name
    assert status["level"] == LEVEL
    assert [c["id"] for c in status["order"]["capabilities"]] == ["cap1", "cap2"]
    assert status["order"]["capabilities"][1]["blocks"][0]["usage"] == "partial"
    assert status["chat_brief"]["level"] == LEVEL
    assert status["unreadable"] == []


@pytest.mark.parametrize("lines", [["writing app.py"], ["writing app.py", "running tests"]])
def test_activity_lines_merge_ledger_and_writer_progress(tmp_path: Path, lines: list) -> None:
    ws = _workspace(tmp_path)
    Ledger(ws, clock=lambda: 10.0).append(2, StepEvent.started)
    progress = ws / facts.WRITER_PROGRESS_RELPATH
    progress.write_text(
        "".join(json.dumps({"ts": facts.iso(20.0 + i), "line": text}) + "\n" for i, text in enumerate(lines))
        + json.dumps({"ts": "bad", "line": "skipped"}) + "\n",
        encoding="utf-8",
    )
    unreadable: list = []
    rows = facts.activity_lines(ws, Ledger(ws).read(), unreadable)
    assert [r["text"] for r in rows] == ["STEP_STARTED"] + lines
    assert rows[0]["role"] == "step 2"
    assert unreadable == []


@pytest.mark.parametrize("unmet,not_met", [(["x"], []), ([], ["y", "z"])])
def test_qa_findings_rows_skip_what_was_met(tmp_path: Path, unmet: list, not_met: list) -> None:
    qa = tmp_path / "qa"
    _receipts(qa, unmet, not_met)
    found = facts.qa_findings(*qa_receipts.load_receipts(qa))
    assert [r["text"] for r in found["rows"]] == unmet + not_met
    assert "fine" not in [r["text"] for r in found["rows"]]


@pytest.mark.parametrize("notes", [[], ["an address any user can point anywhere"], ["one", "two"]])
def test_what_the_grader_saw_beside_his_list_is_shown_and_fails_nothing(tmp_path: Path, notes: list) -> None:
    """Real warnings were written to the receipt and nobody saw them."""
    ws, qa = _workspace(tmp_path), qa_root_for(tmp_path / "flow_ws")
    _receipts(qa, [], [])
    receipt = json.loads((qa / qa_receipts.GRADER_FILE).read_text(encoding="utf-8"))
    (qa / qa_receipts.GRADER_FILE).write_text(json.dumps({**receipt, "advisory": notes}), encoding="utf-8")
    _record(ws, "store_green", PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS"), (9, "STORE_GREEN")])
    status = flow_build_status(ws, qa)
    assert status["qa_findings"]["notes"] == notes
    # what the Writer's sheet leaves open is read beside them
    assert facts.qa_findings(*qa_receipts.load_receipts(qa), sheet_open=["Row M1 has no test: a line"])["notes"] == [*notes, "Row M1 has no test: a line"]
    assert (status["qa_findings"]["rows"], status["hold_reasons"], status["stop"]) == ([], [], None)


@pytest.mark.parametrize("said", [None, {"saved": True, "url": "https://x/tree/build/p"}, {"saved": False, "why": "BuildsPushError"}])
def test_the_screen_is_told_where_the_product_was_saved(tmp_path: Path, said) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "store_green", PLANNED)
    if said is not None:
        qa_root_for(ws).mkdir(parents=True, exist_ok=True)
        (qa_root_for(ws) / facts.SAVED_FILE).write_text(json.dumps(said), encoding="utf-8")
    (ws / "docs" / "SAVED.json").write_text(json.dumps({"saved": True, "url": "https://elsewhere"}), encoding="utf-8")  # the Writer's word is not asked
    assert flow_build_status(ws, qa_root_for(ws))["saved"] == said


@pytest.mark.parametrize("said", [[None, "keep the adapters thin"], [None, None], ["", "b"]])
def test_the_architects_advice_on_the_coder_reaches_the_user(tmp_path: Path, said: list) -> None:
    ws = _workspace(tmp_path)
    _review(ws, "approved", None, [("feedback", "a"), ("pass", "b")])
    review = plan_review.load_review(ws)
    for entry, advice in zip(review.rounds, said):
        entry.verdict.advice_on_coder = advice
    assert facts.plan_review_facts(review)["advice"] == [a for a in said if a]


@pytest.mark.parametrize("pass_age", [10.0, 200.0])
def test_a_further_pass_of_the_coder_has_its_own_full_limit(tmp_path: Path, pass_age: float) -> None:
    ws = _workspace(tmp_path)
    record = _record(ws, "running", PLANNED + [(5, "approved"), (6, "written")])
    start = (ws / flow_run.FLOW_RUN_RELPATH).stat().st_mtime
    now = start + 5000.0
    before = facts.status_facts(ws, None, record, level=None, step_timeout_s=3600.0, now=now)
    Ledger(ws, clock=lambda: now - pass_age).append(7, StepEvent.started, "pass 2 of 3: still working")
    after = facts.status_facts(ws, None, record, level=None, step_timeout_s=3600.0, now=now)
    assert before["deadline"]["deadline_in_s"] == 0.0
    assert after["deadline"]["deadline_in_s"] == pytest.approx(3600.0 - pass_age)


@pytest.mark.parametrize("rounds,feedback", [([("feedback", "a"), ("pass", "b")], 1), ([("off_track", "c")], 0)])
def test_plan_review_facts_counts_rounds(tmp_path: Path, rounds, feedback: int) -> None:
    ws = _workspace(tmp_path)
    decision = "approved" if rounds[-1][0] == "pass" else "plan_blocked"
    _review(ws, decision, None if decision == "approved" else "off_track", rounds)
    got = facts.plan_review_facts(plan_review.load_review(ws))
    assert (got["rounds"], got["feedback_rounds"], got["decision"]) == (len(rounds), feedback, decision)


@pytest.mark.parametrize("status_word,files", [("BUILT", ["a.py", "b.py"]), ("NOT_BUILT", [])])
def test_build_receipt_summary(tmp_path: Path, status_word: str, files: list) -> None:
    ws = _workspace(tmp_path)
    _record(ws, "running", PLANNED + [(5, "approved"), (6, "written")])
    _build_receipt(ws, status_word, files)
    got = flow_build_status(ws, qa_root_for(ws))["build_receipt"]
    assert (got["status"], got["files_written"]) == (status_word, len(files))


@pytest.mark.parametrize("outcome", ["running", "not_started"])
def test_status_facts_not_started_has_no_times(tmp_path: Path, outcome: str) -> None:
    ws = _workspace(tmp_path)
    record = _record(ws, outcome, []) if outcome == "running" else {"build_id": "", "outcome": "not_started", "steps": []}
    got = facts.status_facts(ws, None, record, level=None, step_timeout_s=60.0)
    assert (got["started_at"] is None) == (outcome == "not_started")
    assert got["running_step"] == (2 if outcome == "running" else None)
    assert got["qa_findings"] is None


# ---- the hold reasons have one rule ------------------------------------------


@pytest.mark.parametrize(("probe_id", "cover_index"), [("p1", 0), ("q7", 1)])
def test_hold_reasons_equal_what_the_round_returns_on_hold(tmp_path: Path, probe_id: str, cover_index: int) -> None:
    """A real round 2 that HOLDs (a product booted, a scripted Grader): the
    reasons ``run_qa_round`` returns equal ``hold_reasons`` over the receipts it
    wrote, and the status page reads the same list."""
    from tests.factory.flow import test_step8_round_chain as chain

    cover = chain.REQ0 if cover_index == 0 else {"unassigned": 0}
    tests = [chain._probe(probe_id, "/missing", cover), chain._probe("p9", "/ping", chain.REQ1)]
    out, qa = chain._round(tmp_path, tests, chain._llm("not_met"), round_=2, grading_cover=chain.REQ0)
    assert out.status == "HOLD"
    assert qa_round.hold_reasons(*qa_receipts.load_receipts(qa)) == out.reasons
    product = tmp_path / "product"
    (product / "docs").mkdir(exist_ok=True)
    ran = PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY"), (7, "BUILT"), (8, "HOLD")]
    flow_run.write_flow_run(product, {"build_id": "b1", "outcome": "held_qa", "steps": [_entry(s, st) for s, st in ran]})
    assert flow_build_status(product, qa)["hold_reasons"] == out.reasons


# ---- through the route -------------------------------------------------------


@pytest.mark.parametrize("outcome,stop_kind", [("plan_blocked", "plan_blocked"), ("running", None)])
def test_get_flow_status_carries_the_screen_facts(tmp_path: Path, monkeypatch, outcome: str, stop_kind) -> None:
    ws = _workspace(tmp_path)
    ran = PLANNED + ([(5, "plan_blocked")] if outcome == "plan_blocked" else [])
    _record(ws, outcome, ran)
    _order(ws, "Route Product")
    if outcome == "plan_blocked":
        _review(ws, "plan_blocked", "off_track", [("off_track", "x")])
    pd = SimpleNamespace(generation={"engine": "flow", "output_dir": str(ws)}, platform_id="p1")
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: SimpleNamespace(product_design=pd))
    payload = flow_build_router.get_flow_status("s1", Response(), principal=None)
    assert [s["step"] for s in payload["steps"]] == [s for s, _ in ran]
    assert (payload["stop"] or {}).get("kind") == stop_kind
    assert payload["running_step"] == (None if stop_kind else 5)
    assert payload["order"]["product_name"] == "Route Product"
    assert payload["actions"][0] == "check_again"
    assert set(facts.FACT_KEYS) <= set(payload)
    assert not any(str(v).startswith(str(tmp_path)) for v in payload["receipts"].values())
    # The route copies every fact the screen's module gives it: one it leaves out never reaches the page.
    given = set(flow_build_status(ws, qa_root_for(ws)))
    assert given <= set(payload) and "quality" in given


# ---- the screen's name table matches the engine -------------------------------


def _names() -> dict:
    return json.loads(FLOW_NAMES.read_text(encoding="utf-8"))


def _gate_check_ids() -> list:
    tree = ast.parse(Path(store_gate.__file__).read_text(encoding="utf-8"))
    return sorted({
        n.args[0].value for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "CheckResult"
        and n.args and isinstance(n.args[0], ast.Constant)
    })


@pytest.mark.parametrize(
    "table,expected",
    [
        ("steps", [str(s) for s in range(facts.CHAT_STEP, flow_run.LAST_STEP + 1)]),
        ("stops", sorted(facts.STOP_KINDS)),
        ("gate_checks", _gate_check_ids()),
    ],
)
def test_flow_step_names_key_to_the_engine(table: str, expected: list) -> None:
    keys = list(_names()[table])
    assert sorted(keys, key=lambda k: (len(k), k)) == sorted(expected, key=lambda k: (len(k), k))
    if table == "steps":
        assert {str(s) for s in runner.STEPS} | {str(s) for s in range(flow_run.FIRST_STEP, flow_run.LAST_STEP + 1)} <= set(keys)
        assert all(v["label"] and v["running"] for v in _names()["steps"].values())
        assert _names()["review_step"] == str(facts.QA_STEP)

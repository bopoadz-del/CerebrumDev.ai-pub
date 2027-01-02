"""The flow build's status facts for the build screen, read off the engine's own files.

``flow_adapter.flow_build_status`` returns the run record's vocabulary; the
build screen also needs to know which step is running now, when the run and
the step started, when the engine last wrote anything, how the run ended,
why a HOLD held, what the Architect ordered and what the Tester and Grader
found. Every one of those is already written to disk by the engine:

* ``docs/FLOW_RUN.json``    the run record (steps that ended, the outcome);
* ``docs/FLOW_LEDGER.jsonl`` steps 2 to 4 starting, ending or refused, with times;
* ``docs/CHAT_BRIEF.json``  written when the build started (step 1's result);
* ``docs/FLOW_ERROR.json``  written when a step raised and the run stopped;
* ``docs/ARCHITECT_ORDER.json``, ``docs/PLAN_REVIEW.json``,
  ``docs/BUILD_RECEIPT.json`` (for a run that ended ``not_built``, the facts of
  its last round, made by ``build_round.not_built_facts``),
  ``docs/writer_progress.jsonl``;
* the boot, Tester and Grader receipts in the QA root (outside the product).

This module only reads. It decides on typed fields (step numbers, statuses,
outcomes, receipt models), never on wording. A file a loader refuses is named
under ``unreadable`` instead of being skipped in silence.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.factory.flow import architect_order, build_receipt, build_round, flow_run, plan_review, qa_receipts, qa_round
from app.factory.flow import inspection, pilot_label, quality_report, runner
from app.factory.flow import brief_compiler, store_gate, work_plan
from app.factory.flow.ledger import Ledger, LedgerError, StepEvent

#: The keys this module adds to the status payload (the route copies them).
FACT_KEYS = (
    "running_step",
    "steps_done",
    "steps_total",
    "started_at",
    "step_started_at",
    "last_event_at",
    "deadline",
    "stop",
    "hold_reasons",
    "build_reasons",
    "qa_findings",
    "quality",
    "label",
    "qa_budget",
    "plan_review",
    "build_receipt",
    "saved",
    "boot",
    "activity_log",
    "order",
    "chat_brief",
    "product_name",
    "level",
    "actions",
    "stopped",
    "control",
    "unreadable",
)

CHAT_STEP = 1  # the chat (step 1) is never in the run record: it is done once a run exists
STEPS_TOTAL = flow_run.LAST_STEP
BUILD_STEP = flow_run.RETRY[1]  # step 7, the step the QA retry returns to
SEAL_STEP = build_round.SEAL_STEP  # step 6, which may go on beside step 7
QA_STEP = flow_run.RETRY[0]  # step 8, the Tester and Grader round
RETRY_STATUS = "RETRY"  # qa_round.RoundOutcome.status when step 8 sends the build back
NOT_BUILT_OUTCOME = "not_built"  # flow_run.OUTCOMES: a step-7 round spent its passes without closing
PLAN_FEEDBACK = "feedback"  # plan_review round-1 decision that sends the plan back to the Writer

#: How the run ended: the run record's own ended outcomes, plus ``run_error``
#: for a step that raised (``docs/FLOW_ERROR.json``). A closed set.
ENDED_OUTCOMES = tuple(o for o in flow_run.OUTCOMES if o not in ("running", "store_green"))
RUN_ERROR = "run_error"
STOP_KINDS = (*ENDED_OUTCOMES, RUN_ERROR)

#: Actions the server accepts for a flow build, by the routes that exist.
CHECK_AGAIN = "check_again"  # GET flow-status
START_OVER = "start_over"  # POST flow/start with the stored chat brief
STOP = "stop"  # POST coder-control {action: stop}: the flow's run-record stop
TRY_AGAIN = "try_again"  # POST flow/try-again: flow_adapter.try_again_flow
DOWNLOAD = "download_platform"  # GET product/package: flow_package, only for a store-green run
COPY = "download_copy"  # GET product/package?as_is=1: flow_package.require_ended, a build that ended without passing

#: The stops Try again picks up (``flow_run.reopen``): the owner's Stop, an
#: interrupted server, a step that raised, and a step's own verdict short of a
#: finished product. Nobody has to start from scratch to go on.
REOPENABLE_KINDS = (*flow_run.STOPPED_OUTCOMES, *flow_run.UNFINISHED_OUTCOMES, RUN_ERROR)

CHAT_BRIEF_RELPATH = Path("docs") / "CHAT_BRIEF.json"  # written by routers.flow_build.start_flow_core
CONTROL_RELPATH = Path("docs") / "coder_control.json"  # written by routers.session_product.set_coder_control
FLOW_ERROR_RELPATH = Path("docs") / "FLOW_ERROR.json"  # written by routers.flow_build._run_flow_build
SAVED_FILE = "SAVED.json"  # in the QA root, written by flow_package.save_to_builds
WRITER_PROGRESS_RELPATH = Path("docs") / "writer_progress.jsonl"  # flow.codewhale_worker, step 7
ACTIVITY_TAIL = 30

#: The product-root files whose last write is engine activity.
_ACTIVITY_FILES = (
    flow_run.FLOW_RUN_RELPATH,
    CHAT_BRIEF_RELPATH,
    FLOW_ERROR_RELPATH,
    Path(architect_order.ORDER_RELPATH),
    brief_compiler.BRIEF_RELPATH,
    work_plan.PLAN_RELPATH,
    Path(plan_review.REVIEW_RELPATH),
    Path(build_receipt.RECEIPT_RELPATH),
    store_gate.GATE_RELPATH,
    WRITER_PROGRESS_RELPATH,
)
_QA_FILES = (
    qa_receipts.BOOT_FILE,
    qa_receipts.TESTER_FILE,
    qa_receipts.GRADER_FILE,
    *qa_receipts.INSPECTION_FILES,
    # written at every answer of the inspector, so an inspection that goes on is seen to go on
    *(inspection.log_name(name, attempt) for name in qa_receipts.INSPECTION_FILES for attempt in (1, 2)),
)


def iso(ts: Optional[float]) -> Optional[str]:
    """A UTC ISO-8601 time from epoch seconds; None stays None."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _mtime(path: Path) -> Optional[float]:
    return path.stat().st_mtime if path.is_file() else None


def _epoch(text: Any) -> Optional[float]:
    """Epoch seconds from an ISO time string the engine wrote; None when it is not one."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def in_progress_step(record: Dict[str, Any], events: List[Dict[str, Any]]) -> int:
    """The step the run is working on, by the record's own order rule.

    With no step recorded yet, steps 2 to 4 are still running and only the
    ledger knows which: the step after the last one that ended (step 2 when
    none has). After a recorded step, the next step is the one after it,
    except that a step 8 that asked for a retry sends the run back to step 7.
    """
    steps = record["steps"]
    if not steps:
        ended = [e["step"] for e in events if e.get("event") == StepEvent.done.value and e.get("step") in runner.STEPS]
        return max(ended) + 1 if ended else runner.STEPS[0]
    last = steps[-1]
    if last["step"] == QA_STEP and last["status"] == RETRY_STATUS:
        return BUILD_STEP
    beside = [e for e in events if e.get("step") in (SEAL_STEP, BUILD_STEP)]
    if last["step"] == SEAL_STEP - 1 and any(e["step"] == BUILD_STEP for e in beside):
        # The Writer builds while step 6 goes on beside him; it is step 6 only where that was refused.
        refused = (beside[-1]["step"], beside[-1].get("event")) == (SEAL_STEP, StepEvent.refused.value)
        return SEAL_STEP if refused else BUILD_STEP
    return min(last["step"] + 1, STEPS_TOTAL)


def retry_rounds(record: Dict[str, Any]) -> int:
    """How many step-8 rounds sent the build back to step 7."""
    return sum(1 for e in record["steps"] if e["step"] == QA_STEP and e["status"] == RETRY_STATUS)


def _ledger_events(workspace: Path, unreadable: List[str]) -> List[Dict[str, Any]]:
    try:
        return Ledger(workspace).read()
    except LedgerError:
        unreadable.append(Path(Ledger(workspace).path).name)
        return []


def _load(loader: Any, root: Path, name: str, errors: Tuple[type, ...], unreadable: List[str]) -> Any:
    """``loader(root)`` when ``root/name`` exists; a refused file is named, never hidden."""
    if not (Path(root) / name).is_file():
        return None
    try:
        return loader(root)
    except errors:
        unreadable.append(Path(name).name)
        return None


def _read_json(path: Path, unreadable: List[str]) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        unreadable.append(path.name)
        return None
    return data if isinstance(data, dict) else None


def step_started_at(record: Dict[str, Any], events: List[Dict[str, Any]], step: int, workspace: Path) -> Optional[float]:
    """When ``step`` started: its last ``STEP_STARTED`` in the ledger for steps 2
    to 4, otherwise the last write of the run record (the end of the step
    before it)."""
    if not record["steps"]:
        starts = [e["at"] for e in events if e.get("step") == step and e.get("event") == StepEvent.started.value]
        return max(starts) if starts else _mtime(Path(workspace) / CHAT_BRIEF_RELPATH)
    if step == BUILD_STEP:
        # Step 6 may be recorded while he builds: his round began with its own line.
        ended = max((e["at"] for e in events if e.get("event") == StepEvent.done.value and e.get("step") != SEAL_STEP), default=0.0)
        starts = [e["at"] for e in events
                  if (e.get("step"), e.get("event")) == (step, StepEvent.started.value) and not e.get("detail") and e["at"] >= ended]
        if starts:
            return max(starts)
    return _mtime(Path(workspace) / flow_run.FLOW_RUN_RELPATH)


def last_event_time(workspace: Path, qa_root: Optional[Path], events: List[Dict[str, Any]]) -> Optional[float]:
    """The engine's last write: the newest ledger line, writer progress line or
    step file."""
    times = [e["at"] for e in events if isinstance(e.get("at"), (int, float))]
    times += [t for t in (_mtime(Path(workspace) / rel) for rel in _ACTIVITY_FILES) if t is not None]
    if qa_root is not None:
        times += [t for t in (_mtime(Path(qa_root) / name) for name in _QA_FILES) if t is not None]
    return max(times) if times else None


def activity_lines(workspace: Path, events: List[Dict[str, Any]], unreadable: List[str]) -> List[Dict[str, Any]]:
    """The tail of what the engine reported: ledger events and the step-7
    writer's progress lines (sanitized when written), oldest first."""
    rows: List[Tuple[float, Dict[str, Any]]] = []
    for e in events:
        text = e["event"] + (f" {e['detail']}" if e.get("detail") else "")
        rows.append((float(e["at"]), {"ts": iso(e["at"]), "role": f"step {e['step']}", "text": text}))
    progress = Path(workspace) / WRITER_PROGRESS_RELPATH
    if progress.is_file():
        for raw in progress.read_text(encoding="utf-8").splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                unreadable.append(progress.name)
                break
            at = _epoch(line.get("ts")) if isinstance(line, dict) else None
            if at is None or not isinstance(line.get("line"), str):
                continue
            rows.append((at, {"ts": iso(at), "role": f"step {BUILD_STEP}", "text": line["line"]}))
    rows.sort(key=lambda row: row[0])
    return [row for _, row in rows[-ACTIVITY_TAIL:]]


def qa_findings(
    tester: qa_receipts.TesterReceipt,
    grader: qa_receipts.GraderReceipt,
    sheet_open: Sequence[str] = (),
    inspections: Sequence[qa_receipts.InspectionReceipt] = (),
) -> Dict[str, Any]:
    """One row per failure the round's receipts name: each unmet probe
    expectation, each item judged not met, each level breach, each fault proven on
    the running product and what could not be tried there. ``notes`` is what
    is left to fix later (the stories that did not hold, what the Grader saw
    beside his list, what the Writer's sheet leaves open): it fails nothing and is only shown."""
    rows: List[Dict[str, Any]] = []
    for result in tester.results:
        for unmet in result.unmet:
            rows.append({"seat": "tester", "item_id": result.item_id, "text": unmet, "evidence": result.observation})
    for one in tester.held_for():
        rows.append({"seat": "tester", "item_id": one.name, "text": one.told(), "evidence": one.said})
    for verdict in grader.verdicts:
        if verdict.verdict != "met":
            rows.append({"seat": "grader", "item_id": verdict.item_id, "text": verdict.why, "evidence": verdict.evidence})
    for breach in grader.level_breaches:
        rows.append({"seat": "grader", "item_id": "", "text": breach, "evidence": ""})
    for said in inspections:
        for item in qa_receipts.proven_faults(said):
            rows.append({"seat": "inspector", "item_id": "", "text": inspection.fault_reason(item), "evidence": item.whose_words})
        for item in qa_receipts.must_be_tried(said):
            rows.append({"seat": "inspector", "item_id": "", "text": f"{inspection.NOT_TRIED_LEAD}{item.key}", "evidence": item.seen})
    return {
        "tester": {"status": tester.status, "reason": tester.reason},
        "grader": {"status": grader.status, "reason": grader.reason},
        "rows": rows,
        "inspections": [{"status": said.status, "not_tried": said.not_tried} for said in inspections],
        "notes": [*store_gate.later_notes(tester, grader), *sheet_open, *(note for said in inspections for note in said.notes)],
    }


def plan_review_facts(review: plan_review.PlanReview) -> Dict[str, Any]:
    """The plan review's decision, its rounds against the budget, every finding
    and the Architect's advice on the coder, for the user."""
    return {
        "decision": review.decision,
        "blocked_reason": review.blocked_reason,
        "rounds": len(review.rounds),
        "budget": plan_review.MAX_ROUNDS,
        "feedback_rounds": sum(1 for r in review.rounds if r.verdict.decision == PLAN_FEEDBACK),
        "findings": [
            {"round": r.round, "check": f.check, "section": f.section, "says": f.says}
            for r in review.rounds
            for f in r.verdict.findings
        ],
        "advice": [r.verdict.advice_on_coder for r in review.rounds if r.verdict.advice_on_coder],
    }


def not_built_reasons(record: Dict[str, Any], receipt: Optional[build_receipt.BuildReceipt]) -> List[str]:
    """Why the last round of a run that ended ``not_built`` did not close, made
    by ``build_round.not_built_facts`` from its build receipt (the same facts
    the Writer was sent); empty for any other outcome."""
    if record["outcome"] != NOT_BUILT_OUTCOME or receipt is None:
        return []
    return build_round.not_built_facts(receipt)


def stop_record(
    record: Dict[str, Any],
    at: int,
    error: Optional[Dict[str, Any]],
    review: Optional[Dict[str, Any]],
    gate: Optional[Dict[str, Any]],
    build_reasons: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """How the run ended, or None while it runs (or once it is store green).

    ``kind`` is one of ``STOP_KINDS``: the run record's ended outcome, or
    ``run_error`` when a step raised and the record stayed ``running``. The
    step is the last recorded step for a step's own verdict and the step in
    progress for an error, the owner's Stop or an interrupted server.
    ``build_reasons`` (``not_built_reasons``) are the facts of the last round
    of a ``not_built`` run; the stop carries them for that kind only. Codes go
    under ``technical`` only."""
    outcome = record["outcome"]
    if outcome in flow_run.STOPPED_OUTCOMES:
        # The owner's Stop or an interrupted server ends a run inside a step
        # that recorded nothing: the step it stopped in is the step in progress.
        kind = outcome
        step = at
    elif outcome in ENDED_OUTCOMES:
        kind = outcome
        step = record["steps"][-1]["step"] if record["steps"] else at
    elif outcome == "running" and error is not None:
        kind = RUN_ERROR
        step = at
    else:
        return None
    if kind == "plan_blocked" and review is not None:
        fix_rounds = review["feedback_rounds"]
    else:
        fix_rounds = retry_rounds(record)
    failed_checks = [c.get("check") for c in (gate or {}).get("checks", []) if c.get("state") != store_gate.PASSED]
    blocked_reason = (review or {}).get("blocked_reason") if kind == "plan_blocked" else None
    codes = [kind] + ([blocked_reason] if blocked_reason else []) + (failed_checks if kind == "not_ready" else [])
    error_class = (error or {}).get("error") if kind == RUN_ERROR else None
    if error_class:
        codes.append(str(error_class))
    return {
        "kind": kind,
        "step": str(step),
        "step_index": step,
        "steps_total": STEPS_TOTAL,
        "steps_done": step - 1,
        "fix_rounds": fix_rounds,
        "blocked_reason": blocked_reason,
        "failed_checks": failed_checks if kind == "not_ready" else [],
        "build_reasons": list(build_reasons or []) if kind == NOT_BUILT_OUTCOME else [],
        "error_class": error_class,
        "technical": {
            "code": kind,
            "reason_chain": codes,
            "message": str((error or {}).get("message") or "") if kind == RUN_ERROR else "",
        },
    }


def server_actions(
    in_flight: bool,
    chat_brief: Optional[Dict[str, Any]],
    stop_kind: Optional[str] = None,
    store_green: bool = False,
    built: bool = False,
) -> List[str]:
    """The actions the server accepts now, by the routes that exist: a status
    read always; Stop while the run is in flight; Try again on a stop that
    ``flow_run.reopen`` picks up (``REOPENABLE_KINDS``); the download once the
    run is store green, and a copy of what a stopped run has ``built``; a fresh start from the
    stored chat brief once no run is in flight (``flow/start`` refuses one
    while a run is in flight)."""
    actions = [CHECK_AGAIN]
    if in_flight:
        actions.append(STOP)
    elif stop_kind in REOPENABLE_KINDS:
        actions += [TRY_AGAIN, COPY] if built else [TRY_AGAIN]
    elif store_green:
        actions.append(DOWNLOAD)
    if not in_flight and chat_brief is not None:
        actions.append(START_OVER)
    return actions


def status_facts(
    workspace: Path,
    qa_root: Optional[Path],
    record: Dict[str, Any],
    *,
    level: Optional[str],
    step_timeout_s: float,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Every fact of ``FACT_KEYS``, from the engine's files.

    ``record`` is the run record ``flow_adapter.read_flow_run`` read;
    ``level`` is the plan review's level (null before step 5);
    ``step_timeout_s`` is the step-7 limit the run was given."""
    workspace = Path(workspace)
    clock = time.time() if now is None else now
    unreadable: List[str] = []
    started = record["outcome"] != "not_started"
    events = _ledger_events(workspace, unreadable)
    error = _read_json(workspace / FLOW_ERROR_RELPATH, unreadable) if started else None
    stopped = _read_json(workspace / flow_run.FLOW_STOP_RELPATH, unreadable) if started else None
    control = _read_json(workspace / CONTROL_RELPATH, unreadable)
    chat_brief = _read_json(workspace / CHAT_BRIEF_RELPATH, unreadable)
    order = _load(architect_order.load_order, workspace, architect_order.ORDER_RELPATH, (architect_order.OrderError,), unreadable)
    review_model = _load(plan_review.load_review, workspace, plan_review.REVIEW_RELPATH, (plan_review.PlanNotApproved,), unreadable)
    review = plan_review_facts(review_model) if review_model is not None else None
    receipt = _load(build_receipt.load_receipt, workspace, build_receipt.RECEIPT_RELPATH, (build_receipt.ReceiptError,), unreadable)
    gate = _read_json(workspace / store_gate.GATE_RELPATH, unreadable)

    pair = boot = None
    looked: Tuple[qa_receipts.InspectionReceipt, ...] = ()
    if qa_root is not None:
        errors = (qa_receipts.ReceiptMissing, qa_receipts.ReceiptMalformed)
        if (Path(qa_root) / qa_receipts.GRADER_FILE).is_file():
            pair = _load(qa_receipts.load_receipts, Path(qa_root), qa_receipts.TESTER_FILE, errors, unreadable)
        last_round = next((entry for entry in reversed(record.get("steps") or []) if entry["step"] == QA_STEP), None)
        if last_round is not None:
            try:
                looked = flow_run.load_inspections(Path(qa_root), last_round)
            except errors:
                unreadable.append(qa_receipts.INSPECTION_FILE)
        boot = _load(qa_receipts.load_boot_receipt, Path(qa_root), qa_receipts.BOOT_FILE, errors, unreadable)

    at = in_progress_step(record, events) if started else CHAT_STEP
    build_reasons = not_built_reasons(record, receipt) if started else []
    stop = stop_record(record, at, error, review, gate, build_reasons) if started else None
    running = started and record["outcome"] == "running" and stop is None
    running_step = at if running else None
    if record["outcome"] == "store_green":
        steps_done = STEPS_TOTAL
    elif stop is not None:
        steps_done = stop["steps_done"]
    else:
        steps_done = at - 1 if started else 0

    step_start = step_started_at(record, events, at, workspace) if running else None
    deadline = None
    if running_step == BUILD_STEP and step_start is not None:
        # Each pass of the Writer has the whole limit; a further pass is a
        # step 7 start of its own in the ledger.
        starts = [e["at"] for e in events if e.get("step") == BUILD_STEP and e.get("event") == StepEvent.started.value]
        deadline = {
            "anchor": "STEP_STARTED",
            "ceiling_s": step_timeout_s,
            "deadline_in_s": max(0.0, step_timeout_s - (clock - max([step_start, *starts]))),
        }
    started_at = _mtime(workspace / CHAT_BRIEF_RELPATH) if started else None
    if started and started_at is None and events:
        started_at = min(e["at"] for e in events)

    return {
        "running_step": running_step,
        "steps_done": steps_done,
        "steps_total": STEPS_TOTAL,
        "started_at": iso(started_at),
        "step_started_at": iso(step_start),
        "last_event_at": iso(last_event_time(workspace, qa_root, events)) if started else None,
        "deadline": deadline,
        "stop": stop,
        "hold_reasons": qa_round.hold_reasons(*pair, looked) if pair is not None and record["outcome"] == "held_qa" else [],
        "build_reasons": build_reasons,
        "qa_findings": (
            qa_findings(*pair, sheet_open=receipt.sheet_open if receipt is not None else (), inspections=looked) if pair is not None else None
        ),
        # What a finished platform may be called, with all that was not proven of it.
        # What was tried of it and what was not, with the time the tests took.
        "quality": quality_report.load(qa_root, record["build_id"]) if started and qa_root is not None else None,
        "label": pilot_label.label(record, order.level if order is not None else level),
        "qa_budget": flow_run.rounds_allowed(record["steps"]),
        "plan_review": review,
        "build_receipt": (
            {
                "status": receipt.status,
                "round": receipt.round,
                "files_written": len(receipt.files_written),
                "manifest_missing": list(receipt.manifest_missing),
                "environment_missing": list(receipt.environment_missing),
                "selftest": receipt.selftest.model_dump(mode="json"),
            }
            if receipt is not None
            else None
        ),
        "boot": (
            {"booted": boot.booted, "host": boot.host, "health": boot.health, "output_tail": boot.output_tail}
            if boot is not None
            else None
        ),
        # Where a finished product was saved, or why it was not (``flow_package``).
        "saved": _read_json(Path(qa_root) / SAVED_FILE, unreadable) if qa_root is not None else None,
        "activity_log": activity_lines(workspace, events, unreadable),
        "order": order.model_dump(mode="json") if order is not None else None,
        "chat_brief": chat_brief,
        "product_name": order.product_name if order is not None else None,
        "level": level or (order.level if order is not None else None) or (chat_brief or {}).get("level"),
        "actions": server_actions(
            running,
            chat_brief,
            stop["kind"] if stop is not None else None,
            store_green=record["outcome"] == "store_green",
            built=any(entry["step"] == 7 for entry in record.get("steps") or []),
        ),
        # The owner's Stop or an interrupted server: the step it stopped in,
        # who stopped it and when (``docs/FLOW_STOP.json``), else None.
        "stopped": stopped,
        # The last control pressed (``docs/coder_control.json``): stop or run.
        "control": control.get("action") if control is not None else None,
        "unreadable": sorted(set(unreadable)),
    }

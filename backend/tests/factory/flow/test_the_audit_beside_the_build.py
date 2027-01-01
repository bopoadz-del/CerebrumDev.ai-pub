"""The Writer builds while the Architect audits: the run's own driver, with a real step-7 round.

Two unlike products that really run (``audited_products``). The Writer and the Architect are
doubles; the threads, the files, the record and the ledger are real.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from types import SimpleNamespace

import pytest

from app.core.model_ladder import PAYMENT_REFUSED, ModelUnavailable
from app.factory import flow_status_facts
from app.factory.flow import (
    beside_build, build_receipt, build_round, close_declaration, flow_run, plan_audit, plan_review, qa_brief, run_flow,
    work_plan, writer_note,
)
from app.factory.flow.architect_order import load_order
from app.factory.flow.codewhale_worker import WorkerReceipt
from app.factory.flow.ledger import Ledger
from app.factory.flow.llm import CallStopped
from app.factory.flow.qa_gen import generate_testing
from app.factory.flow.step_events import StepEvents
from tests.factory.flow import test_flow_run_step8_9 as step8_9
from tests.factory.flow.audited_products import BUILD, NAMES, Architect, code_of, product_with_a_plan, the_forgotten_field
from tests.factory.flow.build_root import whole_sheet
from tests.factory.flow.role_post import RolePost, role_env
from tests.factory.flow.test_build_round_chain import GREEN, START
from tests.factory.flow.test_qa_gen import SEED
from tests.factory.flow.test_the_first_administrator_proves_it import CODE, PROOFS
from tests.factory.flow.test_the_technical_audit import _tested

SEALING = "write the lists"
#: How long one run may take here; a sound one needs a second or two.
LIMIT_S = 20


class Enough(BaseException):
    """The test has seen what it came for: the run goes no further than step 8."""


def within(seconds, work):
    """What ``work`` gives or raises. Two threads that wait for each other end the test, not the suite."""
    came = []

    def go():
        try:
            came.append((work(), None))
        except BaseException as exc:  # noqa: BLE001 — raised again in the test
            came.append((None, exc))

    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    thread.join(seconds)
    assert came, f"still waiting after {seconds} seconds"
    given, wrong = came[0]
    if wrong is not None:
        raise wrong
    return given


class Seats:
    """The Architect's two jobs beside the build, each held back until the test lets it go."""

    def __init__(self, *corrections, **kw):
        self.auditor = Architect(*corrections, **kw)
        self.audit_may_end, self.lists_may_end = threading.Event(), threading.Event()
        self.audit_may_end.set(), self.lists_may_end.set()
        self.lists, self.fail_lists, self.auditing, self.sealing = 0, 0, threading.Event(), threading.Event()

    def __call__(self, messages):
        if messages[0]["content"] == plan_audit._TEACHING:
            self.auditing.set()
            assert self.audit_may_end.wait(LIMIT_S / 2)
            return self.auditor(messages)
        assert messages[0]["content"] == SEALING
        self.lists += 1
        self.sealing.set()
        assert self.lists_may_end.wait(LIMIT_S / 2)
        if self.lists <= self.fail_lists:
            raise ValueError("the provider is away")
        return {"ok": True}


class Writer:
    """Builds what the plan he was given says; where a note is there when he looks, he builds
    that. ``looks`` is what he does before he looks: a test's hand on the other side."""

    def __init__(self, name, looks=None, tests=None):
        self.name, self.looks, self.tests, self.prompts, self.saw = name, looks, tests, [], []

    def __call__(self, prompt, root, **_kw):
        self.prompts.append(prompt)
        if self.looks:
            self.looks(len(self.prompts))
        note = root / writer_note.NOTE_RELPATH
        there = note.is_file()
        self.saw.append(there)
        for path, text in code_of(self.name, corrected=there).items():
            (root / path).write_text(text, encoding="utf-8")
        environment = [{"id": item["id"], "paths": [next(iter(code_of(self.name, corrected=there)))]} for item in build_receipt.declared_environment_items(load_order(root).level)]
        said = {"start": START, "environment": environment, "test_command": GREEN, close_declaration.SHEET: whole_sheet(root)}
        if there:
            said["note"] = hashlib.sha256(note.read_bytes()).hexdigest()
        (root / close_declaration.CLOSE_DECLARATION_RELPATH).write_text(json.dumps(said), encoding="utf-8")
        return WorkerReceipt(status="completed", termination_reason=None, provider="fake", model="fake", error=None)


def _lists(product_root, qa_root, llm, *, build_id, reply_returns):
    """Step 6's own writing, short: one question, then the seal, with the tests of the plan in force."""
    review = plan_review.require_approved(product_root)
    llm([{"role": "system", "content": SEALING}])
    order = load_order(product_root)
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion="a sealed criterion", evidence="a sealed place")]
    step8_9.seal_brief(qa_root, level=order.level, build_id=build_id, grading=grading)
    plan = work_plan.parse_plan((product_root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    (qa_root / "tests_of.json").write_text(json.dumps([review.plan_in_force, generate_testing(plan, order, order.level, SEED).module_text]), encoding="utf-8")
    return qa_root / qa_brief.QA_BRIEF_NAME


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(flow_run.qa_brief, "write_qa_brief", _lists)
    monkeypatch.setattr(run_flow, "WAITS_S", (0.05, 0.05))
    monkeypatch.setattr(flow_run, "run_step8", lambda *a, **k: (_ for _ in ()).throw(Enough()))

    def drive(name, seats, writer, audit_s=20.0):
        root = tmp_path / "product"
        if not root.exists():
            product_with_a_plan(root, name)
        monkeypatch.setattr(build_round, "run_worker_job_with_stall_retry", writer)
        try:
            return within(LIMIT_S, lambda: run_flow.drive(
                {}, root, tmp_path / "qa", tmp_path / "store", session_id="s", timeout_s=30, evidence_max_bytes=10,
                boot_timeout_s=5, env=role_env(), post=RolePost(architect=seats), audit_s=audit_s))
        except Enough:
            return flow_run.load_flow_run(root)

    drive.root, drive.qa = tmp_path / "product", tmp_path / "qa"
    return drive


def _steps(record):
    return [entry["step"] for entry in record["steps"]]


def _lines(root):
    return [(e["step"], e["event"]) for e in Ledger(root).read()]


@pytest.mark.parametrize("name", NAMES)
def test_a_correction_made_while_he_builds_is_in_the_plan_the_note_the_tests_and_the_code(tmp_path, run, name):
    key, _setting, field, *_ = PROOFS[name]
    seats = Seats(the_forgotten_field(name))
    seats.audit_may_end.clear()
    begun = []

    def looks(_pass):
        begun.append(seats.auditing.wait(LIMIT_S / 2))  # he is at work, and the audit goes on
        assert not (run.root / writer_note.NOTE_RELPATH).exists()
        seats.audit_may_end.set()
        until = time.monotonic() + LIMIT_S / 2
        while not (run.root / writer_note.NOTE_RELPATH).is_file() and time.monotonic() < until:
            time.sleep(0.01)

    writer = Writer(name, looks)
    record = run(name, seats, writer)
    assert begun == [True] and _steps(record) == [2, 3, 4, 5, 6, 7] and record["steps"][-1]["status"] == "BUILT"
    # his first message says that it will come, where, when to look, that it wins and who else must hear of it
    first = writer.prompts[0]
    for said in ("goes through the technical part of the plan now", writer_note.NOTE_RELPATH.as_posix(), "after each part you finish",
                 "always once more before you close", "wins over the technical part", "do not wait for it", "hand on to each helper",
                 "needs no answer", "stay as they are", '"note"'):
        assert said in first
    assert CODE not in first and len(writer.prompts) == 1
    # in the locked plan, in his folder, in the tests and in the finished code
    plan = work_plan.parse_plan((run.root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    assert next(r for r in plan.routes if r.key() == key).sample[field] == CODE
    assert field in (run.root / writer_note.NOTE_RELPATH).read_text(encoding="utf-8")
    in_force, tests = json.loads((run.qa / "tests_of.json").read_text(encoding="utf-8"))
    assert in_force == plan_review.require_approved(run.root).plan_in_force and CODE in tests
    code = tmp_path / "built" / "code"
    code.mkdir(parents=True)
    for path in code_of(name, corrected=True):
        (code / path).write_text((run.root / path).read_text(encoding="utf-8"), encoding="utf-8")
    assert _tested(run.root, tmp_path / "built", name, plan) == "PASS"
    assert not [line for line in build_receipt.load_receipt(run.root).sheet_open if "note" in line or "Architect" in line]
    lines = _lines(run.root)
    assert lines.index((7, "STEP_STARTED")) < lines.index((6, "STEP_DONE")) < lines.index((7, "STEP_DONE"))


@pytest.mark.parametrize("name", NAMES)
def test_he_cannot_close_before_the_note(run, name):
    """He is done before the audit is: the build waits, and he comes back once to read."""
    seats, closed = Seats(the_forgotten_field(name)), []
    seats.audit_may_end.clear()

    def looks(n):
        if n == 1:
            threading.Timer(0.6, lambda: (closed.append((run.root / build_receipt.RECEIPT_RELPATH).exists()), seats.audit_may_end.set())).start()

    writer = Writer(name, looks)
    record = run(name, seats, writer)
    assert closed == [False] and writer.saw == [False, True] and record["steps"][-1]["status"] == "BUILT"
    # the second message has the plan as it is now, and speaks of the note as of one that is there
    assert CODE in writer.prompts[1] and "A note to you stands at" in writer.prompts[1] and "Your last pass did not close" in writer.prompts[1]


@pytest.mark.parametrize("name", NAMES)
def test_when_the_audits_time_runs_out_nobody_waits_longer(run, name):
    seats = Seats()
    seats.audit_may_end.clear()
    writer = Writer(name, lambda n: None)
    started = time.monotonic()
    record = run(name, seats, writer, audit_s=0.5)
    seats.audit_may_end.set()
    assert time.monotonic() - started < 15 and record["steps"][-1]["status"] == "BUILT"
    note = (run.root / writer_note.NOTE_RELPATH).read_text(encoding="utf-8")
    assert "did not finish" in note and "corrected nothing" not in note
    assert any("did not get to" in line for line in build_receipt.load_receipt(run.root).sheet_open)


@pytest.mark.parametrize("name, fault", [(NAMES[0], "no route closes a site"), (NAMES[1], "a paper can never be given back")])
def test_a_fault_in_the_plan_itself_stands_on_the_finished_build(run, name, fault):
    record = run(name, Seats(faults=[fault]), Writer(name))
    assert record["steps"][-1]["status"] == "BUILT"
    receipt = build_receipt.load_receipt(run.root)
    assert any(fault in line for line in receipt.sheet_open)
    # It is kept apart too, so the label names it (pilot_label.not_proven).
    assert [line for line in receipt.plan_open if fault in line] and set(receipt.plan_open) <= set(receipt.sheet_open)


@pytest.mark.parametrize("name", NAMES)
def test_lists_that_fail_are_written_again_and_nothing_is_built_twice(run, name):
    seats = Seats(the_forgotten_field(name))
    seats.fail_lists = 2
    writer = Writer(name)
    record = run(name, seats, writer)
    assert _steps(record)[-2:] == [6, 7] and seats.lists == 3
    assert [line for line in _lines(run.root) if line == (6, "STEP_REFUSED")] == [(6, "STEP_REFUSED")] * 2


@pytest.mark.parametrize("name", NAMES)
def test_when_only_the_lists_failed_the_closed_build_is_kept_for_the_next_try(run, name):
    seats, writer = Seats(the_forgotten_field(name)), Writer(name)
    seats.fail_lists = 3
    with pytest.raises(ValueError, match="the provider is away"):
        run(name, seats, writer)
    built, asked = len(writer.prompts), len(seats.auditor.asked)
    record = flow_run.load_flow_run(run.root)
    assert _steps(record) == [2, 3, 4, 5] and build_receipt.load_receipt(run.root).status == "BUILT"
    assert flow_status_facts.in_progress_step(record, Ledger(run.root).read()) == 6
    record = run(name, seats, writer)
    assert _steps(record) == [2, 3, 4, 5, 6, 7] and record["steps"][-1]["status"] == "BUILT"
    assert (len(writer.prompts), len(seats.auditor.asked)) == (built, asked)  # nobody builds or audits again


# where the Architect is when it is pressed, and whether the Writer is still at work or has just closed
@pytest.mark.parametrize("held, at_work", [("audit_may_end", True), ("audit_may_end", False), ("lists_may_end", True), ("lists_may_end", False)])
@pytest.mark.parametrize("name", NAMES)
def test_a_stop_while_both_work_leaves_the_files_at_rest_and_going_on_ends_well(run, name, held, at_work):
    seats = Seats(the_forgotten_field(name))
    getattr(seats, held).clear()
    begun = seats.auditing if held == "audit_may_end" else seats.sealing

    def looks(n):
        assert begun.wait(LIMIT_S / 2)
        build_receipt.request_stop(run.root, by="the owner", at=1.0)
        if at_work:
            build_receipt.check_stop(run.root)  # as the real worker does while it runs

    writer = Writer(name, looks)
    record = run(name, seats, writer)
    assert record["outcome"] == "owner_stopped" and _steps(record) == [2, 3, 4, 5]
    assert json.loads((run.root / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))["step"] == 7

    def files():
        return {p: p.read_bytes() for folder in (run.root, run.qa) if folder.exists() for p in folder.rglob("*") if p.is_file()}

    rest = files()
    getattr(seats, held).set()  # the model answers now, and nobody is there
    time.sleep(0.5)
    assert files() == rest
    build_receipt.clear_stop(run.root)
    flow_run.reopen(run.root, failed=False)
    audited = plan_audit.load(run.qa, BUILD) is not None
    asked = len(seats.auditor.asked)
    writer = Writer(name)
    record = run(name, seats, writer)
    assert _steps(record) == [2, 3, 4, 5, 6, 7] and record["steps"][-1]["status"] == "BUILT"
    assert audited == (held == "lists_may_end") and (len(seats.auditor.asked) == asked) == audited
    # started again after the note was written, his first message says that it is there
    if audited and not at_work:
        assert writer.prompts == []  # his build had closed, and is not built again
    else:
        assert ("A note to you stands at" in writer.prompts[0]) == audited


@pytest.mark.parametrize("name", NAMES)
def test_the_page_shows_the_writer_at_work_while_step_6_goes_on(run, name):
    seats, seen = Seats(), []
    seats.lists_may_end.clear()

    def looks(_n):
        assert seats.sealing.wait(LIMIT_S / 2)
        events = Ledger(run.root).read()
        record = flow_run.load_flow_run(run.root)
        seen.append((flow_status_facts.in_progress_step(record, events), flow_status_facts.step_started_at(record, events, 7, run.root)))
        seats.lists_may_end.set()

    run(name, seats, Writer(name, looks))
    events = Ledger(run.root).read()
    begun = next(e["at"] for e in events if (e["step"], e["event"]) == (7, "STEP_STARTED"))
    assert seen == [(7, begun)]
    # step 6 recorded meanwhile moves neither
    record = flow_run.load_flow_run(run.root)
    record["steps"] = record["steps"][:5]
    until = [e for e in events if (e["step"], e["event"]) not in ((7, "STEP_DONE"), (8, "STEP_STARTED"))]
    assert flow_status_facts.in_progress_step(record, until) == 7 and flow_status_facts.step_started_at(record, until, 7, run.root) == begun


@pytest.mark.parametrize("name", NAMES)
def test_with_no_time_for_an_audit_the_steps_run_one_after_the_other_as_before(run, name):
    seats, writer = Seats(), Writer(name)
    record = run(name, seats, writer, audit_s=0)
    assert _steps(record) == [2, 3, 4, 5, 6, 7] and not seats.auditor.asked and "ARCHITECT_NOTE" not in writer.prompts[0]
    lines = _lines(run.root)
    assert lines.index((6, "STEP_DONE")) < lines.index((7, "STEP_STARTED"))


def test_before_the_lists_are_written_a_prompt_needs_the_blind_sentence_and_after_it_no_list_text(tmp_path):
    root, qa = product_with_a_plan(tmp_path / "product", NAMES[0]), tmp_path / "qa"
    assert flow_run.check_blind(f"build it. {qa_brief.BLIND_SENTENCE}", qa, root)
    with pytest.raises(flow_run.BlindRuleBroken, match="sentence is missing"):
        flow_run.check_blind("build it", qa, root)
    flow_run_record = flow_run.load_flow_run(root)
    _lists(root, qa, lambda messages: {}, build_id=BUILD, reply_returns=1)
    flow_run_record["steps"].append({"step": 6, "status": "written", "files": [{"file": "f", "sha256": "0" * 64}]})
    flow_run.write_flow_run(root, flow_run_record)
    with pytest.raises(flow_run.BlindRuleBroken, match="criterion appears"):
        flow_run.check_blind(f"{qa_brief.BLIND_SENTENCE} a sealed criterion", qa, root)


def test_what_goes_wrong_before_the_note_is_told_at_once_and_what_goes_wrong_after_it_when_he_closed():
    def before(_side):
        raise beside_build.SealFailed("no audit")

    def after(side):
        side.note_is_there()
        raise beside_build.SealFailed("no lists")

    with pytest.raises(beside_build.SealFailed, match="no audit"):
        within(5, beside_build.Beside(None, before, lambda: False).wait_note)
    side = beside_build.Beside(None, after, lambda: False)
    within(5, side.wait_note)
    time.sleep(0.1)
    within(5, side.wait_note)
    with pytest.raises(beside_build.SealFailed, match="no lists"):
        within(5, side.wait_sealed)
    assert side.gone() is False
    within(5, side.leave)
    assert side.gone() is True
    with pytest.raises(CallStopped):
        side.ask([])


@pytest.mark.parametrize("install, receipt, built_again", [
    (0, None, False), (3, None, None), (0, "not a receipt", True), (0, {"round": 2}, True), (0, {"build_id": "c" * 32}, True),
])
@pytest.mark.parametrize("name", NAMES)
def test_only_this_rounds_own_closed_build_is_taken_as_it_stands(run, monkeypatch, name, install, receipt, built_again):
    """The lists failed after it had closed. What stands on disk is recorded with its requirements
    installed again; where it is another round's, another build's or unreadable, it is built."""
    seats = Seats()
    seats.fail_lists = 3
    with pytest.raises(ValueError):
        run(name, seats, Writer(name))
    path = run.root / build_receipt.RECEIPT_RELPATH
    if receipt is not None:
        path.write_text(receipt if isinstance(receipt, str) else json.dumps({**json.loads(path.read_text(encoding="utf-8")), **receipt}), encoding="utf-8")
    installed = []

    def again(root, timeout_s):
        installed.append(root)
        return SimpleNamespace(exit_code=install)

    monkeypatch.setattr(build_round, "install_requirements", again)
    writer = Writer(name)
    if built_again is None:
        with pytest.raises(build_round.WorkerPassNotBuilt, match="did not install again"):
            run(name, seats, writer)
        return
    record = run(name, seats, writer)
    assert record["steps"][-1]["status"] == "BUILT" and bool(writer.prompts) == built_again == (not installed)


def _sealing(root, work, gone=lambda: False):
    events = StepEvents(root, "s", BUILD)
    started = time.monotonic()
    try:
        within(10, lambda: run_flow._until_sealed(root, work, events, gone))
        ended = None
    except BaseException as exc:  # noqa: BLE001 — the test asks which one it is
        ended = exc
    return ended, time.monotonic() - started


@pytest.mark.parametrize("who", ["the round left", "the owner stopped"])
def test_the_wait_before_another_try_ends_at_once_when_nobody_needs_it(tmp_path, monkeypatch, who):
    monkeypatch.setattr(run_flow, "WAITS_S", (30.0,))
    tried, left = [], []

    def work():
        tried.append(1)
        if who == "the round left":
            left.append(1)
        else:
            build_receipt.request_stop(tmp_path, by="the owner", at=1.0)
        raise ValueError("away")

    ended, took = _sealing(tmp_path, work, lambda: bool(left))
    assert isinstance(ended, beside_build.Left if left else build_receipt.OwnerStopped) and tried == [1] and took < 5


@pytest.mark.parametrize("waits", [(0.6,), (0.3, 0.4)])
def test_between_two_tries_there_is_a_wait_and_after_the_last_one_the_error_is_told(tmp_path, monkeypatch, waits):
    monkeypatch.setattr(run_flow, "WAITS_S", waits)
    tried = []
    ended, took = _sealing(tmp_path, lambda: tried.append(1) or [][0])
    assert isinstance(ended, beside_build.SealFailed) and isinstance(ended.__cause__, IndexError) and len(tried) == len(waits) + 1 and took >= sum(waits)


@pytest.mark.parametrize("error, told", [
    (CallStopped("stop"), CallStopped), (ModelUnavailable(PAYMENT_REFUSED, "no account"), beside_build.SealFailed),
])
def test_a_stop_and_a_model_with_no_account_are_not_tried_again(tmp_path, error, told):
    tried = []

    def work():
        tried.append(1)
        raise error

    ended, took = _sealing(tmp_path, work)
    assert type(ended) is told and tried == [1] and took < 5
    assert ((6, "STEP_REFUSED") in _lines(tmp_path)) == (told is beside_build.SealFailed)


@pytest.mark.parametrize("name", NAMES)
def test_an_audit_that_is_left_ends_at_once_though_no_model_answers(tmp_path, name):
    root, qa = product_with_a_plan(tmp_path / "product", name), tmp_path / "qa"
    seats = Seats()
    seats.audit_may_end.clear()
    side = beside_build.Beside(
        seats, lambda side: plan_audit.audit_and_lock(root, qa, BUILD, llm=side.ask, limit_s=8.0, should_stop=side.gone), lambda: False)
    side.start()
    assert seats.auditing.wait(5)
    started = time.monotonic()
    within(5, side.leave)
    assert time.monotonic() - started < 3 and not side._thread.is_alive()
    seats.audit_may_end.set()
    assert plan_audit.load(qa, BUILD) is None and not (root / writer_note.NOTE_RELPATH).exists()

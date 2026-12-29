"""Chain: a product root with an approved plan, a run record and a sealed QA
brief -> ``build_round.run_step7_round`` -> the moved CodeWhale Writer's pass ->
the close from the Writer's declaration -> the run's step-7 entry.

The Writer is a ``WriterJob`` (``(prompt, root) -> WorkerReceipt``): the moved
CodeWhale worker writes the product files and, at the end of its pass, its
close declaration (``docs/CLOSE_DECLARATION.json``). Code reads that file and
closes the build through ``build_run.close_build`` -- which runs the declared
self-test once in a clean process -- then records the round as the run's step 7.

The run's build id and round come from the record. A retry's facts are the last
step-8 round's failed behaviour only (never its reasons, never list text); every
prompt passes the Blind Rule check before the Writer sees it (first round and
every retry). A pass that did not end well, or a missing/invalid close
declaration, is a named fact for the Writer (``WorkerPassNotBuilt``), never a
closed build. Each refusal happens before any Writer call.

The old JSON loop (``build_loop``/``build_actions``) and its coder sub-agent are
gone; its delegate/accept and blind-sub-agent cases are retired with it (see the
PR body)."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import app.factory.flow.build_round as br
import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import (
    architect_order, brief_compiler, build_run, close_declaration, codewhale_worker, collector, factory_stamp, page_findings, page_walk,
    second_look, writer_continuation,
)
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import RECEIPT_RELPATH, OwnerStopped
from app.factory.flow.codewhale_worker import WorkerReceipt
from app.factory.flow.ledger import Ledger
from app.factory.flow.plan_review import sha256_of
from app.factory.flow.qa_receipts import GraderReceipt, TesterReceipt
from app.factory.flow.qa_round import RoundOutcome
from tests.factory.flow import test_flow_run_step8_9 as step8_9
from tests.factory.flow.build_root import make_root, whole_sheet

BUILD = "b" * 32
START = {"argv": ["run"], "port": 8000, "health": "/health"}
GREEN = [sys.executable, "-c", "print('ok')"]
RED = [sys.executable, "-c", "raise SystemExit(3)"]
ORDER_ONLY = "a line of the user's order that the brief never repeats"
CRITERION = "the sealed grading criterion text that only the Grader holds"

_DEFAULT_DECL = object()


class FakeCodeWhale:
    """A CodeWhale Writer stand-in: a ``WriterJob``. It records every prompt it
    is handed, writes the given product files and (unless told not to) a close
    declaration into the product root, then returns a ``WorkerReceipt`` of the
    given status. No network, no CLI -- the one seam a run drives with a double."""

    def __init__(
        self,
        writes=None,
        *,
        test_command=None,
        declaration=_DEFAULT_DECL,
        status="completed",
        error=None,
        termination_reason=None,
    ):
        self.writes = dict(writes or {})
        self.test_command = list(test_command) if test_command is not None else list(GREEN)
        self.declaration = declaration
        self.status = status
        self.error = error
        self.termination_reason = termination_reason
        self.prompts = []

    def __call__(self, prompt, root):
        from pathlib import Path

        self.prompts.append(prompt)
        root = Path(root)
        for rel, content in self.writes.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        decl = self.declaration
        if decl is _DEFAULT_DECL:
            decl = {"start": START, "environment": [], "test_command": self.test_command}
        if isinstance(decl, dict) and close_declaration.SHEET not in decl:
            decl = {**decl, close_declaration.SHEET: whole_sheet(root)}
        if decl is not None:
            path = root / close_declaration.CLOSE_DECLARATION_RELPATH
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(decl), encoding="utf-8")
        return WorkerReceipt(
            status=self.status,
            termination_reason=self.termination_reason,
            provider="fake",
            model="fake",
            error=self.error,
        )


def _product(tmp_path, level, steps, paths=("svc/a.py",), records=()):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    make_root(product, list(paths), level=level, write_files=False, records=list(records))
    order = architect_order.load_order(product)
    order = order.model_copy(update={"unassigned_requirements": [ORDER_ONLY]})
    architect_order.write_order(product, order)
    brief_compiler.write_brief(product, order, collector.load_collection(product))
    plan_review.write_review(
        product,
        plan_review.PlanReview(
            build_id=BUILD,
            level=level,
            decision="approved",
            blocked_reason=None,
            approved_plan_sha256=plan_review.sha256_of(product / plan_review.PLAN_RELPATH),
            approved_plan_json_sha256=plan_review.sha256_of(product / plan_review.PLAN_JSON_RELPATH),
            approved_order_sha256=plan_review.sha256_of(product / plan_review.ORDER_RELPATH),
            approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
            coder_trace="absent",
            rounds=[],
        ),
    )
    entries = [
        {"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]} for n, s in steps
    ]
    flow_run.write_flow_run(product, {"build_id": BUILD, "outcome": "running", "steps": entries})
    # Grading-only brief plus the code-generated Testing List, sealed the way
    # step 6 does. The generated module is not run here (the step-8 gate test
    # doubles the Tester); step 7's blind check only loads the brief.
    grading = [
        qa_brief.GradingItem(
            id="g1", covers=[{"level_item": 0}], criterion=CRITERION, evidence="the product's files"
        )
    ]
    step8_9.seal_brief(qa, level=level, build_id=BUILD, grading=grading)
    return product, qa


def _outcome(status, round_, feedback, reasons=()):
    tester = TesterReceipt(
        build_id=BUILD, fingerprint="f", status="FAIL", results=[], reason="a probe failed"
    )
    grader = GraderReceipt(
        build_id=BUILD,
        fingerprint="f",
        level="prototype",
        status="FAIL",
        verdicts=[],
        reason="an item not met",
    )
    return RoundOutcome(status, round_, tester, grader, list(feedback), list(reasons))


def _writer(paths, **kw):
    """A CodeWhale double that writes ``paths`` and a default close declaration."""
    return FakeCodeWhale({p: f"{p}\n" for p in paths}, **kw)


def _round(product, qa, writer, retry, timeout_s=30):
    return br.run_step7_round(product, qa, writer_job=writer, retry=retry, timeout_s=timeout_s)


FIRST = [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")]
AFTER_RETRY = FIRST + [(7, "BUILT"), (8, "RETRY")]


@pytest.mark.parametrize(
    "level,paths", [("prototype", ["svc/a.py"]), ("pilot", ["pkg/x.py", "pkg/y.py"])]
)
def test_the_first_round_runs_under_the_records_build_and_round_one_with_no_qa_facts(
    tmp_path, level, paths
):
    product, qa = _product(tmp_path, level, FIRST, paths)
    writer = _writer(paths)
    _record, receipt = _round(product, qa, writer, None)
    assert (receipt.build_id, receipt.round) == (BUILD, 1)
    assert (product / RECEIPT_RELPATH).is_file()
    prompt = writer.prompts[0]
    lead = br.retry_facts.__defaults__[0].read_text(encoding="utf-8")
    # The prompt passes the Blind Rule, and it carries the close-declaration
    # instructions so the Writer knows where and what to write.
    assert BLIND_SENTENCE in prompt
    assert close_declaration.CLOSE_DECLARATION_RELPATH.as_posix() in prompt
    # The environment ids named to the Writer are this build's level's, read
    # from the order on disk: a prototype Writer is told to declare none, a
    # pilot Writer its level's ids, never the other level's line.
    other = {"prototype": "pilot", "pilot": "prototype"}[level]
    assert close_declaration.environment_instruction(level) in prompt
    assert close_declaration.environment_instruction(other) not in prompt
    assert close_declaration.selftest_instruction() in prompt
    assert "Step 8, round" not in prompt and "Step 8, round" in lead


@pytest.mark.parametrize(
    "feedback",
    [[ORDER_ONLY], [ORDER_ONLY, "the product does not start with its declared start command"]],
)
def test_a_retry_gives_the_writer_the_failed_behaviour_only_and_runs_as_round_two(
    tmp_path, feedback
):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    secret = f"t1: expected status 200 at /svc_a; {CRITERION}"
    writer = _writer(["svc/a.py"])
    facts = br.retry_facts(flow_run.load_flow_run(product), _outcome("RETRY", 1, feedback))
    _record, receipt = _round(
        product, qa, writer, _outcome("RETRY", 1, feedback, reasons=[secret, "g1: why"])
    )
    assert (receipt.build_id, receipt.round) == (BUILD, 2)
    prompt = writer.prompts[0]
    assert facts[0] == "Step 8, round 1: " + facts[0].split(": ", 1)[1] and facts[1:] == feedback
    assert all(line in prompt for line in facts)
    # The retry prompt is Blind-checked too: no sealed list text reaches the Writer.
    assert secret not in prompt and "g1: why" not in prompt and CRITERION not in prompt
    assert BLIND_SENTENCE in prompt


@pytest.mark.parametrize("leak", [CRITERION, f"make this hold: {CRITERION}"])
def test_feedback_carrying_sealed_list_text_is_refused_before_any_writer_call(tmp_path, leak):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    writer = _writer(["svc/a.py"])
    with pytest.raises(flow_run.BlindRuleBroken):
        _round(product, qa, writer, _outcome("RETRY", 1, [leak]))
    assert writer.prompts == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize(
    "steps,retry,match",
    [
        (FIRST, _outcome("RETRY", 1, [ORDER_ONLY]), "no step-8 round has run"),
        (FIRST + [(7, "BUILT"), (8, "RETRY")], None, "its outcome must be passed"),
        (AFTER_RETRY, _outcome("HOLD", 1, [ORDER_ONLY]), "only after a RETRY"),
        (FIRST + [(7, "BUILT"), (8, "PASS")], _outcome("RETRY", 1, [ORDER_ONLY]), "recorded PASS"),
        (AFTER_RETRY, _outcome("RETRY", 2, [ORDER_ONLY]), "round 2, the last round run is 1"),
        (AFTER_RETRY, _outcome("RETRY", 1, []), "no failed behaviour"),
    ],
)
def test_qa_feedback_that_is_not_the_last_rounds_retry_is_refused_before_any_writer_call(
    tmp_path, steps, retry, match
):
    product, qa = _product(tmp_path, "prototype", steps)
    writer = _writer(["svc/a.py"])
    with pytest.raises(br.RetryOutOfTurn, match=match):
        _round(product, qa, writer, retry)
    assert writer.prompts == []


@pytest.mark.parametrize(
    "steps,outcome,error",
    [
        (AFTER_RETRY + [(7, "BUILT"), (8, "RETRY")], "running", flow_run.FlowRunInvalid),
        (AFTER_RETRY, "held_qa", flow_run.RunNotRunning),
    ],
)
def test_no_round_past_the_cap_or_after_the_run_ended(tmp_path, steps, outcome, error):
    product, qa = _product(tmp_path, "prototype", FIRST)
    entries = [
        {"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]} for n, s in steps
    ]
    flow_run.write_flow_run(product, {"build_id": BUILD, "outcome": outcome, "steps": entries})
    writer = _writer(["svc/a.py"])
    with pytest.raises(error):
        _round(product, qa, writer, _outcome("RETRY", 2, [ORDER_ONLY]))
    assert writer.prompts == []


@pytest.mark.parametrize("inside", ["qa", "docs/qa"])
def test_a_qa_root_inside_the_product_is_refused_before_any_writer_call(tmp_path, inside):
    product, _qa = _product(tmp_path, "prototype", FIRST)
    writer = _writer(["svc/a.py"])
    with pytest.raises(qa_brief.QaRootInsideProduct):
        _round(product, product / inside, writer, None)
    assert writer.prompts == []


@pytest.mark.parametrize("round_", [1, 2])
def test_the_lead_line_comes_from_the_json_hints(tmp_path, round_):
    hints = tmp_path / "hints.json"
    hints.write_text('{"lead": "round {round} lead"}', encoding="utf-8")
    steps = FIRST + [(7, "BUILT"), (8, "RETRY")] * round_
    record = {"build_id": BUILD, "steps": [{"step": n, "status": s} for n, s in steps]}
    assert br.retry_facts(record, _outcome("RETRY", round_, [ORDER_ONLY]), hints) == [
        f"round {round_} lead",
        ORDER_ONLY,
    ]


@pytest.mark.parametrize(
    "steps,retry,selftest,status,outcome",
    [
        (FIRST, None, GREEN, "BUILT", "running"),
        # a round whose passes are spent and still red ends the run not_built
        (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]), RED, "NOT_BUILT", "not_built"),
    ],
)
def test_the_round_is_recorded_as_the_runs_step_7_from_the_receipt_it_wrote(
    tmp_path, steps, retry, selftest, status, outcome
):
    product, qa = _product(tmp_path, "prototype", steps)
    writer = _writer(["svc/a.py"], test_command=selftest)
    record, receipt = _round(product, qa, writer, retry)
    assert receipt.status == status
    assert record == flow_run.load_flow_run(product)
    assert len(record["steps"]) == len(steps) + 1 and record["outcome"] == outcome
    assert record["steps"][-1] == {
        "step": 7,
        "status": status,
        "files": [{"file": RECEIPT_RELPATH, "sha256": sha256_of(product / RECEIPT_RELPATH)}],
    }


@pytest.mark.parametrize(
    "writer,match",
    [
        # A pass that did not end well is never closed as built (R-b).
        (
            FakeCodeWhale({"svc/a.py": "x\n"}, status="error", termination_reason="cli_crash",
                          error="the CLI crashed"),
            "did not end well",
        ),
        # A pass that ended well but wrote no close declaration.
        (FakeCodeWhale({"svc/a.py": "x\n"}, declaration=None), "no close declaration"),
        # A pass whose close declaration does not meet the form.
        (
            FakeCodeWhale({"svc/a.py": "x\n"}, declaration={"start": START, "environment": []}),
            "does not meet the form",
        ),
    ],
)
def test_a_pass_not_closed_as_built_records_no_step_7_and_names_the_fact(tmp_path, writer, match):
    product, qa = _product(tmp_path, "prototype", FIRST)
    before = flow_run.load_flow_run(product)
    with pytest.raises(br.WorkerPassNotBuilt, match=match):
        _round(product, qa, writer, None)
    assert flow_run.load_flow_run(product) == before
    assert not (product / RECEIPT_RELPATH).exists()


class _TesterRan(Exception):
    pass


@pytest.mark.parametrize("steps", [FIRST, AFTER_RETRY])
def test_the_tester_runs_only_after_the_round_recorded_step_7(tmp_path, monkeypatch, steps):
    """Spec C, sequential gates: the Tester cannot run before step 7 ends.
    ``flow_run.run_step8`` refuses, before the Tester is called, a record whose
    last step is not 7; once this round records step 7 the same call reaches
    the Tester."""
    product, qa = _product(tmp_path, "prototype", steps)
    retry = _outcome("RETRY", 1, [ORDER_ONLY]) if steps == AFTER_RETRY else None
    calls = []

    def tester(*args, **kwargs):
        calls.append(args)
        raise _TesterRan()

    monkeypatch.setattr(flow_run.qa_round, "run_qa_round", tester)
    step8 = dict(llm=object(), evidence_max_bytes=100_000, boot_timeout_s=20)
    before = flow_run.load_flow_run(product)
    with pytest.raises(flow_run.FlowRunInvalid, match="step 8 cannot follow step"):
        flow_run.run_step8(product, qa, **step8)
    assert calls == [] and flow_run.load_flow_run(product) == before

    _round(product, qa, _writer(["svc/a.py"]), retry)
    with pytest.raises(_TesterRan):
        flow_run.run_step8(product, qa, **step8)
    assert len(calls) == 1


# --- #418 grade 1, fault 3 and the also-fix: the outcome's types and its build ---


def _other_build(outcome, which):
    receipt = getattr(outcome, which).model_copy(update={"build_id": "c" * 32})
    return dataclasses.replace(outcome, **{which: receipt})


@pytest.mark.parametrize(
    "retry,match",
    [
        (dataclasses.replace(_outcome("RETRY", 1, [ORDER_ONLY]), round=True), "not a whole number"),
        (dataclasses.replace(_outcome("RETRY", 1, [ORDER_ONLY]), round="1"), "not a whole number"),
        (dataclasses.replace(_outcome("RETRY", 1, []), feedback="abc"), "non-empty text lines"),
        (_outcome("RETRY", 1, [ORDER_ONLY, " "]), "non-empty text lines"),
        (_outcome("RETRY", 1, [ORDER_ONLY, 7]), "non-empty text lines"),
        ({"status": "RETRY", "round": 1, "feedback": [ORDER_ONLY]}, "not a step-8 round outcome"),
        (_other_build(_outcome("RETRY", 1, [ORDER_ONLY]), "tester"), "Tester receipt is of build"),
        (_other_build(_outcome("RETRY", 1, [ORDER_ONLY]), "grader"), "Grader receipt is of build"),
    ],
)
def test_an_outcome_of_the_wrong_form_or_another_build_is_refused_before_any_writer_call(
    tmp_path, retry, match
):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    writer = _writer(["svc/a.py"])
    with pytest.raises(br.RetryOutOfTurn, match=match):
        _round(product, qa, writer, retry)
    assert writer.prompts == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize("feedback", [[ORDER_ONLY], [ORDER_ONLY, "a second failed behaviour"]])
def test_retry_facts_takes_a_well_formed_outcome_of_this_build(tmp_path, feedback):
    product, _qa = _product(tmp_path, "prototype", AFTER_RETRY)
    facts = br.retry_facts(flow_run.load_flow_run(product), _outcome("RETRY", 1, feedback))
    assert facts[1:] == feedback


# --- step 7 from the role settings: the moved worker, closed from its declaration ---


def _fake_worker_writing(paths, *, declaration=_DEFAULT_DECL, status="completed", error=None):
    """A ``run_worker_job`` double: writes ``paths`` and (by default) a valid
    close declaration into the checkout, records the call, returns a receipt."""
    from pathlib import Path

    seen = {}

    def worker(prompt, checkout_dir, *, tenant_store=None, timeout_s=None, product_id="",
               progress=None, **_ignored):
        seen["prompt"] = prompt
        seen["root"] = Path(checkout_dir)
        seen["timeout_s"] = timeout_s
        seen["tenant_store"] = tenant_store
        seen["product_id"] = product_id
        root = Path(checkout_dir)
        for p in paths:
            path = root / p
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{p}\n", encoding="utf-8")
        decl = declaration
        if decl is _DEFAULT_DECL:
            decl = {"start": START, "environment": [], "test_command": GREEN, close_declaration.SHEET: whole_sheet(checkout_dir)}
        if decl is not None:
            path = root / close_declaration.CLOSE_DECLARATION_RELPATH
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(decl), encoding="utf-8")
        return WorkerReceipt(status=status, termination_reason=None, provider="fake",
                             model="fake", error=error)

    return worker, seen


@pytest.mark.parametrize(
    "paths,tenant,pid",
    [(["svc/a.py"], "ts", "pid"), (["pkg/x.py", "pkg/y.py"], None, "")],
)
def test_step7_from_roles_runs_the_moved_worker_and_closes_from_its_declaration(
    tmp_path, monkeypatch, paths, tenant, pid
):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=tuple(paths))
    worker, seen = _fake_worker_writing(paths)
    monkeypatch.setattr(br, "run_worker_job_with_stall_retry", worker)
    record, receipt = br.run_step7_from_roles(
        product, qa, retry=None, timeout_s=30, tenant_store=tenant, product_id=pid
    )
    assert receipt.status == "BUILT" and record["steps"][-1]["step"] == 7
    # The adapter is thin: it hands the worker the Blind-checked prompt and the
    # product root, and threads the run's inputs straight through.
    assert BLIND_SENTENCE in seen["prompt"]
    assert seen["root"] == product and seen["timeout_s"] == 30
    assert seen["tenant_store"] == tenant and seen["product_id"] == pid


@pytest.mark.parametrize("stalls,paths", [(1, ["svc/a.py"]), (1, ["pkg/x.py", "pkg/y.py"]), (2, ["svc/a.py"])])
def test_step7_from_roles_starts_a_silent_coder_once_more_on_the_same_files(tmp_path, monkeypatch, stalls, paths):
    """A pass that goes silent is stopped and started again once, with the same
    brief and folder; a second silence ends the step by its own name."""
    product, qa = _product(tmp_path, "prototype", FIRST, paths=tuple(paths))
    worker, _seen = _fake_worker_writing(paths)
    calls, waited = [], []

    def silent_first(prompt, checkout_dir, **k):
        calls.append((prompt, checkout_dir, k["timeout_s"]))
        if len(calls) <= stalls:
            raise codewhale_worker._WorkerStall(480.0, 3, 1)
        return worker(prompt, checkout_dir, **k)

    monkeypatch.setattr(codewhale_worker, "run_worker_job", silent_first)
    monkeypatch.setattr(codewhale_worker, "_stall_retry_backoff", waited.append)
    if stalls == 1:
        record, receipt = br.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
        assert receipt.status == "BUILT" and record["steps"][-1]["step"] == 7
    else:
        with pytest.raises(codewhale_worker.WorkerError, match=codewhale_worker.WORKER_STALLED):
            br.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
    assert len(calls) == 2 and calls[0] == calls[1] and calls[0][1:] == (product, 30)
    assert waited == [codewhale_worker.STALL_RETRY_BACKOFF_S]


def _cut_coder(monkeypatch, worker, cuts, works):
    """The worker, cut by its time limit ``cuts`` times; while it ``works`` the
    pass leaves a tool call in its progress record and a file, as the real one does."""
    prompts = []

    def cut_first(prompt, checkout_dir, **k):
        prompts.append(prompt)
        if len(prompts) > cuts:
            return worker(prompt, checkout_dir, **k)
        if works:
            log = checkout_dir / writer_continuation.PROGRESS_RELPATH
            stamp = datetime.now(timezone.utc).isoformat()
            log.write_text(json.dumps({"ts": stamp, "tool": "write"}) + "\nnot a record\n", encoding="utf-8")
            (checkout_dir / f"half_{len(prompts)}.py").write_text("A = 1\n", encoding="utf-8")
        raise codewhale_worker.WorkerWallTimeout("cut")

    monkeypatch.setattr(br, "run_worker_job_with_stall_retry", cut_first)
    return prompts


@pytest.mark.parametrize("cuts,paths", [(1, ["svc/a.py"]), (2, ["pkg/x.py", "pkg/y.py"])])
def test_a_coder_cut_by_the_clock_while_working_goes_on_and_the_build_closes(tmp_path, monkeypatch, cuts, paths):
    """A pass that reached its hour ended the build, however much it had done.
    It goes on in a fresh pass on the same files, behind the list of what is
    done; each further pass has its line in the ledger and its own full limit."""
    product, qa = _product(tmp_path, "prototype", FIRST, paths=tuple(paths))
    worker, _seen = _fake_worker_writing(paths)
    prompts = _cut_coder(monkeypatch, worker, cuts, works=True)
    record, receipt = br.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
    assert receipt.status == "BUILT" and record["steps"][-1]["step"] == 7
    assert len(prompts) == cuts + 1 and "ALREADY DONE" not in prompts[0]
    for n, prompt in enumerate(prompts[1:], 2):
        first, rest = prompts[0][:prompts[0].after_facts[0]], prompts[0][prompts[0].after_facts[0]:]
        assert prompt.startswith("ALREADY DONE") and prompt.endswith("\n\n" + rest) and first and prompt.index(first) < prompt.index("Files on disk (")
        assert f"This is pass {n} of {writer_continuation.DEFAULT_MAX_PASSES}." in prompt
        assert f"  half_{n - 1}.py" in prompt.splitlines()
    lines = [e["detail"] for e in Ledger(product).read() if e["step"] == 7 and e["event"] == "STEP_STARTED"]
    assert [d.split(":")[0] for d in lines] == [f"pass {n} of 3" for n in range(2, cuts + 2)]


@pytest.mark.parametrize("works,limit,ran", [(False, "3", 1), (True, "3", 3), (True, "1", 1)])
def test_a_cut_coder_that_was_not_working_or_has_used_his_passes_ends_the_step(tmp_path, monkeypatch, works, limit, ran):
    monkeypatch.setenv("FACTORY_WRITER_MAX_PASSES", limit)
    product, qa = _product(tmp_path, "prototype", FIRST)
    worker, _seen = _fake_worker_writing(["svc/a.py"])
    old = time.time() - 7200
    for path in product.rglob("*"):
        os.utime(path, (old, old))
    prompts = _cut_coder(monkeypatch, worker, 9, works)
    with pytest.raises(codewhale_worker.WorkerWallTimeout):
        br.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
    assert len(prompts) == ran and not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize("ago,steps,files", [(30, 1, 1), (900, 0, 0), (-60, 0, 0)])
def test_progress_counts_only_what_the_window_holds(tmp_path, ago, steps, files):
    now = time.time()
    (tmp_path / "docs").mkdir()
    stamp = datetime.fromtimestamp(now - ago, tz=timezone.utc).isoformat()
    (tmp_path / writer_continuation.PROGRESS_RELPATH).write_text(
        json.dumps({"ts": stamp, "tool": "bash"}) + "\n" + json.dumps({"ts": stamp, "line": "said"}) + "\n[]\n{}\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("A = 1\n", encoding="utf-8")
    os.utime(tmp_path / "app.py", (now - ago, now - ago))
    got = writer_continuation.progress_on_disk(tmp_path, now=now, window_s=600.0)
    assert got == {"steps": steps, "files_grown": files}
    assert writer_continuation.progress_on_disk(tmp_path / "gone", now=now, window_s=600.0) == {"steps": 0, "files_grown": 0}


def test_step7_from_roles_does_not_close_a_pass_that_did_not_end_well(tmp_path, monkeypatch):
    product, qa = _product(tmp_path, "prototype", FIRST)
    worker, _seen = _fake_worker_writing(["svc/a.py"], status="error", error="the CLI crashed")
    monkeypatch.setattr(br, "run_worker_job_with_stall_retry", worker)
    with pytest.raises(br.WorkerPassNotBuilt, match="did not end well"):
        br.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize(
    "declaration,match",
    [
        (None, "no close declaration"),
        ({"start": START, "environment": []}, "does not meet the form"),
        ({"start": START, "environment": [], "test_command": []}, "does not meet the form"),
    ],
)
def test_step7_from_roles_returns_a_missing_or_bad_declaration_as_a_named_fact(
    tmp_path, monkeypatch, declaration, match
):
    product, qa = _product(tmp_path, "prototype", FIRST)
    worker, _seen = _fake_worker_writing(["svc/a.py"], declaration=declaration)
    monkeypatch.setattr(br, "run_worker_job_with_stall_retry", worker)
    with pytest.raises(br.WorkerPassNotBuilt, match=match):
        br.run_step7_from_roles(product, qa, retry=None, timeout_s=30)
    assert not (product / RECEIPT_RELPATH).exists()


# --- the Factory-owned guard, re-homed from the retired loop into the adapter ---


@pytest.mark.parametrize(
    "owned_rel", ["factory_stamped/constraints.txt", "factory_stamped/money_settings.py"]
)
def test_a_pass_that_writes_a_factory_owned_file_is_taken_back_and_not_built(tmp_path, owned_rel):
    product, qa = _product(tmp_path, "pilot", FIRST, paths=("svc/a.py",))
    factory_stamp.stamp(product, "pilot")
    owned = product / owned_rel
    before = owned.read_bytes()
    writer = FakeCodeWhale({"svc/a.py": "a\n", owned_rel: "tampered\n"})
    with pytest.raises(br.WorkerPassNotBuilt, match="pass changed Factory-owned files"):
        _round(product, qa, writer, None)
    assert owned.read_bytes() == before  # taken back
    assert not (product / RECEIPT_RELPATH).exists()  # never closed as built


@pytest.mark.parametrize(
    "owned_rel", ["factory_stamped/constraints.txt", "factory_stamped/money_settings.py"]
)
def test_a_self_test_that_writes_a_factory_owned_file_leaves_no_receipt(tmp_path, owned_rel):
    product, qa = _product(tmp_path, "pilot", FIRST, paths=("svc/a.py",))
    factory_stamp.stamp(product, "pilot")
    owned = product / owned_rel
    before = owned.read_bytes()
    selftest = [sys.executable, "-c", f"open({str(owned)!r}, 'a').write('x')"]
    writer = FakeCodeWhale({"svc/a.py": "a\n"}, test_command=selftest)
    with pytest.raises(br.WorkerPassNotBuilt, match="self-test changed Factory-owned"):
        _round(product, qa, writer, None)
    assert owned.read_bytes() == before
    assert not (product / RECEIPT_RELPATH).exists()


# --- a pass that does not close the build goes back to the Writer once ---


class Passes:
    """A Writer whose passes differ: the n-th call is the n-th double's."""

    def __init__(self, *doubles):
        self.doubles, self.prompts = list(doubles), []

    def __call__(self, prompt, root):
        self.prompts.append(prompt)
        return self.doubles[len(self.prompts) - 1](prompt, root)


SELFTEST_SAID = "boom: the widget is not wired"
RED_WITH_OUTPUT = [sys.executable, "-c", f"print(bytes.fromhex('{SELFTEST_SAID.encode().hex()}').decode()); raise SystemExit(5)"]
RETRY_LEAD = json.loads(br.RETRY_FACTS_PATH.read_text(encoding="utf-8"))["lead"].format(round=1)
NOT_CLOSED_FIRST = [
    # the declaration's start is of another form; what stands beside the form is not looked at
    (dict(declaration={"start": {"argv": START["argv"]}, "environment": [], "test_command": GREEN, "readiness": "ok"}),
     ["does not meet the form"]),
    # no declaration at all
    (dict(declaration=None), ["no close declaration"]),
    # the declared self-test is red in the Factory's clean process
    (dict(test_command=RED_WITH_OUTPUT), [json.dumps(RED_WITH_OUTPUT), "ended with exit 5", SELFTEST_SAID]),
    # the pass itself did not end well
    (dict(status="error", termination_reason="cli_crash", error="the CLI crashed"), ["did not end well"]),
]


@pytest.mark.parametrize("first,told", NOT_CLOSED_FIRST)
@pytest.mark.parametrize("steps,retry", [(FIRST, None), (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]))])
def test_a_pass_that_does_not_close_goes_back_once_with_the_facts_and_the_next_pass_closes(
    tmp_path, steps, retry, first, told
):
    product, qa = _product(tmp_path, "prototype", steps)
    writer = Passes(_writer(["svc/a.py"], **first), _writer(["svc/a.py"]))
    record, receipt = _round(product, qa, writer, retry)
    assert receipt.status == "BUILT" and receipt.round == br.rounds_run(record) + 1
    assert record["steps"][-1]["status"] == "BUILT" and len(record["steps"]) == len(steps) + 1
    assert len(writer.prompts) == 2
    # the first pass is told nothing of the kind; the second is told the lead and each fact
    assert br.NOT_CLOSED_LEAD not in writer.prompts[0]
    assert br.NOT_CLOSED_LEAD in writer.prompts[1]
    for fact in told:
        assert fact in writer.prompts[1] and fact not in writer.prompts[0]
    assert SELFTEST_SAID not in json.dumps(RED_WITH_OUTPUT)
    # both prompts pass the Blind Rule; on a retry round both carry the round's step-8 facts
    for prompt in writer.prompts:
        assert BLIND_SENTENCE in prompt and CRITERION not in prompt
        assert (RETRY_LEAD in prompt) == (retry is not None)


@pytest.mark.parametrize("first,told", [NOT_CLOSED_FIRST[1], NOT_CLOSED_FIRST[3]])
def test_two_passes_that_do_not_close_end_the_round_as_before_with_the_fact(tmp_path, first, told):
    product, qa = _product(tmp_path, "prototype", FIRST)
    before = flow_run.load_flow_run(product)
    writer = Passes(_writer(["svc/a.py"], **first), _writer(["svc/a.py"], **first))
    with pytest.raises(br.WorkerPassNotBuilt, match=told[0]):
        _round(product, qa, writer, None)
    assert len(writer.prompts) == br.CLOSE_PASSES == 2
    assert flow_run.load_flow_run(product) == before


def _paper(environment, **kw):
    return {"start": START, "environment": environment, "test_command": GREEN, **kw}


WRONG_PAPERS = [
    (_paper([{"id": "deploy_scripts", "paths": ["/app/ops/deploy_scripts.txt"]}]), "'/app/ops/deploy_scripts.txt' is not a path inside the product root"),
    (_paper([{"id": "env_settings", "paths": ["notes/own.md"]}]), "no item that was not asked for): deploy_scripts, env_settings\n"),
    (_paper([{"id": "health_check", "paths": ["svc/a.py"]}]), "no item that was not asked for): deploy_scripts, env_settings, health_check"),
    (_paper([], start={"argv": START["argv"]}), "start.port: Field required"),
]


@pytest.mark.parametrize("wrong,told", WRONG_PAPERS)
def test_a_paper_that_is_not_right_is_told_once_beside_the_two_passes(tmp_path, wrong, told):
    """The product is sound and only its paper is not. It is told once and is no pass of the
    two; wrong again, it is one of them like any other."""
    paths = ["svc/a.py", "ops/deploy_scripts.txt", "ops/env_settings.txt"]
    right = _paper([{"id": item, "paths": [f"ops/{item}.txt"]} for item in ("deploy_scripts", "env_settings")])
    files = [*paths, "notes/own.md"]
    product, qa = _product(tmp_path, "pilot", FIRST, paths=paths)
    writer = Passes(_writer(files, declaration=wrong), _writer(files, declaration={**right, "test_command": RED_WITH_OUTPUT}),
                    _writer(files, declaration=right))
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == br.CLOSE_PASSES + 1
    assert told in writer.prompts[1] and told not in writer.prompts[0] and SELFTEST_SAID in writer.prompts[2]

    (tmp_path / "again").mkdir()
    other, sealed = _product(tmp_path / "again", "pilot", FIRST, paths=paths)
    stubborn = Passes(*[_writer(files, declaration=wrong)] * 4)
    try:
        _record, receipt = _round(other, sealed, stubborn, None)
        assert receipt.status == "NOT_BUILT"
    except br.WorkerPassNotBuilt as exc:
        assert told in str(exc)
    assert len(stubborn.prompts) == br.CLOSE_PASSES + 1


@pytest.mark.parametrize("steps,retry", [(FIRST, None), (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]))])
@pytest.mark.parametrize("last,why", [NOT_CLOSED_FIRST[1], NOT_CLOSED_FIRST[3]])
def test_a_run_gone_on_with_tells_the_writer_why_the_last_pass_was_refused(tmp_path, steps, retry, last, why):
    product, qa = _product(tmp_path, "prototype", steps)
    with pytest.raises(br.WorkerPassNotBuilt):
        _round(product, qa, Passes(*[_writer(["svc/a.py"], **last)] * 2), retry)
    (product / close_declaration.CLOSE_DECLARATION_RELPATH).unlink(missing_ok=True)
    again = _writer(["svc/a.py"])
    record, receipt = _round(product, qa, again, retry)
    assert receipt.status == "BUILT" and br.NOT_CLOSED_LEAD in again.prompts[0] and why[0] in again.prompts[0]
    assert not (qa / br.REFUSED_NAME).exists()  # it is told to the round it was of, and to no later one
    br._keep_refusal(qa, {**record, "build_id": "another"}, why[0])
    assert br._kept_refusal(qa, record) == []


@pytest.mark.parametrize("missing", [["svc/b.py"], ["svc/b.py", "svc/c.py"]])
def test_planned_files_not_on_disk_are_named_to_the_next_pass(tmp_path, missing):
    paths = ["svc/a.py", *missing]
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    writer = Passes(_writer(["svc/a.py"]), _writer(paths))
    record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 2
    assert "not on disk: " + ", ".join(missing) in writer.prompts[1]
    # a build still not built after the last pass is recorded as it is, as before
    (tmp_path / "again").mkdir()
    product2, qa2 = _product(tmp_path / "again", "prototype", FIRST, paths=paths)
    stuck = Passes(_writer(["svc/a.py"]), _writer(["svc/a.py"]))
    record2, receipt2 = _round(product2, qa2, stuck, None)
    assert receipt2.status == "NOT_BUILT" and record2["steps"][-1]["status"] == "NOT_BUILT"
    assert len(stuck.prompts) == 2


@pytest.mark.parametrize("steps,retry", [(FIRST, None), (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]))])
def test_a_first_pass_that_closes_built_ends_the_round_with_one_pass(tmp_path, steps, retry):
    product, qa = _product(tmp_path, "prototype", steps)
    writer = Passes(_writer(["svc/a.py"]), _writer(["svc/a.py"]))
    record, receipt = _round(product, qa, writer, retry)
    assert receipt.status == "BUILT" and record["steps"][-1]["status"] == "BUILT"
    assert len(writer.prompts) == 1 and br.NOT_CLOSED_LEAD not in writer.prompts[0]


@pytest.mark.parametrize("steps,retry", [(FIRST, None), (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]))])
def test_a_self_test_that_does_not_finish_in_time_is_named_to_the_next_pass(tmp_path, steps, retry):
    product, qa = _product(tmp_path, "prototype", steps)
    slow = [sys.executable, "-c", "import time; time.sleep(120)"]
    writer = Passes(_writer(["svc/a.py"], test_command=slow), _writer(["svc/a.py"]))
    record, receipt = _round(product, qa, writer, retry, timeout_s=8)
    assert receipt.status == "BUILT" and len(writer.prompts) == 2
    assert "did not finish in time" in writer.prompts[1] and json.dumps(slow) in writer.prompts[1]
    assert "did not finish in time" not in writer.prompts[0]


@pytest.mark.parametrize("level", ["pilot", "production"])
def test_environment_items_with_no_file_declared_are_named_to_the_next_pass(tmp_path, level):
    from app.factory.flow import build_receipt

    ids = [item["id"] for item in build_receipt.declared_environment_items(level)]
    assert ids
    paths = ["svc/a.py", *[f"ops/{item}.txt" for item in ids]]
    product, qa = _product(tmp_path, level, FIRST, paths=paths)
    declared = {
        "start": START,
        "environment": [{"id": item, "paths": [f"ops/{item}.txt"]} for item in ids],
        "test_command": GREEN,
    }
    writer = Passes(_writer(paths), _writer(paths, declaration=declared))
    record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 2
    named = "and no item that was not asked for): " + ", ".join(ids)
    assert named in writer.prompts[1] and named not in writer.prompts[0]


# ---- the second look: a build that closed with rows of its sheet untested ----


def _said(sheet, **kw):
    return {"start": START, "environment": [], "test_command": GREEN, close_declaration.SHEET: sheet, **kw}


def _files(product):
    return {rel.as_posix(): (product / rel).read_bytes() for rel in second_look._files(product)
            if rel.as_posix() != RECEIPT_RELPATH}


@pytest.mark.parametrize("steps,retry", [(FIRST, None), (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]))])
@pytest.mark.parametrize("first,gap", [([], "Row C1 has no test: "), ([{"row": "C1", "tests": ["tests/test_a.py::test_two_people"]}],
                                        "Row C1 names a test that is not in the product: tests/test_a.py::test_two_people")])
def test_a_build_with_untested_rows_is_looked_at_once_more_and_the_better_build_stands(tmp_path, steps, retry, first, gap):
    product, qa = _product(tmp_path, "prototype", steps)
    rows = [row for row, _ in build_run.sheet_rows(product)]
    whole = [{"row": row, "tests": ["tests/test_a.py::test_two_people[x]"]} for row in rows]
    better = FakeCodeWhale({"svc/a.py": "put right\n", "tests/test_a.py": "def test_two_people(): ...\n"}, declaration=_said(whole))
    writer = Passes(_writer(["svc/a.py"], declaration=_said(first)), better)
    record, receipt = _round(product, qa, writer, retry)
    assert (receipt.status, receipt.sheet_open, len(writer.prompts)) == ("BUILT", [], 2)
    assert record["steps"][-1]["status"] == "BUILT" and (product / "svc/a.py").read_text(encoding="utf-8") == "put right\n"
    before, look = writer.prompts
    assert br.SHEET_LEAD not in before and br.SHEET_LEAD in look and gap in look and gap not in before
    assert look.startswith(writer_continuation.ON_DISK[0]) and "  svc/a.py" in look and CRITERION not in look
    assert not (qa / second_look.FOLDER).exists()


def _breaks(product):
    (product / "svc/a.py").write_text("broken\n", encoding="utf-8")
    (product / "svc/keep.py").unlink()
    (product / "svc/new.py").write_text("half done\n", encoding="utf-8")
    raise RuntimeError("the provider refused")


@pytest.mark.parametrize("look", [
    dict(test_command=RED), dict(declaration=None, status="error", error="the CLI crashed"), dict(declaration=_said([], start=None)), None,
])
def test_a_look_that_does_not_close_changes_nothing_and_ends_no_build(tmp_path, look):
    product, qa = _product(tmp_path, "prototype", FIRST)
    first = _writer(["svc/a.py", "svc/keep.py"], declaration=_said("not a list"))
    after = {}

    def closing(prompt, root):
        done = first(prompt, root)
        after.update(_files(product))
        return done

    second = (lambda prompt, root: _breaks(root)) if look is None else FakeCodeWhale({"svc/a.py": "broken\n", "svc/new.py": "x\n"}, **look)
    writer = Passes(closing, second)
    record, receipt = _round(product, qa, writer, None)
    assert (receipt.status, record["steps"][-1]["status"], len(writer.prompts)) == ("BUILT", "BUILT", 2)
    assert _files(product) == after and receipt.selftest.exit_code == 0
    assert receipt.sheet_open == close_declaration.sheet_gaps(product, build_run.sheet_rows(product)) != []
    assert br.load_receipt(product) == receipt and not (qa / second_look.FOLDER).exists()


@pytest.mark.parametrize("error", [OSError("no space left"), PermissionError("read only")])
def test_with_no_copy_there_is_no_look_and_the_build_goes_on(tmp_path, monkeypatch, error):
    product, qa = _product(tmp_path, "prototype", FIRST)

    def full(*_):
        raise error

    monkeypatch.setattr(second_look, "keep", full)
    writer = Passes(_writer(["svc/a.py"], declaration=_said([])))
    record, receipt = _round(product, qa, writer, None)
    assert len(writer.prompts) == 1 and receipt.status == record["steps"][-1]["status"] == "BUILT" and receipt.sheet_open


@pytest.mark.parametrize("cut", [OwnerStopped("stopped by the owner"), KeyboardInterrupt()])
def test_a_look_that_is_cut_off_leaves_the_closed_build_and_the_next_run_goes_on_from_it(tmp_path, cut):
    product, qa = _product(tmp_path, "prototype", FIRST)
    before = flow_run.load_flow_run(product)

    def stopped(prompt, root):
        (root / "svc/a.py").write_text("half done\n", encoding="utf-8")
        raise cut

    with pytest.raises(type(cut)):
        _round(product, qa, Passes(_writer(["svc/a.py"], declaration=_said([])), stopped), None)
    assert (product / "svc/a.py").read_text(encoding="utf-8") == "svc/a.py\n" and flow_run.load_flow_run(product) == before
    # a server that died had no time to put anything back
    (product / "svc/a.py").write_text("half done\n", encoding="utf-8")
    unused = Passes()
    record, receipt = _round(product, qa, unused, None)
    assert unused.prompts == [] and receipt.status == record["steps"][-1]["status"] == "BUILT"
    assert (product / "svc/a.py").read_text(encoding="utf-8") == "svc/a.py\n" and not (qa / second_look.FOLDER).exists()


@pytest.mark.parametrize("build_id,round_", [("c" * 32, 1), (BUILD, 2)])
def test_a_copy_of_another_build_or_round_and_one_cut_short_are_not_put_back(tmp_path, build_id, round_):
    product, qa = _product(tmp_path, "prototype", FIRST)
    _round(product, qa, _writer(["svc/a.py"]), None)
    second_look.keep(product, qa, br.load_receipt(product))
    assert second_look.kept(qa, BUILD, 1) and not second_look.kept(qa, build_id, round_)
    (qa / second_look.FOLDER / second_look.MARK).unlink()
    assert not second_look.kept(qa, BUILD, 1)


@pytest.mark.parametrize("stands", ["a folder", "a link"])
def test_what_stands_in_a_files_place_makes_way_and_the_factorys_papers_go_on(tmp_path, stands):
    product, qa = _product(tmp_path, "prototype", FIRST)
    _round(product, qa, _writer(["svc/a.py"]), None)
    second_look.keep(product, qa, br.load_receipt(product))
    outside = tmp_path / "outside.txt"
    outside.write_text("not the product's\n", encoding="utf-8")
    (product / "svc/a.py").unlink()
    if stands == "a folder":
        (product / "svc/a.py").mkdir()
        (product / "svc/a.py/x.py").write_text("x\n", encoding="utf-8")
    else:
        try:
            (product / "svc/a.py").symlink_to(outside)
        except OSError:
            pytest.skip(reason="this system makes no links")
    record = (product / flow_run.FLOW_RUN_RELPATH).read_bytes()
    second_look.put_back(product, qa)
    assert (product / "svc/a.py").read_text(encoding="utf-8") == "svc/a.py\n" and not (product / "svc/a.py").is_symlink()
    assert outside.read_text(encoding="utf-8") == "not the product's\n"
    assert (product / flow_run.FLOW_RUN_RELPATH).read_bytes() == record


# ---- the walk: the Writer's main work done on his pages when the build has closed ----

SENDS = [{"do": "send", "name": "in", "as": "Ana", "method": "POST", "path": "/sign-in", "json": {"name": "ana"}}]


def _walked(monkeypatch, route):
    """The plan of this build names *route* as its page; every walk done is counted."""
    done = []
    real = page_walk.seen
    monkeypatch.setattr(page_walk, "page_route", lambda root: route)

    def seen(root, receipt, report):
        assert report.name == page_findings.NAME and root.resolve() not in report.resolve().parents  # the Writer reads none of it
        done.append(receipt.round)
        return real(root, receipt, report=report)

    monkeypatch.setattr(page_walk, "seen", seen)
    return done


def _looks(product):
    return [e["detail"] for e in Ledger(product).read() if e["step"] == 7 and e["event"] == "STEP_STARTED" and "second look" in e["detail"]]


@pytest.mark.parametrize("route", ["GET /", "GET /counter"])
def test_a_build_with_a_page_and_no_walk_is_looked_at_once_more_and_what_is_still_met_is_a_note(tmp_path, monkeypatch, route):
    product, qa = _product(tmp_path, "prototype", FIRST)
    done = _walked(monkeypatch, route)
    sheet = whole_sheet(product)
    better = FakeCodeWhale({"svc/a.py": "put right\n"}, declaration=_said(sheet, walk=SENDS))
    writer = Passes(_writer(["svc/a.py"], declaration=_said(sheet)), better)
    _record, receipt = _round(product, qa, writer, None)
    before, look = writer.prompts
    no_walk = f'The plan names a page ({route}) and the close declaration has no "walk": nobody has opened a page of this product.'
    assert all(told in before and told in look for told in page_walk.instructions(product)) and len(page_walk.instructions(product)) == 2
    assert br.WALK_LEAD in look and no_walk in look and br.WALK_LEAD not in before and no_walk not in before
    assert br.SHEET_LEAD not in look and look.index(br.WALK_LEAD) < look.index(no_walk)
    assert receipt.status == "BUILT" and (product / "svc/a.py").read_text(encoding="utf-8") == "put right\n"
    assert receipt.sheet_open[-1] == f'{br.ON_THE_PAGES} The "walk" has no page step: no page of the product was opened ({route} is the page the plan names).'
    assert len([line for line in receipt.sheet_open if line.startswith(br.ON_THE_PAGES)]) == 1 and len(receipt.sheet_open) == len(sheet) + 1
    assert _looks(product) == ["second look: the walk met something"] and done == [1, 1]
    assert br.load_receipt(product) == receipt


@pytest.mark.parametrize("route", ["GET /", "GET /counter"])
def test_a_look_at_the_walk_that_does_not_close_leaves_the_build_and_the_note(tmp_path, monkeypatch, route):
    product, qa = _product(tmp_path, "prototype", FIRST)
    _walked(monkeypatch, route)
    sheet = whole_sheet(product)
    writer = Passes(_writer(["svc/a.py"], declaration=_said(sheet)), FakeCodeWhale({"svc/a.py": "broken\n"}, declaration=_said(sheet, walk=SENDS, test_command=RED)))
    _record, receipt = _round(product, qa, writer, None)
    assert (receipt.status, len(writer.prompts)) == ("BUILT", 2) and (product / "svc/a.py").read_text(encoding="utf-8") == "svc/a.py\n"
    assert receipt.sheet_open[-1] == f'{br.ON_THE_PAGES} The plan names a page ({route}) and the close declaration has no "walk": nobody has opened a page of this product.'


@pytest.mark.parametrize("route", ["GET /", ""])
def test_rows_with_no_test_and_what_the_walk_met_go_back_in_one_look(tmp_path, monkeypatch, route):
    product, qa = _product(tmp_path, "prototype", FIRST)
    done = _walked(monkeypatch, route)
    whole = FakeCodeWhale({"svc/a.py": "put right\n"}, declaration=_said(whole_sheet(product), **({"walk": SENDS} if route else {})))
    writer = Passes(_writer(["svc/a.py"], declaration=_said([])), whole)
    _record, receipt = _round(product, qa, writer, None)
    look = writer.prompts[1]
    assert br.SHEET_LEAD in look and "Row C1 has no test: " in look and (br.WALK_LEAD in look) is bool(route)
    assert _looks(product) == ["second look: rows of the sheet have no test" + (" and the walk met something" if route else "")]
    assert done == [1, 1] and bool([line for line in receipt.sheet_open if line.startswith(br.ON_THE_PAGES)]) is bool(route)
    if route:
        assert look.index(br.SHEET_LEAD) < look.index("Row C1 has no test: ") < look.index(br.WALK_LEAD)


@pytest.mark.parametrize("paths", [["svc/a.py"], ["pkg/x.py", "pkg/y.py"]])
def test_a_build_with_no_page_is_not_asked_for_a_walk_and_none_is_done_twice(tmp_path, monkeypatch, paths):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    done = _walked(monkeypatch, "")
    writer = Passes(_writer(paths, declaration=_said(whole_sheet(product))))
    _record, receipt = _round(product, qa, writer, None)
    assert len(writer.prompts) == 1 and page_walk.STEPS_HEADER not in writer.prompts[0] and br.WALK_LEAD not in writer.prompts[0]
    assert done == [1] and not [line for line in receipt.sheet_open if line.startswith(br.ON_THE_PAGES)] and _looks(product) == []


BAKERY_RULES = [architect_order.RecordRule(record="order", once_only=["an order is paid once"], ends=["a cancelled order is not baked"])]
LIBRARY_RULES = [
    architect_order.RecordRule(record="loan", needs_first=["the reader is a member before a book is lent"]),
    architect_order.RecordRule(record="book", once_only=["a book that is out is not lent again"]),
]


@pytest.mark.parametrize("records,told", [
    (BAKERY_RULES, ["order, happens only once: an order is paid once", "order, how it ends: a cancelled order is not baked"]),
    (LIBRARY_RULES, ["loan, must exist first: the reader is a member before a book is lent",
                     "book, happens only once: a book that is out is not lent again"]),
])
def test_each_rule_of_a_record_is_a_row_and_one_with_no_test_comes_back_once(tmp_path, records, told):
    product, qa = _product(tmp_path, "prototype", FIRST, records=records)
    rows = build_run.sheet_rows(product)
    rules = [(row, text) for row, text in rows if row.startswith("R")]
    assert rules == [(f"R{n}", f"{build_run.RULE_ROW} {text}") for n, text in enumerate(told, 1)]
    assert [row for row, _ in rows][:1] == ["C1"] and brief_compiler.rule_texts(architect_order.load_order(product)) == told
    left = [entry for entry in whole_sheet(product) if entry["row"] != "R1"]
    whole = [*left, {"row": "R1", "tests": ["tests/test_a.py::test_broken_and_refused"]}]
    better = FakeCodeWhale({"svc/a.py": "put right\n", "tests/test_a.py": "def test_broken_and_refused(): ...\n"}, declaration=_said(whole))
    writer = Passes(_writer(["svc/a.py"], declaration=_said(left)), better)
    _record, receipt = _round(product, qa, writer, None)
    before, look = writer.prompts
    gap = f"Row R1 has no test: {build_run.RULE_ROW} {told[0]}"
    assert all(f"- {row}: {text}" in before for row, text in rules) and gap in look and gap not in before
    assert receipt.status == "BUILT" and not [line for line in receipt.sheet_open if line.startswith("Row ") or told[0] in line]


@pytest.mark.parametrize("paths", [["svc/a.py"], ["pkg/x.py", "pkg/y.py"]])
def test_a_product_with_no_rules_of_a_record_has_no_such_row(tmp_path, paths):
    product, _qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    assert brief_compiler.rule_texts(architect_order.load_order(product)) == []
    assert [row for row, _ in build_run.sheet_rows(product) if row.startswith("R")] == []


@pytest.mark.parametrize("why", ["the plan has no route for it", "no such record in this product"])
def test_the_user_reads_what_the_sheet_leaves_open_and_a_row_with_a_reason_is_no_gap(tmp_path, why):
    product, qa = _product(tmp_path, "prototype", FIRST)
    (row, text), *_ = build_run.sheet_rows(product)
    sheet = [{**entry, "cannot": why if entry["row"] == row else entry["cannot"]} for entry in whole_sheet(product)]
    writer = Passes(_writer(["svc/a.py"], declaration=_said(sheet)))
    _record, receipt = _round(product, qa, writer, None)
    assert len(writer.prompts) == 1 and receipt.sheet_open[0] == f"Not kept, says the Writer ({why}): {text}"
    assert f"- {row}: {text}" in writer.prompts[0]


@pytest.mark.parametrize("steps,retry", [(FIRST, None), (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]))])
def test_a_retry_starts_from_the_product_on_disk_and_a_first_round_does_not(tmp_path, steps, retry):
    product, qa = _product(tmp_path, "prototype", steps)
    (product / "svc").mkdir()
    (product / "svc/a.py").write_text("from the first round\n", encoding="utf-8")
    writer = _writer(["svc/a.py"])
    _round(product, qa, writer, retry)
    assert writer.prompts[0].startswith(writer_continuation.ON_DISK[0]) == (retry is not None)


@pytest.mark.parametrize("call", ['run("blk-pulled", input={})', "load('blk-pulled')"])
def test_a_block_the_plan_uses_and_no_code_calls_comes_back_until_it_is_called(tmp_path, call):
    """The maintenance pilot planned to use 18 blocks and called 2: it wrote the others' work by hand."""
    product, qa = _product(tmp_path, "prototype", FIRST)
    loader = product / factory_stamp.STAMPED_RELPATH / factory_stamp.BLOCKS_NAME
    loader.parent.mkdir(parents=True, exist_ok=True)
    loader.write_text("def run(block, **said): ...\ndef load(block): ...\n", encoding="utf-8")
    (row, text), = [r for r in build_run.sheet_rows(product) if r[0].startswith("B")]
    assert (row, text) == ("B1", "the product is built on the block blk-pulled: use it")
    by_hand = "# blk-pulled: a careful copy of what it does\n"
    named = [{**entry, "tests": ["tests/test_a.py"], "cannot": ""} if entry["row"] == row else entry for entry in whole_sheet(product)]
    test = {"tests/test_a.py": "from factory_stamped.store_blocks import run\nrun('blk-pulled')\n"}
    writer = Passes(
        FakeCodeWhale({"svc/a.py": by_hand, **test}, declaration=_said(named)),
        FakeCodeWhale({"svc/a.py": f"from factory_stamped.store_blocks import run, load\n{call}\n", **test}, declaration=_said(named)),
    )
    _record, receipt = _round(product, qa, writer, None)
    gap = (f"Row {row}, no code of the product calls this block and the sheet names no file that holds what was taken from it; "
           f"name the file, or build on the block, or say why not: {text}")
    assert gap in writer.prompts[1] and f"- {row}: {text}" in writer.prompts[0]
    assert (len(writer.prompts), receipt.status) == (2, "BUILT") and not [n for n in receipt.sheet_open if row in n]
    # a reason is taken as it stands, and read by the user
    why = [{**e, "tests": [], "cannot": "it has no way to do this"} if e["row"] == row else e for e in named]
    (product / close_declaration.CLOSE_DECLARATION_RELPATH).write_text(json.dumps(_said(why)), encoding="utf-8")
    assert close_declaration.sheet_gaps(product, [(row, text)], [row]) == []
    assert close_declaration.sheet_notes(product, [(row, text)], [row]) == [f"Not kept, says the Writer (it has no way to do this): {text}"]


LOADS = "from factory_stamped.store_blocks import load as _load\nfrom factory_stamped.store_blocks import run as _run\n"
HELPER = LOADS + "def go(block, **said):\n    return _run(block, **said)\ndef load(block):\n    return _load(block)\n"


@pytest.mark.parametrize("files,called", [
    # as the fleet pilot wrote it: one small file over the loader, and each adapter names its block to it
    ({"app/runner.py": HELPER, "app/mail.py": "from .runner import go\ngo('blk-pulled', input={})\n"}, True),
    ({"desk/runner.py": HELPER, "desk/a.py": "from desk.runner import load as get\nTHING = get('blk-pulled')\n"}, True),
    ({"app/runner.py": HELPER, "app/a.py": "from . import runner\nBLOCK = 'blk-pulled'\nrunner.go(BLOCK)\n"}, True),
    ({"app/runner.py": HELPER, "app/a.py": "import app.runner\napp.runner.go(block='blk-pulled')\n"}, True),
    ({"app/runner.py": HELPER, "app/a.py": "import app.runner as r\nr.go('blk-pulled')\n"}, True),
    ({"app/blocks/__init__.py": HELPER, "app/__init__.py": "", "app/a.py": "from app.blocks import go\ngo('blk-pulled')\n"}, True),
    ({"app/runner.py": HELPER, "app/safe.py": "from .runner import go\ndef sure(b):\n    return go(b)\n",
      "app/a.py": "from .safe import sure\nsure('blk-pulled')\n"}, True),
    ({"app/runner.py": HELPER, "other/runner.py": "x = 1\n", "app/a.py": "from app.runner import go\ngo('blk-pulled')\n"}, True),
    # a helper is there and the block is not handed to it
    ({"app/runner.py": HELPER, "app/a.py": "from .runner import go\ngo('blk-other', 3)\nNAME = 'blk-pulled'\n"}, False),
    ({"app/runner.py": HELPER, "app/a.py": "from .fields import wrong\nwrong('blk-pulled')\n", "app/fields.py": "def wrong(f): ...\n"}, False),
    ({"app/runner.py": HELPER, "app/a.py": "from .runner import go\n(lambda b: b)('blk-pulled')\ngo(other)\n"}, False),
    ({"app/runner.py": HELPER, "app/a.py": "from .runner import go\ngo('blk-pulled'\n"}, False),
    ({"app/runner.py": HELPER, "tests/test_a.py": "from app.runner import go\ngo('blk-pulled')\n"}, False),
])
def test_a_block_named_to_a_helper_of_the_product_is_called(tmp_path, files, called):
    """The fleet pilot called its 11 blocks, 9 of them so, and was sent back for those 9."""
    product, _qa = _product(tmp_path, "prototype", FIRST)
    loader = factory_stamp.STAMPED_RELPATH / factory_stamp.BLOCKS_NAME
    for rel, text in {loader.as_posix(): "def run(block, **said): ...\n", **files}.items():
        (product / rel).parent.mkdir(parents=True, exist_ok=True)
        (product / rel).write_text(text, encoding="utf-8")
    assert build_run.uncalled_rows(product) == ([] if called else ["B1"])


@pytest.mark.parametrize("taken,settled", [
    (["svc/money.py"], True), ("svc/money.py", True), (["svc/money.py", "desk/rates.py"], True),
    (["svc/money.py", "svc/gone.py"], False), ([], False), (None, False), (7, False), ([7], False), (["../money.py"], False),
    # the Store's own copy is what was taken from, not what was made of it
    (["vendor/blocks/blk-pulled/block.py"], False), (["vendor\\\\blocks\\\\blk-pulled\\\\block.py"], False),
])
def test_a_block_whose_code_was_taken_and_changed_is_used_without_a_call(tmp_path, taken, settled):
    """Owner, 25 Dec: the Writer makes his own changes and takes what he needs from each block."""
    for rel in ("svc/money.py", "desk/rates.py", "vendor/blocks/blk-pulled/block.py", "tests/test_a.py", "docs/x"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    sheet = [{"row": "B1", "tests": ["tests/test_a.py"], "taken": taken}, {"row": "B2", "tests": ["tests/test_a.py"]}]
    (tmp_path / close_declaration.CLOSE_DECLARATION_RELPATH).write_text(json.dumps({"sheet": sheet}), encoding="utf-8")
    rows = [("B1", "built on one"), ("B2", "built on two")]
    gaps = close_declaration.sheet_gaps(tmp_path, rows, ["B1", "B2"])
    assert [gap.split(",")[0] for gap in gaps] == ([] if settled else ["Row B1"]) + ["Row B2"]


@pytest.mark.parametrize("exit_code", [1, 124])
def test_requirements_that_do_not_install_again_leave_the_copy_and_the_next_run_goes_on(tmp_path, monkeypatch, exit_code):
    """The product is back and cannot be imported yet: the step is run again, and finds the copy."""
    product, qa = _product(tmp_path, "prototype", FIRST)
    before = flow_run.load_flow_run(product)
    writer = Passes(_writer(["svc/a.py"], declaration=_said([])), FakeCodeWhale({"svc/a.py": "broken\n"}, test_command=RED))
    monkeypatch.setattr(br, "install_requirements", lambda root, timeout_s: SimpleNamespace(exit_code=exit_code))
    with pytest.raises(br.WorkerPassNotBuilt, match=f"did not install again .exit {exit_code}."):
        _round(product, qa, writer, None)
    assert flow_run.load_flow_run(product) == before and second_look.kept(qa, BUILD, 1)
    monkeypatch.setattr(br, "install_requirements", lambda root, timeout_s: SimpleNamespace(exit_code=0))
    record, receipt = _round(product, qa, Passes(), None)
    assert receipt.status == record["steps"][-1]["status"] == "BUILT" and not (qa / second_look.FOLDER).exists()
    assert (product / "svc/a.py").read_text(encoding="utf-8") == "svc/a.py\n"


@pytest.mark.parametrize("named", [[5], [None, "svc/a.py"], ["../outside.py"], ["svc/a.py::no_such_name"]])
def test_a_test_that_is_no_name_of_a_file_in_the_product_is_a_gap(tmp_path, named):
    product, _qa = _product(tmp_path, "prototype", FIRST)
    (product / "svc").mkdir()
    (product / "svc/a.py").write_text("def test_two_people(): ...\n", encoding="utf-8")
    (product.parent / "outside.py").write_text("x\n", encoding="utf-8")
    path = product / close_declaration.CLOSE_DECLARATION_RELPATH
    path.write_text(json.dumps(_said([{"row": "C1", "tests": named}])), encoding="utf-8")
    assert close_declaration.sheet_gaps(product, [("C1", "a row")]) == [f"Row C1 names a test that is not in the product: {named[0]}"]
    path.write_text(json.dumps(_said([{"row": "C1", "tests": ["svc/a.py::test_two_people", "svc/a.py"]}])), encoding="utf-8")
    assert close_declaration.sheet_gaps(product, [("C1", "a row")]) == []


#: A walk nobody can do as it is written, and what is said of each of its steps.
NO_WALK = [{"do": "page", "name": "in", "as": "Ana", "path": "/"}, {"do": "shows", "step": "gone", "field": "text", "contains": "x"}]
SAID_OF_IT = ["Step 1 (in) cannot be done as it is written: a page step needs a \"size\": phone or computer.",
              "Step 2 cannot be done as it is written: shows names the step 'gone', which was not done since the last start."]


@pytest.mark.parametrize("paths", [["svc/a.py"], ["pkg/x.py", "pkg/y.py"]])
def test_a_walk_nobody_can_do_comes_back_with_the_declaration_and_takes_no_pass_and_no_look(tmp_path, monkeypatch, paths):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    done = _walked(monkeypatch, "")
    sheet = whole_sheet(product)
    writer = Passes(_writer(paths, declaration=_said(sheet, walk=NO_WALK)), _writer(paths, declaration=_said(sheet, walk=SENDS, test_command=RED)),
                    _writer(paths, declaration=_said(sheet)))
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 3 and done == [1] and _looks(product) == []
    assert all(said in writer.prompts[1] for said in [*SAID_OF_IT, br.NOT_CLOSED_LEAD]) and "ended with exit 3" in writer.prompts[2]


@pytest.mark.parametrize("paths", [["svc/a.py"], ["pkg/x.py", "pkg/y.py"]])
def test_a_walk_told_of_once_closes_the_build_and_never_undoes_a_second_look(tmp_path, monkeypatch, paths):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    _walked(monkeypatch, "")
    sheet = whole_sheet(product)
    still = [_writer(paths, declaration=_said(sheet, walk=NO_WALK)) for _ in range(2)]
    better = FakeCodeWhale({paths[0]: "put right\n"}, declaration=_said(sheet, walk=NO_WALK))
    writer = Passes(*still, better)
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 3 and br.WALK_LEAD in writer.prompts[2]
    assert (product / paths[0]).read_text(encoding="utf-8") == "put right\n"
    assert [line for line in receipt.sheet_open if line.startswith(br.ON_THE_PAGES)] == [f"{br.ON_THE_PAGES} {said}" for said in [*SAID_OF_IT, "The walk was not begun."]]


@pytest.mark.parametrize("dockerfile,said", [
    ('CMD ["uvicorn", "shop.main:app"]\n', 'runs ["uvicorn", "shop.main:app"]'),
    ("CMD uvicorn clinic.main:app\n", "has no command written as a JSON list"),
])
def test_a_start_that_differs_from_the_dockerfile_is_told_when_the_build_closes(tmp_path, dockerfile, said):
    """The Store gate compares the two at the very end, after all the tests. It is told here,
    once and beside the two passes; a product that keeps it goes on, and the gate decides."""
    class Built:
        def __init__(self, text):
            self.text = text

        def __call__(self, prompt, root):
            (root / "Dockerfile").write_text(self.text, encoding="utf-8")
            return _writer(["svc/a.py"])(prompt, root)

    right = f"CMD {json.dumps(START['argv'])}\n"
    product, qa = _product(tmp_path, "prototype", FIRST)
    writer = Passes(Built(dockerfile), Built(right))
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 2
    assert said in writer.prompts[1] and said not in writer.prompts[0]

    (tmp_path / "again").mkdir()
    other, sealed = _product(tmp_path / "again", "prototype", FIRST)
    kept = Passes(*[Built(dockerfile)] * 3)
    _record, receipt = _round(other, sealed, kept, None)
    assert receipt.status == "BUILT" and len(kept.prompts) == 2

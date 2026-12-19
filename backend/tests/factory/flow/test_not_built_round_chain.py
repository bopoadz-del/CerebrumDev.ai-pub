"""A step-7 round that does not end BUILT is a failed round of the run's two,
not a crash (FMTAKE order 19 Dec 07:17Z).

The fact behind it: a whole run with the real coder built every planned file,
declared a self-test command that went red in the Factory's clean process, the
receipt said ``NOT_BUILT``, and step 8 then raised ``BuildNotEnded`` -- a
``FLOW_ERROR`` and no typed outcome. Now:

- the round is recorded as the run's step 7 and goes back to step 7, never on
  to step 8 (``flow_run.check_steps`` takes 7 -> 7 only after a ``NOT_BUILT``;
  ``flow_run.run_step8`` refuses a step 7 that is not ``BUILT``);
- its facts reach the Writer on the next step 7, made by code from the receipt
  (``build_round.not_built_facts``): the command as run, its exit, the end of
  its output, the manifest files missing, the environment ids, the refused
  declaration -- never the QA lists, and through ``flow_run.check_blind``;
- a last round that did not close ends the run ``not_built``, with the facts
  and the restart offer on the status (``flow_adapter.flow_build_status``);
- the handoff says how the Factory runs the self-test, from
  ``build_selftest``'s own constants (``how_it_runs``).

The chain tests drive the REAL ``run_flow.run_flow``: steps 5 and 6 are taken
as recorded (the record already holds them), step 7 is the real round with a
writer double in place of the CodeWhale worker, step 8 boots the product the
double wrote (a grader double judges), step 9 is the real Store gate.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.factory.flow.build_round as br
import app.factory.flow.build_selftest as build_selftest
import app.factory.flow.flow_run as flow_run
import app.factory.flow.run_flow as run_flow
from app.factory.flow import build_receipt, plan_review, qa_brief, qa_receipts
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import BUILT, NOT_BUILT, RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow_adapter import flow_build_status, qa_round_number
from tests.factory.flow.test_build_round_chain import FakeCodeWhale
from tests.factory.flow.test_flow_run_step8_9 import SERVER, _met, _port
from tests.factory.flow.test_run_flow_chain import _roles_env
from tests.factory.flow.test_steps_7_to_9_adapter_receipt_chain import BUILD, CASES, _world

GREEN = [sys.executable, "-c", "print('ok')"]
CRITERION = "the grading criterion text that only the sealed grading list holds"
PROBE_PATH = "/health"


def _seal(qa):
    """The sealed lists step 8 runs, with a criterion no Writer text holds."""
    testing = [
        qa_brief.TestingItem(
            id="t1",
            covers=[{"level_item": 0}],
            probe={"kind": "http", "method": "GET", "path": PROBE_PATH},
            expect={"status": 200},
        )
    ]
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion=CRITERION, evidence="e")]
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA, build_id=BUILD, level="prototype", seed="s",
        approved_plan_sha256="p", fingerprint=qa_brief.fingerprint(testing, grading),
        testing=testing, grading=grading,
    )
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")


def _writes(case, port, *, with_plan_file=True):
    argv = [sys.executable, "server.py", str(port)]
    writes = {"server.py": SERVER, "Dockerfile": "FROM scratch\nCMD " + json.dumps(argv) + "\n"}
    if with_plan_file:
        writes[case["svc"]] = "# built by the Writer\n"
    return writes, {"argv": argv, "port": port, "health": PROBE_PATH}


def _declared(case, port, test_command, *, with_plan_file=True):
    writes, start = _writes(case, port, with_plan_file=with_plan_file)
    return FakeCodeWhale(writes, declaration={"start": start, "environment": [], "test_command": test_command})


class Rounds:
    """The CodeWhale worker double for a whole run: one ``FakeCodeWhale`` per
    step-7 round, in turn; it keeps every prompt it was handed."""

    def __init__(self, writers):
        self.writers = list(writers)
        self.prompts = []

    def __call__(self, prompt, checkout_dir, **_run_inputs):
        self.prompts.append(prompt)
        return self.writers[len(self.prompts) - 1](prompt, Path(checkout_dir))


def _run(tmp_path, monkeypatch, case, writers, *, timeout_s=30.0):
    """The real ``run_flow`` on a product whose steps 2 to 6 are recorded."""
    product, qa, store = _world(tmp_path, case)
    _seal(qa)
    worker = Rounds(writers)
    monkeypatch.setattr(br, "run_worker_job", worker)
    monkeypatch.setattr(flow_run, "run_step5", lambda root, **k: flow_run.load_flow_run(root))
    monkeypatch.setattr(flow_run, "run_step6", lambda root, qa_root, **k: flow_run.load_flow_run(root))
    real_step8 = flow_run.run_step8
    eights = []

    def step8(root, qa_root, **kwargs):
        eights.append(flow_run.load_flow_run(root)["steps"][-1])
        return real_step8(root, qa_root, **{**kwargs, "llm": _met})

    monkeypatch.setattr(flow_run, "run_step8", step8)
    record = run_flow.run_flow(
        product, qa, store, timeout_s=timeout_s, evidence_max_bytes=100_000,
        boot_timeout_s=20, http_timeout_s=5, env=_roles_env(),
    )
    return SimpleNamespace(product=product, qa=qa, record=record, worker=worker, eights=eights)


def _shape(record):
    return [(entry["step"], entry["status"]) for entry in record["steps"][5:]]


# ---- the chain: real run_flow, writer double --------------------------------------

RED = [
    ([sys.executable, "-c", "import sys; print('collected 0 items'); sys.exit(4)"], "exited 4", "collected 0 items"),
    ([sys.executable, "-c", "import sys; sys.stderr.write('No module named app'); sys.exit(2)"], "exited 2",
     "No module named app"),
]


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
@pytest.mark.parametrize("red,exited,tail", RED, ids=["exit4", "exit2"])
def test_a_red_round_then_a_green_round_reaches_step_8_and_the_store(tmp_path, monkeypatch, case, red, exited, tail):
    port = _port()
    run = _run(tmp_path, monkeypatch, case, [_declared(case, port, red), _declared(case, port, GREEN)])
    assert _shape(run.record) == [(7, NOT_BUILT), (7, BUILT), (8, "PASS"), (9, "STORE_GREEN")]
    assert run.record["outcome"] == "store_green"
    # Step 8 ran once, on the BUILT round 2, never on the red round.
    assert [entry["status"] for entry in run.eights] == [BUILT]
    assert qa_receipts.load_receipts(run.qa)[0].status == "PASS"
    # Round 2's prompt carries round 1's facts, made by code from its receipt.
    retry = run.worker.prompts[1]
    assert "Step 7, round 1:" in retry and json.dumps(red) in retry and exited in retry and tail in retry
    assert "Step 7, round" not in run.worker.prompts[0]


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
@pytest.mark.parametrize("red,timeout_s,said", [
    (RED[0][0], 30.0, "exited 4"),
    ([sys.executable, "-c", "import time; time.sleep(30)"], 1.0, "was stopped after"),
])
def test_two_rounds_that_do_not_close_end_the_run_not_built_with_no_step_8(
    tmp_path, monkeypatch, case, red, timeout_s, said
):
    port = _port()
    run = _run(tmp_path, monkeypatch, case, [_declared(case, port, red)] * 2, timeout_s=timeout_s)
    assert _shape(run.record) == [(7, NOT_BUILT), (7, NOT_BUILT)]
    assert run.record["outcome"] == "not_built" and flow_run.load_flow_run(run.product) == run.record
    assert run.eights == [] and not (run.qa / qa_receipts.TESTER_FILE).exists()
    # The status shows the outcome, the last round's facts and the restart offer.
    status = flow_build_status(run.product, run.qa)
    receipt = build_receipt.load_receipt(run.product)
    assert receipt.round == 2
    assert status["outcome"] == "not_built" and status["build_reasons"] == br.not_built_facts(receipt)
    assert any(said in line for line in status["build_reasons"])
    # The build screen's stop: step 7 stopped, the same facts on it.
    assert (status["stop"]["kind"], status["stop"]["step"]) == ("not_built", "7")
    assert status["stop"]["build_reasons"] == status["build_reasons"]
    assert status["restart_suggestion"] == br.not_built_restart()


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_the_retry_prompt_carries_the_self_test_tail_and_no_qa_text(tmp_path, monkeypatch, case):
    port = _port()
    red = [sys.executable, "-c", f"import sys; print('E   ImportError: {case['cap']}'); sys.exit(1)"]
    run = _run(tmp_path, monkeypatch, case, [_declared(case, port, red), _declared(case, port, GREEN)])
    retry = run.worker.prompts[1]
    assert f"E   ImportError: {case['cap']}" in retry
    assert flow_run.check_blind(retry, run.qa, run.product) == retry
    assert BLIND_SENTENCE in retry and CRITERION not in retry


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_a_self_test_output_that_holds_sealed_list_text_is_refused_by_the_blind_check(tmp_path, monkeypatch, case):
    """The facts are checked like every Writer prompt: an output tail that
    holds the sealed criterion never reaches the Writer."""
    port = _port()
    red = [sys.executable, "-c", f"import sys; print({CRITERION!r}); sys.exit(1)"]
    writers = [_declared(case, port, red), _declared(case, port, GREEN)]
    with pytest.raises(flow_run.BlindRuleBroken):
        _run(tmp_path, monkeypatch, case, writers)


@pytest.mark.parametrize("declaration,named", [
    (None, "no close declaration at docs/CLOSE_DECLARATION.json"),
    ({"start": {"argv": ["run"], "port": 8000, "health": "/health"}, "environment": []}, "test_command"),
])
@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_a_refused_close_declaration_is_a_round_that_goes_back_to_the_writer(
    tmp_path, monkeypatch, case, declaration, named
):
    port = _port()
    writes, _start = _writes(case, port)
    first = FakeCodeWhale(writes, declaration=declaration)
    run = _run(tmp_path, monkeypatch, case, [first, _declared(case, port, GREEN)])
    assert _shape(run.record) == [(7, NOT_BUILT), (7, BUILT), (8, "PASS"), (9, "STORE_GREEN")]
    retry = run.worker.prompts[1]
    assert "close declaration not accepted: " in retry and named in retry


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_manifest_files_missing_are_a_round_that_names_the_files(tmp_path, monkeypatch, case):
    port = _port()
    writers = [_declared(case, port, GREEN, with_plan_file=False), _declared(case, port, GREEN)]
    run = _run(tmp_path, monkeypatch, case, writers)
    assert _shape(run.record) == [(7, NOT_BUILT), (7, BUILT), (8, "PASS"), (9, "STORE_GREEN")]
    retry = run.worker.prompts[1]
    assert f"not on disk: {case['svc']}" in retry


# ---- the record: rounds are step-7 entries -----------------------------------------

def _entries(*pairs):
    planned = [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")]
    return [{"step": s, "status": st, "files": [{"file": "f", "sha256": "0" * 64}]} for s, st in planned + list(pairs)]


@pytest.mark.parametrize("pairs", [
    [(7, NOT_BUILT), (7, BUILT)],
    [(7, NOT_BUILT), (7, BUILT), (8, "RETRY")],
])
def test_check_steps_takes_7_after_a_step_7_not_built(pairs):
    flow_run.check_steps(_entries(*pairs), max_rounds=2)


@pytest.mark.parametrize("pairs,match", [
    ([(7, BUILT), (7, BUILT)], "step 7 cannot follow step 7"),
    ([(7, "written"), (7, BUILT)], "step 7 cannot follow step 7"),
    ([(7, NOT_BUILT), (7, NOT_BUILT), (7, BUILT)], "after 2 rounds: a run has at most 2"),
    ([(7, NOT_BUILT), (7, BUILT), (8, "RETRY"), (7, BUILT)], "after 2 rounds: a run has at most 2"),
])
def test_check_steps_refuses_7_again_after_a_built_round_or_past_the_cap(pairs, match):
    with pytest.raises(flow_run.FlowRunInvalid, match=match):
        flow_run.check_steps(_entries(*pairs), max_rounds=2)


def _receipt(**over):
    fields = dict(
        build_id=BUILD, round=1, status=NOT_BUILT, level="prototype",
        work_plan_sha256="a" * 64, build_brief_sha256="c" * 64,
        files_written=[], manifest_missing=[],
        selftest=SelfTestResult(argv=["x"], exit_code=1, timed_out=False, output_tail="boom", seconds=0.5),
        start=None,
    )
    fields.update(over)
    return BuildReceipt(**fields)


def _write_run(root, pairs, outcome="running"):
    flow_run.write_flow_run(root, {"build_id": BUILD, "outcome": outcome, "steps": _entries(*pairs)})


def _put_receipt(root, receipt):
    path = root / RECEIPT_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")


@pytest.mark.parametrize("pairs,round_,outcome", [
    ([], 1, "running"),
    ([(7, NOT_BUILT)], 2, "not_built"),
    ([(7, BUILT), (8, "RETRY")], 2, "not_built"),
])
def test_record_step7_ends_the_run_not_built_on_its_last_round(tmp_path, pairs, round_, outcome):
    _write_run(tmp_path, pairs)
    _put_receipt(tmp_path, _receipt(round=round_))
    record = flow_run.record_step7(tmp_path)
    assert record["outcome"] == outcome and record["steps"][-1]["status"] == NOT_BUILT


@pytest.mark.parametrize("round_", [1, 2])
def test_record_step7_keeps_a_built_round_running(tmp_path, round_):
    _write_run(tmp_path, [] if round_ == 1 else [(7, NOT_BUILT)])
    selftest = SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1)
    _put_receipt(tmp_path, _receipt(round=round_, status=BUILT, selftest=selftest,
                                    start={"argv": ["run"], "port": 8000, "health": "/health"}))
    assert flow_run.record_step7(tmp_path)["outcome"] == "running"


@pytest.mark.parametrize("pairs", [[(7, NOT_BUILT)], [(7, BUILT), (8, "RETRY"), (7, NOT_BUILT)]])
def test_step_8_never_runs_on_a_step_7_that_did_not_close(tmp_path, monkeypatch, pairs):
    _write_run(tmp_path, pairs)
    before = (tmp_path / flow_run.FLOW_RUN_RELPATH).read_bytes()
    monkeypatch.setattr(flow_run.qa_round, "run_qa_round", lambda *a, **k: pytest.fail("step 8 ran"))
    with pytest.raises(flow_run.StepOutOfTurn, match="step 7 ended NOT_BUILT: step 8 runs only on a BUILT build"):
        flow_run.run_step8(tmp_path, tmp_path / "qa", llm=_met, evidence_max_bytes=10, boot_timeout_s=1, http_timeout_s=1)
    assert (tmp_path / flow_run.FLOW_RUN_RELPATH).read_bytes() == before


@pytest.mark.parametrize("built_round", [1, 2])
def test_step_8_tests_the_round_the_last_step_7_built(tmp_path, monkeypatch, built_round):
    """Round numbers are step-7 rounds: after a round that did not close, step
    8 tests round 2, and keeps its receipts under that round."""
    pairs = [(7, BUILT)] if built_round == 1 else [(7, NOT_BUILT), (7, BUILT)]
    _write_run(tmp_path, pairs)
    seen = []

    class _Stop(Exception):
        pass

    def qa_round_double(receipt, round_, *a, **k):
        seen.append(round_)
        raise _Stop

    monkeypatch.setattr(flow_run.qa_round, "run_qa_round", qa_round_double)
    monkeypatch.setattr(flow_run.qa_brief, "load_qa_brief", lambda root: SimpleNamespace(build_id=BUILD, fingerprint="f"))
    monkeypatch.setattr(flow_run.qa_brief, "sealed_root", lambda root, qa: qa)
    monkeypatch.setattr(flow_run.qa_brief, "load_testing_list", lambda qa: [])
    monkeypatch.setattr(flow_run.qa_brief, "load_grading_list", lambda qa: [])
    monkeypatch.setattr(flow_run.build_receipt, "load_receipt", lambda root: SimpleNamespace(build_id=BUILD))
    monkeypatch.setattr(flow_run.architect_order, "load_order", lambda root: SimpleNamespace(level="prototype"))
    monkeypatch.setattr(flow_run.grader, "collect_evidence", lambda root, max_bytes: {})
    with pytest.raises(_Stop):
        flow_run.run_step8(tmp_path, tmp_path / "qa", llm=_met, evidence_max_bytes=10, boot_timeout_s=1, http_timeout_s=1)
    assert seen == [built_round]


# ---- the facts, made by code from the receipt ---------------------------------------

@pytest.mark.parametrize("selftest,want", [
    (SelfTestResult(argv=["python", "-m", "x"], exit_code=4, timed_out=False, output_tail="\nE   No module\n", seconds=1.5),
     ['Your test_command ["python", "-m", "x"] ran once in the Factory\'s clean process and exited 4 after 1.5 seconds.',
      "The end of its output:\nE   No module"]),
    (SelfTestResult(argv=["make", "check"], exit_code=None, timed_out=True, output_tail="", seconds=9.0),
     ['Your test_command ["make", "check"] ran once in the Factory\'s clean process and was stopped after 9.0 seconds, '
      "before it finished."]),
    (SelfTestResult(argv=["nope"], exit_code=None, timed_out=False, output_tail="could not start 'nope'", seconds=0.0),
     ['Your test_command ["nope"] could not be started in the Factory\'s clean process.',
      "The end of its output:\ncould not start 'nope'"]),
])
def test_not_built_facts_say_how_the_self_test_ended(selftest, want):
    assert br.not_built_facts(_receipt(selftest=selftest)) == want


GREEN_TEST = SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="ok", seconds=0.1)


@pytest.mark.parametrize("over,want", [
    ({"selftest": GREEN_TEST, "manifest_missing": ["a.py", "b/c.py"]},
     ["These files of the approved plan's file manifest are not on disk: a.py, b/c.py."]),
    ({"selftest": GREEN_TEST, "environment_missing": ["env_db", "env_secret"]},
     ["These environment items are not declared as asked, or a file they name is not on disk or not in the "
      "file manifest: env_db, env_secret."]),
    ({"selftest": None, "declaration_refused": "close declaration not accepted: no file", "manifest_missing": ["m.py"]},
     ["close declaration not accepted: no file",
      "These files of the approved plan's file manifest are not on disk: m.py."]),
])
def test_not_built_facts_name_the_missing_files_ids_and_refused_declaration(over, want):
    assert br.not_built_facts(_receipt(**over)) == want


@pytest.mark.parametrize("receipt,match", [
    (_receipt(status=BUILT, selftest=GREEN_TEST, start={"argv": ["r"], "port": 1, "health": "/h"}), "is BUILT"),
    (_receipt(selftest=GREEN_TEST), "NOT_BUILT with no fact that says why"),
])
def test_not_built_facts_refuse_a_receipt_with_nothing_to_send_back(receipt, match):
    with pytest.raises(br.RetryOutOfTurn, match=match):
        br.not_built_facts(receipt)


@pytest.mark.parametrize("texts", [{"tag": "one"}, {"tag": "two"}])
def test_the_not_built_texts_come_from_the_json_hints(tmp_path, texts):
    hints = tmp_path / "hints.json"
    keys = ("lead", "declaration_refused", "selftest_exit", "selftest_timed_out", "selftest_not_started",
            "selftest_tail", "manifest_missing", "environment_missing", "restart")
    body = {key: f"{texts['tag']} {key}" for key in keys}
    body.update(selftest_exit=texts["tag"] + " {argv} {exit_code}", restart=texts["tag"] + " {rounds}")
    hints.write_text(json.dumps({"lead": "-", "not_built": body}), encoding="utf-8")
    assert br.not_built_facts(_receipt(), hints) == [f'{texts["tag"]} ["x"] 1', f'{texts["tag"]} selftest_tail']
    assert br.not_built_restart(hints) == f"{texts['tag']} {flow_run.MAX_ROUNDS}"


@pytest.mark.parametrize("retry,match", [
    (None, "its build receipt must be passed, not a NoneType"),
    ("a receipt", "must be passed, not a str"),
    (_receipt(build_id="c" * 32), "of build 'c"),
    (_receipt(round=2), "of round 2, the last round run is 1"),
])
def test_retry_facts_after_a_round_that_did_not_close_take_only_that_rounds_receipt(retry, match):
    record = {"build_id": BUILD, "steps": _entries((7, NOT_BUILT))}
    with pytest.raises(br.RetryOutOfTurn, match=match):
        br.retry_facts(record, retry)


@pytest.mark.parametrize("round_", [1, 2])
def test_retry_facts_after_a_round_that_did_not_close_lead_with_that_round(round_):
    pairs = [(7, NOT_BUILT)] if round_ == 1 else [(7, BUILT), (8, "RETRY"), (7, NOT_BUILT)]
    record = {"build_id": BUILD, "steps": _entries(*pairs)}
    receipt = _receipt(round=round_)
    facts = br.retry_facts(record, receipt)
    assert facts[0].startswith(f"Step 7, round {round_}: the build you wrote did not close")
    assert facts[1:] == br.not_built_facts(receipt)


# ---- the receipt and the close of a refused declaration ----------------------------

@pytest.mark.parametrize("over,match", [
    ({"declaration_refused": "close declaration not accepted: x", "selftest": GREEN_TEST}, "close declaration refused"),
    ({"selftest": None}, "BUILT needs a green self-test"),
])
def test_a_built_receipt_needs_an_accepted_declaration_and_a_self_test(over, match):
    with pytest.raises(ValueError, match=match):
        _receipt(status=BUILT, start={"argv": ["r"], "port": 1, "health": "/h"}, **{"selftest": GREEN_TEST, **over})


@pytest.mark.parametrize("fact", ["close declaration not accepted: a", "close declaration not accepted: b"])
def test_a_not_built_receipt_may_hold_no_self_test(fact):
    receipt = _receipt(selftest=None, declaration_refused=fact)
    assert BuildReceipt.model_validate(json.loads(json.dumps(receipt.model_dump(by_alias=True)))) == receipt


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_make_receipt_never_closes_built_with_a_refused_declaration(tmp_path, case):
    product, _qa, _store = _world(tmp_path, case)
    for rel in (case["svc"],):
        (product / rel).parent.mkdir(parents=True, exist_ok=True)
        (product / rel).write_text("x\n", encoding="utf-8")
    start = {"argv": ["run"], "port": 8000, "health": "/health"}
    kwargs = dict(build_id=BUILD, round=1, selftest=GREEN_TEST, start=start, environment=[])
    assert build_receipt.make_receipt(product, **kwargs).status == BUILT
    refused = build_receipt.make_receipt(product, declaration_refused="close declaration not accepted: z", **kwargs)
    assert refused.status == NOT_BUILT and refused.declaration_refused == "close declaration not accepted: z"


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_close_refused_writes_a_not_built_receipt_from_the_product_root(tmp_path, case):
    product, _qa, _store = _world(tmp_path, case)
    receipt = br.close_refused(product, build_id=BUILD, round=1, fact=f"close declaration not accepted: {case['cap']}")
    assert receipt == build_receipt.load_receipt(product)
    assert (receipt.status, receipt.selftest, receipt.start) == (NOT_BUILT, None, None)
    assert receipt.manifest_missing == [case["svc"]]
    assert receipt.declaration_refused == f"close declaration not accepted: {case['cap']}"


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
def test_close_refused_needs_the_approved_plan(tmp_path, case):
    product, _qa, _store = _world(tmp_path, case)
    (product / plan_review.BRIEF_RELPATH).write_text("changed after approval\n", encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved):
        br.close_refused(product, build_id=BUILD, round=1, fact="close declaration not accepted: x")
    assert not (product / RECEIPT_RELPATH).exists()


# ---- point 3: how the Factory runs the self-test, from build_selftest's constants ----

@pytest.mark.parametrize("name", ["root_a", "root_b"])
def test_the_self_test_process_holds_only_the_named_variables(tmp_path, monkeypatch, name):
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/venv")
    monkeypatch.setenv("PYTHONPATH", "/somewhere")
    root = tmp_path / name
    env = build_selftest.minimal_env(root)
    assert set(env) <= set(build_selftest.PASSTHROUGH) | set(build_selftest.ROOT_VARS)
    assert all(env[k] == str(root) for k in build_selftest.ROOT_VARS)


@pytest.mark.parametrize("passthrough,root_vars", [(("PATH",), ("HOME",)), (("PATH", "TMP"), ("HOME", "USERPROFILE"))])
def test_how_it_runs_names_exactly_the_constants_the_self_test_runs_with(monkeypatch, passthrough, root_vars):
    monkeypatch.setattr(build_selftest, "PASSTHROUGH", passthrough)
    monkeypatch.setattr(build_selftest, "ROOT_VARS", root_vars)
    said = build_selftest.how_it_runs()
    assert f"holds only {', '.join(passthrough)} (each" in said
    assert f"and {', '.join(root_vars)} set to the product root" in said
    assert "once" in said and "no shell" in said and "working directory" in said


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_the_handoff_tells_the_writer_how_the_self_test_runs(level):
    from app.factory.flow.close_declaration import declaration_instructions

    assert build_selftest.how_it_runs() in declaration_instructions(level)


# ---- the status --------------------------------------------------------------------

@pytest.mark.parametrize("pairs,want", [
    ([(7, NOT_BUILT), (7, BUILT), (8, "PASS")], 2),
    ([(7, BUILT), (8, "RETRY"), (7, BUILT), (8, "HOLD")], 2),
    ([(7, BUILT), (8, "RETRY"), (7, NOT_BUILT)], 1),
    ([(7, NOT_BUILT)], 0),
])
def test_the_qa_round_is_the_round_the_last_step_8_tested(pairs, want):
    assert qa_round_number(_entries(*pairs)) == want


@pytest.mark.parametrize("outcome,pairs", [("running", [(7, NOT_BUILT)]), ("store_green", [(7, BUILT), (8, "PASS"), (9, "STORE_GREEN")])])
def test_the_status_has_no_build_reasons_unless_the_run_ended_not_built(tmp_path, outcome, pairs):
    _write_run(tmp_path, pairs, outcome=outcome)
    status = flow_build_status(tmp_path)
    assert status["outcome"] == outcome and status["build_reasons"] == []
    assert status["restart_suggestion"] is None

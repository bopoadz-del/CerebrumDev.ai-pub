"""A step-7 round that spends its passes without closing the build ends the
run with a typed outcome, ``not_built`` -- not a crash.

``build_round.run_step7_round`` (#456) gives the Writer ``CLOSE_PASSES``
passes in one round, each pass that does not close sending its facts back.
When the last pass still leaves the receipt ``NOT_BUILT``:

- ``flow_run.record_step7`` records the round and ends the run ``not_built``
  (it was never tested, and no pass is left in it);
- ``run_flow`` stops there: step 8 does not run;
- the status (``flow_adapter.flow_build_status``) carries the round's facts
  (``build_round.not_built_facts``, the same facts the Writer was sent) and
  the restart offer (``build_round.not_built_restart``).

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
import app.factory.flow.flow_run as flow_run
import app.factory.flow.run_flow as run_flow
from app.factory.flow import build_receipt, qa_brief, qa_receipts
from app.factory.flow.build_receipt import BUILT, NOT_BUILT, RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow_adapter import flow_build_status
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
    step-7 pass, in turn; it keeps every prompt it was handed."""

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
    ([sys.executable, "-c", "import sys; print('collected 0 items'); sys.exit(4)"], 30.0, "ended with exit 4"),
    ([sys.executable, "-c", "import time; time.sleep(30)"], 1.0, "did not finish in time"),
]


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
@pytest.mark.parametrize("red,timeout_s,said", RED, ids=["exit4", "timeout"])
def test_a_round_that_spends_its_passes_ends_the_run_not_built_with_no_step_8(
    tmp_path, monkeypatch, case, red, timeout_s, said
):
    port = _port()
    passes = [_declared(case, port, red)] * br.CLOSE_PASSES
    run = _run(tmp_path, monkeypatch, case, passes, timeout_s=timeout_s)
    assert len(run.worker.prompts) == br.CLOSE_PASSES
    assert _shape(run.record) == [(7, NOT_BUILT)]
    assert run.record["outcome"] == "not_built" and flow_run.load_flow_run(run.product) == run.record
    assert run.eights == [] and not (run.qa / qa_receipts.TESTER_FILE).exists()
    # The status shows the outcome, the round's facts and the restart offer.
    status = flow_build_status(run.product, run.qa)
    receipt = build_receipt.load_receipt(run.product)
    assert receipt.status == NOT_BUILT and receipt.round == 1
    assert status["outcome"] == "not_built" and status["build_reasons"] == br.not_built_facts(receipt)
    assert any(said in line for line in status["build_reasons"])
    # The build screen's stop: step 7 stopped, the same facts on it.
    assert (status["stop"]["kind"], status["stop"]["step"]) == ("not_built", "7")
    assert status["stop"]["build_reasons"] == status["build_reasons"]
    offer = json.loads(br.RETRY_FACTS_PATH.read_text(encoding="utf-8"))["not_built_restart"]
    assert status["restart_suggestion"] == offer.format(passes=br.CLOSE_PASSES)


@pytest.mark.parametrize("case", CASES, ids=[c["cap"] for c in CASES])
@pytest.mark.parametrize("red", [RED[0][0], [sys.executable, "-c", "import sys; sys.exit(2)"]], ids=["exit4", "exit2"])
def test_a_red_pass_then_a_green_pass_keeps_the_run_going_to_the_store(tmp_path, monkeypatch, case, red):
    port = _port()
    run = _run(tmp_path, monkeypatch, case, [_declared(case, port, red), _declared(case, port, GREEN)])
    assert _shape(run.record) == [(7, BUILT), (8, "PASS"), (9, "STORE_GREEN")]
    assert run.record["outcome"] == "store_green"
    assert [entry["status"] for entry in run.eights] == [BUILT]
    assert flow_build_status(run.product, run.qa)["build_reasons"] == []


@pytest.mark.parametrize("text", ["Again, with {passes} passes.", "{passes} passes: start over"])
def test_the_restart_offer_comes_from_the_json_texts_with_the_passes(tmp_path, text):
    path = tmp_path / "retry_facts.json"
    path.write_text(json.dumps({"not_built_restart": text}), encoding="utf-8")
    assert br.not_built_restart(path) == text.format(passes=br.CLOSE_PASSES)
    assert str(br.CLOSE_PASSES) in br.not_built_restart(path)


def _entries(*pairs):
    return [{"step": s, "status": st, "files": [{"file": "f", "sha256": f"{s:064x}"}]} for s, st in pairs]


DONE = [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")]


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


def _write_run(root, pairs):
    flow_run.write_flow_run(root, {"build_id": BUILD, "outcome": "running", "steps": _entries(*DONE, *pairs)})


def _put_receipt(root, receipt):
    path = root / RECEIPT_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")


@pytest.mark.parametrize("pairs,round_", [([], 1), ([(7, BUILT), (8, "RETRY")], 2)])
def test_record_step7_ends_the_run_not_built_on_a_round_that_did_not_close(tmp_path, pairs, round_):
    _write_run(tmp_path, pairs)
    _put_receipt(tmp_path, _receipt(round=round_))
    record = flow_run.record_step7(tmp_path)
    assert record["outcome"] == "not_built" and record["steps"][-1]["status"] == NOT_BUILT
    with pytest.raises(flow_run.RunNotRunning, match="the run is not_built: step 8 does not run"):
        flow_run.require_next(record, 8, max_rounds=flow_run.MAX_ROUNDS)


@pytest.mark.parametrize("pairs,round_", [([], 1), ([(7, BUILT), (8, "RETRY")], 2)])
def test_record_step7_keeps_a_built_round_running(tmp_path, pairs, round_):
    _write_run(tmp_path, pairs)
    selftest = SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1)
    _put_receipt(tmp_path, _receipt(round=round_, status=BUILT, selftest=selftest,
                                    start={"argv": ["run"], "port": 8000, "health": "/health"}))
    assert flow_run.record_step7(tmp_path)["outcome"] == "running"

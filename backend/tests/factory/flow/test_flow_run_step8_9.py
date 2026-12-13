"""The run record's turns into and out of step 8: ``record_step7`` reads the
receipt ``close_build`` wrote, ``run_step9`` comes only after a step 8 that
passed. Each refusal leaves docs/FLOW_RUN.json as it was."""
from __future__ import annotations

import json
import socket
import sys
import textwrap

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.product_host as product_host
import app.factory.flow.levels as levels
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow.architect_order import ArchitectOrder, write_order
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow.qa_receipts import GRADER_FILE, PLAIN_PROCESS, TESTER_FILE, load_boot_receipt
from tests.factory.flow.test_step8_tester_chain import ProcessHost


def _entry(step, status):
    return {"step": step, "status": status, "files": [{"file": "f", "sha256": f"{step:064x}"}]}


PLANNED = [(2, "written"), (3, "written"), (4, "written")]


def _run(tmp_path, steps):
    record = {"build_id": "b" * 32, "outcome": "running", "steps": [_entry(s, st) for s, st in PLANNED + steps]}
    flow_run.write_flow_run(tmp_path, record)
    return (tmp_path / flow_run.FLOW_RUN_RELPATH).read_bytes()


def _receipt(tmp_path, *, build_id="b" * 32, round_=1, status="NOT_BUILT"):
    receipt = BuildReceipt(
        build_id=build_id, round=round_, status=status, level="lvl",
        work_plan_sha256="a" * 64, build_brief_sha256="c" * 64,
        files_written=[], manifest_missing=["app.py"],
        selftest=SelfTestResult(argv=["x"], exit_code=1, timed_out=False, output_tail="", seconds=0.1),
        start=None,
    )
    path = tmp_path / RECEIPT_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")
    return path


@pytest.mark.parametrize("ran,round_", [([(5, "approved"), (6, "written")], 1),
                                        ([(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY")], 2)])
def test_record_step7_records_this_rounds_receipt(tmp_path, ran, round_):
    _run(tmp_path, ran)
    path = _receipt(tmp_path, round_=round_)
    record = flow_run.record_step7(tmp_path)
    assert record["steps"][-1] == {
        "step": 7, "status": "NOT_BUILT", "files": [{"file": RECEIPT_RELPATH, "sha256": flow_run.plan_review.sha256_of(path)}],
    }
    assert flow_run.load_flow_run(tmp_path) == record


@pytest.mark.parametrize("ran,receipt,reason", [
    ([(5, "approved"), (6, "written")], {"build_id": "e" * 32}, "not this run's build"),
    ([(5, "approved"), (6, "written")], {"round_": 2}, "round 2, the run is at round 1"),
    ([(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")], {"round_": 2}, "ended PASS"),
    ([(5, "approved"), (6, "written"), (7, "BUILT"), (8, "HOLD")], {"round_": 2}, "ended HOLD"),
])
def test_record_step7_refuses_a_receipt_out_of_turn(tmp_path, ran, receipt, reason):
    before = _run(tmp_path, ran)
    _receipt(tmp_path, **receipt)
    with pytest.raises(flow_run.StepOutOfTurn, match=reason):
        flow_run.record_step7(tmp_path)
    assert (tmp_path / flow_run.FLOW_RUN_RELPATH).read_bytes() == before


@pytest.mark.parametrize("last", ["RETRY", "HOLD"])
def test_run_step9_runs_only_after_a_passing_step8(tmp_path, last):
    before = _run(tmp_path, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, last)])
    with pytest.raises(flow_run.StepOutOfTurn, match=f"step 8 ended {last}: step 9 runs only after a PASS"):
        flow_run.run_step9(tmp_path, tmp_path.parent / "qa", tmp_path.parent / "store")
    assert (tmp_path / flow_run.FLOW_RUN_RELPATH).read_bytes() == before


# --- step 8 as a chain: real files in, a real product booted, the record out ---

SERVER = textwrap.dedent(
    """
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200 if self.path in ("/health", "/ping") else 404)
            self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)
LEVEL = levels.level_ids()[0]
REQUIREMENT = "the first requirement in the user's own words"
BUILD_ID = "b" * 32


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _world(tmp_path, probe_path, ran):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    (product / "server.py").write_text(SERVER, encoding="utf-8")
    (product / "docs").mkdir()
    (product / "docs" / "BUILD_BRIEF.md").write_text(f"# Brief\n\n{REQUIREMENT}\n", encoding="utf-8")
    (product / "docs" / "WORK_PLAN.md").write_text("# Work plan\n\nserver.py serves /health.\n", encoding="utf-8")
    write_order(product, ArchitectOrder.model_validate({
        "level": LEVEL, "product_name": "unit",
        "capabilities": [{"id": "cap1", "description": "d", "requirements": [REQUIREMENT], "origin": "user"}],
    }))
    port = _port()
    receipt = BuildReceipt(
        build_id=BUILD_ID, round=sum(s == 8 for s, _ in ran) + 1, status="BUILT", level=LEVEL,
        work_plan_sha256="a" * 64, build_brief_sha256="c" * 64, files_written=["server.py"], manifest_missing=[],
        selftest=SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1),
        start={"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"},
    )
    (product / RECEIPT_RELPATH).write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")
    reply = qa_brief.QaReply.model_validate({
        "testing": [{"id": "p1", "covers": [{"capability_id": "cap1", "requirement": 0}],
                     "probe": {"kind": "http", "method": "GET", "path": probe_path},
                     "expect": {"status": 200}}],
        "grading": [{"id": "g1", "covers": [{"capability_id": "cap1", "requirement": 0}],
                     "criterion": "crit", "evidence": "evid"}],
    })
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA, build_id=BUILD_ID, level=LEVEL, seed="s", approved_plan_sha256="h",
        fingerprint=qa_brief.fingerprint(reply.testing, reply.grading), testing=reply.testing, grading=reply.grading,
    )
    qa.mkdir()
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    _run(product, ran)
    return product, qa


def _met(messages):
    return {"verdicts": [{"item_id": "g1", "verdict": "met", "evidence": "serve_forever", "why": "w"}]}


STEP8 = [
    ("/ping", [(5, "approved"), (6, "written"), (7, "BUILT")], "PASS", "running"),
    ("/missing", [(5, "approved"), (6, "written"), (7, "BUILT")], "RETRY", "running"),
    ("/missing", [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY"), (7, "BUILT")], "HOLD", "held_qa"),
]


@pytest.mark.parametrize("probe_path,ran,status,outcome", STEP8)
def test_run_step8_records_the_round_on_the_sealed_lists(tmp_path, probe_path, ran, status, outcome):
    product, qa = _world(tmp_path, probe_path, ran)
    record, round_ = flow_run.run_step8(
        product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    assert (round_.status, round_.round, record["outcome"]) == (status, sum(s == 8 for s, _ in ran) + 1, outcome)
    assert record["steps"][-1] == {"step": 8, "status": status, "files": [
        {"file": TESTER_FILE, "sha256": flow_run.plan_review.sha256_of(qa / TESTER_FILE)},
        {"file": GRADER_FILE, "sha256": flow_run.plan_review.sha256_of(qa / GRADER_FILE)}]}
    assert flow_run.load_flow_run(product) == record
    kept = qa / flow_run.ROUNDS_DIR / str(round_.round)
    assert sorted(p.name for p in kept.iterdir()) == sorted(flow_run.ROUND_RECEIPTS)
    for name in flow_run.ROUND_RECEIPTS:
        assert (kept / name).read_bytes() == (qa / name).read_bytes()
    assert round_.feedback == ([] if status == "PASS" else [REQUIREMENT])
    assert (round_.reasons != []) == (status == "HOLD")
    on_disk = (product / flow_run.FLOW_RUN_RELPATH).read_text(encoding="utf-8")
    for list_text in (probe_path, "p1", "g1", "crit", "evid"):
        assert list_text not in on_disk
    # check_blind on the record itself: its one fact is that a record is no Writer prompt
    # (no blind sentence); no list text leaks. Control: the probe path put in is named.
    with pytest.raises(flow_run.BlindRuleBroken, match=r"^the blind sentence is missing$"):
        flow_run.check_blind(on_disk, qa, product)
    with pytest.raises(flow_run.BlindRuleBroken, match=r"p1: path appears in the Writer prompt"):
        flow_run.check_blind(on_disk + probe_path, qa, product)


@pytest.mark.parametrize("fixed,second_status", [(False, "HOLD"), (True, "PASS")])
def test_run_step8_keeps_each_rounds_receipts_apart(tmp_path, fixed, second_status):
    """Round 1 RETRY, then step 7 again, then round 2: rounds/1 still holds
    round 1's receipts after round 2 wrote the same names again."""
    product, qa = _world(tmp_path, "/missing", [(5, "approved"), (6, "written"), (7, "BUILT")])
    _, first = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    assert first.status == "RETRY"
    round1 = {name: (qa / name).read_bytes() for name in flow_run.ROUND_RECEIPTS}
    # Round 2: the product now serves the probed path (the retry fixed it) or still does not.
    port = _port()
    receipt = json.loads((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    receipt.update(round=2, start={"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"})
    (product / RECEIPT_RELPATH).write_text(json.dumps(receipt), encoding="utf-8")
    flow_run.record_step7(product)
    brief = json.loads((qa / qa_brief.QA_BRIEF_NAME).read_text(encoding="utf-8"))
    assert brief["testing"][0]["probe"]["path"] == "/missing"
    if fixed:
        (product / "server.py").write_text(SERVER.replace('"/ping"', '"/missing"'), encoding="utf-8")
    record, second = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    assert (second.round, second.status, [e["step"] for e in record["steps"]]) == (2, second_status, [2, 3, 4, 5, 6, 7, 8, 7, 8])
    for name in flow_run.ROUND_RECEIPTS:
        assert (qa / flow_run.ROUNDS_DIR / "1" / name).read_bytes() == round1[name]
        assert (qa / flow_run.ROUNDS_DIR / "2" / name).read_bytes() == (qa / name).read_bytes()
    assert (qa / flow_run.ROUNDS_DIR / "2" / flow_run.qa_receipts.BOOT_FILE).read_bytes() != round1[flow_run.qa_receipts.BOOT_FILE]


def _write_receipts(qa, tag):
    for name in flow_run.ROUND_RECEIPTS:
        (qa / name).write_text(json.dumps({"name": name, "tag": tag}), encoding="utf-8")


@pytest.mark.parametrize("again", [1, 2])
def test_a_round_kept_again_overwrites_only_its_own_copy(tmp_path, again):
    """A round that runs again before it is recorded (its error went up) keeps
    its receipts again: its own rounds/<n>/ copy takes the new receipts and
    every other round's copy stays as it was."""
    qa = tmp_path / "qa"
    qa.mkdir()
    for round_ in (1, 2):
        _write_receipts(qa, f"round {round_}")
        flow_run.keep_round(qa, round_)
    _write_receipts(qa, f"round {again}, run again")
    kept = flow_run.keep_round(qa, again)
    assert kept == qa / flow_run.ROUNDS_DIR / str(again)
    for round_ in (1, 2):
        tag = f"round {again}, run again" if round_ == again else f"round {round_}"
        for name in flow_run.ROUND_RECEIPTS:
            held = json.loads((qa / flow_run.ROUNDS_DIR / str(round_) / name).read_text(encoding="utf-8"))
            assert held == {"name": name, "tag": tag}
    assert sorted(p.name for p in (qa / flow_run.ROUNDS_DIR).iterdir()) == ["1", "2"]


# --- step 9 as a chain: step 9's own real world (Store, Collector, plan, receipts), the record out ---

STEP9 = [("as_built", "STORE_GREEN", "store_green"), ("no_dockerfile", "NOT_READY", "not_ready")]


@pytest.mark.parametrize("change,status,outcome", STEP9)
def test_run_step9_records_the_gate_and_ends_the_run(tmp_path, change, status, outcome):
    from tests.factory.flow.test_store_gate_chain import LEVELS, _env_build
    product, qa, store, _ids = _env_build(tmp_path, LEVELS[0])
    if change == "no_dockerfile":
        (product / "Dockerfile").unlink()
    _run(product, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")])
    record, result = flow_run.run_step9(product, qa, store)
    gate = product / "docs" / "STORE_GATE.json"
    assert (result.status, record["outcome"]) == (status, outcome)
    assert record["steps"][-1] == {"step": 9, "status": status, "files": [
        {"file": "docs/STORE_GATE.json", "sha256": flow_run.plan_review.sha256_of(gate)}]}
    assert flow_run.load_flow_run(product) == record
    with pytest.raises(flow_run.RunNotRunning, match=f"the run is {outcome}: step 9 does not run"):
        flow_run.run_step9(product, qa, store)


@pytest.mark.parametrize("level_at,run_id", [(0, "e" * 32), (-1, "0" * 31 + "1")])
def test_run_step9_refuses_a_gate_for_another_build(tmp_path, level_at, run_id):
    from tests.factory.flow.test_store_gate_chain import LEVELS, _env_build
    product, qa, store, _ids = _env_build(tmp_path, LEVELS[level_at])
    record = {"build_id": run_id, "outcome": "running",
              "steps": [_entry(s, st) for s, st in PLANNED + [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")]]}
    flow_run.write_flow_run(product, record)
    before = (product / flow_run.FLOW_RUN_RELPATH).read_bytes()
    with pytest.raises(flow_run.StepOutOfTurn, match=f"the QA brief is for build {'b' * 32}, not this run's build"):
        flow_run.run_step9(product, qa, store)
    assert (product / flow_run.FLOW_RUN_RELPATH).read_bytes() == before
    assert not (product / "docs" / "STORE_GATE.json").exists()


FOREIGN = [("qa_brief", "e" * 32, "the QA brief"), ("qa_brief", "0" * 31 + "1", "the QA brief"),
           ("receipt", "e" * 32, "the build receipt"), ("receipt", "0" * 31 + "1", "the build receipt")]


@pytest.mark.parametrize("which,foreign_id,named", FOREIGN)
def test_run_step8_refuses_a_brief_or_receipt_for_another_build(tmp_path, which, foreign_id, named):
    product, qa = _world(tmp_path, "/ping", [(5, "approved"), (6, "written"), (7, "BUILT")])
    path = qa / qa_brief.QA_BRIEF_NAME if which == "qa_brief" else product / RECEIPT_RELPATH
    data = json.loads(path.read_text(encoding="utf-8"))
    data["build_id"] = foreign_id
    path.write_text(json.dumps(data), encoding="utf-8")
    before = (product / flow_run.FLOW_RUN_RELPATH).read_bytes()
    with pytest.raises(flow_run.StepOutOfTurn, match=f"^{named} is for build {foreign_id}, not this run's build {BUILD_ID}$"):
        flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    assert (product / flow_run.FLOW_RUN_RELPATH).read_bytes() == before
    assert not (qa / TESTER_FILE).exists() and not (qa / GRADER_FILE).exists()


@pytest.mark.parametrize("probe_path,ran,status,outcome", STEP8[:2])
def test_run_step8_boots_the_product_on_the_host_it_is_given(tmp_path, probe_path, ran, status, outcome):
    """The host passed to run_step8 reaches the Tester: the product is built and
    started on it, its container is removed after the probes, and the round's
    boot receipt (kept in rounds/<n>/) names the host."""
    product, qa = _world(tmp_path, probe_path, ran)
    (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    start = json.loads((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))["start"]
    host = ProcessHost(start["argv"])
    boot = product_host.HostBoot(host, product_host.HostLimits(30, 20, 5, 5), poll_s=0.05, tail_chars=200)
    record, round_ = flow_run.run_step8(
        product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5, host_boot=boot)
    assert (round_.status, record["outcome"]) == (status, outcome)
    assert [c[0] for c in host.calls] == ["build", "start", "stop"]
    assert host.calls[1] == ("start", f"flow-{BUILD_ID}", start["port"])
    assert load_boot_receipt(qa).host == "ProcessHost"
    kept = json.loads((qa / flow_run.ROUNDS_DIR / "1" / "BOOT_RECEIPT.json").read_text(encoding="utf-8"))
    assert (kept["booted"], kept["host"]) == (True, "ProcessHost")


@pytest.mark.parametrize("probe_path,ran,status,outcome", STEP8[:2])
def test_run_step8_with_no_host_starts_a_plain_process(tmp_path, probe_path, ran, status, outcome):
    product, qa = _world(tmp_path, probe_path, ran)
    _, round_ = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    assert round_.status == status
    assert (load_boot_receipt(qa).booted, load_boot_receipt(qa).host) == (True, PLAIN_PROCESS)

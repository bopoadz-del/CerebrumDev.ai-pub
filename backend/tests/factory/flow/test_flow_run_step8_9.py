"""The run record's turns into and out of step 8: ``record_step7`` reads the
receipt ``close_build`` wrote, ``run_step9`` comes only after a step 8 that
passed. Each refusal leaves docs/FLOW_RUN.json as it was.

The step-8 chain runs the real mechanism: code generates the Testing List from
the approved plan (``qa_gen``), the brief is sealed grading-only beside the
product, and step 8's Tester runs the generated pytest module in-process against
a clean copy of the product (no server, no port). A sound product passes every
generated test (PASS); a product with a planted type fault fails one route's
test, so the round RETRYs and then HOLDs on the capped second round.
"""
from __future__ import annotations

import json
import socket
import sys

import pytest

import app.factory.flow.build_round as build_round
import app.factory.flow.flow_run as flow_run
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.qa_gen as qa_gen
import app.factory.flow.qa_round as qa_round
from app.factory.flow.architect_order import ArchitectOrder, OrderCapability, write_order
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow.qa_receipts import BOOT_FILE, GRADER_FILE, PLAIN_PROCESS, TESTER_FILE, load_boot_receipt
from app.factory.flow.work_plan import CapabilityPlan, PlannedFile, PlannedRoute, WorkPlan
from tests.factory.flow.test_step8_grader_chain import quoted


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
    ([(5, "approved"), (6, "written"), (7, "BUILT"), (8, "HOLD")], {"round_": 3}, "round 3, the run is at round 2"),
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
    with pytest.raises(flow_run.FlowRunInvalid, match=f"step 8.* ended {last}"):
        flow_run.run_step9(tmp_path, tmp_path.parent / "qa", tmp_path.parent / "store")
    assert (tmp_path / flow_run.FLOW_RUN_RELPATH).read_bytes() == before


# --- step 8 as a chain: a real product, the generated Tester in-process, the record out ---

#: The product under test: a FastAPI app with an open ``/health`` (a declared
#: boolean) and an items capability that reads records back. ``SERVER`` is sound
#: (``/health`` replies the declared boolean) and importable as ``server:app``;
#: ``SERVER_FAULTY`` replies a string there, so only ``/health``'s generated
#: route test fails. Consumers write ``SERVER`` verbatim as the product's app.
_APP = '''
from fastapi import FastAPI
from pydantic import BaseModel
app = FastAPI()
_DATA = []
@app.get("/health")
def health():
    return {"ok": __OK__}
class Item(BaseModel):
    name: str = ""
@app.post("/items")
def make(item: Item):
    _DATA.append(item.name)
    return {"item_id": str(len(_DATA))}
@app.get("/items")
def listing():
    return {"items": list(_DATA)}
'''
SERVER = _APP.replace("__OK__", "True")
SERVER_FAULTY = _APP.replace("__OK__", '"yes"')

LEVEL = "prototype"
REQUIREMENT = "the first requirement in the user's own words"
BUILD_ID = "b" * 32
# Distinctive grading list text, to prove no list text reaches the Writer-readable record.
CRIT = "GRADING-CRITERION-XYZZY"
EVID = "GRADING-EVIDENCE-PLUGH"


def plan_for(*, cap_id="items", extra_files=()) -> WorkPlan:
    """The approved route plan the generator reads: the items capability over the
    three routes ``SERVER`` serves, with the QA facts (field types, app entry,
    data-folder setting). ``extra_files`` are non-route product files a build adds."""
    files = [PlannedFile(path="server.py", purpose="app")]
    files += [PlannedFile(path=p, purpose="x") for p in extra_files]
    return WorkPlan(
        files=files,
        routes=[
            PlannedRoute(method="GET", path="/health", file="server.py", purpose="health",
                         reply=["ok"], reply_types={"ok": "boolean"}),
            PlannedRoute(method="POST", path="/items", file="server.py", purpose="create",
                         request=["name"], sample={"name": "first"}, reply=["item_id"],
                         request_types={"name": "text"}, reply_types={"item_id": "id_ref"}),
            PlannedRoute(method="GET", path="/items", file="server.py", purpose="list",
                         reply=["items"], reply_types={"items": "list"}),
        ],
        capabilities=[CapabilityPlan(
            capability_id=cap_id, routes=["GET /health", "POST /items", "GET /items"], approach="x")],
        readiness={"health_route": "GET /health",
                   "open_routes": ["GET /health", "POST /items", "GET /items"]},
        data_dir_setting="ITEMS_DIR", app_entry="server:app",
    )


def order_for(*, cap_id="items", req=REQUIREMENT, level=LEVEL, product_name="unit") -> ArchitectOrder:
    return ArchitectOrder(level=level, product_name=product_name, capabilities=[
        OrderCapability(id=cap_id, description="items", requirements=[req], origin="user", blocks=[])])


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def seal_brief(qa, *, plan=None, order=None, level=LEVEL, build_id=BUILD_ID, grading=None):
    """Seal the grading-only brief and the code-generated Testing List, the way
    step 6 does, so step 8 reads real sealed files. The generated module comes
    from ``plan``/``order`` (a route plan); it is not the on-disk WORK_PLAN."""
    plan = plan if plan is not None else plan_for()
    order = order if order is not None else order_for(level=level)
    generated = qa_gen.generate_testing(plan, order, level, seed="7" * 64)
    testing_sha = qa_gen.generated_fingerprint(generated.module_text, generated.manifest)
    if grading is None:
        grading = [qa_brief.GradingItem(id="g1", covers=[qa_brief.Cover(capability_id=order.capabilities[0].id, requirement=0)],
                                        criterion=CRIT, evidence=EVID)]
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA, build_id=build_id, level=level, seed="s",
        approved_plan_sha256="h", testing_sha256=testing_sha,
        fingerprint=qa_brief.fingerprint(grading, [], testing_sha), grading=grading, settings=[])
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    (qa / qa_gen.QA_TESTING_MODULE_NAME).write_text(generated.module_text, encoding="utf-8")
    (qa / qa_gen.QA_TESTING_MANIFEST_NAME).write_text(
        json.dumps(generated.manifest_document(build_id=build_id, level=level, seed="7" * 64), indent=2) + "\n",
        encoding="utf-8")


def _world(tmp_path, sound, ran):
    """A real product (sound or faulty), its build receipt BUILT, a sealed
    grading-only brief with the generated tests, and a run record at ``ran``."""
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    (product / "server.py").write_text(SERVER if sound else SERVER_FAULTY, encoding="utf-8")
    (product / "docs").mkdir()
    (product / "docs" / "BUILD_BRIEF.md").write_text(f"# Brief\n\n{REQUIREMENT}\n", encoding="utf-8")
    (product / "docs" / "WORK_PLAN.md").write_text("# Work plan\n\nserver.py serves /health.\n", encoding="utf-8")
    write_order(product, order_for())
    port = _port()
    receipt = BuildReceipt(
        build_id=BUILD_ID, round=sum(s == 8 for s, _ in ran) + 1, status="BUILT", level=LEVEL,
        work_plan_sha256="a" * 64, build_brief_sha256="c" * 64, files_written=["server.py"], manifest_missing=[],
        selftest=SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1),
        start={"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"},
    )
    (product / RECEIPT_RELPATH).write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")
    seal_brief(qa)
    _run(product, ran)
    return product, qa


def _met(messages):
    # The Grader checks the evidence is a literal excerpt of a product file.
    return {"verdicts": [{"item_id": "g1", "verdict": "met", **quoted(messages), "why": "w"}]}


STEP8 = [
    (True, [(5, "approved"), (6, "written"), (7, "BUILT")], "PASS", "running"),
    (False, [(5, "approved"), (6, "written"), (7, "BUILT")], "RETRY", "running"),
    (False, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY"), (7, "BUILT")], "HOLD", "held_qa"),
]


@pytest.mark.parametrize("sound,ran,status,outcome", STEP8)
def test_run_step8_records_the_round_on_the_sealed_lists(tmp_path, sound, ran, status, outcome):
    product, qa = _world(tmp_path, sound, ran)
    record, round_ = flow_run.run_step8(
        product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    assert (round_.status, round_.round, record["outcome"]) == (status, sum(s == 8 for s, _ in ran) + 1, outcome)
    assert record["steps"][-1] == {"step": 8, "status": status, "files": [
        {"file": name, "sha256": flow_run.plan_review.sha256_of(qa / name)} for name in (BOOT_FILE, TESTER_FILE, GRADER_FILE)]}
    assert flow_run.load_flow_run(product) == record
    kept = qa / flow_run.ROUNDS_DIR / str(round_.round)
    assert sorted(p.name for p in kept.iterdir()) == sorted(flow_run.ROUND_RECEIPTS)
    for name in flow_run.ROUND_RECEIPTS:
        assert (kept / name).read_bytes() == (qa / name).read_bytes()
    # The Writer gets the requirement the failed route serves and what the test saw.
    assert round_.feedback == ([] if status == "PASS" else [REQUIREMENT, "GET /health reply field 'ok' is not boolean"])
    assert (round_.reasons != []) == (status == "HOLD")
    on_disk = (product / flow_run.FLOW_RUN_RELPATH).read_text(encoding="utf-8")
    for list_text in (CRIT, EVID, "g1"):
        assert list_text not in on_disk
    # check_blind on the record itself: its one fact is that a record is no Writer prompt
    # (no blind sentence); no list text leaks. Control: a grading criterion put in is named.
    with pytest.raises(flow_run.BlindRuleBroken, match=r"^the blind sentence is missing$"):
        flow_run.check_blind(on_disk, qa, product)
    with pytest.raises(flow_run.BlindRuleBroken, match=r"g1: criterion appears in the Writer prompt"):
        flow_run.check_blind(on_disk + CRIT, qa, product)


@pytest.mark.parametrize(
    "why,sent",
    [("server.py has no page that lists the items", True), (f"it must do this: {CRIT}", False), (f"look at {EVID}", False)],
)
def test_what_the_grader_found_reaches_the_retry_and_is_the_same_from_the_kept_receipts(tmp_path, why, sent):
    """The Tester passes and the Grader does not: the Writer gets the requirement
    and what the Grader found. A finding that quotes the sealed list is left
    out, so the retry's prompt is not refused by the Blind Rule check. A run
    picked up again from the kept receipts gives the same lines."""
    product, qa = _world(tmp_path, True, [(5, "approved"), (6, "written"), (7, "BUILT")])

    def not_met(messages):
        return {"verdicts": [{"item_id": "g1", "verdict": "not_met", "evidence": "", "why": why}]}

    _, round_ = flow_run.run_step8(product, qa, llm=not_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    assert round_.status == "RETRY" and round_.tester.status == "PASS"
    assert round_.feedback == [REQUIREMENT] + ([qa_round.FOUND_LEAD + why] if sent else [])
    assert flow_run.retry_outcome(product, qa).feedback == round_.feedback
    prompt = "\n".join(round_.feedback) + "\n" + BLIND_SENTENCE
    assert qa_brief.blind_leaks(prompt, qa, flow_run.held_text(product)) == []
    assert flow_run.withheld_texts(product, qa) == [CRIT, EVID]


@pytest.mark.parametrize("fixed,second_status", [(False, "HOLD"), (True, "PASS")])
def test_run_step8_keeps_each_rounds_receipts_apart(tmp_path, fixed, second_status):
    """Round 1 RETRY, then step 7 again, then round 2: rounds/1 still holds
    round 1's receipts after round 2 wrote the same names again."""
    product, qa = _world(tmp_path, False, [(5, "approved"), (6, "written"), (7, "BUILT")])
    _, first = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    assert first.status == "RETRY"
    round1 = {name: (qa / name).read_bytes() for name in flow_run.ROUND_RECEIPTS}
    # Round 2: the retry fixed the product (it now replies the declared type) or it did not.
    port = _port()
    receipt = json.loads((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    receipt.update(round=2, start={"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"})
    (product / RECEIPT_RELPATH).write_text(json.dumps(receipt), encoding="utf-8")
    flow_run.record_step7(product)
    if fixed:
        (product / "server.py").write_text(SERVER.replace("__OK__", "True"), encoding="utf-8")
    seen = []
    record, second = flow_run.run_step8(product, qa, llm=lambda said: seen.append(said) or _met(said), evidence_max_bytes=100_000, boot_timeout_s=120)
    # The Grader is shown his own round before, and only his own.
    assert "in the round before" in seen[0][1]["content"] and "- g1: met. w" in seen[0][1]["content"]
    assert (second.round, second.status, [e["step"] for e in record["steps"]]) == (2, second_status, [2, 3, 4, 5, 6, 7, 8, 7, 8])
    for name in flow_run.ROUND_RECEIPTS:
        assert (qa / flow_run.ROUNDS_DIR / "1" / name).read_bytes() == round1[name]
        assert (qa / flow_run.ROUNDS_DIR / "2" / name).read_bytes() == (qa / name).read_bytes()
    # The fixed round's kept Tester receipt now passes where round 1's did not.
    assert json.loads(round1[TESTER_FILE])["status"] == "FAIL"
    kept2 = json.loads((qa / flow_run.ROUNDS_DIR / "2" / TESTER_FILE).read_text(encoding="utf-8"))
    assert kept2["status"] == ("PASS" if fixed else "FAIL")


def _pass_again(product, round_):
    """Step 7's record of one more pass of the Writer, on a port of its own."""
    port = _port()
    receipt = json.loads((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    receipt.update(round=round_, start={"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"})
    (product / RECEIPT_RELPATH).write_text(json.dumps(receipt), encoding="utf-8")
    return flow_run.record_step7(product)


@pytest.mark.parametrize("fixed", [True, False])
def test_a_held_build_goes_on_with_what_held_it_and_is_judged_again(tmp_path, fixed):
    """Held after round 2, the user goes on: the Writer gets what round 2 saw, on the same
    files, and the build has two more rounds on the same lists."""
    judge = lambda: flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    product, qa = _world(tmp_path, False, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "RETRY"), (7, "BUILT")])
    record, held = judge()
    assert record["outcome"] == "held_qa" and flow_run.next_step(record) is None
    record = flow_run.reopen(product, failed=False)
    retry = flow_run.retry_outcome(product, qa)
    assert (retry.status, retry.round, retry.feedback) == ("RETRY", 2, held.feedback) and held.feedback
    assert build_round.retry_facts(record, retry)[1:] == held.feedback
    _pass_again(product, 3)
    if fixed:
        (product / "server.py").write_text(SERVER.replace("__OK__", "True"), encoding="utf-8")
    record, third = judge()
    assert (third.round, third.status, record["outcome"]) == (3, "PASS" if fixed else "RETRY", "running")
    if not fixed:
        _pass_again(product, 4)
        record, fourth = judge()
        assert (fourth.round, fourth.status, record["outcome"]) == (4, "HOLD", "held_qa")


@pytest.mark.parametrize("fault", ["import a_module_nobody_has\n", "raise RuntimeError('a_module_nobody_has')\n"])
def test_tests_that_cannot_run_hold_the_build_and_charge_the_product_nothing(tmp_path, fault):
    """The lists are made again, and the Writer is told what was seen: a product that ends the
    test process looks the same. It is no round, and no behaviour is said to have failed."""
    product, qa = _world(tmp_path, True, [(5, "approved"), (6, "written"), (7, "BUILT")])
    real = flow_run.qa_brief.load_testing_module
    broken = fault + real(qa)
    flow_run.qa_brief.load_testing_module = lambda root: broken
    try:
        record, round_ = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    finally:
        flow_run.qa_brief.load_testing_module = real
    assert (round_.status, round_.unjudged, round_.feedback) == ("HOLD", True, [])
    assert (record["outcome"], record["steps"][-1]["status"]) == ("held_qa", flow_run.NOT_JUDGED)
    record = flow_run.reopen(product, failed=False)
    assert flow_run.next_step(record) == 6 and flow_run.retry_outcome(product, qa) is None
    again = flow_run.flow_run_record(record["build_id"], "running", record["steps"] + [dict(record["steps"][-4], step=6, status="written")])
    flow_run.write_flow_run(product, again)
    assert flow_run.next_step(again) == 7
    (told,) = flow_run.unjudged_facts(again)
    assert "nothing in it was judged" in told and "a_module_nobody_has" not in told
    unclosed = {"step": 7, "status": "NOT_BUILT", "files": again["steps"][-1]["files"]}
    assert flow_run.unjudged_facts({**again, "steps": [*again["steps"], unclosed]}) == [told]
    assert flow_run.unjudged_facts({**again, "steps": again["steps"][:-2]}) == flow_run.unjudged_facts({**again, "steps": []}) == []
    _pass_again(product, 1)
    record, judged = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    assert (judged.status, judged.round, flow_run.rounds_allowed(record["steps"])) == ("PASS", 1, 2)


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


@pytest.mark.parametrize("rule, kind", [("a visit is booked once", "does_not_apply"), ("a paper is read by its owner alone", "no_route")])
def test_the_label_names_a_safety_rule_said_not_to_apply_and_is_not_held_by_it(tmp_path, monkeypatch, rule, kind):
    from tests.factory.flow.test_store_gate_chain import LEVELS, _env_build
    product, qa, store, _ids = _env_build(tmp_path, LEVELS[0])
    _run(product, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")])
    entry = {"id": "a1", "line": rule, "why": "the Architect's own reason", "kind": kind, "safety": kind != "does_not_apply", "guards": True}
    monkeypatch.setattr(flow_run.quality_report, "load", lambda _qa, _build: {"untried": [entry], "safety_named": True, "rules": 1})
    record, _result = flow_run.run_step9(product, qa, store)
    said = flow_run.pilot_label.kernel()["safety"]["said_not_to_apply"].format(rules=rule)
    assert (said in record["not_proven"]) is (kind == "does_not_apply")
    assert [one["id"] for one in record["safety_untried"]] == ([] if kind == "does_not_apply" else ["a1"])


@pytest.mark.parametrize("change,status,outcome", STEP9)
def test_run_step9_records_the_gate_and_ends_the_run(tmp_path, monkeypatch, change, status, outcome):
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
    if status == "STORE_GREEN":
        with pytest.raises(flow_run.RunNotStopped):
            flow_run.reopen(product, failed=False)
        return
    # The user goes on: the Writer gets what the gate said, not the last round's empty list.
    record = flow_run.reopen(product, failed=False)
    assert flow_run.next_step(record) == 7
    said = flow_run._gate_feedback(product, qa, record["steps"][-1])
    assert said == ["The Store gate was not passed: environment"]  # its reason quotes the sealed list here, and is left out
    result = json.loads(gate.read_text(encoding="utf-8"))
    result["checks"][0].update(state="failed", reasons=["one library is too old", "another is missing"])
    gate.write_text(json.dumps(result), encoding="utf-8")
    named = {"files": [{"file": "docs/STORE_GATE.json", "sha256": flow_run.plan_review.sha256_of(gate)}]}
    (qa / "STORE_GATE.json").write_bytes(gate.read_bytes())
    gate.unlink()  # the Writer's folder has lost it, the QA root has not
    first = result["checks"][0]["check"]
    monkeypatch.setattr(flow_run.qa_brief, "load_grading_list", lambda qa_root: [])
    monkeypatch.setattr(flow_run, "withheld_texts", lambda *roots: ["another is"])  # a sealed text goes to no Writer
    assert f"The Store gate, {first}: one library is too old" in flow_run._gate_feedback(product, qa, named)
    assert not any("another is missing" in line for line in flow_run._gate_feedback(product, qa, named))
    (qa / "STORE_GATE.json").write_text("{}", encoding="utf-8")  # neither copy is the recorded one: the run is not stuck for it
    assert flow_run._gate_feedback(product, qa, named) == ["The Store gate was not passed"]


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
    product, qa = _world(tmp_path, True, [(5, "approved"), (6, "written"), (7, "BUILT")])
    path = qa / qa_brief.QA_BRIEF_NAME if which == "qa_brief" else product / RECEIPT_RELPATH
    data = json.loads(path.read_text(encoding="utf-8"))
    data["build_id"] = foreign_id
    path.write_text(json.dumps(data), encoding="utf-8")
    before = (product / flow_run.FLOW_RUN_RELPATH).read_bytes()
    with pytest.raises(flow_run.StepOutOfTurn, match=f"^{named} is for build {foreign_id}, not this run's build {BUILD_ID}$"):
        flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    assert (product / flow_run.FLOW_RUN_RELPATH).read_bytes() == before
    assert not (qa / TESTER_FILE).exists() and not (qa / GRADER_FILE).exists()


@pytest.mark.parametrize("sound,ran,status,outcome", STEP8[:2])
def test_run_step8_boots_the_product_in_process(tmp_path, sound, ran, status, outcome):
    """Step 8 no longer starts the product as its own process on a port: the
    Tester imports the app in-process. The round's boot receipt records that
    in-process boot (``booted``, host ``PLAIN_PROCESS``) with the start command
    the build declared, so the Store gate reads the same receipt as before."""
    product, qa = _world(tmp_path, sound, ran)
    start = json.loads((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))["start"]
    _, round_ = flow_run.run_step8(product, qa, llm=_met, evidence_max_bytes=100_000, boot_timeout_s=120)
    assert round_.status == status
    boot = load_boot_receipt(qa)
    assert (boot.booted, boot.host) == (True, PLAIN_PROCESS)
    assert boot.start_argv == start["argv"]

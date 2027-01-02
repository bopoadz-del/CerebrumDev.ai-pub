"""What a finished product may be called (``pilot_label``): from the round's receipts into
the run's record, and from there to the saved build, the download and the screen."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.factory import flow_package, flow_status_facts
from app.factory.build.platform_identity import branch_of_record, mint_platform_id
from app.factory.flow import flow_run, level_checks, pilot_label, qa_receipts, work_plan
from app.factory.flow.architect_order import write_order
from tests.factory.flow import test_flow_run_step8_9 as step8_9
from tests.factory.flow.small_products import BAKERY, BOTH, LIBRARY
from tests.factory.flow.test_flow_package import _client, _finished, _git, builds  # noqa: F401 - a fixture
from tests.factory.flow.test_inspection import KEY
from tests.factory.flow.test_inspection_round import _receipt_of, _world

SAID = pilot_label.kernel()
UNPROVEN = {condition["id"]: condition["unproven"] for condition in SAID["conditions"]}
FILES = [*flow_run.ROUND_RECEIPTS, *qa_receipts.INSPECTION_FILES]


def _looked(small, *more, held=("requirement:book:0", None)):
    keys = [key or KEY[small.things] for key in held]
    items = [{"key": key, "status": "held", "steps": [{"do": "start"}], "seen": "fine"} for key in keys]
    return qa_receipts.InspectionReceipt(build_id="b", fingerprint="f", status="PASS", items=[*items, *more])


def _untried(check, why="there is no way to see it here"):
    return {"key": f"level:{check}", "status": "could_not_try", "seen": why}


@pytest.mark.parametrize("words", [{"words": {"ready": "fit for a pilot"}}, {"conditions": [{"id": "main_work"}], "levels": ["pilot"]}])
def test_the_words_of_the_label_are_read_once_from_their_file(tmp_path, monkeypatch, words):
    said = tmp_path / "said.json"
    said.write_text(json.dumps(words), encoding="utf-8")
    monkeypatch.setattr(pilot_label, "KERNEL_PATH", said)
    pilot_label.kernel.cache_clear()
    try:
        assert pilot_label.kernel() == words
        said.write_text("{}", encoding="utf-8")
        assert pilot_label.kernel() == words
    finally:
        pilot_label.kernel.cache_clear()


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_what_was_not_proven_is_said_and_what_was_proven_is_not(tmp_path, small):
    root, _ = _world(tmp_path, small)
    receipt = _receipt_of(small, 1)
    nothing = pilot_label.not_proven(root, "pilot", receipt, ())
    assert nothing[:3] == [UNPROVEN["main_work"], UNPROVEN["record_rules"], UNPROVEN["no_loss"]] and UNPROVEN["clean_computer"] not in nothing
    looked = pilot_label.not_proven(root, "pilot", receipt, [_looked(small, _untried("own_password"))])
    assert not set(UNPROVEN.values()) & set(looked)
    assert any("PostgreSQL" in line for line in looked) and any("Docker" in line for line in looked) and any("AI model" in line for line in looked)
    assert "own password" in looked[-1] and looked[-1].endswith("(not tried: there is no way to see it here)")
    # A second inspector who found a way has shown it.
    second = _looked(small, {**_untried("own_password"), "status": "held", "steps": [{"do": "start"}]})
    assert pilot_label.not_proven(root, "pilot", receipt, [_looked(small, _untried("own_password")), second]) == looked[:-1]


@pytest.mark.parametrize("small, why", [(BAKERY, "the health path would not answer twice"), (LIBRARY, "no second copy could be started here")], ids=lambda v: getattr(v, "things", None))
def test_a_check_that_code_runs_too_and_he_could_not_try_is_on_the_label_with_his_reason(tmp_path, small, why):
    root, _ = _world(tmp_path, small)
    not_here = {entry["check"] for entry in SAID["not_here"] if "check" in entry}
    run_by_code = [c for c in level_checks.checks_for("pilot", frozenset(level_checks.Fact)) if c.runner is not None and c.id not in not_here]
    looked = pilot_label.not_proven(root, "pilot", _receipt_of(small, 1), [_looked(small, *(_untried(c.id, why) for c in run_by_code))])
    assert run_by_code and [SAID["not_tried"].format(what=c.requirement, why=why) for c in run_by_code] == looked[-len(run_by_code):]


@pytest.mark.parametrize("small, held, missing", [(BAKERY, ("requirement:book:0",), "record_rules"), (LIBRARY, (None,), "main_work")], ids=["orders", "loans"])
def test_a_list_with_nothing_of_a_kind_on_it_proves_nothing_of_that_kind(tmp_path, small, held, missing):
    root, _ = _world(tmp_path, small)
    left = pilot_label.not_proven(root, "pilot", _receipt_of(small, 1), [_looked(small, held=held)])
    assert set(UNPROVEN.values()) & set(left) == {UNPROVEN[missing]}


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
@pytest.mark.parametrize("status", ["held", "could_not_try"])
def test_what_the_plan_answers_and_no_story_showed_proves_and_keeps_back_neither_the_main_work_nor_the_rules(tmp_path, small, status):
    root, _ = _world(tmp_path, small)
    plan = {"key": f"{qa_receipts.PLAN_KEY}a1", "status": status, "steps": [{"do": "start"}] if status == "held" else [], "seen": "tried"}
    left = pilot_label.not_proven(root, "pilot", _receipt_of(small, 1), [_looked(small, plan)])
    assert not {UNPROVEN["main_work"], UNPROVEN["record_rules"]} & set(left)
    alone = qa_receipts.InspectionReceipt(build_id="b", fingerprint="f", status="PASS", items=[plan])
    left = pilot_label.not_proven(root, "pilot", _receipt_of(small, 1), [alone])
    assert {UNPROVEN["main_work"], UNPROVEN["record_rules"]} <= set(left)


def _record(outcome="store_green", inspected=1, **more):
    files = [{"file": name, "sha256": "0" * 64} for name in FILES[: 3 + inspected]]
    entry = {"files": [{"file": "f", "sha256": "0" * 64}]}
    steps = [{"step": n, "status": said, **entry} for n, said in ((2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written"), (7, "BUILT"))]
    steps += [{"step": 8, "status": "PASS", "files": files}, {"step": 9, "status": "STORE_GREEN", **entry}]
    listed = {"safety_untried": []} if outcome == "store_green" and isinstance(more.get("not_proven"), list) else {}
    return {"build_id": "b" * 32, "outcome": outcome, "steps": steps, **listed, **more}


@pytest.mark.parametrize("record, level, text, left, inspected", [
    (_record(not_proven=[]), "pilot", "pilot ready", [], "inspected once"),
    (_record(not_proven=["PostgreSQL"]), "pilot", "pilot ready, except:", ["PostgreSQL"], "inspected once"),
    (_record(inspected=2, not_proven=["x"]), "production", "pilot ready, except:", ["x"], SAID["inspected"][2]),
    (_record(inspected=0), "pilot", "pilot ready, except:", [SAID["earlier"], SAID["safety"]["before"]], "not inspected"),
])
def test_pilot_ready_is_said_without_more_only_when_nothing_is_left(record, level, text, left, inspected):
    said = pilot_label.label(record, level)
    assert said == {"text": text, "blocked": [], "not_proven": left, "inspected": inspected}
    lines = pilot_label.as_text(said).split("\n")
    assert lines[0] == text and lines[1:-1] == [f"- {line}" for line in left] and lines[-1] == f"({inspected})"


@pytest.mark.parametrize("record, level", [(_record(not_proven=[]), "prototype"), (_record("held_qa"), "pilot"), (_record("running"), "production"), (_record(), None)])
def test_nothing_else_is_called_pilot_ready(record, level):
    assert pilot_label.label(record, level) is None


@pytest.mark.parametrize("record", [_record("held_qa", not_proven=["x"]), _record(not_proven="x"), _record(not_proven=[""])])
def test_only_a_finished_record_holds_the_list(tmp_path, record):
    with pytest.raises(flow_run.FlowRunInvalid, match="not_proven"):
        flow_run.write_flow_run(tmp_path, record)


@pytest.mark.parametrize("level_id", SAID["levels"])
def test_step_9_writes_the_list_into_the_run_and_a_sealed_value_is_covered(tmp_path, monkeypatch, level_id):
    from tests.factory.flow.test_store_gate_chain import _env_build

    product, qa, store, _ = _env_build(tmp_path, level_id)
    step8_9._run(product, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")])
    monkeypatch.setattr(flow_run, "load_inspections", lambda folder, entry: (_looked(BAKERY, _untried("used_from_the_page", "signed in with hush-hush")),))
    monkeypatch.setattr(flow_run, "withheld_texts", lambda *roots: ["hush-hush"])
    record, _ = flow_run.run_step9(product, qa, store)
    assert record["outcome"] == "store_green" and flow_run.load_flow_run(product) == record
    assert record["not_proven"] and "hush-hush" not in json.dumps(record) and "not tried: signed in with (a value" in record["not_proven"][-1]


@pytest.mark.parametrize("level_id, plan_open", [
    ("pilot", ["A fault in the plan itself, seen when it was approved and still there after it went back once: no route closes an order"]),
    ("production", ["The technical audit of the plan did not get to: a loan given back twice", "A fault in the plan itself: no route ends a loan"]),
    ("pilot", []),
], ids=["one_fault", "fault_and_audit", "none"])
def test_what_the_plan_itself_still_has_wrong_stands_on_the_label_and_the_saved_build(tmp_path, monkeypatch, level_id, plan_open):
    from tests.factory.flow.test_store_gate_chain import _env_build

    product, qa, store, _ = _env_build(tmp_path, level_id)
    step8_9._run(product, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")])
    monkeypatch.setattr(flow_run, "load_inspections", lambda folder, entry: (_looked(BAKERY),))
    before = pilot_label.not_proven(product, level_id, flow_run.build_receipt.load_receipt(product), (_looked(BAKERY),))
    receipt = flow_run.build_receipt.load_receipt(product)
    flow_run.build_receipt.write_receipt(product, receipt.model_copy(update={"plan_open": plan_open}))
    record, _ = flow_run.run_step9(product, qa, store)
    assert record["not_proven"] == [*before, *plan_open]
    # The saved build's commit says the label as pilot_label.as_text writes it.
    told = pilot_label.as_text(pilot_label.label(record, level_id))
    assert all(f"- {line}" in told for line in plan_open)


def _for_real_users(tmp_path, name, level_id):
    root = _finished(tmp_path, name, ("app/main.py",))
    order = step8_9.order_for(product_name=name, level=level_id)
    write_order(root, order)
    work_plan.write_plan(root, step8_9.plan_for(extra_files=("app/main.py",)), order)
    flow_run.write_flow_run(root, _record(not_proven=["PostgreSQL: it was not run on it"]))
    return root


@pytest.mark.parametrize("name, level_id", [("Bakery Orders", "pilot"), ("Hill Library", "production")])
def test_the_saved_build_and_the_download_say_it_with_the_list(tmp_path, builds, monkeypatch, name, level_id):  # noqa: F811
    root, pid = _for_real_users(tmp_path, name, level_id), mint_platform_id()
    assert flow_package.save_to_builds(root, pid)["saved"]
    message = _git(builds, "log", "-1", "--format=%B", branch_of_record(pid))
    for text in ("passed all its steps", "pilot ready, except:", "- PostgreSQL: it was not run on it", "(inspected once)"):
        assert text in message
    reply = _client(monkeypatch, root, []).get("/v1/sessions/s1/product/package")
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        paper = archive.read(pilot_label.PAPER).decode("utf-8")
    assert paper.startswith(f"# {name}\n\nPilot ready, except:\n- PostgreSQL") and not (root / pilot_label.PAPER).exists()


@pytest.mark.parametrize("small, wrong", [(BAKERY, ()), (LIBRARY, ("twice",))], ids=["orders", "loans"])
def test_the_screen_is_told_what_came_of_using_the_product(tmp_path, small, wrong):
    """The rows, the reasons and the notes of the build screen, from the receipts on disk."""
    product, qa = _world(tmp_path, small, *wrong)
    fault = {"key": "other:x", "status": "fault", "steps": [{"do": "start"}], "seen": "it is lost", "expected": "kept", "reason": "loss", "replayed": True}
    left = {"key": "requirement:book:0", "status": "could_not_try", "seen": "no way in"}
    said = qa_receipts.InspectionReceipt(
        build_id="b", fingerprint="f", status="FAIL" if wrong else "NOT_RUN", items=[fault] if wrong else [left],
        not_tried=[] if wrong else ["no way in"], notes=["the title is cut"],
    )
    qa_receipts.write_inspection_receipt(qa, said)
    qa_receipts.write_tester_receipt(qa, qa_receipts.TesterReceipt(
        build_id="b", fingerprint="f", status="PASS", results=[qa_receipts.ProbeResult(item_id="t", ran=True, observation="o")]))
    qa_receipts.write_grader_receipt(qa, qa_receipts.GraderReceipt(
        build_id="b", fingerprint="f", level="prototype", status="PASS",
        verdicts=[qa_receipts.ItemVerdict(item_id="g1", verdict="met", evidence="e")]))
    record = _record("held_qa")
    record["steps"] = [*record["steps"][:-2], {**record["steps"][-2], "status": "HOLD"}]
    facts = flow_status_facts.status_facts(product, qa, record, level=None, step_timeout_s=10)
    (row,) = facts["qa_findings"]["rows"]
    assert row["seat"] == "inspector" and ("it is lost" in row["text"] if wrong else row["evidence"] == "no way in")
    assert facts["hold_reasons"] and "the title is cut" in facts["qa_findings"]["notes"] and facts["label"] is None
    assert facts["qa_findings"]["inspections"] == [{"status": said.status, "not_tried": said.not_tried}]
    (qa / qa_receipts.INSPECTION_FILE).write_text("{}", encoding="utf-8")
    assert qa_receipts.INSPECTION_FILE in flow_status_facts.status_facts(product, qa, record, level=None, step_timeout_s=10)["unreadable"]


@pytest.mark.parametrize("outcome, not_proven", [
    ("running", ["the mail was not tried"]), ("store_green", "the mail was not tried"), ("store_green", [""]), ("store_green", [3]),
])
def test_only_a_finished_product_goes_out_with_lines_nobody_has_shown(outcome, not_proven):
    with pytest.raises(flow_run.FlowRunInvalid, match="not_proven"):
        flow_run.flow_run_record("b1", outcome, [], not_proven)


@pytest.mark.parametrize("build_id, outcome, why", [("b1", "nearly", "outcome"), ("", "running", "build_id"), (7, "running", "build_id")])
def test_a_record_of_a_run_says_what_ended_and_whose_it_is(build_id, outcome, why):
    with pytest.raises(flow_run.FlowRunInvalid, match=why):
        flow_run.flow_run_record(build_id, outcome, [])

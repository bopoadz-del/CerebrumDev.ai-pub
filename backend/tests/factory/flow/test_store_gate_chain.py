"""Step 9 chain: a real Store folder, step 3's real Collector, a product root
and a qa_root outside it, then ``run_store_gate`` and the files it writes."""

from __future__ import annotations

import json
import shutil

import pytest

import app.factory.flow.levels as levels
from app.factory.flow import qa_brief, qa_receipts
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.collector import collect
from app.factory.flow.store import MANIFEST, REGISTRY
from app.factory.flow.work_plan import BlockPlan, CapabilityPlan, Decision, PlannedFile, WorkPlan, write_plan
from app.factory.flow.store_gate import StoreGateError, dockerfile_command, run_store_gate

BUILD = "b" * 32
TESTING = [qa_brief.TestingItem(id="t1", covers=[qa_brief.Cover(unassigned=0)],
                                probe=qa_brief.CommandProbe(kind="command", argv=["x"], timeout_s=5),
                                expect=qa_brief.Expect(exit_code=0))]
GRADING = [qa_brief.GradingItem(id="g1", covers=[qa_brief.Cover(unassigned=0)], criterion="c", evidence="e")]
FP = qa_brief.fingerprint(TESTING, GRADING)
LEVELS = levels.level_ids()
STORE_KEYS = {"id": None, "inputs": [], "outputs": [], "acceptance": ["x"], "digests": {}, "signature": "s"}
ARGV = ["serve", "--port", "8000"]


def _order(level_id, block_ids):
    blocks = [OrderBlock(block_id=b, usage="whole", suggestion="use it") for b in block_ids]
    return ArchitectOrder(level=level_id, product_name="Neutral", capabilities=[
        OrderCapability(id="c1", description="d", requirements=["r"], origin="user", blocks=blocks)])


def _store(tmp, ids):
    root = tmp / "store"
    for bid in ids:
        folder = root / REGISTRY / bid
        folder.mkdir(parents=True)
        (folder / MANIFEST).write_text(json.dumps({**STORE_KEYS, "id": bid}), encoding="utf-8")
        (folder / "block.py").write_text(f"VALUE = '{bid}'\n", encoding="utf-8")
    return root


def _scratch(product, name, drop=None):
    data = {"id": name, "inputs": [{"name": "a"}], "outputs": [{"name": "b"}], "acceptance": ["does a thing"]}
    data.pop(drop, None)
    folder = product / "scratch_blocks" / name
    folder.mkdir(parents=True)
    (folder / "block.json").write_text(json.dumps(data), encoding="utf-8")


def _qa(qa_root, *, split=False, tester="PASS", grader="PASS", unlisted=False, build=BUILD, boot=True, dockerfile=None, argv=ARGV):
    qa_root.mkdir(parents=True, exist_ok=True)
    brief = qa_brief.QaBrief(schema="qa_brief.v1", build_id=BUILD, level="x", seed="s", approved_plan_sha256="p",
                             fingerprint=FP, testing=TESTING, grading=GRADING)
    (qa_root / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")
    failed = "gX" if unlisted else "g1"
    ok = tester == "PASS"
    qa_receipts.write_tester_receipt(qa_root, qa_receipts.TesterReceipt(
        build_id=build, fingerprint=FP, status=tester, reason="" if ok else "a probe missed",
        results=[qa_receipts.ProbeResult(item_id="t1", ran=True, observation="seen", unmet=[] if ok else ["status"])]))
    good = grader == "PASS"
    qa_receipts.write_grader_receipt(qa_root, qa_receipts.GraderReceipt(
        build_id=BUILD if split else build, fingerprint=FP, level="x", status=grader, reason="" if good else "an item missed",
        verdicts=[qa_receipts.ItemVerdict(item_id=failed, verdict="met" if good else "not_met",
                                          evidence="seen" if good else "")]))
    qa_receipts.write_boot_receipt(qa_root, qa_receipts.BootReceipt(
        build_id=BUILD, booted=boot, start_argv=argv, dockerfile_sha256=dockerfile, health="/h", output_tail=""))


def _plan(product, order, fetched, built, left_out):
    """Step 4's real writer: fetched blocks used whole, ``built`` built new
    (their block.json is in the manifest), ``left_out`` decided not_used."""
    manifest = [f"scratch_blocks/{n}/block.json" for n in built] + ["app.py"]
    plan = WorkPlan(
        files=[PlannedFile(path=p, purpose="x") for p in manifest],
        capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="build it")],
        blocks=[*(BlockPlan(block_id=b, decision=Decision.use_whole, how="use") for b in fetched),
                *(BlockPlan(block_id=b, decision=Decision.build_new, how="build") for b in built),
                *(BlockPlan(block_id=b, decision=Decision.not_used, how="skip") for b in left_out)])
    write_plan(product, plan, order)


def _product(tmp, level_id, *, store, fetched=("blk_a",), scratch=("made_x",), dockerfile=True, left_out=()):
    product = tmp / "product"
    order = _order(level_id, list(fetched) + list(scratch) + list(left_out))
    write_order(product, order)
    collect(order, store, product)
    _plan(product, order, fetched, scratch, left_out)
    for name in scratch:
        _scratch(product, name)
    text = f'FROM scratch\nCMD {json.dumps(ARGV)}\n'
    if dockerfile:
        (product / "Dockerfile").write_bytes(text.encode())
    return product, text


def _sha(text):
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


def _green_env(tmp, level_id, **qa):
    store = _store(tmp, ["blk_a", "blk_b"])
    product, text = _product(tmp, level_id, store=store)
    _qa(tmp / "qa", dockerfile=_sha(text), **qa)
    return product, tmp / "qa", store


def _states(outcome):
    return {c.check: c for c in outcome.checks}


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_fully_good_build_is_green_or_names_the_environment_item_it_cannot_check(tmp_path, level_id):
    product, qa, store = _green_env(tmp_path, level_id)
    outcome = run_store_gate(product, qa, store)
    states = _states(outcome)
    assert [states[c].state for c in ("qa_receipts", "block_certificate", "store_recommendations")] == ["passed"] * 3
    on_disk = json.loads((product / "docs" / "STORE_GATE.json").read_text())
    assert on_disk["build_id"] == BUILD and on_disk["level"] == level_id
    pending = [i["id"] for i in levels.environment_items(level_id) if i["id"] != "docker_boot"]
    assert on_disk["status"] == outcome.status
    assert [(c["check"], c["state"]) for c in on_disk["checks"]] == [
        ("qa_receipts", "passed"), ("block_certificate", "passed"), ("store_recommendations", "passed"),
        ("environment", states["environment"].state)]
    assert on_disk["checks"][0] == {"check": "qa_receipts", "state": "passed", "reasons": [], "advisory": []}
    if pending:
        assert outcome.status == "NOT_READY" and states["environment"].reasons == [
            f"environment item {i} has no checker in the dock yet" for i in pending]
    else:
        assert outcome.status == "STORE_GREEN" and states["environment"].reasons == []
    recs = json.loads((product / "docs" / "STORE_RECOMMENDATIONS.json").read_text())
    assert [b["block_id"] for b in recs["blocks"]] == ["made_x"] and len(recs["blocks"][0]["receipts"]) == 2
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    assert cert["fetched"][0]["identical"] is True and cert["fetched"][0]["pristine_sha256"]


@pytest.mark.parametrize("kind", ["tester", "grader"])
def test_a_failed_listed_item_blocks_and_writes_no_recommendations(tmp_path, kind):
    product, qa, store = _green_env(tmp_path, LEVELS[0], **{kind: "FAIL"})
    states = _states(run_store_gate(product, qa, store))
    assert states["qa_receipts"].state == "failed"
    assert any(kind in r for r in states["qa_receipts"].reasons)
    assert not (product / "docs" / "STORE_RECOMMENDATIONS.json").exists()


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_failure_the_brief_never_listed_is_advisory_only(tmp_path, level_id):
    product, qa, store = _green_env(tmp_path, level_id, grader="FAIL", unlisted=True)
    res = _states(run_store_gate(product, qa, store))["qa_receipts"]
    assert res.state == "passed" and res.advisory == ["grader failed gX, which the QA brief never listed"]


@pytest.mark.parametrize("build", ["c" * 32, "d" * 32])
def test_a_receipt_from_another_build_is_refused(tmp_path, build):
    product, qa, store = _green_env(tmp_path, LEVELS[0], build=build)
    res = _states(run_store_gate(product, qa, store))["qa_receipts"]
    assert res.state == "failed" and f"is for build {build}" in res.reasons[0]


@pytest.mark.parametrize("change", ["edit", "extra", "remove"])
def test_a_fetched_block_that_differs_from_the_store_is_refused(tmp_path, change):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    folder = product / "vendor" / "blocks" / "blk_a"
    if change == "edit":
        (folder / "block.py").write_text("VALUE = 'changed'\n", encoding="utf-8")
    elif change == "extra":
        (folder / "adapter.py").write_text("x = 1\n", encoding="utf-8")
    else:
        shutil.rmtree(folder)
    res = _states(run_store_gate(product, qa, store))["block_certificate"]
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    assert res.state == "failed" and cert["fetched"][0]["identical"] is False and cert["fetched"][0]["differs"]
    assert {"edit": "block.py: changed", "extra": "adapter.py: extra"}.get(change, "folder missing") in cert["fetched"][0]["differs"][0]


@pytest.mark.parametrize("drop", ["acceptance", "inputs"])
def test_a_scratch_block_without_the_stores_form_is_refused_and_not_recommended(tmp_path, drop):
    store = _store(tmp_path, ["blk_a"])
    product, text = _product(tmp_path, LEVELS[0], store=store, scratch=("made_y",))
    (product / "scratch_blocks" / "made_y" / "block.json").unlink()
    _scratch_replace(product, "made_y", drop)
    _qa(tmp_path / "qa", dockerfile=_sha(text))
    states = _states(run_store_gate(product, tmp_path / "qa", store))
    assert states["block_certificate"].state == "failed" and drop in states["block_certificate"].reasons[0]
    assert json.loads((product / "docs" / "STORE_RECOMMENDATIONS.json").read_text())["blocks"] == []


def _scratch_replace(product, name, drop):
    (product / "scratch_blocks" / name).rmdir()
    _scratch(product, name, drop=drop)


@pytest.mark.parametrize("left_out", [("made_y",), ("made_y", "made_z")])
def test_a_scratch_block_the_plan_leaves_out_needs_no_block_json_and_a_built_one_still_does(tmp_path, left_out):
    store = _store(tmp_path, ["blk_a"])
    product, text = _product(tmp_path, LEVELS[0], store=store, scratch=("made_x",), left_out=left_out)
    _qa(tmp_path / "qa", dockerfile=_sha(text))
    res = _states(run_store_gate(product, tmp_path / "qa", store))["block_certificate"]
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    assert res.state == "passed" and [e["block_id"] for e in cert["scratch"]] == ["made_x"]
    (product / "scratch_blocks" / "made_x" / "block.json").unlink()
    res = _states(run_store_gate(product, tmp_path / "qa", store))["block_certificate"]
    assert res.state == "failed" and "made_x" in res.reasons[0]


def test_an_unreadable_work_plan_raises_with_the_reason(tmp_path):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    (product / "docs" / "WORK_PLAN.json").write_text("{nope")
    with pytest.raises(StoreGateError) as err:
        run_store_gate(product, qa, store)
    assert "work plan" in str(err.value)


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_an_unwritable_recommendations_target_never_blocks(tmp_path, level_id):
    product, qa, store = _green_env(tmp_path, level_id)
    (product / "docs" / "STORE_RECOMMENDATIONS.json").mkdir()
    res = _states(run_store_gate(product, qa, store))["store_recommendations"]
    assert res.state == "passed" and "was not written" in res.advisory[0]


@pytest.mark.parametrize("case", ["not_booted", "other_dockerfile", "other_argv", "no_dockerfile"])
def test_boot_fact_failures_name_the_reason(tmp_path, case):
    store = _store(tmp_path, ["blk_a"])
    product, text = _product(tmp_path, LEVELS[0], store=store, scratch=(), dockerfile=case != "no_dockerfile")
    kw = {"not_booted": {"boot": False}, "other_argv": {"argv": ["other"]}}.get(case, {})
    _qa(tmp_path / "qa", dockerfile=_sha("changed" if case == "other_dockerfile" else text), **kw)
    res = _states(run_store_gate(product, tmp_path / "qa", store))["environment"]
    expected = {"not_booted": "booted: true", "other_dockerfile": "dockerfile_sha256",
                "other_argv": "is not the Dockerfile's command", "no_dockerfile": "no Dockerfile"}[case]
    assert res.state == "failed" and any(expected in r for r in res.reasons)


@pytest.mark.parametrize("text,expected", [
    ('CMD ["a", "b"]\n', ["a", "b"]),
    ('ENTRYPOINT ["x"]\nCMD ["y"]\n', ["x", "y"]),
    ("CMD run it\n", None),
    ("FROM scratch\n", None),
    ('cmd\t["q"]\n', ["q"]),
    ('  ENTRYPOINT ["p"]\n  CMD ["r", "s"]\n', ["p", "r", "s"]),
    ('CMDX ["z"]\n', None),
    ('RUN echo CMD ["z"]\n', None),
    ('CMD ["a"]\nCMD ["b"]\n', ["b"]),
])
def test_dockerfile_command_reads_the_exec_form_only(text, expected):
    assert dockerfile_command(text) == expected


@pytest.mark.parametrize("what", ["collection", "store_block"])
def test_unreadable_inputs_raise_with_the_reason(tmp_path, what):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    if what == "collection":
        (product / "docs" / "BLOCKS_COLLECTED.json").write_text("{not json")
    else:
        shutil.rmtree(store / "registry_gone", ignore_errors=True)
        data = json.loads((product / "docs" / "BLOCKS_COLLECTED.json").read_text())
        data["pulled"]["ghost"] = {"sha256": "0"}
        (product / "docs" / "BLOCKS_COLLECTED.json").write_text(json.dumps(data))
    with pytest.raises(StoreGateError) as err:
        run_store_gate(product, qa, store)
    assert ("cannot be read" if what == "collection" else "ghost") in str(err.value)


@pytest.mark.parametrize("shape", [[], {"from_scratch": []}, {"pulled": []}])
def test_a_collected_list_of_the_wrong_shape_raises(tmp_path, shape):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    (product / "docs" / "BLOCKS_COLLECTED.json").write_text(json.dumps(shape))
    with pytest.raises(StoreGateError) as err:
        run_store_gate(product, qa, store)
    assert "has no pulled" in str(err.value)


@pytest.mark.parametrize("breakage,expected", [
    ("missing", "scratch_blocks/made_x/block.json"),
    ("garbled", "block.json cannot be read"),
    ("list", "block.json is not a JSON object"),
])
def test_a_scratch_block_file_that_is_missing_or_unreadable_is_named(tmp_path, breakage, expected):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    target = product / "scratch_blocks" / "made_x" / "block.json"
    if breakage == "missing":
        target.unlink()
    else:
        target.write_text("{oops" if breakage == "garbled" else "[]")
    res = _states(run_store_gate(product, qa, store))["block_certificate"]
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    assert res.state == "failed" and cert["scratch"][0]["form_ok"] is False
    assert expected in cert["scratch"][0]["missing"][0]


@pytest.mark.parametrize("missing", ["TESTER_RECEIPT.json", "GRADER_RECEIPT.json"])
def test_an_absent_receipt_fails_check_one_with_the_cause_not_a_crash(tmp_path, missing):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    (qa / missing).unlink()
    res = _states(run_store_gate(product, qa, store))["qa_receipts"]
    assert res.state == "failed" and missing in res.reasons[0]


@pytest.mark.parametrize("other", ["c" * 32, "e" * 32])
def test_receipts_for_two_different_builds_fail_check_one_with_the_cause(tmp_path, other):
    store = _store(tmp_path, ["blk_a", "blk_b"])
    product, text = _product(tmp_path, LEVELS[0], store=store)
    _qa(tmp_path / "qa", dockerfile=_sha(text), build=other, split=True)
    res = _states(run_store_gate(product, tmp_path / "qa", store))["qa_receipts"]
    assert res.state == "failed" and "not for the same build" in res.reasons[0]

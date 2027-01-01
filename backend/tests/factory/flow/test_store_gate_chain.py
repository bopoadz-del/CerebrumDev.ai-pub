"""Step 9 chain: a real Store folder, step 3's real Collector, a product root
and a qa_root outside it, then ``run_store_gate`` and the files it writes."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest

import app.factory.flow.levels as levels
from app.factory.flow import qa_brief, qa_gen, qa_receipts
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.build_receipt import make_receipt, write_receipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow.collector import collect
from app.factory.flow.store import MANIFEST, REGISTRY
from app.factory.flow.work_plan import BlockPlan, CapabilityPlan, Decision, PlannedFile, WorkPlan, write_plan
from app.factory.flow.store_gate import StoreGateError, dockerfile_command, run_store_gate
from tests.factory.flow.store_certificates import certify

BUILD = "b" * 32
# The Testing List is now the code-generated pytest module; the Store gate reads
# only its coverage manifest (the "listed" test ids) and the Tester receipt. A
# minimal sealed module + manifest listing one test (``t1``, the id the Tester
# receipt below carries) stands in for a real generated module here.
TESTING_MODULE = "def test_t1():\n    pass\n"
TESTING_MANIFEST = [{"id": "t1", "covers": [{"unassigned": 0}]}]
TESTING_SHA = qa_gen.generated_fingerprint(TESTING_MODULE, TESTING_MANIFEST)
GRADING = [qa_brief.GradingItem(id="g1", covers=[qa_brief.Cover(unassigned=0)], criterion="c", evidence="e")]


def _seal_tests(qa_root):
    """Seal the generated Testing List files the Store gate reads: the module and
    its coverage manifest (``{"tests": [...]}``)."""
    (qa_root / qa_gen.QA_TESTING_MODULE_NAME).write_text(TESTING_MODULE, encoding="utf-8")
    (qa_root / qa_gen.QA_TESTING_MANIFEST_NAME).write_text(
        json.dumps({"tests": TESTING_MANIFEST}, indent=2) + "\n", encoding="utf-8")
LEVELS = levels.level_ids()
STORE_KEYS = {"id": None, "inputs": [], "outputs": [], "acceptance": ["x"], "signature": "s"}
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
        body = f"VALUE = '{bid}'\n"
        manifest = {**STORE_KEYS, "id": bid, "digests": {MANIFEST: "0" * 64, "block.py": hashlib.sha256(body.encode("utf-8")).hexdigest()}}
        (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        certify(folder)
        (folder / "block.py").write_text(body, encoding="utf-8")
    return root


def _scratch(product, name, drop=None):
    data = {"id": name, "inputs": [{"name": "a"}], "outputs": [{"name": "b"}], "acceptance": ["does a thing"]}
    data.pop(drop, None)
    folder = product / "scratch_blocks" / name
    folder.mkdir(parents=True)
    (folder / "block.json").write_text(json.dumps(data), encoding="utf-8")


def _qa(qa_root, *, env=(), env_unmet=(), split=False, tester="PASS", grader="PASS", unlisted=False, build=BUILD, boot=True, dockerfile=None, argv=ARGV):
    qa_root.mkdir(parents=True, exist_ok=True)
    extra = [qa_brief.GradingItem(id=f"g_{i}", covers=[qa_brief.Cover(environment=i)], criterion="c", evidence="e")
             for i in env]
    grading = [*GRADING, *extra]
    fp = qa_brief.fingerprint(grading, [], TESTING_SHA)
    brief = qa_brief.QaBrief(schema="qa_brief.v1", build_id=BUILD, level="x", seed="s", approved_plan_sha256="p",
                             testing_sha256=TESTING_SHA, fingerprint=fp, grading=grading)
    (qa_root / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")
    _seal_tests(qa_root)
    failed = "gX" if unlisted else "g1"
    ok = tester == "PASS"
    qa_receipts.write_tester_receipt(qa_root, qa_receipts.TesterReceipt(
        build_id=build, fingerprint=fp, status=tester, reason="" if ok else "a probe missed",
        results=[qa_receipts.ProbeResult(item_id="t1", ran=True, observation="seen", unmet=[] if ok else ["status"])]))
    good = grader == "PASS"
    qa_receipts.write_grader_receipt(qa_root, qa_receipts.GraderReceipt(
        build_id=BUILD if split else build, fingerprint=fp, level="x", status=grader if not env_unmet else "FAIL", reason="" if good and not env_unmet else "an item missed",
        verdicts=[qa_receipts.ItemVerdict(item_id=failed, verdict="met" if good else "not_met",
                                          evidence="seen" if good else ""),
                  *(qa_receipts.ItemVerdict(item_id=f"g_{i}", verdict="not_met" if i in env_unmet else "met",
                                            evidence="" if i in env_unmet else "seen") for i in env)]))
    qa_receipts.write_boot_receipt(qa_root, qa_receipts.BootReceipt(
        build_id=BUILD, booted=boot, host=qa_receipts.PLAIN_PROCESS, start_argv=argv, dockerfile_sha256=dockerfile, health="/h", output_tail=""))


def _plan(product, order, fetched, built, left_out, extra=()):
    """Step 4's real writer: fetched blocks used whole, ``built`` built new
    (their block.json is in the manifest), ``left_out`` decided not_used."""
    manifest = [f"scratch_blocks/{n}/block.json" for n in built] + ["app.py", *extra]
    plan = WorkPlan(
        files=[PlannedFile(path=p, purpose="x") for p in manifest],
        capabilities=[CapabilityPlan(capability_id="c1", files=["app.py"], approach="build it")],
        blocks=[*(BlockPlan(block_id=b, decision=Decision.use_whole, how="use") for b in fetched),
                *(BlockPlan(block_id=b, decision=Decision.build_new, how="build") for b in built),
                *(BlockPlan(block_id=b, decision=Decision.not_used, how="skip") for b in left_out)])
    write_plan(product, plan, order)


def _product(tmp, level_id, *, store, fetched=("blk_a",), scratch=("made_x",), dockerfile=True, left_out=(), extra=()):
    product = tmp / "product"
    order = _order(level_id, list(fetched) + list(scratch) + list(left_out))
    write_order(product, order)
    collect(order, store, product)
    _plan(product, order, fetched, scratch, left_out, extra)
    (product / "docs" / "BUILD_BRIEF.md").write_text("brief", encoding="utf-8")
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


def _declared_ids(level_id):
    """The level's environment items the Writer declares: those with no proof."""
    return [i["id"] for i in levels.environment_items(level_id) if "proof" not in i]


def _env_files(ids):
    return {i: [f"env/{i}.txt"] for i in ids}


def _write_env(product, ids, paths=None):
    """Write the declared files and step 7's real receipt that names them."""
    declared = paths or _env_files(ids)
    for rels in declared.values():
        for rel in rels:
            (product / rel).parent.mkdir(parents=True, exist_ok=True)
            (product / rel).write_text("x\n", encoding="utf-8")
    selftest = SelfTestResult(argv=["t"], exit_code=0, timed_out=False, output_tail="", seconds=0.1)
    receipt = make_receipt(product, build_id=BUILD, round=1, selftest=selftest,
                           start={"argv": ARGV, "port": 8000, "health": "/h"},
                           environment=[{"id": i, "paths": p} for i, p in declared.items()])
    write_receipt(product, receipt)


def _env_build(tmp, level_id, **qa):
    """A build whose declared environment items are present and judged."""
    ids = _declared_ids(level_id)
    store = _store(tmp, ["blk_a", "blk_b"])
    product, text = _product(tmp, level_id, store=store, extra=[p for ps in _env_files(ids).values() for p in ps])
    _write_env(product, ids)
    _qa(tmp / "qa", dockerfile=_sha(text), env=ids, **qa)
    return product, tmp / "qa", store, ids


def _environment(product, qa, store):
    return _states(run_store_gate(product, qa, store))["environment"]


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_fully_good_build_is_store_green_at_every_level(tmp_path, level_id):
    product, qa, store, ids = _env_build(tmp_path, level_id)
    outcome = run_store_gate(product, qa, store)
    states = _states(outcome)
    on_disk = json.loads((product / "docs" / "STORE_GATE.json").read_text())
    assert outcome.status == "STORE_GREEN" and on_disk["status"] == "STORE_GREEN"
    assert on_disk["build_id"] == BUILD and on_disk["level"] == level_id
    assert [(c["check"], c["state"]) for c in on_disk["checks"]] == [
        ("qa_receipts", "passed"), ("block_certificate", "passed"), ("store_recommendations", "passed"),
        ("environment", "passed")]
    assert on_disk["checks"][0] == {"check": "qa_receipts", "state": "passed", "reasons": [], "advisory": []}
    assert states["environment"].reasons == []
    recs = json.loads((product / "docs" / "STORE_RECOMMENDATIONS.json").read_text())
    assert [b["block_id"] for b in recs["blocks"]] == ["made_x"] and len(recs["blocks"][0]["receipts"]) == 2
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    assert cert["fetched"][0]["identical"] is True and cert["fetched"][0]["pristine_sha256"]


@pytest.fixture
def pilot():
    return next(level_id for level_id in LEVELS if len(_declared_ids(level_id)) == 2)


@pytest.mark.parametrize("which", [0, 1])
def test_a_declared_file_that_is_gone_is_named(tmp_path, pilot, which):
    product, qa, store, ids = _env_build(tmp_path, pilot)
    (product / "env" / f"{ids[which]}.txt").unlink()
    res = _environment(product, qa, store)
    assert res.state == "failed"
    assert res.reasons == [f"{ids[which]}: env/{ids[which]}.txt is not on disk"]


@pytest.mark.parametrize("empty", [0, 1])
def test_an_item_declared_with_no_path_is_named(tmp_path, pilot, empty):
    ids = _declared_ids(pilot)
    store = _store(tmp_path, ["blk_a", "blk_b"])
    product, text = _product(tmp_path, pilot, store=store, extra=[f"env/{i}.txt" for i in ids])
    _write_env(product, ids, {i: [] if n == empty else [f"env/{i}.txt"] for n, i in enumerate(ids)})
    _qa(tmp_path / "qa", dockerfile=_sha(text), env=ids)
    res = _environment(product, tmp_path / "qa", store)
    assert res.reasons == [f"{ids[empty]}: declares no path"]


@pytest.mark.parametrize("planned", [0, 1])
def test_a_declared_file_outside_the_manifest_is_named(tmp_path, pilot, planned):
    ids = _declared_ids(pilot)
    store = _store(tmp_path, ["blk_a", "blk_b"])
    product, text = _product(tmp_path, pilot, store=store, extra=[f"env/{ids[planned]}.txt"])
    _write_env(product, ids)
    _qa(tmp_path / "qa", dockerfile=_sha(text), env=ids)
    res = _environment(product, tmp_path / "qa", store)
    left = ids[1 - planned]
    assert res.reasons == [f"{left}: env/{left}.txt is not in the work plan's file manifest"]


@pytest.mark.parametrize("declared", [0, 1])
def test_an_item_the_receipt_does_not_declare_is_named(tmp_path, pilot, declared):
    ids = _declared_ids(pilot)
    store = _store(tmp_path, ["blk_a", "blk_b"])
    product, text = _product(tmp_path, pilot, store=store, extra=[f"env/{ids[declared]}.txt"])
    _write_env(product, [ids[declared]])
    _qa(tmp_path / "qa", dockerfile=_sha(text), env=ids)
    res = _environment(product, tmp_path / "qa", store)
    other = ids[1 - declared]
    assert res.state == "failed"
    assert res.reasons == [f"{other}: the build receipt declares it 0 times, it needs exactly one entry"]


@pytest.mark.parametrize("which", [0, 1])
def test_a_covering_item_the_grader_did_not_meet_is_named(tmp_path, pilot, which):
    ids = _declared_ids(pilot)
    store = _store(tmp_path, ["blk_a", "blk_b"])
    product, text = _product(tmp_path, pilot, store=store, extra=[p for ps in _env_files(ids).values() for p in ps])
    _write_env(product, ids)
    _qa(tmp_path / "qa", dockerfile=_sha(text), env=ids, env_unmet=[ids[which]])
    res = _environment(product, tmp_path / "qa", store)
    assert res.state == "failed"
    assert res.reasons == [f"{ids[which]}: grading item g_{ids[which]} covering environment:{ids[which]} is not_met, not met"]


@pytest.mark.parametrize("covered", [0, 1])
def test_an_item_no_grading_item_covers_is_named(tmp_path, pilot, covered):
    ids = _declared_ids(pilot)
    store = _store(tmp_path, ["blk_a", "blk_b"])
    product, text = _product(tmp_path, pilot, store=store, extra=[p for ps in _env_files(ids).values() for p in ps])
    _write_env(product, ids)
    _qa(tmp_path / "qa", dockerfile=_sha(text), env=[ids[covered]])
    res = _environment(product, tmp_path / "qa", store)
    other = ids[1 - covered]
    assert res.reasons == [f"{other}: no grading item covers environment:{other}"]


@pytest.mark.parametrize("damage", ["missing", "not_json"])
def test_an_unreadable_build_receipt_names_the_cause_for_every_declared_item(tmp_path, pilot, damage):
    product, qa, store, ids = _env_build(tmp_path, pilot)
    path = product / "docs" / "BUILD_RECEIPT.json"
    path.unlink() if damage == "missing" else path.write_text("{", encoding="utf-8")
    res = _environment(product, qa, store)
    assert res.state == "failed" and len(res.reasons) == 2
    assert all(r.startswith(f"{i}: its facts cannot be read") for r, i in zip(res.reasons, ids))


@pytest.mark.parametrize("damage", ["build_receipt", "work_plan"])
def test_a_level_with_no_declared_item_reads_neither_the_receipt_nor_the_plan(tmp_path, damage):
    product, qa, store, ids = _env_build(tmp_path, LEVELS[0])
    assert ids == []
    (product / "docs" / ("BUILD_RECEIPT.json" if damage == "build_receipt" else "WORK_PLAN.md")).unlink(missing_ok=True)
    assert _environment(product, qa, store).state == "passed"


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
def test_a_scratch_block_without_the_stores_form_is_a_note_and_not_recommended(tmp_path, drop):
    store = _store(tmp_path, ["blk_a"])
    product, text = _product(tmp_path, LEVELS[0], store=store, scratch=("made_y",))
    (product / "scratch_blocks" / "made_y" / "block.json").unlink()
    _scratch_replace(product, "made_y", drop)
    _qa(tmp_path / "qa", dockerfile=_sha(text))
    states = _states(run_store_gate(product, tmp_path / "qa", store))
    assert states["block_certificate"].state == "passed" and drop in states["block_certificate"].advisory[0]
    assert json.loads((product / "docs" / "STORE_RECOMMENDATIONS.json").read_text())["blocks"] == []


def _scratch_replace(product, name, drop):
    (product / "scratch_blocks" / name).rmdir()
    _scratch(product, name, drop=drop)


@pytest.mark.parametrize("left_out", [("made_y",), ("made_y", "made_z")])
def test_a_scratch_block_the_plan_leaves_out_needs_no_block_json_and_a_built_ones_lack_is_told(tmp_path, left_out):
    store = _store(tmp_path, ["blk_a"])
    product, text = _product(tmp_path, LEVELS[0], store=store, scratch=("made_x",), left_out=left_out)
    _qa(tmp_path / "qa", dockerfile=_sha(text))
    res = _states(run_store_gate(product, tmp_path / "qa", store))["block_certificate"]
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    assert res.state == "passed" and [e["block_id"] for e in cert["scratch"]] == ["made_x"]
    (product / "scratch_blocks" / "made_x" / "block.json").unlink()
    res = _states(run_store_gate(product, tmp_path / "qa", store))["block_certificate"]
    assert res.state == "passed" and "made_x" in res.advisory[0]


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
    ('CMD ["a"]\nHEALTHCHECK --interval=30s \\\n  CMD curl -f http://localhost/health\n', ["a"]),
    ('CMD ["a", \\\n  # the port\n\n  "b"]\n', ["a", "b"]),
    ('RUN x \\\n  y\nENTRYPOINT ["a"] \\', ["a"]),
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
    ("a_folder", "scratch_blocks/made_x/block.json"),
    ("garbled", "block.json cannot be read"),
    ("list", "block.json is not a JSON object"),
])
def test_a_scratch_block_file_that_is_missing_or_unreadable_is_named(tmp_path, breakage, expected):
    product, qa, store = _green_env(tmp_path, LEVELS[0])
    target = product / "scratch_blocks" / "made_x" / "block.json"
    if breakage == "missing":
        target.unlink()
    elif breakage == "a_folder":
        target.unlink()
        target.mkdir()
    else:
        target.write_text("{oops" if breakage == "garbled" else "[]")
    res = _states(run_store_gate(product, qa, store))["block_certificate"]
    cert = json.loads((product / "docs" / "BLOCK_CERTIFICATE.json").read_text())
    # The product runs without it: the owner's rule of 24 December makes it a note, never a stop.
    assert res.state == "passed" and res.reasons == [] and cert["scratch"][0]["form_ok"] is False
    assert any("to fix later" in note and expected in note for note in res.advisory)
    assert expected in cert["scratch"][0]["missing"][0]
    if breakage in ("missing", "a_folder"):  # the path itself, not a read error that happens to quote it
        assert cert["scratch"][0]["missing"] == [expected]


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

"""Run memory stores validated findings and reads bounded, current context."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.factory.build.run_memory as memory
from app.factory.build.product_grader import grade_record, layer2
from tests.factory.test_a_grader import smoke_blueprint  # noqa: F401,F811

BPS = [
    {"product_id": "p_a", "capabilities": [{"id": "alpha_task", "description": "Handle alpha."}], "ui_modules": []},
    {"product_id": "p_b", "capabilities": [{"id": "beta-task", "description": "Handle beta."}], "ui_modules": []},
]


def _write_product(root: Path, bp, *, marker: str = "return {'value': payload}") -> None:
    for cap in bp["capabilities"]:
        cid = str(cap["id"])
        path = root / "app" / "actions" / f"{cid.replace('-', '_')}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"def handle(payload):\n    {marker}\n", encoding="utf-8")
    routes = "\n".join(
        f"@app.post('/v1/{str(c['id']).replace('-', '_')}')\ndef route_{i}(payload):\n    return payload\n"
        for i, c in enumerate(bp["capabilities"])
    )
    (root / "app" / "main.py").write_text("app = None\n" + routes, encoding="utf-8")


def _grade(bp, *, failing=()):
    questions = layer2.layer2_questions(bp)
    functions = []
    for cap in bp["capabilities"]:
        cid = str(cap["id"])
        failed = cid in failing
        functions.append({
            "capability_id": cid,
            "two_input_passed": not failed,
            "mutants_killed": [] if failed else ["field_dependence"],
            "mutants_survived": ["field_dependence"] if failed else [],
            "detail": "observed failure" if failed else "",
            "depends_on": [],
            "one_input_passed": False,
            "blocks_cannot_run": {},
            "probe": {"inputs": [{"private": 123}], "answers": [{"private": 456}]},
            "ok": not failed,
        })
    fn = {
        "ok": not failing,
        "functions": functions,
        "ungraded": [],
        "failing": list(failing),
        "graded": len(functions),
        "min_functions": 0,
    }
    ui = {"ok": True, "ran": True, "steps": [], "failing": []}
    grounding = questions[-1]["text"]
    l2 = {
        "ran": True,
        "verdicts": [{"question": grounding, "verdict": "PASS", "evidence": "quoted source"}],
        "open_fails": [],
        "unasked": [],
    }
    return grade_record.build_grade(product_id=str(bp["product_id"]), functions=fn, ui=ui, layer2=l2)


def _registry(root: Path, bp) -> memory.RunMemory:
    return memory.RunMemory(root, [str(c["id"]) for c in bp["capabilities"]], blueprint=bp)


@pytest.mark.parametrize("bp", BPS)
def test_record_grade_stores_verbatim_fields_without_probe_and_reopens_with_reset(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp, marker="return {'value': 1}")
    registry = _registry(tmp_path, bp)
    update = registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    assert update.written == 1
    stored = registry.read()[0]
    assert stored["finding"]["capability_id"] == cid
    assert stored["finding"]["detail"] == "observed failure"
    assert "probe" not in stored["finding"]
    assert stored["status"] == "open"
    assert stored["pointer"]["line_start"] == 1 and stored["pointer"]["line_end"] == 2
    first = registry.inject(registry.read(), capability_ids=[cid])
    assert first.held == 1 and "return {'value': 1}" in first.text

    # One observed pass closes the finding: there is no two-round rule.
    _write_product(tmp_path, bp, marker="return {'value': 2}")
    closed = registry.record_grade(_grade(bp), build_id="build-b", can_pass=True, pr="pr-b")
    once = registry.read()[0]
    assert closed.closed == 1 and once["status"] == "fixed"
    assert once["fix"]["pr"] == "pr-b"
    assert "return {'value': 2}" in registry.inject(registry.read(), capability_ids=[cid]).text

    _write_product(tmp_path, bp, marker="return {'value': 4}")
    reopened = registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-d", can_pass=True)
    current = registry.read()[0]
    assert reopened.reopened == 1
    assert current["status"] == "open"
    assert [h["status"] for h in current["history"]][-1] == "reopened"


@pytest.mark.parametrize("bp", BPS)
def test_a_grade_that_cannot_pass_does_not_close_anything(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    registry.record_grade(_grade(bp), build_id="build-b", can_pass=False)
    record = registry.read()[0]
    assert record["status"] == "open"
    _write_product(tmp_path, bp, marker="return {'value': 'changed'}")
    update = registry.record_grade(_grade(bp), build_id="build-d", can_pass=True)
    record = registry.read()[0]
    assert update.closed == 1 and record["status"] == "fixed"


@pytest.mark.parametrize("bp", BPS)
def test_phantom_file_refuses_the_whole_write(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    registry = _registry(tmp_path, bp)
    with pytest.raises(memory.MemoryWriteRefused, match="nonexistent file"):
        registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    assert not registry.path.exists()


@pytest.mark.parametrize("bp", BPS)
def test_phantom_symbol_refuses_the_whole_write(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    target = tmp_path / "app" / "actions" / f"{cid.replace('-', '_')}.py"
    target.write_text("def handler(payload):\n    return {'value': payload}\n", encoding="utf-8")
    registry = _registry(tmp_path, bp)
    with pytest.raises(memory.MemoryWriteRefused, match="exactly one existing symbol"):
        registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    assert not registry.path.exists()


@pytest.mark.parametrize("bp", BPS)
def test_changed_span_is_stale_counted_and_never_injected(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp, marker="return {'old': 1}")
    registry = _registry(tmp_path, bp)
    registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    _write_product(tmp_path, bp, marker="return {'new': 2}")
    records = registry.read()
    injection = registry.inject(records, capability_ids=[cid])
    assert records[0]["freshness"] == "stale"
    assert injection.held == 0 and injection.stale == 1
    assert "1 stale excluded" in injection.text
    assert "return {'new': 2}" not in injection.text and "return {'old': 1}" not in injection.text


@pytest.mark.parametrize("bp", BPS)
def test_schema_version_and_concurrent_revision_fail_closed(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    first = _registry(tmp_path, bp)
    second = _registry(tmp_path, bp)
    first.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    with pytest.raises(memory.ConcurrentMemoryWrite):
        second.record_grade(_grade(bp), build_id="build-b", can_pass=True)
    raw = json.loads(first.path.read_text(encoding="utf-8"))
    raw["records"][0]["schema_version"] += 1
    first.path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(memory.MemoryMigrationError):
        _registry(tmp_path, bp).read()


@pytest.mark.parametrize("bp", BPS)
def test_overturn_keeps_both_sides_and_requires_a_ruling(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    key = registry.read()[0]["finding_key"]
    with pytest.raises(memory.MemoryWriteRefused):
        registry.overturn(key, ruling_id="", build_id="build-b")
    registry.overturn(key, ruling_id="ruling-b", build_id="build-b")
    records = registry.read()
    assert records[0]["status"] == "overturned"
    assert [h["status"] for h in records[0]["history"]][:2] == ["raised", "overturned"]
    assert registry.overturned_keys(records) == frozenset({key})
    assert registry.inject(records, capability_ids=[cid], role="writer").held == 0
    assert registry.inject(records, capability_ids=[cid], role="grader").held == 1


@pytest.mark.parametrize("count", [2, 25])
def test_injection_is_relevant_and_hard_capped(count, tmp_path):
    bp = {
        "product_id": "many",
        "capabilities": [{"id": f"cap_{i}", "description": f"Capability {i}"} for i in range(count)],
        "ui_modules": [],
    }
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    failing = tuple(str(c["id"]) for c in bp["capabilities"])
    registry.record_grade(_grade(bp, failing=failing), build_id="build-a", can_pass=True)
    records = registry.read()
    injection = registry.inject(records, capability_ids=list(failing))
    assert injection.held <= memory.MAX_INJECTION_RECORDS
    assert len(injection.text.encode("utf-8")) <= memory.MAX_INJECTION_BYTES
    assert injection.held + injection.omitted == injection.relevant == count
    other = registry.inject(records, capability_ids=[failing[0]], rule_classes=["handler_error"])
    assert other.relevant == 1
    none = registry.inject(records, capability_ids=[failing[0]], rule_classes=["layer2_fail"])
    assert none.held == 0 and none.relevant == 0


@pytest.mark.parametrize("bp", BPS)
def test_blind_regrade_reports_disagreement_and_withholds_memory(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    calls = []

    def complete(messages):
        body = json.loads(messages[-1]["content"])
        informed = "run_memory" in body
        calls.append((body, informed))
        verdict = "FAIL" if informed and body["questions"][0].get("text", "").startswith("Does the product deliver") else "PASS"
        return json.dumps([{"id": q["id"], "verdict": verdict, "evidence": "quoted"} for q in body["questions"]])

    out = layer2.run_layer2(
        {"compiled_brief": "brief", "rendered_product": "product", "layer1": {"ok": True}},
        bp,
        complete,
        run_memory="RUN MEMORY -- one record",
        blind_regrade_capabilities=[cid],
    )
    evaluation = out["memory_evaluation"]
    assert evaluation["sampled"] == 1 and evaluation["compared"] == 1
    assert evaluation["disagreements"] == 1
    paired = [informed for body, informed in calls if body["questions"][0]["id"] == "q1"]
    assert paired == [True, False]


@pytest.mark.parametrize("bp", BPS)
def test_overturned_finding_is_removed_from_the_store_facing_grade(bp, tmp_path):
    from app.factory.build.grader import _without_overturned, _writer_finding_key

    cid = str(bp["capabilities"][0]["id"])
    grade = _grade(bp, failing=(cid,))
    cleaned = _without_overturned(grade, [_writer_finding_key("function", cid)])
    assert cleaned["certified"] is True
    assert cleaned["layer1"]["functions"]["failing"] == []
    assert cleaned["layer1"]["functions"]["functions"][0]["ok"] is False
    grade_record.write_grade_json(tmp_path, cleaned)
    assert grade_record.certification_refusal(tmp_path) is None


@pytest.mark.parametrize("bp", BPS)
def test_writer_and_architect_public_prompt_read_the_same_registry(bp, tmp_path):
    from app.factory.build.writer_prompt import render_writer_prompt

    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    writer_view = memory.prompt_memory(tmp_path, bp, role="writer")
    architect_view = memory.prompt_memory(tmp_path, bp, role="architect")
    object_view = memory.prompt_memory(
        tmp_path,
        SimpleNamespace(capabilities=[SimpleNamespace(**c) for c in bp["capabilities"]]),
        role="writer",
    )
    assert writer_view == architect_view == object_view
    assert "you hold 1 of 1" in writer_view and "def handle(payload):" in writer_view
    prompt = render_writer_prompt(type("Blueprint", (), bp)(), brief="build", run_memory=writer_view)
    assert writer_view in prompt


@pytest.mark.parametrize("bp", BPS)
def test_source_grade_schema_change_is_refused_before_it_can_close_a_finding(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    changed = _grade(bp)
    changed["schema"] = "product_grade.future"
    with pytest.raises(memory.MemoryMigrationError):
        registry.record_grade(changed, build_id="build-b", can_pass=True)
    assert registry.read()[0]["status"] == "open"
    raw = json.loads(registry.path.read_text(encoding="utf-8"))
    raw["records"][0]["grade_schema"] = "product_grade.future"
    registry.path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(memory.MemoryMigrationError):
        _registry(tmp_path, bp).read()


@pytest.mark.parametrize("bp", BPS)
def test_ui_route_reference_is_validated_and_recorded(bp, tmp_path):
    from app.factory.build.authority import capability_route

    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    route = capability_route(cid)
    grade = _grade(bp)
    row = {"name": f"route:{route}", "kind": "route", "target": route, "passed": False, "status": "completed"}
    grade["layer1"]["ui"].update({"ok": False, "steps": [row], "failing": [row["name"]]})
    registry = _registry(tmp_path, bp)
    update = registry.record_grade(grade, build_id="build-a", can_pass=True)
    assert update.written == 1
    record = registry.read()[0]
    assert record["finding"] == row and record["capability_id"] == cid
    bad = _grade(bp)
    bad_row = dict(row, name="route:/v1/absent", target="/v1/absent")
    bad["layer1"]["ui"].update({"ok": False, "steps": [bad_row], "failing": [bad_row["name"]]})
    with pytest.raises(memory.MemoryWriteRefused, match="nonexistent route"):
        _registry(tmp_path, bp).record_grade(bad, build_id="build-b", can_pass=True)


@pytest.mark.parametrize("source_value", [1, 2])
def test_role_runner_public_path_persists_memory_and_reports_the_read(smoke_blueprint, tmp_path, monkeypatch, source_value):  # noqa: F811
    from app.factory.build import grader
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind
    from app.factory.build.runner import RoleRunner
    from tests.factory.test_a_grader import _fake_pass, _fake_pass_harness

    bp = grader._as_mapping(smoke_blueprint)
    cid = str(bp["capabilities"][0]["id"])
    workspace = tmp_path / "build"
    _write_product(workspace, bp, marker=f"return {{'value': {source_value}}}")
    grade = _grade(bp, failing=(cid,))
    item = f"function grade FAIL: {cid} -- why: observed failure"
    key = grader._writer_finding_key("function", cid)
    verdict = grader.GraderVerdict(
        tier=grader.NOT_CERTIFIED,
        items=(item,),
        writer_items=(item,),
        writer_keys=(key,),
        grade=grade,
    )
    monkeypatch.delenv(grader.DISABLE_ENV, raising=False)
    monkeypatch.setattr(grader, "run_grader", lambda **kwargs: verdict)
    roles = _fake_pass_harness(monkeypatch)
    roles[BuildRole.WRITER] = _fake_pass
    runner = RoleRunner(
        smoke_blueprint,
        workspace,
        roles=roles,
        brief='{"ask": "Build the declared capabilities.", "documents": {"file_types": [], "uploads": false}}',
    )
    runner.run()
    records = _registry(workspace, bp).read()
    assert len(records) == 1 and records[0]["finding_key"] == key
    notes = [
        event for event in runner.ledger.events()
        if event.kind is EventKind.NOTE and (event.payload or {}).get("run_memory")
    ]
    assert notes and notes[-1].payload["run_memory"]["written"] == 1
    assert "blind_regrade" in notes[-1].payload["run_memory"]


@pytest.mark.parametrize("rel", ["../outside.py", "../../outside.py"])
def test_source_pointer_cannot_escape_the_repository(rel, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside.py").write_text("def handle(payload):\n    return payload\n", encoding="utf-8")
    with pytest.raises(memory.MemoryWriteRefused, match="outside the product repository"):
        memory._symbol_span(root, rel, "handle")


@pytest.mark.parametrize("bp", BPS)
def test_snapshot_reopens_the_exact_grade_and_bad_write_inputs_are_refused(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    grade = _grade(bp, failing=(cid,))
    registry.record_grade(grade, build_id="build-a", can_pass=True)
    record = registry.read()[0]
    snapshot_path = registry.path.parent / record["source"]["grade_file"]
    assert json.loads(snapshot_path.read_text(encoding="utf-8")) == grade
    for bad_grade, build_id, can_pass in ((None, "build-b", True), (grade, "", True), (grade, "build-b", "yes")):
        with pytest.raises(memory.MemoryWriteRefused):
            registry.record_grade(bad_grade, build_id=build_id, can_pass=can_pass)
    for bad_ruling in ("", " ", None):
        with pytest.raises(memory.MemoryWriteRefused):
            registry.overturn(record["finding_key"], ruling_id=bad_ruling, build_id="build-b")


@pytest.mark.parametrize("bp", BPS)
def test_capability_outside_the_blueprint_and_os_write_failure_are_refused(bp, tmp_path, monkeypatch):
    _write_product(tmp_path, bp)
    grade = _grade(bp)
    row = grade["layer1"]["functions"]["functions"][0]
    row.update({"capability_id": "not_declared", "ok": False, "detail": "observed"})
    grade["layer1"]["functions"].update({"ok": False, "failing": ["not_declared"]})
    with pytest.raises(memory.MemoryWriteRefused, match="outside the blueprint"):
        _registry(tmp_path, bp).record_grade(grade, build_id="build-a", can_pass=True)

    def fail_replace(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(memory.os, "replace", fail_replace)
    with pytest.raises(memory.MemoryError, match="could not be written"):
        _registry(tmp_path, bp)._write([])


@pytest.mark.parametrize("bp", BPS)
def test_review_finding_keeps_verbatim_verdict_evidence_and_code_pointer(bp, tmp_path):
    _write_product(tmp_path, bp)
    grade = _grade(bp)
    question = layer2.layer2_questions(bp)[0]["text"]
    verdict = {"question": question, "verdict": "FAIL", "evidence": "exact quoted product evidence"}
    grade["layer2"]["verdicts"].insert(0, verdict)
    grade["layer2"]["open_fails"] = [question]
    grade["certified"] = False
    registry = _registry(tmp_path, bp)
    registry.record_grade(grade, build_id="build-review", can_pass=True)
    record = registry.read()[0]
    assert record["finding"] == verdict
    assert record["rule"] == "layer2_fail"
    assert record["source"]["grade_file"].endswith(".json")
    text = registry.inject(registry.read(), capability_ids=[str(bp["capabilities"][0]["id"])]).text
    assert "exact quoted product evidence" in text and "def handle(payload):" in text


@pytest.mark.parametrize("bp", BPS)
def test_missing_source_snapshot_fails_the_read(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    _write_product(tmp_path, bp)
    registry = _registry(tmp_path, bp)
    registry.record_grade(_grade(bp, failing=(cid,)), build_id="build-a", can_pass=True)
    record = registry.read()[0]
    (registry.path.parent / record["source"]["grade_file"]).unlink()
    with pytest.raises(memory.MemoryMigrationError, match="not re-openable"):
        registry.read()


@pytest.mark.parametrize(("left", "right"), [({"a": 1}, {"a": 2}), ({"b": 1}, {"b": 2})])
def test_digest_changes_with_the_input(left, right):
    assert memory._digest(left) != memory._digest(right)


@pytest.mark.parametrize("outside", [False, True])
def test_safe_relative_refuses_root_and_escape(tmp_path, outside):
    root = tmp_path / "root"
    root.mkdir()
    path = tmp_path / "outside.py" if outside else root
    with pytest.raises(memory.MemoryWriteRefused):
        memory._safe_relative(path, root)


@pytest.mark.parametrize("kind", ["directory", "non_utf8"])
def test_read_source_refuses_unreadable_input(tmp_path, kind):
    path = tmp_path / "bad.py"
    if kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"\xff\xfe")
    with pytest.raises(memory.MemoryWriteRefused, match="unreadable"):
        memory._read_source(path)


@pytest.mark.parametrize("body", ["first\nsecond\n", "other\n"])
def test_file_span_round_trip_and_empty_or_missing_refusal(tmp_path, body):
    (tmp_path / "source.ts").write_text(body, encoding="utf-8")
    pointer = memory._file_span(tmp_path, "source.ts")
    assert memory._read_span(tmp_path, pointer) == body
    (tmp_path / "empty.ts").write_text("", encoding="utf-8")
    with pytest.raises(memory.MemoryWriteRefused, match="empty"):
        memory._file_span(tmp_path, "empty.ts")
    with pytest.raises(memory.MemoryWriteRefused, match="nonexistent"):
        memory._file_span(tmp_path, "missing.ts")


@pytest.mark.parametrize("name", ["absent_a.py", "absent_b.py"])
def test_read_span_names_a_missing_pointer_file(tmp_path, name):
    pointer = {"file": name, "line_start": 1, "line_end": 1, "span_sha256": "x"}
    with pytest.raises(memory.MemoryWriteRefused, match="pointer file is missing"):
        memory._read_span(tmp_path, pointer)


@pytest.mark.parametrize("route", ["/v1/a", "/v1/b"])
def test_route_pointer_requires_application_source(tmp_path, route):
    with pytest.raises(memory.MemoryWriteRefused, match="no application source"):
        memory._route_pointer(tmp_path, route)


@pytest.mark.parametrize("rel", ["app/actions/a.py", "app/actions/b.py"])
def test_workspace_fingerprint_ignores_a_file_missing_between_listing_and_read(tmp_path, monkeypatch, rel):
    from app.factory.build import runner

    monkeypatch.setattr(runner, "rework_seed_paths", lambda _root: [rel])
    monkeypatch.setattr(Path, "is_file", lambda _self: False)
    monkeypatch.setattr(Path, "read_bytes", lambda _self: b"must not be read")
    assert memory.workspace_fingerprint(tmp_path) == hashlib.sha256().hexdigest()


@pytest.mark.parametrize("bp", BPS)
def test_default_blueprint_is_derived_from_capability_ids(bp, tmp_path):
    cid = str(bp["capabilities"][0]["id"])
    registry = memory.RunMemory(tmp_path, [cid])
    assert registry.blueprint == {"capabilities": [{"id": cid}]}


@pytest.mark.parametrize("bp", BPS)
def test_registry_directory_is_an_unreadable_revision(bp, tmp_path):
    with pytest.raises(memory.MemoryError, match="unreadable"):
        memory.RunMemory(tmp_path, [str(bp["capabilities"][0]["id"])], path=tmp_path)


@pytest.mark.parametrize("raw", ["{", '{"schema":"other","records":[]}'])
def test_invalid_registry_json_and_root_schema_are_refused(tmp_path, raw):
    path = tmp_path / "memory.json"
    path.write_text(raw, encoding="utf-8")
    registry = memory.RunMemory(tmp_path, ["cap_a"], path=path)
    with pytest.raises(memory.MemoryMigrationError):
        registry.read()


@pytest.mark.parametrize("bp", BPS)
def test_snapshot_os_failure_is_named(bp, tmp_path, monkeypatch):
    registry = _registry(tmp_path, bp)

    def fail_replace(*_args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(memory.os, "replace", fail_replace)
    with pytest.raises(memory.MemoryError, match="snapshot could not be written"):
        registry._snapshot(_grade(bp))


@pytest.mark.parametrize("bp", BPS)
def test_empty_overturn_set_preserves_the_grade_object(bp):
    from app.factory.build.grader import _without_overturned

    grade = _grade(bp)
    assert _without_overturned(grade, []) is grade


@pytest.mark.parametrize("dispatched", [("INFRA",), ("FRONTEND", "INFRA")])
def test_writer_memory_survives_specialist_scope_rendering(dispatched):
    from app.factory.build.writer_prompt import SPECIALISTS_HEAD, render_writer_prompt

    bp = type("Blueprint", (), BPS[0])()
    marker = "RUN MEMORY -- bounded source context"
    prompt = render_writer_prompt(bp, run_memory=marker, dispatched_specialists=dispatched)
    assert marker in prompt and "YOUR SCOPE: BACKEND" in prompt
    assert SPECIALISTS_HEAD not in prompt


@pytest.mark.parametrize(
    ("records", "names", "keys"),
    [
        (
            [
                {"status": "open", "writer_item": "alpha_fn", "finding_key": "k_alpha"},
                {"status": "open", "writer_item": "beta_fn", "finding_key": "k_beta"},
                {"status": "resolved", "writer_item": "gamma_fn", "finding_key": "k_gamma"},
                {"status": "overturned", "writer_item": "delta_fn", "finding_key": "k_delta"},
            ],
            ["alpha_fn", "beta_fn"],
            ["k_alpha", "k_beta"],
        ),
        (
            [
                {"status": "open", "writer_item": "only_fn", "finding_key": "k_only"},
                {"status": "fixed", "writer_item": "done_fn", "finding_key": "k_done"},
            ],
            ["only_fn"],
            ["k_only"],
        ),
    ],
)
def test_previous_payload_names_only_open_failures(tmp_path, records, names, keys):
    registry = memory.RunMemory(tmp_path, ["cap_a", "cap_b"])
    payload = registry.previous_payload(records)
    assert payload == {"failure_names": names, "failure_keys": keys}


@pytest.mark.parametrize(
    "records",
    [
        [{"status": "resolved", "writer_item": "gamma_fn", "finding_key": "k_gamma"}],
        [{"status": "overturned", "writer_item": "delta_fn", "finding_key": "k_delta"}],
    ],
)
def test_previous_payload_empty_when_nothing_open(tmp_path, records):
    registry = memory.RunMemory(tmp_path, ["cap_a"])
    assert registry.previous_payload(records) == {"failure_names": [], "failure_keys": []}
    assert registry.previous_payload([]) == {"failure_names": [], "failure_keys": []}

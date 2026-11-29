"""A function-grade FAIL raised inside a file the Factory stamped is the
Factory's, not the writer's.

The probe records the workspace file the handle's exception was raised in
(the innermost frame inside the workspace). The grader reads the build's
own receipt of stamped files: a FAIL raised in one of them goes to
``factory_owed``; every other FAIL (raised in a writer file, or raising
nothing) stays the writer's. What the probe did not see raised is never
billed to the Factory.

Every name here (capabilities, helper modules) is invented and decides
nothing; which files are the Factory's is read from the stamp list the test
sets, never from a name.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

# Imported by full module path so the CI-M mutation gate associates this
# file with grader.py and function_grader.py.
import app.factory.build.factory_receipt as factory_receipt
import app.factory.build.grader as grader
import app.factory.build.product_grader.function_grader as fg
from tests.factory.grader_contract import COMPUTES, write_models

IDS = ["intake_form", "invoice_total", "visit_log", "tenant_notice"]
WRITER_RUN = {"provider": "writerco", "model": "writer-model-1"}

RAISES_ON_CALL = "def compute(payload):\n    raise RuntimeError('helper refused')\n"
RAISES_ON_IMPORT = "raise RuntimeError('helper will not load')\ndef compute(payload):\n    return {}\n"
CONSTANT = "def handle(payload):\n    return {'ok': True}\n"
RAISES_ITSELF = "def handle(payload):\n    raise ValueError('handle refused')\n"
#: The library raises; the innermost workspace frame is the handle's.
LIBRARY_RAISES = "import json\ndef handle(payload):\n    return json.loads('not json')\n"


def _calls(helper: str) -> str:
    return f"from app.{helper} import compute\ndef handle(payload):\n    return compute(payload)\n"


def _workspace(tmp_path: Path, bodies: dict, extra: dict = None) -> Path:
    actions = tmp_path / "app" / "actions"
    actions.mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text("")
    (actions / "__init__.py").write_text("")
    for cid, body in bodies.items():
        (actions / f"{cid}.py").write_text(body)
    write_models(tmp_path, list(bodies))
    for rel, text in (extra or {}).items():
        (tmp_path / rel).write_text(text)
    return tmp_path


def _bp(ids):
    return {"capabilities": [{"id": i, "description": f"record the {i} entry with owner and amount"} for i in ids]}


# --- the probe observes where a handle's exception was raised ----------------


@pytest.mark.parametrize("helper", ["zorblat_helper", "plinket_rules"])
@pytest.mark.parametrize("helper_body", [RAISES_ON_CALL, RAISES_ON_IMPORT])
def test_the_probe_names_the_workspace_file_that_raised(tmp_path, helper, helper_body):
    bad = "visit_log"
    ws = _workspace(
        tmp_path,
        {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS},
        {f"app/{helper}.py": helper_body},
    )
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    assert grade.failing == [bad], grade.to_dict()
    assert grade.raised_in(bad) == f"app/{helper}.py"
    # Passing functions raised nothing, and a name that is not failing has no file.
    assert all(f.raised_in == "" for f in grade.functions if f.capability_id != bad)
    assert grade.raised_in("intake_form") == "" and grade.raised_in("no_such_capability") == ""
    (row,) = [f for f in grade.to_dict()["functions"] if f["capability_id"] == bad]
    assert row["raised_in"] == f"app/{helper}.py"


@pytest.mark.parametrize("bad", ["invoice_total", "tenant_notice"])
@pytest.mark.parametrize("body,raised", [
    (RAISES_ITSELF, True), (LIBRARY_RAISES, True), (CONSTANT, False),
])
def test_a_handle_that_raises_itself_names_its_own_file_and_one_that_answers_names_none(
    tmp_path, bad, body, raised
):
    ws = _workspace(tmp_path, {i: (body if i == bad else COMPUTES) for i in IDS})
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    assert grade.failing == [bad], grade.to_dict()
    assert grade.raised_in(bad) == (f"app/actions/{bad}.py" if raised else "")


@pytest.mark.parametrize("gap,helper", [("invoice_total", "zorblat_helper"), ("visit_log", "plinket_rules")])
def test_the_one_input_path_names_the_file_that_raised_too(tmp_path, gap, helper):
    ws = _workspace(
        tmp_path,
        {i: (_calls(helper) if i == gap else COMPUTES) for i in IDS},
        {f"app/{helper}.py": RAISES_ON_CALL},
    )
    write_models(ws, IDS, declared=[i for i in IDS if i != gap])
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    assert grade.failing == [gap], grade.to_dict()
    assert grade.raised_in(gap) == f"app/{helper}.py"


# --- who the FAIL is billed to ------------------------------------------------


class _Receipt:
    def __init__(self, files):
        self.files = dict.fromkeys(files, "digest")

    def file_origin(self, rel):
        return SimpleNamespace(owner="factory", reason=f"stamped ({rel})")


class _Functions:
    def __init__(self, raised):
        self._raised = raised

    def raised_in(self, name):
        return self._raised.get(name, "")

    def evidence(self, name):
        return f"why: {name} raised" if name in self._raised else ""


@pytest.mark.parametrize("name,rel", [("invoice_total", "app/zorblat_helper.py"), ("visit_log", "app/plinket_rules.py")])
def test_a_fail_raised_in_a_stamped_file_is_owed_by_the_factory(name, rel):
    owed = grader.function_owed(_Functions({name: rel}), name, _Receipt([rel]))
    assert owed == f"FACTORY owes function grade FAIL: {name} in {rel} (stamped ({rel})) -- why: {name} raised"


@pytest.mark.parametrize("raised,stamped", [
    ({"invoice_total": "app/actions/invoice_total.py"}, ["app/zorblat_helper.py"]),  # writer's file
    ({"invoice_total": ""}, ["app/zorblat_helper.py"]),  # raised nothing
    ({}, ["app/zorblat_helper.py"]),  # no record at all
    ({"invoice_total": "app/zorblat_helper.py"}, []),  # nothing stamped
    ({"invoice_total": ""}, ["", "app/zorblat_helper.py"]),  # raised nothing, whatever the receipt lists
    ({}, [""]),
])
def test_a_fail_not_raised_in_a_stamped_file_stays_the_writers(raised, stamped):
    assert grader.function_owed(_Functions(raised), "invoice_total", _Receipt(stamped)) is None


def test_a_grade_with_no_raised_in_answer_bills_nothing_to_the_factory():
    assert grader.function_owed(SimpleNamespace(), "invoice_total", _Receipt(["app/zorblat_helper.py"])) is None


# --- through run_grader --------------------------------------------------------


@pytest.fixture()
def graded(monkeypatch):
    """An independent Layer 2 that passes every question and a green UI, so
    only the function grade decides."""
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "grader-key")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.graderco.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "grader-model-1")

    def complete(messages):
        questions = json.loads(messages[-1]["content"])["questions"]
        return json.dumps([{"id": q["id"], "verdict": "PASS", "evidence": "quoted"} for q in questions])

    monkeypatch.setattr(grader, "_grader_complete", complete)
    ui = SimpleNamespace(ran=True, failing=[], errors=[], ok=True, steps=[], not_run=[],
                         to_dict=lambda: {"ok": True, "ran": True, "failing": [], "steps": []})
    monkeypatch.setattr(grader, "_grade_ui", lambda *a, **k: (ui, True, ""))


@pytest.mark.parametrize("bad,helper", [("invoice_total", "zorblat_helper"), ("visit_log", "plinket_rules")])
@pytest.mark.parametrize("stamped", [True, False])
def test_run_grader_bills_a_fail_raised_in_a_stamped_file_to_the_factory(
    tmp_path, graded, monkeypatch, bad, helper, stamped
):
    rel = f"app/{helper}.py"
    monkeypatch.setattr(factory_receipt, "factory_stamped_paths", lambda: (rel,) if stamped else ())
    ws = _workspace(tmp_path, {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS}, {rel: RAISES_ON_CALL})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.NOT_CERTIFIED  # the bar is unchanged either way
    writer_fails = [i for i in verdict.writer_items if i.startswith("function grade FAIL: ")]
    owed = [i for i in verdict.factory_owed if i.startswith("FACTORY owes function grade FAIL: ")]
    if stamped:
        assert writer_fails == []
        (row,) = owed
        assert row.startswith(f"FACTORY owes function grade FAIL: {bad} in {rel} (in a file the Factory rendered")
        assert "why: handle raised: RuntimeError: helper refused" in row
        assert row in verdict.items
    else:
        assert owed == []
        assert [i.split(grader.EVIDENCE_SEP)[0] for i in writer_fails] == [f"function grade FAIL: {bad}"]
    # The record keeps where it was raised, whoever is billed.
    record = json.loads((ws / "grade.json").read_text("utf-8"))
    (fn,) = [f for f in record["layer1"]["functions"]["functions"] if f["capability_id"] == bad]
    assert fn["raised_in"] == rel

"""A function-grade FAIL that files the Factory stamped raised on their
own is the Factory's, not the writer's.

The probe records every real workspace file the handle's exception passed
through, outermost first, each marked "import" (the file's module-level
code: it raised while being loaded) or "call". The probe's own code and
frozen modules are no file and are never recorded. The grader reads the
build's own receipt of stamped files: when the innermost run of frames is
all stamped files and one of them was being imported, no writer code passed
it a value and the FAIL goes to ``factory_owed``. A raise inside a stamped
function the writer's code called stays the writer's (which input caused it
is not observed), and what the probe did not see raised bills nothing.

Every name here (capabilities, helper modules) is invented and decides
nothing; which files are the Factory's is read from the stamp list the test
sets, never from a name.
"""
from __future__ import annotations

import importlib.util
import json
import os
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
#: A validator that refuses a value its caller passed: it raises by design.
REFUSES_BAD_VALUE = (
    "def compute(payload):\n"
    "    if payload.get('kind') != 'known':\n"
    "        raise ValueError('unknown kind ' + repr(payload.get('kind')))\n"
    "    return {}\n"
)
WONT_COMPILE = "def compute(payload)\n    return {}\n"


def _net(address: str) -> str:
    return f"import socket\ndef compute(payload):\n    return socket.create_connection(('{address}', 80))\n"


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


def _row(grade, cid):
    (row,) = [f for f in grade.to_dict()["functions"] if f["capability_id"] == cid]
    return row


# --- the probe observes where a handle's exception was raised ----------------


@pytest.mark.parametrize("helper", ["zorblat_helper", "plinket_rules"])
@pytest.mark.parametrize("helper_body,at", [(RAISES_ON_CALL, "call"), (RAISES_ON_IMPORT, "import")])
def test_the_probe_records_the_workspace_frames_the_exception_passed(tmp_path, helper, helper_body, at):
    bad = "visit_log"
    ws = _workspace(
        tmp_path,
        {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS},
        {f"app/{helper}.py": helper_body},
    )
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    assert grade.failing == [bad], grade.to_dict()
    assert grade.raised_in(bad) == f"app/{helper}.py"
    # The handle's frame is the call when the helper raised on call, its
    # import when the helper would not load; the helper's frame matches.
    assert grade.raised_frames(bad) == [[f"app/actions/{bad}.py", at], [f"app/{helper}.py", at]]
    # Passing functions raised nothing, and a name that is not failing has no file.
    assert all(f.raised_in == "" and f.raised_frames == [] for f in grade.functions if f.capability_id != bad)
    assert grade.raised_in("intake_form") == "" and grade.raised_frames("no_such_capability") == []
    row = _row(grade, bad)
    assert row["raised_in"] == f"app/{helper}.py" and row["raised_frames"][-1] == [f"app/{helper}.py", at]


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
    assert grade.raised_frames(bad) == ([[f"app/actions/{bad}.py", "call"]] if raised else [])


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


@pytest.mark.parametrize("bad,address", [("visit_log", "203.0.113.9"), ("invoice_total", "198.51.100.7")])
def test_a_refused_connection_names_the_workspace_file_never_the_probes_own_code(tmp_path, bad, address):
    """The probe refuses the connection inside its own ``-c`` code; that code
    is no workspace file, so the helper that reached out is the last frame."""
    helper = "netty_helper"
    ws = _workspace(
        tmp_path,
        {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS},
        {f"app/{helper}.py": _net(address)},
    )
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    row = _row(grade, bad)
    assert row["ok"] is False, row
    assert row["raised_in"] == f"app/{helper}.py", row
    assert all(not p.startswith("<") for p, _ in row["raised_frames"])
    assert row["raised_frames"] == [[f"app/actions/{bad}.py", "call"], [f"app/{helper}.py", "call"]]


@pytest.mark.parametrize("bad", ["visit_log", "tenant_notice"])
@pytest.mark.parametrize("case", ["missing", "handle_wont_compile"])
def test_a_handle_that_does_not_load_records_only_real_workspace_files(tmp_path, bad, case):
    """A missing handle module leaves only importlib's frozen frames: nothing
    is recorded. A handle that will not compile is recorded as its own file,
    raised at its import -- never ``<frozen ...>``."""
    ws = _workspace(tmp_path, {i: (WONT_COMPILE if i == bad else COMPUTES) for i in IDS})
    if case == "missing":
        (ws / "app" / "actions" / f"{bad}.py").unlink()
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    row = _row(grade, bad)
    assert row["ok"] is False, row
    expected = [] if case == "missing" else [[f"app/actions/{bad}.py", "import"]]
    assert row["raised_frames"] == expected, row
    assert row["raised_in"] == (expected[-1][0] if expected else "")


@pytest.mark.parametrize("helper", ["zorblat_helper", "plinket_rules"])
def test_a_helper_that_will_not_compile_is_recorded_as_raised_at_its_import(tmp_path, helper):
    bad = "invoice_total"
    ws = _workspace(
        tmp_path,
        {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS},
        {f"app/{helper}.py": WONT_COMPILE},
    )
    grade = fg.grade_functions(_bp(IDS), capability_ids=IDS, workspace=ws)
    assert grade.raised_frames(bad) == [[f"app/actions/{bad}.py", "import"], [f"app/{helper}.py", "import"]]


# --- raised_frames itself, in-process ------------------------------------------


def _raise_from(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        module.compute({})
    except BaseException as exc:  # noqa: BLE001 - the exception is what is under test
        return exc
    raise AssertionError("the helper did not raise")


@pytest.mark.parametrize("pseudo", ["<string>", "<frozen importlib._bootstrap>"])
def test_a_pseudo_file_named_under_the_root_is_no_workspace_file(tmp_path, monkeypatch, pseudo):
    """Run from the workspace, a pseudo-file name resolves to a path under it;
    it is still no file, so it is never recorded."""
    monkeypatch.chdir(tmp_path)
    try:
        exec(compile("raise ValueError('refused')", pseudo, "exec"))
    except ValueError as exc:
        assert fg.raised_frames(exc, str(tmp_path)) == []
    # The same exception from a real file in the workspace is recorded.
    (tmp_path / "h.py").write_text(RAISES_ON_CALL)
    assert fg.raised_frames(_raise_from(tmp_path / "h.py", "h_mod"), str(tmp_path)) == [["h.py", "call"]]


@pytest.mark.parametrize("name", ["lib", "rules"])
def test_a_sibling_directory_sharing_the_roots_prefix_is_outside_it(tmp_path, name):
    ws, sibling = tmp_path / "ws", tmp_path / "ws2"
    ws.mkdir()
    sibling.mkdir()
    (sibling / f"{name}.py").write_text(RAISES_ON_CALL)
    exc = _raise_from(sibling / f"{name}.py", f"{name}_sib")
    assert fg.raised_frames(exc, str(ws)) == []
    assert fg.raised_frames(exc, str(sibling)) == [[f"{name}.py", "call"]]


@pytest.mark.parametrize("name", ["lib", "rules"])
def test_a_root_reached_through_a_link_is_resolved(tmp_path, name):
    real = tmp_path / "real"
    (real / "app").mkdir(parents=True)
    (real / "app" / f"{name}.py").write_text(RAISES_ON_CALL)
    link = tmp_path / "link"
    try:
        os.symlink(real, link, target_is_directory=True)
    except (OSError, NotImplementedError) as err:
        pytest.skip(reason=f"cannot make a directory link here: {err}")
    exc = _raise_from(real / "app" / f"{name}.py", f"{name}_link")
    assert fg.raised_frames(exc, str(link)) == [[f"app/{name}.py", "call"]]


# --- who the FAIL is billed to ------------------------------------------------


class _Receipt:
    def __init__(self, files):
        self.files = dict.fromkeys(files, "digest")

    def file_origin(self, rel):
        return SimpleNamespace(owner="factory", reason=f"stamped ({rel})")


class _Functions:
    def __init__(self, frames):
        self._frames = frames

    def raised_frames(self, name):
        return self._frames.get(name, [])

    def evidence(self, name):
        return f"why: {name} raised" if name in self._frames else ""


H = "app/actions/invoice_total.py"


@pytest.mark.parametrize("frames,stamped,inner", [
    # the stamped helper raised while the writer's handle imported it
    ([[H, "import"], ["app/zorblat_helper.py", "import"]], ["app/zorblat_helper.py"], "app/zorblat_helper.py"),
    # the writer's call loaded a stamped module, which raised while loading
    ([[H, "call"], ["app/plinket_rules.py", "import"]], ["app/plinket_rules.py"], "app/plinket_rules.py"),
    # a stamped module, while loading, called stamped code that raised
    ([[H, "import"], ["app/db.py", "import"], ["app/pool.py", "call"]], ["app/db.py", "app/pool.py"],
     "app/pool.py"),
])
def test_a_fail_stamped_files_raised_on_their_own_is_owed_by_the_factory(frames, stamped, inner):
    owed = grader.function_owed(_Functions({"invoice_total": frames}), "invoice_total", _Receipt(stamped))
    assert owed == (
        f"FACTORY owes function grade FAIL: invoice_total in {inner} (stamped ({inner})) -- why: invoice_total raised"
    )


@pytest.mark.parametrize("frames,stamped", [
    ([[H, "call"]], ["app/zorblat_helper.py"]),  # the writer's own file
    ([[H, "call"], ["app/zorblat_helper.py", "call"]], ["app/zorblat_helper.py"]),  # writer called it
    ([[H, "import"], ["app/zorblat_helper.py", "call"]], ["app/zorblat_helper.py"]),  # writer's import called it
    # a stamped file loaded fine, then stamped code the writer called raised
    ([[H, "call"], ["app/plinket_rules.py", "call"], ["app/pool.py", "call"]],
     ["app/plinket_rules.py", "app/pool.py"]),
    # a stamped module's import ran writer code that raised
    ([["app/db.py", "import"], [H, "call"]], ["app/db.py"]),
    # the writer's file is between the stamped import and the raise
    ([["app/db.py", "import"], [H, "call"], ["app/pool.py", "call"]], ["app/db.py", "app/pool.py"]),
    ([[H, "import"], ["app/zorblat_helper.py", "import"]], []),  # nothing stamped
    ([], ["app/zorblat_helper.py"]),  # raised nothing
    ([], [""]),  # raised nothing, whatever the receipt lists
])
def test_a_fail_the_writers_code_reached_stays_the_writers(frames, stamped):
    assert grader.function_owed(_Functions({"invoice_total": frames}), "invoice_total", _Receipt(stamped)) is None


@pytest.mark.parametrize("functions", [SimpleNamespace(), _Functions({})])
def test_a_grade_with_no_frames_bills_nothing_to_the_factory(functions):
    assert grader.function_owed(functions, "invoice_total", _Receipt(["app/zorblat_helper.py"])) is None


@pytest.mark.parametrize("data,frames", [
    ({"raised_frames": [["app/a.py", "call"], ["app/b.py", "import"]]},
     [["app/a.py", "call"], ["app/b.py", "import"]]),
    ({"raised_frames": [["app/a.py", "call"], ["", "call"], ["app/c.py", "maybe"], ["app/d.py"], "app/e.py"]},
     [["app/a.py", "call"]]),
    ({"raised_frames": None}, []),
    ({}, []),
])
def test_only_well_formed_frames_are_kept_from_the_probe_record(data, frames):
    out = fg._raised(data)
    assert out == {"raised_frames": frames, "raised_in": frames[-1][0] if frames else ""}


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


def _grade(ws, monkeypatch, stamped):
    monkeypatch.setattr(factory_receipt, "factory_stamped_paths", lambda: tuple(stamped))
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.NOT_CERTIFIED  # the bar is unchanged either way
    writer_fails = [i for i in verdict.writer_items if i.startswith("function grade FAIL: ")]
    owed = [i for i in verdict.factory_owed if i.startswith("FACTORY owes function grade FAIL: ")]
    return verdict, writer_fails, owed


@pytest.mark.parametrize("bad,helper", [("invoice_total", "zorblat_helper"), ("visit_log", "plinket_rules")])
@pytest.mark.parametrize("stamped", [True, False])
def test_run_grader_bills_a_stamped_file_that_will_not_load_to_the_factory(
    tmp_path, graded, monkeypatch, bad, helper, stamped
):
    rel = f"app/{helper}.py"
    ws = _workspace(tmp_path, {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS}, {rel: RAISES_ON_IMPORT})
    verdict, writer_fails, owed = _grade(ws, monkeypatch, [rel] if stamped else [])
    if stamped:
        assert writer_fails == []
        (row,) = owed
        assert row.startswith(f"FACTORY owes function grade FAIL: {bad} in {rel} (in a file the Factory rendered")
        assert "RuntimeError: helper will not load" in row
        assert row in verdict.items
    else:
        assert owed == []
        assert [i.split(grader.EVIDENCE_SEP)[0] for i in writer_fails] == [f"function grade FAIL: {bad}"]
    # The record keeps where it was raised, whoever is billed.
    record = json.loads((ws / "grade.json").read_text("utf-8"))
    (fn,) = [f for f in record["layer1"]["functions"]["functions"] if f["capability_id"] == bad]
    assert fn["raised_in"] == rel


@pytest.mark.parametrize("bad,helper", [("invoice_total", "zorblat_helper"), ("visit_log", "plinket_rules")])
@pytest.mark.parametrize("body", [REFUSES_BAD_VALUE, RAISES_ON_CALL])
def test_run_grader_keeps_a_raise_in_a_stamped_function_the_writer_called_as_the_writers(
    tmp_path, graded, monkeypatch, bad, helper, body
):
    """The writer's handle hands a stamped validator its own wrong value: the
    validator raises by design. Who caused it is not observed, so the FAIL
    is handed back to the writer, never ended as the Factory's."""
    rel = f"app/{helper}.py"
    ws = _workspace(tmp_path, {i: (_calls(helper) if i == bad else COMPUTES) for i in IDS}, {rel: body})
    verdict, writer_fails, owed = _grade(ws, monkeypatch, [rel])
    assert owed == []
    assert [i.split(grader.EVIDENCE_SEP)[0] for i in writer_fails] == [f"function grade FAIL: {bad}"]
    record = json.loads((ws / "grade.json").read_text("utf-8"))
    (fn,) = [f for f in record["layer1"]["functions"]["functions"] if f["capability_id"] == bad]
    assert fn["raised_in"] == rel and fn["raised_frames"][-1] == [rel, "call"]

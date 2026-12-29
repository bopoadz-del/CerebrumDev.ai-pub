"""The Writer's close declaration, read and shaped: a good file round-trips with
its exact fields, and a missing or malformed one gives a named reason worded for
the Writer (never a raw error). The step-7 adapter in test_build_round_chain
exercises it end to end; this file covers the module on its own.

Every value-asserting case runs over two distinct inputs (CI-M-b)."""

from __future__ import annotations

import json

import pytest

from app.factory.flow.close_declaration import (
    CLOSE_DECLARATION_RELPATH,
    CloseDeclaration,
    CloseDeclarationError,
    declaration_fact,
    declaration_instructions,
    read_close_declaration,
)

START = {"argv": ["run"], "port": 8000, "health": "/health"}
OTHER_START = {"argv": ["uvicorn", "app:app", "--port", "9100"], "port": 9100, "health": "/ready"}


def _write(root, data):
    path = root / CLOSE_DECLARATION_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "decl",
    [
        {"start": START, "environment": [{"id": "env_settings", "paths": ["ops/app.env"]}],
         "test_command": ["python", "-m", "pytest", "-q"]},
        {"start": OTHER_START, "environment": [], "test_command": ["pytest"]},
    ],
)
def test_a_good_declaration_round_trips_with_its_exact_fields(tmp_path, decl):
    _write(tmp_path, decl)
    got = read_close_declaration(tmp_path)
    assert got.test_command == decl["test_command"]
    assert [got.start.argv, got.start.port, got.start.health] == [
        decl["start"]["argv"], decl["start"]["port"], decl["start"]["health"]
    ]
    assert [(e.id, e.paths) for e in got.environment] == [
        (e["id"], e["paths"]) for e in decl["environment"]
    ]


@pytest.mark.parametrize("subdir", [None, "nested"])
def test_a_missing_file_is_a_named_reason(tmp_path, subdir):
    root = tmp_path if subdir is None else tmp_path / subdir
    root.mkdir(exist_ok=True)
    with pytest.raises(CloseDeclarationError, match="no close declaration") as err:
        read_close_declaration(root)
    assert CLOSE_DECLARATION_RELPATH.as_posix() in str(err.value)


@pytest.mark.parametrize(
    "text,match",
    [
        ("not json at all", "not valid JSON"),
        ("[1, 2, 3]", "one JSON object"),
        ('"a bare string"', "one JSON object"),
    ],
)
def test_a_file_that_is_not_one_json_object_is_refused(tmp_path, text, match):
    _write(tmp_path, text)
    with pytest.raises(CloseDeclarationError, match=match):
        read_close_declaration(tmp_path)


@pytest.mark.parametrize(
    "data",
    [
        {"start": START, "environment": []},  # no test_command
        {"start": START, "environment": [], "test_command": []},  # empty list
        {"environment": [], "test_command": ["x"]},  # no start
        {"start": {**START, "unexpected": 1}, "test_command": ["x"]},  # a start of another form
        {"start": START, "environment": [], "test_command": ["pytest", ""]},  # empty item
    ],
)
def test_a_declaration_that_misses_the_form_is_a_named_reason(tmp_path, data):
    _write(tmp_path, data)
    with pytest.raises(CloseDeclarationError, match="does not meet the form"):
        read_close_declaration(tmp_path)


@pytest.mark.parametrize("beside", [
    {"readiness": {"health_route": "GET /health"}},
    {"remarks": ["two tests are slow"], "sheet": [], "walk": [], "note": "ab"},
])
def test_what_stands_beside_the_form_costs_no_pass(tmp_path, beside):
    """A real pilot lost a pass of 34 minutes to one word beside a complete form."""
    form = {"start": START, "environment": [], "test_command": ["pytest", "-q"]}
    _write(tmp_path, {**form, **beside})
    assert read_close_declaration(tmp_path).model_dump() == form
    _write(tmp_path, {"start": START, **beside})
    with pytest.raises(CloseDeclarationError, match="does not meet the form .*test_command: Field required$"):
        read_close_declaration(tmp_path)


@pytest.mark.parametrize("argv", [["pytest", "-q"], ["python", "-m", "pytest"]])
def test_check_test_command_keeps_a_good_argv_unchanged(argv):
    assert CloseDeclaration.check_test_command(argv) == argv


@pytest.mark.parametrize("bad", [[""], ["pytest", ""]])
def test_check_test_command_refuses_an_empty_item(bad):
    with pytest.raises(ValueError, match="empty item"):
        CloseDeclaration.check_test_command(bad)


@pytest.mark.parametrize(
    "reason",
    [
        "the close declaration is not valid JSON: x",
        "no close declaration at docs/CLOSE_DECLARATION.json: write it with start",
    ],
)
def test_declaration_fact_wraps_the_reason_for_the_writer(reason):
    assert declaration_fact(CloseDeclarationError(reason)) == f"close declaration not accepted: {reason}"


@pytest.mark.parametrize("level_id", ["prototype", "pilot", "production"])
@pytest.mark.parametrize("key", ['"start"', '"environment"', '"test_command"', '"sheet"'])
def test_declaration_instructions_name_where_and_what(key, level_id):
    lines = declaration_instructions(level_id)
    joined = "\n".join(lines)
    assert len(lines) == 6
    assert CLOSE_DECLARATION_RELPATH.as_posix() in joined
    assert key in joined
    assert "not closed" in joined


@pytest.mark.parametrize("dockerfile,argv", [
    ('FROM python:3.11\nCMD ["serve", "--port", "8000"]\n', ["serve", "--port", "8000"]),
    ('FROM python:3.11\nENTRYPOINT ["python", "-m"]\nCMD ["web.run", "--port", "9000"]\n',
     ["python", "-m", "web.run", "--port", "9000"]),
])
def test_a_start_written_as_the_writer_is_told_is_the_command_the_store_gate_reads(tmp_path, dockerfile, argv):
    """The step-7 prompt tells the Writer how the Store gate reads a Dockerfile's
    command; a start written that way is what the gate reads, and the same start
    with the interpreter put in front of it is not."""
    from app.factory.flow.close_declaration import start_instruction
    from app.factory.flow.store_gate import dockerfile_command

    line = start_instruction()
    assert all(line in declaration_instructions(level) for level in ("prototype", "pilot", "production"))
    assert "ENTRYPOINT followed by its CMD" in line and "JSON list" in line
    _write(tmp_path, {"start": {"argv": argv, "port": 8000, "health": "/health"}, "environment": [],
                      "test_command": ["pytest"]})
    declared = read_close_declaration(tmp_path)
    assert dockerfile_command(dockerfile) == declared.start.argv
    assert dockerfile_command(dockerfile) != ["python", "-m"] + declared.start.argv


@pytest.mark.parametrize("level_id", ["prototype", "pilot", "production"])
def test_the_instructions_name_exactly_the_ids_the_receipt_holds_the_declaration_to(level_id):
    """The Writer is told the level's own environment ids (read from the level
    data), or told to write none: it never has to guess an id."""
    from app.factory.flow import levels
    from app.factory.flow.build_receipt import BOOT_RECEIPT_PROOF, declared_environment_items
    from app.factory.flow.close_declaration import environment_instruction

    wanted = declared_environment_items(level_id)
    line = environment_instruction(level_id)
    assert line in declaration_instructions(level_id)
    proven = [i for i in levels.environment_items(level_id) if i.get("proof") == BOOT_RECEIPT_PROOF]
    assert wanted == [i for i in levels.environment_items(level_id) if i not in proven]
    for item in wanted:
        assert f'"{item["id"]}" ({item["text"]})' in line
    for item in proven:
        assert f'"{item["id"]}"' not in line
    assert ('"environment": []' in line) is (not wanted)
    assert ("for no other id" in line) is bool(wanted)


@pytest.mark.parametrize("level_id, guessed", [("prototype", "sign_in_route"), ("pilot", "SESSION_SECRET"),
                                               ("production", "dockerfile")])
def test_a_declaration_written_to_the_instruction_has_no_gap_and_a_guessed_id_is_one(tmp_path, level_id, guessed):
    """The instruction and the receipt read one list: entries for the named ids
    close with no environment gap; an id the level does not ask for is a gap."""
    from types import SimpleNamespace

    from app.factory.flow.build_receipt import EnvironmentEntry, declared_environment_items, environment_gaps

    (tmp_path / "ops").mkdir()
    (tmp_path / "ops" / "f.txt").write_text("x\n", encoding="utf-8")
    facts = SimpleNamespace(level=level_id, manifest=["ops/f.txt"])
    told = [EnvironmentEntry(id=i["id"], paths=["ops/f.txt"]) for i in declared_environment_items(level_id)]
    assert environment_gaps(tmp_path, facts, told) == []
    assert environment_gaps(tmp_path, facts, [*told, EnvironmentEntry(id=guessed, paths=["ops/f.txt"])]) == [guessed]


@pytest.mark.parametrize("stray", ["VIRTUAL_ENV", "PYTEST_ADDOPTS"])
@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_what_the_writer_is_told_about_the_self_test_is_how_it_is_run(tmp_path, monkeypatch, level_id, stray):
    """The instruction carries the fact, and the fact is what ``run_selftest``
    does: a child it runs sees the variables the fact names and no variable of
    the Factory's own shell."""
    import sys

    import os

    from app.factory.flow import build_selftest
    from app.factory.flow.build_selftest import PASSTHROUGH, SET_BY_START, clean_process_fact, run_selftest
    from app.factory.flow.close_declaration import selftest_instruction

    fact = clean_process_fact()
    assert fact in selftest_instruction() and selftest_instruction() in declaration_instructions(level_id)
    monkeypatch.setenv(stray, "set in the Factory's own shell")
    handed = {}
    real_run = build_selftest.run_product

    def spy(*args, **kwargs):
        handed.update(kwargs["env"])
        return real_run(*args, **kwargs)

    monkeypatch.setattr(build_selftest, "run_product", spy)
    code = "import json, os; print(json.dumps({k: os.environ[k] for k in os.environ}))"
    result = run_selftest(tmp_path, [sys.executable, "-c", code], 60)
    seen = json.loads(result.output_tail.strip().splitlines()[-1])
    assert result.exit_code == 0 and stray not in seen and stray not in fact
    # the environment run_selftest hands the process is exactly what the fact names:
    # the passed-through names the Factory's own environment holds, and the names it sets
    assert set(handed) == {name for name in PASSTHROUGH if name in os.environ} | set(SET_BY_START)
    assert all(handed[name] == os.environ[name] for name in PASSTHROUGH if name in os.environ and name != "PATH")
    first, programs, rest = handed["PATH"].split(os.pathsep, 2)
    assert rest == os.environ["PATH"] and "flow_clean_python_" in first and "first on PATH" in fact
    assert programs == str(build_selftest.packages_dir(tmp_path) / "bin") and "programs of the packages" in fact
    for name in SET_BY_START:
        assert name in fact and seen[name] == str(tmp_path)
    for name in PASSTHROUGH:
        assert name in fact


LAYOUTS = [("app", "tests/check_app.py"), ("planner_core", "checks/deep/run_checks.py")]


@pytest.mark.parametrize("package, script", LAYOUTS)
def test_the_clean_process_finds_the_products_own_packages_from_the_root(tmp_path, monkeypatch, package, script):
    """A whole run with the real coder closed NOT_BUILT: the declared command
    ran in a folder below the root and could not import the product's own
    package, which the Writer's shell and the product's image both find. The
    self-test now finds it; a package that is not under the root is still not
    found. (Step 8 no longer starts the product as its own process; its boot is
    the generated Tester's in-process import, proven in test_qa_tester.)"""
    import sys

    from app.factory.flow.build_selftest import run_selftest

    monkeypatch.delenv("PYTHONPATH", raising=False)
    (tmp_path / package).mkdir()
    (tmp_path / package / "__init__.py").write_text("ANSWER = 41 + 1\n", encoding="utf-8")
    path = tmp_path / script
    path.parent.mkdir(parents=True)
    path.write_text(f"import {package}, sys\nsys.exit(0 if {package}.ANSWER == 42 else 9)\n", encoding="utf-8")
    assert run_selftest(tmp_path, [sys.executable, script], 60).exit_code == 0
    missing = run_selftest(tmp_path, [sys.executable, "-c", f"import not_{package}"], 60)
    assert missing.exit_code == 1 and f"not_{package}" in missing.output_tail

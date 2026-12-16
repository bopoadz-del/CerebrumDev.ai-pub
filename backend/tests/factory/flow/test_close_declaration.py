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
        {"start": START, "test_command": ["x"], "unexpected": 1},  # extra forbidden
        {"start": START, "environment": [], "test_command": ["pytest", ""]},  # empty item
    ],
)
def test_a_declaration_that_misses_the_form_is_a_named_reason(tmp_path, data):
    _write(tmp_path, data)
    with pytest.raises(CloseDeclarationError, match="does not meet the form"):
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


@pytest.mark.parametrize("key", ['"start"', '"environment"', '"test_command"'])
def test_declaration_instructions_name_where_and_what(key):
    lines = declaration_instructions()
    joined = "\n".join(lines)
    assert len(lines) == 2
    assert CLOSE_DECLARATION_RELPATH.as_posix() in joined
    assert key in joined
    assert "not closed" in joined

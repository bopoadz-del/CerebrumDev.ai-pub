"""The Writer's close declaration, read and shaped: a good file round-trips with
its exact fields, and a missing or malformed one gives a named reason worded for
the Writer (never a raw error). The step-7 adapter in test_build_round_chain
exercises it end to end; this file covers the module on its own."""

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
GOOD = {
    "start": START,
    "environment": [{"id": "env_settings", "paths": ["ops/app.env"]}],
    "test_command": ["python", "-m", "pytest", "-q"],
}


def _write(root, data):
    path = root / CLOSE_DECLARATION_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_a_good_declaration_round_trips_with_its_exact_fields(tmp_path):
    _write(tmp_path, GOOD)
    decl = read_close_declaration(tmp_path)
    assert decl.test_command == ["python", "-m", "pytest", "-q"]
    assert (decl.start.argv, decl.start.port, decl.start.health) == (["run"], 8000, "/health")
    assert [(e.id, e.paths) for e in decl.environment] == [("env_settings", ["ops/app.env"])]


def test_a_missing_file_is_a_named_reason(tmp_path):
    with pytest.raises(CloseDeclarationError, match="no close declaration") as err:
        read_close_declaration(tmp_path)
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


def test_check_test_command_keeps_a_good_argv_and_refuses_an_empty_item():
    assert CloseDeclaration.check_test_command(["pytest", "-q"]) == ["pytest", "-q"]
    for bad in ([""], ["pytest", ""]):
        with pytest.raises(ValueError, match="empty item"):
            CloseDeclaration.check_test_command(bad)


def test_declaration_fact_wraps_the_reason_for_the_writer():
    exc = CloseDeclarationError("the close declaration is not valid JSON: x")
    assert declaration_fact(exc) == (
        "close declaration not accepted: the close declaration is not valid JSON: x"
    )


def test_declaration_instructions_name_where_and_what():
    lines = declaration_instructions()
    assert len(lines) == 2
    joined = "\n".join(lines)
    assert CLOSE_DECLARATION_RELPATH.as_posix() in joined
    for key in ('"start"', '"environment"', '"test_command"'):
        assert key in joined
    assert "not closed" in joined

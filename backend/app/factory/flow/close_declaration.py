"""The Writer's close declaration: one file at the end of a CodeWhale pass.

The old JSON loop closed the build on the Writer's typed ``close`` action, which
carried the start command and the environment items. The moved CodeWhale Writer
writes files instead of returning actions, so it declares the same facts in one
file, ``docs/CLOSE_DECLARATION.json``, read once after the pass:

- ``start``: how to boot the product (the ``StartSpec`` the step-8 Tester uses);
- ``environment``: the level's environment items and the files that make each
  one present (the ``EnvironmentEntry`` list the receipt records);
- ``test_command``: the declared self-test command code runs once in a clean
  process (``build_run.close_build`` -> ``run_selftest``).

Code validates the file; a missing or malformed declaration is returned to the
Writer as a named fact (``declaration_fact``), never a raw error. This module
reads and shapes only -- it starts nothing and writes no receipt.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow.build_receipt import EnvironmentEntry, StartSpec, declared_environment_items
from app.factory.flow.build_selftest import clean_process_fact

#: Where the Writer writes its close declaration, relative to the product root.
CLOSE_DECLARATION_RELPATH = Path("docs") / "CLOSE_DECLARATION.json"


class CloseDeclaration(BaseModel):
    """The Writer's declared close: the same facts the old ``close`` action
    carried, plus the self-test command the gate runs once after the pass."""

    model_config = ConfigDict(extra="forbid")

    start: StartSpec
    environment: list[EnvironmentEntry] = Field(default_factory=list)
    #: argv of the self-test command, run once in a clean process by close_build.
    test_command: list[str] = Field(min_length=1)

    @classmethod
    def _non_empty_argv(cls, value: list[str]) -> list[str]:
        if not all(a for a in value):
            raise ValueError("test_command holds an empty item")
        return value

    @staticmethod
    def check_test_command(value: list[str]) -> list[str]:
        return CloseDeclaration._non_empty_argv(value)


class CloseDeclarationError(ValueError):
    """A close declaration that is missing or does not meet the form. Carries a
    reason worded for the Writer (``declaration_fact``)."""


def _relpath(root: Path) -> Path:
    return Path(root) / CLOSE_DECLARATION_RELPATH


def read_close_declaration(root: Path | str) -> CloseDeclaration:
    """Read and validate ``docs/CLOSE_DECLARATION.json``. Raise
    ``CloseDeclarationError`` with a named reason when it is missing, is not one
    JSON object, or does not meet the ``CloseDeclaration`` form."""
    path = _relpath(Path(root))
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CloseDeclarationError(
            f"no close declaration at {CLOSE_DECLARATION_RELPATH.as_posix()}: "
            "write it with start, environment and test_command at the end of the pass"
        ) from exc
    except OSError as exc:
        raise CloseDeclarationError(
            f"the close declaration at {CLOSE_DECLARATION_RELPATH.as_posix()} could not be read: {exc}"
        ) from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CloseDeclarationError(
            f"the close declaration is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise CloseDeclarationError(
            f"the close declaration must be one JSON object, not a {type(data).__name__}"
        )
    try:
        declaration = CloseDeclaration.model_validate(data)
    except ValidationError as exc:
        raise CloseDeclarationError(
            "the close declaration does not meet the form "
            "(start{argv,port,health}, environment[{id,paths}], test_command[...]): "
            + "; ".join(e["loc"][0] if e.get("loc") else e["msg"] for e in exc.errors())
        ) from exc
    try:
        CloseDeclaration.check_test_command(declaration.test_command)
    except ValueError as exc:
        raise CloseDeclarationError(
            f"the close declaration does not meet the form (test_command): {exc}"
        ) from exc
    return declaration


def declaration_fact(exc: CloseDeclarationError) -> str:
    """The named fact handed back to the Writer when the declaration is missing
    or bad -- never a raw traceback."""
    return f"close declaration not accepted: {exc}"


def environment_instruction(level_id: str) -> str:
    """Which ``environment`` entries the receipt holds the declaration to at
    *level_id*: the level's own item ids, read from the level data. Without
    them the Writer can only guess ids, and the receipt counts every id the
    level does not ask for as a gap (a good build closed NOT_BUILT: whole-run
    seat test, 19 Dec 2026)."""
    items = declared_environment_items(level_id)
    if not items:
        return 'This level asks for no "environment" entry: write "environment": [].'
    named = "; ".join(f'"{item["id"]}" ({item["text"]})' for item in items)
    return (
        f'In "environment" write exactly one entry for each of these ids and for no other id: {named}. '
        "Each entry's paths are the files of the approved plan's file manifest that make the item present; "
        "every path must be on disk."
    )


def selftest_instruction() -> str:
    """What the Writer is told about "test_command": how the Factory runs it
    (the fact, from ``build_selftest``), so he declares one that passes there."""
    return f'On "test_command": {clean_process_fact()} Declare the command that passes when it is run that way.'


def start_instruction() -> str:
    """What the Writer is told about "start": the Store gate compares its argv
    with the command the product's Dockerfile runs, so he writes the two alike
    (a good build was held at step 9 on ``python -m <server>`` against
    ``<server>``: whole-run seat test, 21 Dec 2026)."""
    return (
        'On "start": when the product has a Dockerfile, "argv" is word for word the command that '
        "Dockerfile runs: its ENTRYPOINT followed by its CMD, each written in the Dockerfile as a JSON list. "
        "The two are compared as written, and a build whose start differs from its Dockerfile is held."
    )


def declaration_instructions(level_id: str) -> list[str]:
    """The lines the step-7 prompt carries so the Writer knows where and what to
    write (the prompt says where and what; code validates it). Factory text
    only -- carries no QA list content, so it passes the Blind Rule."""
    return [
        f"When the pass is done, write your close declaration to "
        f"{CLOSE_DECLARATION_RELPATH.as_posix()} as one JSON object with: "
        '"start" {"argv": [...], "port": <int>, "health": "/<path>"}, '
        '"environment" [{"id": "<item>", "paths": ["<repo-relative file>", ...]}, ...], '
        'and "test_command" [<argv of the self-test to run once>].',
        start_instruction(),
        environment_instruction(level_id),
        selftest_instruction(),
        "The build is closed from that file; a missing or malformed declaration "
        "is returned to you as a fact and the build is not closed.",
    ]

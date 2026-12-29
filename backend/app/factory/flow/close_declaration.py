"""The Writer's close declaration: one file at the end of a CodeWhale pass.

The old JSON loop closed the build on the Writer's typed ``close`` action, which
carried the start command and the environment items. The moved CodeWhale Writer
writes files instead of returning actions, so it declares the same facts in one
file, ``docs/CLOSE_DECLARATION.json``, read once after the pass:

- ``start``: how to boot the product (the ``StartSpec`` the step-8 Tester uses);
- ``environment``: the level's environment items and the files that make each
  one present (the ``EnvironmentEntry`` list the receipt records);
- ``test_command``: the declared self-test command code runs once in a clean
  process (``build_run.close_build`` -> ``run_selftest``);
- ``sheet``: for each row of the build's sheet the tests that show it, or why it
  cannot be kept (``build_run.sheet_rows``). It is read apart from the rest
  (``sheet_gaps``): a sheet that is missing or malformed closes no build and stops none.
- ``walk``: the product's main work done once on its pages, as steps; code does it in
  a real browser when the build has closed (``page_walk``). Read apart as the sheet is.
- ``note``: the hash of the note the Factory wrote him (``writer_note``), as he read it.

Code validates the file; a missing or malformed declaration is returned to the
Writer as a named fact (``declaration_fact``), never a raw error. This module
reads and shapes only -- it starts nothing and writes no receipt.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow.build_receipt import EnvironmentEntry, StartSpec, declared_environment_items
from app.factory.flow.build_selftest import clean_process_fact
from app.factory.flow.paths import inside_root

#: Where the Writer writes its close declaration, relative to the product root.
CLOSE_DECLARATION_RELPATH = Path("docs") / "CLOSE_DECLARATION.json"
SHEET = "sheet"
WALK = "walk"
#: The hash of the note as the Writer read it (``writer_note``), read apart as the two above are.
NOTE = "note"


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
    JSON object, or does not meet the ``CloseDeclaration`` form.

    Only the fields of the form are read. The sheet, the walk and the note stand in the
    same file and are read apart; whatever else the Writer put beside them says nothing
    about whether the build is done, and does not cost a pass."""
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
        declaration = CloseDeclaration.model_validate({k: v for k, v in data.items() if k in CloseDeclaration.model_fields})
    except ValidationError as exc:
        raise CloseDeclarationError(
            "the close declaration does not meet the form "
            "(start{argv,port,health}, environment[{id,paths}], test_command[...]): "
            + "; ".join(": ".join([*([".".join(map(str, e["loc"]))] if e["loc"] else []), e["msg"]]) for e in exc.errors())
        ) from exc
    try:
        CloseDeclaration.check_test_command(declaration.test_command)
    except ValueError as exc:
        raise CloseDeclarationError(
            f"the close declaration does not meet the form (test_command): {exc}"
        ) from exc
    return declaration


def _named_test(root: Path, test: Any) -> bool:
    """The test's file is in the product and holds the name it was given
    (``<file>::<test>``, or the file alone)."""
    if not isinstance(test, str):
        return False
    file, *names = test.split("::")
    if not inside_root(file) or not (root / file).is_file():
        return False
    text = (root / file).read_text(encoding="utf-8", errors="replace")
    return all(name.split("[", 1)[0] in text for name in names)


def read_sheet(root: Path | str) -> dict[str, dict[str, Any]]:
    """The filled sheet by row id, as the Writer wrote it; empty when there is none to read."""
    try:
        data = json.loads(_relpath(Path(root)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get(SHEET) if isinstance(data, dict) else None
    return {str(e.get("row")): e for e in entries if isinstance(e, dict)} if isinstance(entries, list) else {}


def _taken_into(root: Path, entry: dict[str, Any]) -> bool:
    """Whether the row names the files of the product that hold what was taken from its
    block, and each of them is there. What was taken, and how well, is not for code to say."""
    files = entry.get("taken")
    files = [files] if isinstance(files, str) else files if isinstance(files, list) else []
    own = [f for f in files if isinstance(f, str) and inside_root(f) and PurePosixPath(f.replace("\\", "/")).parts[:1] != ("vendor",)]
    return bool(files) and len(own) == len(files) and all((root / f).is_file() for f in own)


def sheet_gaps(root: Path | str, rows: Sequence[tuple[str, str]], uncalled: Sequence[str] = ()) -> list[str]:
    """What the filled sheet does not show, as facts: a row with neither a test nor a
    reason, a named test that is not in the product, and the row of a block that no code of the
    product calls (``build_run.uncalled_rows``), with no reason and no file named that holds what was taken from it. Whether a test really tries its
    row is not for code to say."""
    root, sheet = Path(root), read_sheet(root)
    empty, gaps = [], []
    for row, text in rows:
        entry = sheet.get(row, {})
        tests = entry.get("tests")
        tests = [tests] if isinstance(tests, str) else tests if isinstance(tests, list) else []
        lost = [str(test) for test in tests if not _named_test(root, test)]
        reason = str(entry.get("cannot") or "").strip()
        if row in uncalled and not reason and not _taken_into(root, entry):
            gaps.append(f"Row {row}, no code of the product calls this block and the sheet names no file that holds what was "
                        f"taken from it; name the file, or build on the block, or say why not: {text}")
        elif lost:
            gaps.append(f"Row {row} names a test that is not in the product: {', '.join(lost)}")
        elif not tests and not reason:
            empty.append(f"Row {row} has no test: {text}")
    return gaps + empty


def sheet_notes(root: Path | str, rows: Sequence[tuple[str, str]], uncalled: Sequence[str] = ()) -> list[str]:
    """What the user reads of the sheet when the build is closed: its gaps, and each row the
    Writer says cannot be kept, with his reason."""
    sheet = read_sheet(root)
    said = [(row, text, str(sheet.get(row, {}).get("cannot") or "").strip()) for row, text in rows]
    return sheet_gaps(root, rows, uncalled) + [f"Not kept, says the Writer ({why}): {text}" for _, text, why in said if why]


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


def sheet_instruction() -> str:
    return (
        'In the same file fill in the sheet: "sheet" [{"row": "<row id>", "tests": ["<test file>::<test>", ...]}, ...], '
        'one entry for each row, or {"row": "<row id>", "cannot": "<why>"} for a row that cannot be kept inside the plan. '
        'In the row of a block whose code you took and changed, name the files of the product that hold it too: "taken": ["<file>", ...]. '
        "The sheet closes no build and stops none: a row left empty comes back to you once."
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
        sheet_instruction(),
        start_instruction(),
        environment_instruction(level_id),
        selftest_instruction(),
        "The build is closed from that file; a missing or malformed declaration "
        "is returned to you as a fact and the build is not closed.",
    ]

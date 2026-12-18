"""The Writer's self-check: run only the tests for what this pass changed.

Moved whole into the new engine with the Writer (PR 6, owner's ruling R33: the
move brings the Writer whole). This is the ``A`` half of the old
``build/writer_behaviour.py`` self-check -- the targeted-test selection, which
has no tie to the old engine. The old engine's behaviour probe (the ``B`` half,
which imports ``app.models`` / ``app.main`` and knows only the old product
layout) does NOT come: in the new engine the Architect's plan decides the files,
and ``flow/level_checks.py`` does that job (it is already in the Writer's
prompt: the stage-4 kernel and the shared rules block in
``build_run.execution_handoff``).

The selection rule (``select_targeted_tests``) and the stamped script's own
copy of it (``_render_targeted_selection``) are rendered from the SAME source,
so the two can never drift. ``flow/pytest_policy.py`` stamps this script into
the Writer's CLI home and refuses any pytest run that is not its targeted set;
``flow/codewhale_worker.targeted_tests_now`` reads the set the same way.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from collections.abc import Sequence
from pathlib import Path

#: The writer's self-check command, stamped into the workspace so the writer
#: runs only the tests for what it changed before it declares done.
SELF_CHECK_REL = "scripts/factory_checks.py"
SELF_CHECK_COMMAND = f"python {SELF_CHECK_REL}"

#: The product source root the self-check watches for changes, and the test
#: root it selects targeted tests from.
SELF_CHECK_SRC_ROOT = "app"
SELF_CHECK_TEST_ROOT = "tests"


def _source_reference_tokens(relpath: str) -> list[str]:
    """The names a product test may use to reference a source file.

    A handler path ``app/actions/<name>.py`` yields the tokens ``<name>`` and
    ``app.actions.<name>``. A test file whose text names one of these exercises
    that file; a test that names none of them does not. Never a hardwired name:
    the tokens come from the path alone.
    """
    parts = Path(str(relpath)).as_posix().split("/")
    if parts and parts[-1] == "__init__.py":
        parts = parts[:-1]
    if not parts:
        return []
    stem = parts[-1].rsplit(".", 1)[0]
    if not stem or stem == "__init__":
        return []
    module = ".".join(parts[:-1] + [stem]) if len(parts) > 1 else stem
    return [stem, module]


def select_targeted_tests(
    changed_sources: Sequence[str],
    test_files: Sequence[tuple[str, str]],
) -> list[str]:
    """Test files that exercise any changed source -- and nothing else.

    ``changed_sources`` are repo-relative product source paths (``app/...``);
    ``test_files`` is ``(relpath, source_text)`` for every test file on disk.
    A test file is selected when its text names one of the changed files'
    reference tokens as a whole word. Everything else is the code-phase gate's
    and TESTER's to run, not the writer's (F2: the writer never re-runs suites
    the gates own).
    """
    tokens: list[str] = []
    for rel in changed_sources or ():
        tokens.extend(_source_reference_tokens(rel))
    tokens = [t for t in dict.fromkeys(tokens) if t]
    selected = []
    for rel, text in test_files:
        if any(re.search(rf"\b{re.escape(tok)}\b", text or "") for tok in tokens):
            selected.append(rel)
    return sorted(selected)


def _render_targeted_selection() -> str:
    """The two selection functions above, rendered from their own source
    (annotations dropped) -- not a copy the self-check can drift from."""

    class _Unannotate(ast.NodeTransformer):
        def visit_FunctionDef(self, node):
            self.generic_visit(node)
            node.returns = None
            for arg in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
                node.args.vararg,
                node.args.kwarg,
            ):
                if arg is not None:
                    arg.annotation = None
            return node

    lines: list[str] = []
    for fn in (_source_reference_tokens, select_targeted_tests):
        tree = _Unannotate().visit(ast.parse(textwrap.dedent(inspect.getsource(fn))))
        lines += ["", "", ast.unparse(ast.fix_missing_locations(tree))]
    return "\n".join(lines)


_SELF_CHECK_TEMPLATE = '''"""Factory self-check -- the WRITER's own targeted tests.

Factory-owned and re-stamped on every writer pass: editing it changes
nothing, the gate runs its own copy of the same selection. Run it from the
workspace root before declaring done:

    {command}

It runs the targeted tests for the files this pass changed (once a TESTER pass
has put suites on disk): the tests that reference what you touched, and nothing
else -- the code-phase gate and TESTER own their suites. A [suite] line is a
failing test -- every field a handler requires must be declared in that
capability's model FIELDS, and a payload built from those FIELDS must be
accepted. Exit 0 only when there is nothing to fix.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

SRC_ROOT = {src_root}
TEST_ROOT = {test_root}
TIMEOUT_S = 900

{targeted_selection}


def _changed_sources(root):
    """app/** files modified after this script was stamped (mtime > ours).

    The Factory writes this script at the start of the writer pass, after the
    rework seed; the writer's edits land later, so their mtime sorts after
    ours. No git and no content baseline: the staged tree is not a repository,
    and a baseline of the product's own files would put agent bytes into a
    Factory-owned stamp. A first pass has no suites on disk to select, so a
    whole-tree "changed" there selects nothing."""
    try:
        marker = os.path.getmtime(os.path.abspath(__file__))
    except OSError:
        return []
    out = []
    base = os.path.join(root, SRC_ROOT)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            full = os.path.join(dirpath, name)
            try:
                if os.path.getmtime(full) <= marker:
                    continue
            except OSError:
                continue
            out.append(os.path.relpath(full, root).replace(os.sep, "/"))
    return sorted(out)


def _test_files(root):
    """Every test file under tests/ as (relpath, source_text)."""
    out = []
    base = os.path.join(root, TEST_ROOT)
    if not os.path.isdir(base):
        return out
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            if not (name.startswith("test_") or name.endswith("_test.py")):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                with open(full, "r", encoding="utf-8") as fh:
                    out.append((rel, fh.read()))
            except OSError:
                continue
    return sorted(out)


def run_targeted_tests(root, env):
    """The tests for the files this pass changed, and nothing else.

    The code-phase gate (roles_handlers) and TESTER own their suites; the
    writer re-runs only the tests that exercise what it touched, one [suite]
    line per failure.
    """
    changed = _changed_sources(root)
    if not changed:
        print("[suite] no app/ file changed this pass: nothing to re-run here; "
              "the code-phase gate and TESTER own their suites")
        return []
    targeted = select_targeted_tests(changed, _test_files(root))
    if not targeted:
        print("[suite] no test references the changed file(s): "
              + ", ".join(changed))
        return []
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rfE", "-p", "no:cacheprovider",
         "-m", "pilot or not pilot", *targeted],
        cwd=root, capture_output=True, text=True, env=env, timeout=TIMEOUT_S,
    )
    failures = [
        line for line in (proc.stdout or "").splitlines()
        if line.startswith("FAILED ") or line.startswith("ERROR ")
    ]
    if proc.returncode not in (0, 5) and not failures:
        failures.append("ERROR pytest exited " + str(proc.returncode) + ": "
                        + (proc.stdout or proc.stderr or "")[-600:])
    for line in failures:
        print("[suite] " + line)
    return failures


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    env.pop("DATABASE_URL", None)
    suite_failures = run_targeted_tests(root, env)
    if suite_failures:
        print(str(len(suite_failures)) + " targeted test(s) failing")
    else:
        print("no targeted test failing this pass")
    return 1 if suite_failures else 0


if __name__ == "__main__":
    sys.exit(main())
'''


def render_self_check() -> str:
    """The stamped self-check: the targeted tests for the files this pass
    changes -- never the suites the gates own. Rendered from the selection
    functions' own source so the stamp cannot drift from the rule."""
    return _SELF_CHECK_TEMPLATE.format(
        command=SELF_CHECK_COMMAND,
        src_root=repr(SELF_CHECK_SRC_ROOT),
        test_root=repr(SELF_CHECK_TEST_ROOT),
        targeted_selection=_render_targeted_selection(),
    )

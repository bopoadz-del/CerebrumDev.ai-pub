"""Second import gate: the new flow reaches no old Factory module at all.

``test_flow_imports.py`` holds the line against ``app.factory.build``. The old
Factory has modules outside ``build/`` too (``requirement_provenance``,
``product_architect`` and the rest), and the new flow is built beside all of
them. This gate reuses that file's walker and fails on any import of
``app.factory.<name>`` other than ``app.factory.flow`` and its modules, both
in the source (static) and in ``sys.modules`` after a fresh import (live).
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys

import pytest

from tests.factory.flow.test_flow_imports import (
    BACKEND,
    NON_LITERAL,
    RESULT_MARK,
    flow_files,
    imported_names,
    module_name,
)

FACTORY = "app.factory"
FLOW = "app.factory.flow"


def is_old_factory(name: str) -> bool:
    """True for ``app.factory.<x>`` outside the flow; the bare package is allowed."""
    if not name.startswith(FACTORY + "."):
        return False
    return not (name == FLOW or name.startswith(FLOW + "."))


def old_factory_imports(source: str, module: str, is_package: bool) -> list[tuple[int, str]]:
    package = module if is_package else module.rpartition(".")[0]
    found = []
    for node in ast.walk(ast.parse(source)):
        for name in imported_names(node, package):
            if name == NON_LITERAL or is_old_factory(name):
                found.append((getattr(node, "lineno", 0), name))
    return sorted(set(found))


def old_modules_loaded_by(modules: list[str]) -> list[str]:
    code = (
        "import importlib, json, sys\n"
        "for name in json.loads(sys.argv[1]):\n"
        "    importlib.import_module(name)\n"
        "hits = sorted(k for k in sys.modules if k.startswith('app.factory.')\n"
        "              and not (k == 'app.factory.flow' or k.startswith('app.factory.flow.')))\n"
        f"print({RESULT_MARK!r} + json.dumps(hits))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(BACKEND)] + [p for p in [env.get("PYTHONPATH")] if p])
    proc = subprocess.run(
        [sys.executable, "-c", code, json.dumps(modules)],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=600,
    )
    assert proc.returncode == 0, f"importing {modules} failed:\n{proc.stderr}"
    marked = [line for line in proc.stdout.splitlines() if line.startswith(RESULT_MARK)]
    assert marked, f"the import probe printed no result:\n{proc.stdout}\n{proc.stderr}"
    return list(json.loads(marked[-1][len(RESULT_MARK):]))


def test_no_flow_file_imports_an_old_factory_module() -> None:
    files = flow_files()
    assert files
    findings = []
    for path in files:
        hits = old_factory_imports(
            path.read_text(encoding="utf-8"), module_name(path, BACKEND), path.name == "__init__.py"
        )
        findings += [f"{path.relative_to(BACKEND).as_posix()}:{line}: imports {name}" for line, name in hits]
    assert not findings, "app.factory.flow must not import the old Factory:\n" + "\n".join(findings)


def test_flow_modules_load_no_old_factory_module() -> None:
    modules = [module_name(path, BACKEND) for path in flow_files()]
    assert modules
    leaked = old_modules_loaded_by(modules)
    assert not leaked, f"importing the flow loaded old Factory modules: {leaked}"


@pytest.mark.parametrize(
    "source, expected",
    [
        ("from app.factory.requirement_provenance import MAX_RETRIES\n",
         [(1, "app.factory.requirement_provenance"), (1, "app.factory.requirement_provenance.MAX_RETRIES")]),
        ("from app.factory import product_architect\n", [(1, "app.factory.product_architect")]),
        ("from .. import build_jobs\n", [(1, "app.factory.build_jobs")]),
        ("import importlib\nimportlib.import_module('app.factory.gates')\n", [(2, "app.factory.gates")]),
    ],
)
def test_the_gate_reports_a_planted_old_import(source, expected) -> None:
    assert old_factory_imports(source, "app.factory.flow.step", False) == expected


@pytest.mark.parametrize(
    "source",
    [
        "from app.factory.flow import levels\n",
        "from . import levels\n",
        "import app.factory\n",
        "from app.core.model_ladder import ModelUnavailable\n",
    ],
)
def test_the_gate_passes_flow_and_non_factory_imports(source) -> None:
    assert old_factory_imports(source, "app.factory.flow.step", False) == []


@pytest.mark.parametrize("module", ["app.factory.requirement_provenance", "app.factory.product_architect"])
def test_the_live_probe_sees_an_old_module_load(module) -> None:
    assert module in old_modules_loaded_by([module])

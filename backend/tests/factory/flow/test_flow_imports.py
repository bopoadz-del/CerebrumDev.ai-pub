"""Hard import gate: nothing in ``app.factory.flow`` reaches ``app.factory.build``.

The new flow (SPEC_FACTORY_NEW_FLOW_LOCKED_11DEC) is built beside the old
build kernel, never on top of it. Two checks hold that line, and neither is
ever skipped:

* Static: every ``.py`` under ``backend/app/factory/flow/`` (all depths) is
  parsed and walked. ``import x``, ``from x import y``, relative imports
  (resolved to their absolute name), imports inside functions and classes,
  and ``importlib.import_module`` / ``__import__`` calls are all read. Any
  name that is ``app.factory.build`` or under it fails the test, naming
  ``file:line``. A dynamic import whose name is not a string literal fails
  too, because the walker cannot prove where it goes.
* Live: a fresh interpreter imports every flow module and reports every key
  of ``sys.modules`` that is ``app.factory.build`` or under it. Any such key
  fails the test, so an import pulled in through another package is caught
  as well.

The self-tests below plant bad imports in module text and in a temporary
file, and prove each check reports them.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[3]
FLOW_DIR = BACKEND / "app" / "factory" / "flow"
FORBIDDEN = "app.factory.build"
DYNAMIC_IMPORTS = frozenset({"import_module", "__import__"})
NON_LITERAL = "<non-literal dynamic import>"
RESULT_MARK = "FLOW_IMPORT_GATE:"


def is_forbidden(name: str) -> bool:
    return name == FORBIDDEN or name.startswith(FORBIDDEN + ".")


def module_name(path: Path, root: Path) -> str:
    """Dotted name of the module file at *path* under the import *root*."""
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def resolve_relative(target: str | None, level: int, package: str) -> str:
    """Absolute name of ``from <level dots><target>`` inside *package*."""
    if level == 0:
        return target or ""
    parts = package.split(".")
    base = parts[: max(len(parts) - (level - 1), 0)]
    return ".".join(base + ([target] if target else []))


def _is_dynamic_import(func: ast.expr) -> bool:
    if isinstance(func, ast.Name):
        return func.id in DYNAMIC_IMPORTS
    return isinstance(func, ast.Attribute) and func.attr in DYNAMIC_IMPORTS


def _dynamic_target(call: ast.Call, package: str) -> str:
    first = call.args[0] if call.args else None
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return NON_LITERAL
    text = first.value
    dots = len(text) - len(text.lstrip("."))
    anchor = package
    given = [kw.value for kw in call.keywords if kw.arg == "package"] + call.args[1:2]
    for value in given:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            anchor = value.value
    return resolve_relative(text[dots:] or None, dots, anchor)


def imported_names(node: ast.AST, package: str) -> list[str]:
    """Every absolute module name *node* may import (empty: not an import)."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        base = resolve_relative(node.module, node.level, package)
        return [base] + [f"{base}.{alias.name}" for alias in node.names if alias.name != "*"]
    if isinstance(node, ast.Call) and _is_dynamic_import(node.func):
        return [_dynamic_target(node, package)]
    return []


def forbidden_imports(source: str, module: str, is_package: bool) -> list[tuple[int, str]]:
    """(line, name) for every import in *source* that reaches the build kernel."""
    package = module if is_package else module.rpartition(".")[0]
    found = []
    for node in ast.walk(ast.parse(source)):
        for name in imported_names(node, package):
            if name == NON_LITERAL or is_forbidden(name):
                found.append((getattr(node, "lineno", 0), name))
    return sorted(set(found))


def file_findings(path: Path, root: Path) -> list[str]:
    """``file:line: imports name`` for every forbidden import in the file."""
    hits = forbidden_imports(
        path.read_text(encoding="utf-8"), module_name(path, root), path.name == "__init__.py"
    )
    return [f"{path.relative_to(root).as_posix()}:{line}: imports {name}" for line, name in hits]


def flow_files() -> list[Path]:
    return sorted(FLOW_DIR.rglob("*.py"))


def build_modules_loaded_by(modules: list[str]) -> list[str]:
    """Import *modules* in a fresh interpreter; the build-kernel keys of its sys.modules."""
    code = (
        "import importlib, json, sys\n"
        "for name in json.loads(sys.argv[1]):\n"
        "    importlib.import_module(name)\n"
        "prefix = sys.argv[2]\n"
        "hits = sorted(k for k in sys.modules if k == prefix or k.startswith(prefix + '.'))\n"
        f"print({RESULT_MARK!r} + json.dumps(hits))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(BACKEND)] + [p for p in [env.get("PYTHONPATH")] if p])
    proc = subprocess.run(
        [sys.executable, "-c", code, json.dumps(modules), FORBIDDEN],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert proc.returncode == 0, f"importing {modules} failed:\n{proc.stderr}"
    marked = [line for line in proc.stdout.splitlines() if line.startswith(RESULT_MARK)]
    assert marked, f"the import probe printed no result:\n{proc.stdout}\n{proc.stderr}"
    return list(json.loads(marked[-1][len(RESULT_MARK) :]))


# ---- the gate ------------------------------------------------------------


def test_no_flow_file_imports_the_build_kernel() -> None:
    files = flow_files()
    assert files, f"no python files found under {FLOW_DIR}"
    findings = [hit for path in files for hit in file_findings(path, BACKEND)]
    assert not findings, "app.factory.flow must not import app.factory.build:\n" + "\n".join(
        findings
    )


def test_flow_modules_load_without_the_build_kernel() -> None:
    modules = [module_name(path, BACKEND) for path in flow_files()]
    assert modules, f"no flow modules found under {FLOW_DIR}"
    leaked = build_modules_loaded_by(modules)
    assert not leaked, f"importing the flow loaded the build kernel: {leaked}"


# ---- self-tests: each check reports a planted bad import -----------------


@pytest.mark.parametrize(
    "source,module,is_package,expected",
    [
        ("import app.factory.build\n", "app.factory.flow.step", False, [(1, "app.factory.build")]),
        (
            "import os\nimport app.factory.build.gates as g\n",
            "app.factory.flow.step",
            False,
            [(2, "app.factory.build.gates")],
        ),
        (
            "from app.factory.build import gates\n",
            "app.factory.flow.step",
            False,
            [(1, "app.factory.build"), (1, "app.factory.build.gates")],
        ),
        (
            "from app.factory import build\n",
            "app.factory.flow.step",
            False,
            [(1, "app.factory.build")],
        ),
        (
            "def run():\n    from app.factory.build.gates import check\n    return check\n",
            "app.factory.flow.step",
            False,
            [(2, "app.factory.build.gates"), (2, "app.factory.build.gates.check")],
        ),
        (
            "class Step:\n    def run(self):\n        import app.factory.build\n",
            "app.factory.flow.step",
            False,
            [(3, "app.factory.build")],
        ),
        (
            "from ..build import gates\n",
            "app.factory.flow.step",
            False,
            [(1, "app.factory.build"), (1, "app.factory.build.gates")],
        ),
        ("from .. import build\n", "app.factory.flow.step", False, [(1, "app.factory.build")]),
        ("from ... import build\n", "app.factory.flow.sub.step", False, [(1, "app.factory.build")]),
        (
            "from .build import gates\n",
            "app.factory",
            True,
            [(1, "app.factory.build"), (1, "app.factory.build.gates")],
        ),
        (
            "import importlib\nimportlib.import_module('app.factory.build.gates')\n",
            "app.factory.flow.step",
            False,
            [(2, "app.factory.build.gates")],
        ),
        (
            "from importlib import import_module\nimport_module('..build', package='app.factory.flow')\n",
            "app.factory.flow.step",
            False,
            [(2, "app.factory.build")],
        ),
        (
            "from importlib import import_module\nimport_module('.build', 'app.factory')\n",
            "app.factory.flow.step",
            False,
            [(2, "app.factory.build")],
        ),
        (
            "x = __import__('app.factory.build')\n",
            "app.factory.flow.step",
            False,
            [(1, "app.factory.build")],
        ),
        (
            "import importlib\nname = 'x'\nimportlib.import_module(name)\n",
            "app.factory.flow.step",
            False,
            [(3, NON_LITERAL)],
        ),
        (
            "def load(n):\n    return __import__(n)\n",
            "app.factory.flow.step",
            False,
            [(2, NON_LITERAL)],
        ),
    ],
)
def test_the_walker_reports_a_planted_build_import(source, module, is_package, expected) -> None:
    assert forbidden_imports(source, module, is_package) == expected


@pytest.mark.parametrize(
    "source,module,is_package",
    [
        ("import app.factory.build_jobs\n", "app.factory.flow.step", False),
        ("from app.factory import build_jobs\n", "app.factory.flow.step", False),
        ("from app.factory.flow import levels\n", "app.factory.flow.step", False),
        ("from . import levels\n", "app.factory.flow.step", False),
        ("from .levels import level\n", "app.factory.flow", True),
        (
            "from app.factory.requirement_provenance import MAX_RETRIES\n",
            "app.factory.flow.step",
            False,
        ),
        (
            "import importlib\nimportlib.import_module('app.factory.buildx')\n",
            "app.factory.flow.step",
            False,
        ),
        (
            "from importlib import import_module\nimport_module('.levels', package='app.factory.flow')\n",
            "app.factory.flow.step",
            False,
        ),
    ],
)
def test_the_walker_passes_imports_outside_the_build_kernel(source, module, is_package) -> None:
    assert forbidden_imports(source, module, is_package) == []


@pytest.mark.parametrize(
    "relpath,text,expected",
    [
        (
            "app/factory/flow/planted.py",
            '"""Planted."""\n\nfrom app.factory.build import gates\n',
            [
                "app/factory/flow/planted.py:3: imports app.factory.build",
                "app/factory/flow/planted.py:3: imports app.factory.build.gates",
            ],
        ),
        (
            "app/factory/flow/deep/__init__.py",
            "import os\n\n\ndef later():\n    from ...build import gates\n    return gates\n",
            [
                "app/factory/flow/deep/__init__.py:5: imports app.factory.build",
                "app/factory/flow/deep/__init__.py:5: imports app.factory.build.gates",
            ],
        ),
    ],
)
def test_a_planted_file_is_reported_by_file_and_line(tmp_path, relpath, text, expected) -> None:
    path = tmp_path / relpath
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert file_findings(path, tmp_path) == expected


@pytest.mark.parametrize("module", ["app.factory.build", "app.factory.build.authority"])
def test_the_live_probe_sees_a_build_module_load(module) -> None:
    assert module in build_modules_loaded_by([module])


@pytest.mark.parametrize(
    "relpath,expected",
    [
        ("app/factory/flow/levels.py", "app.factory.flow.levels"),
        ("app/factory/flow/__init__.py", "app.factory.flow"),
        ("app/factory/flow/deep/step.py", "app.factory.flow.deep.step"),
    ],
)
def test_module_names_follow_the_file_path(relpath, expected) -> None:
    assert module_name(BACKEND / relpath, BACKEND) == expected

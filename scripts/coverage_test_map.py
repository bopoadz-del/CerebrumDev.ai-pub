#!/usr/bin/env python3
"""Coverage-derived test mapping for the mutation gate (CI-M-a, advisor 23:12Z).

The mutation gate's static ``tests_for`` over-matches: any test file that
imports a module is treated as covering EVERY function in it, so a god-file
like ``app.factory.build.runner`` maps 81 test files per function and CI-M-a
runs past its 60-minute budget.

This generator replaces that with coverage: it runs the suite once, records
which test FILE calls each source function, and writes the mapping. A test
that never calls a function cannot kill its mutant, so dropping the rest
weakens nothing.

Stdlib only (``sys.setprofile`` + an in-process pytest plugin; no coverage
package).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

#: A raw execution triple: (test_file, source_path, function_name).
Execution = tuple[str, str, str]

#: A selection larger than this share of the test files runs in full instead:
#: the run then costs about the same and leaves no doubt.
FULL_RUN_SHARE = 0.6
#: The two files a full run saves as the next run's baseline.
MAP_FILE = "mutation_test_map.json"
FINGERPRINT_FILE = "fingerprint.json"


def build_mapping(executions: Sequence[Execution]) -> dict[str, dict[str, list[str]]]:
    """Collapse execution triples into ``source_path -> function -> test files``.

    Deterministic (files and functions sorted). This is the pure core the
    two-input tests target; the tracing machinery below only feeds it.
    """
    out: dict[str, dict[str, set[str]]] = {}
    for test_file, source_path, fn_name in executions:
        out.setdefault(source_path, {}).setdefault(fn_name, set()).add(test_file)
    return {
        mod: {fn: sorted(files) for fn, files in sorted(funcs.items())}
        for mod, funcs in sorted(out.items())
    }


def load_mapping(repo: Path, mapping_path: str) -> dict[str, dict[str, list[str]]]:
    """Read a committed mapping file; absence or corruption degrades to {}."""
    path = repo / mapping_path
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _function_spans(source_path: Path) -> dict[str, set[int]]:
    """Map function name -> body line numbers (outer and nested both counted)."""
    try:
        tree = ast.parse(source_path.read_text("utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return {}
    spans: dict[str, set[int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            spans.setdefault(node.name, set()).update(
                range(node.lineno, (node.end_lineno or node.lineno) + 1)
            )
    return spans


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class _ImportTimeCode(ast.NodeTransformer):
    """Keep only what runs when the module is imported: each ``def`` shrinks
    to its name, decorators, default values and annotations, so adding,
    removing, renaming or re-decorating a function (which can shadow a name or
    register a handler) or changing a default still counts."""

    def visit_FunctionDef(self, node):
        args = node.args
        every_arg = [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, [args.vararg, args.kwarg])]
        at_import = [
            *node.decorator_list,
            *args.defaults,
            *filter(None, args.kw_defaults),
            *filter(None, [node.returns, *(a.annotation for a in every_arg)]),
        ]
        return ast.Expr(value=ast.Tuple(elts=[ast.Constant(node.name), *at_import], ctx=ast.Load()))

    visit_AsyncFunctionDef = visit_FunctionDef


def source_fingerprint(text: str) -> dict:
    """``{"module": hash, "functions": {name: hash}}`` for one source file.

    Hashes are over the AST, so comments and blank lines do not count. A file
    that does not parse is hashed whole as its module code, so any change to
    it runs the full map.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {"module": "text:" + _digest(text), "functions": {}}
    dumps: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            dumps.setdefault(node.name, []).append(ast.dump(node))
    functions = {name: _digest("\n".join(sorted(d))) for name, d in sorted(dumps.items())}
    return {"module": _digest(ast.dump(_ImportTimeCode().visit(tree))), "functions": functions}


def is_test_module(path: str) -> bool:
    """A test module by name; a ``conftest.py`` is not one (it runs for every test)."""
    name = Path(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def repo_fingerprint(repo: Path, src_roots: Sequence[str]) -> dict:
    """Blob id of every tracked file, a source fingerprint of each ``.py``
    file under the source roots, and for each test module the other ``.py``
    files that name it (``uses``): a test can import helpers from another."""
    out = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=repo, check=True, capture_output=True, text=True).stdout
    files: dict[str, str] = {}
    for entry in out.split("\x00"):
        if "\t" in entry:
            meta, path = entry.split("\t", 1)
            files[path] = meta.split()[1]
    prefixes = tuple(r.rstrip("/") + "/" for r in src_roots)
    texts = {p: (repo / p).read_text("utf-8", "replace") for p in sorted(files) if p.endswith(".py") and (repo / p).is_file()}
    sources = {p: source_fingerprint(t) for p, t in texts.items() if p.startswith(prefixes)}
    stems: dict[str, list[str]] = {}
    for p in texts:
        if is_test_module(p):
            stems.setdefault(Path(p).stem, []).append(p)
    uses: dict[str, list[str]] = {}
    for p, text in texts.items():
        for word in set(re.findall(r"\w+", text)) & set(stems):
            for named in stems[word]:
                if named != p:
                    uses.setdefault(named, []).append(p)
    return {"files": files, "sources": sources, "uses": uses}


def _is_fingerprint(fp: object) -> bool:
    return isinstance(fp, dict) and isinstance(fp.get("files"), dict) and isinstance(fp.get("sources"), dict)


def select_tests(
    baseline_map: dict, baseline_fp: object, head_fp: dict, gate_targets: Sequence[tuple[str, str]], test_files: Sequence[str]
) -> tuple[list[str] | None, str]:
    """The test files whose run can differ from the baseline's, or ``None``
    (with the reason) when that cannot be told and the map must run in full.

    A test that runs a gate target at head either ran the same code at the
    baseline up to its first difference, which is a changed function (whose
    baseline tests are picked), a changed test module or a test module that
    names one (picked), or anything else, data files included (full run); or
    it ran identically, so the baseline already lists it under that target
    (picked).
    """
    if not baseline_map or not _is_fingerprint(baseline_fp):
        return None, "no usable baseline map"
    known = set(test_files)
    old_files, new_files = baseline_fp["files"], head_fp["files"]
    old_src, new_src = baseline_fp["sources"], head_fp["sources"]
    uses: dict[str, set[str]] = {}
    for fp in (baseline_fp, head_fp):
        for named, users in (fp.get("uses") or {}).items():
            uses.setdefault(named, set()).update(users)
    picked: set[str] = set()
    changed_tests: list[str] = []
    for path in sorted(set(old_files) | set(new_files)):
        if old_files.get(path) == new_files.get(path):
            continue
        if is_test_module(path):
            changed_tests.append(path)
        elif path not in old_src and path not in new_src:
            return None, f"{path} changed and is not a source function or a test module"
        elif path not in old_src or path not in new_src or old_src[path].get("module") != new_src[path].get("module"):
            return None, f"import-time code of {path} changed"
        else:
            before, after = old_src[path].get("functions", {}), new_src[path].get("functions", {})
            for name in set(before) | set(after):
                if before.get(name) != after.get(name):
                    picked.update((baseline_map.get(path) or {}).get(name) or [])
    seen: set[str] = set()
    while changed_tests:
        path = changed_tests.pop()
        if path in seen:
            continue
        seen.add(path)
        picked.add(path)
        for user in sorted(uses.get(path, ())):
            if not is_test_module(user):
                return None, f"{user} names the changed test module {path}"
            changed_tests.append(user)
    for path, name in gate_targets:
        picked.update((baseline_map.get(path) or {}).get(name) or [])
    selected = sorted(picked & known)
    if len(selected) > FULL_RUN_SHARE * len(known):
        return None, f"{len(selected)} of {len(known)} test files selected, over {FULL_RUN_SHARE:.0%}"
    return selected, f"{len(selected)} of {len(known)} test files can differ from the baseline"


def gate_targets(repo: Path, base: str, src_roots: Sequence[str]) -> list[tuple[str, str]]:
    """The ``(path, function)`` pairs the mutation gate will look up: the same
    diff and the same function match it uses itself."""
    from mutation_gate import changed_lines, functions_touching, is_test_file

    targets: list[tuple[str, str]] = []
    for path, lines in sorted(changed_lines(base, repo, src_roots).items()):
        file = repo / path
        if not file.is_file() or is_test_file(path):
            continue
        tree = ast.parse(file.read_text("utf-8"))
        targets.extend((path, fn.name) for fn in functions_touching(tree, lines))
    return list(dict.fromkeys(targets))


class _FileContextPlugin:
    """Switch coverage's dynamic context to the current test FILE (not function),
    so one run attributes each covered source line to the file that ran it."""

    def __init__(self, cov, repo: Path):
        self.cov = cov
        self.repo = repo

    def pytest_configure(self, config):
        self.cov.start()

    def pytest_unconfigure(self, config):
        self.cov.stop()

    def pytest_runtest_protocol(self, item, nextitem):
        p = Path(item.path)
        try:
            ctx = p.relative_to(self.repo).as_posix()
        except ValueError:
            ctx = str(p)
        self.cov.switch_context(ctx)


def collect(repo: Path, src_roots: Sequence[str], test_files: Sequence[str], pytest_args: Sequence[str], workdir: str = ".") -> list[Execution]:
    """Run pytest once under coverage with per-FILE dynamic contexts.

    ``switch_context(file)`` costs ~60 switches (one per test file), not the
    ~4400 per-test switches of ``--cov-context=test``, so this is ~1.1x instead
    of ~30x. A source line only has a context when a test FILE executed it, so
    a function's body maps to the files that actually ran it (not mere import).
    """
    import os

    import coverage
    import pytest

    wd = repo / workdir
    rel_tests = (
        [str(Path(t).relative_to(workdir)) for t in test_files]
        if workdir != "."
        else list(test_files)
    )
    src_abs = [str((repo / r).resolve()) for r in src_roots]
    cov = coverage.Coverage(source=src_abs, data_file=None, branch=False)
    plugin = _FileContextPlugin(cov, repo)
    old = os.getcwd()
    os.chdir(wd)
    sys.path.insert(0, str(wd))
    try:
        pytest.main(
            ["-q", "-p", "no:cacheprovider", *pytest_args, *rel_tests],
            plugins=[plugin],
        )
    finally:
        os.chdir(old)
        try:
            sys.path.remove(str(wd))
        except ValueError:
            pass
    data = cov.get_data()
    executions: list[Execution] = []
    for filename in data.measured_files():
        try:
            rel_src = Path(filename).relative_to(repo).as_posix()
        except ValueError:
            continue
        spans = _function_spans(Path(filename))
        if not spans:
            continue
        ctx_by_line = data.contexts_by_lineno(filename) or {}
        for fn_name, lines in spans.items():
            files: set[str] = set()
            for ln in lines:
                for ctx in ctx_by_line.get(ln, ()):
                    if ctx:
                        files.add(ctx)
            for f in sorted(files):
                executions.append((f, rel_src, fn_name))
    return executions


def plan_run(
    repo: Path, src_roots: Sequence[str], test_files: Sequence[str], gate_base: str | None, baseline_dir: str | None, head_fp: dict | None
) -> tuple[str, list[str], str]:
    """``(mode, test files to trace, reason)``; mode is ``full``, ``selective`` or ``unused``."""
    if not gate_base:
        return "full", list(test_files), "no gate base given"
    try:
        targets = gate_targets(repo, gate_base, src_roots)
    except (subprocess.CalledProcessError, SyntaxError) as exc:
        return "full", list(test_files), f"the gate's diff could not be read ({type(exc).__name__})"
    if not targets:
        return "unused", [], "the mutation gate has no changed function to look up"
    if not baseline_dir or head_fp is None:
        return "full", list(test_files), "no baseline given"
    base = Path(baseline_dir)
    picked, why = select_tests(load_mapping(base, MAP_FILE), load_mapping(base, FINGERPRINT_FILE), head_fp, targets, test_files)
    if picked is None:
        return "full", list(test_files), why
    return "selective", picked, why


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", action="append", required=True, help="source root(s) to trace")
    ap.add_argument("--tests", action="append", required=True, help="test root(s)")
    ap.add_argument("--out", required=True, help="mapping JSON path (repo-relative)")
    ap.add_argument("--workdir", default=".", help="directory pytest runs from (e.g. backend)")
    ap.add_argument("--pytest-arg", action="append", default=[])
    ap.add_argument("--gate-base", help="base sha the mutation gate diffs against")
    ap.add_argument("--baseline-dir", help="a full run's saved map and fingerprint")
    ap.add_argument("--save-dir", help="a full run saves its map and fingerprint here")
    a = ap.parse_args(argv)

    repo = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip())
    test_files: list[str] = []
    for root in a.tests:
        test_files.extend(p.relative_to(repo).as_posix() for p in sorted((repo / root).rglob("test_*.py")))

    head_fp = repo_fingerprint(repo, a.src) if a.baseline_dir or a.save_dir else None
    mode, selected, reason = plan_run(repo, a.src, test_files, a.gate_base, a.baseline_dir, head_fp)
    print(f"map mode: {mode} ({reason}); tracing {len(selected)} of {len(test_files)} test files", flush=True)
    executions = collect(repo, a.src, selected, a.pytest_arg, workdir=a.workdir) if selected else []
    mapping = build_mapping(executions)
    out_path = repo / a.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(mapping, indent=2, sort_keys=True) + "\n", "utf-8")
    n_fns = sum(len(funcs) for funcs in mapping.values())
    print(f"mapping: {len(executions)} executions -> {len(mapping)} files, {n_fns} functions -> {out_path}")
    if mode == "full" and a.save_dir and head_fp is not None:
        save = Path(a.save_dir)
        save.mkdir(parents=True, exist_ok=True)
        (save / MAP_FILE).write_text(json.dumps(mapping, sort_keys=True), "utf-8")
        (save / FINGERPRINT_FILE).write_text(json.dumps(head_fp, sort_keys=True), "utf-8")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"mode={mode}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""CI-M-a -- mutation gate on changed functions (ORDERS_29OCT_1710Z-B).

Gate 1 (mutants): for every function CHANGED in ``base...HEAD`` under the
source roots, apply the standard mutants one at a time --

* ``constant_return``   the body becomes ``return None``
* ``drop_rule``         the first ``if`` is removed (its branch never runs)
* ``swallow_exception`` the first ``raise`` becomes ``pass``
* ``bypass_dispatcher`` the first dispatch-like call (``execute`` /
                        ``dispatch*`` / ``route*`` / ``handle*``) is replaced
                        by its first argument

-- and run the tests that reference the function's module. A mutant the
suite does not kill FAILS the PR. A changed function no test references is
a FAIL too (nothing can kill its mutants). No allowlists.

The two-input test lint is its own script: ``scripts/two_input_lint.py`` (CI-M-b).

Stdlib only. Writes a markdown summary to ``--summary`` (posted on the PR
by the workflow) and exits 1 on any red.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

MUTANTS = ("constant_return", "drop_rule", "swallow_exception", "bypass_dispatcher")
DISPATCH_RE = re.compile(r"^(execute|dispatch\w*|route\w*|handle\w*|call_block|run_block)$")
TEST_TIMEOUT_S = 600


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def changed_lines(base: str, repo: Path, roots: Sequence[str]) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    diff = git("diff", "--unified=0", f"{base}...HEAD", "--", *roots, cwd=repo)
    cur: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            p = line[4:]
            cur = p[2:] if p.startswith("b/") and p.endswith(".py") else None
        elif cur and line.startswith("@@"):
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m:
                start, n = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                out.setdefault(cur, set()).update(range(start, start + max(n, 1)))
    return out


def functions_touching(tree: ast.AST, lines: set[int]) -> list[ast.FunctionDef]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            span = set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
            inner = {
                l for c in ast.walk(node) if c is not node and isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef))
                for l in range(c.lineno, (c.end_lineno or c.lineno) + 1)
            }
            if (span - inner) & lines:
                found.append(node)
    return found


def _is_generator(fn: ast.AST) -> bool:
    return any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn))


def _is_trivial(fn: ast.FunctionDef) -> bool:
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(getattr(s, "value", None), ast.Constant))]
    return not body or all(isinstance(s, ast.Pass) for s in body)


def mutate(fn: ast.FunctionDef, kind: str) -> bool:
    """Mutate ``fn`` in place. False when the mutant does not apply."""
    doc = fn.body[:1] if fn.body and isinstance(fn.body[0], ast.Expr) and isinstance(fn.body[0].value, ast.Constant) else []
    if kind == "constant_return":
        if _is_generator(fn) or _is_trivial(fn):
            return False
        fn.body = doc + [ast.Return(value=ast.Constant(value=None))]
        return True
    for parent in ast.walk(fn):
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(parent, field, None)
            if not isinstance(stmts, list):
                continue
            for i, s in enumerate(stmts):
                if kind == "drop_rule" and isinstance(s, ast.If):
                    stmts[i : i + 1] = s.orelse or [ast.Pass()]
                    return True
                if kind == "swallow_exception" and isinstance(s, ast.Raise):
                    stmts[i] = ast.Pass()
                    return True
    if kind == "bypass_dispatcher":
        for node in ast.walk(fn):
            for name, val in ast.iter_fields(node):
                if isinstance(val, ast.Call) and val.args:
                    f = val.func
                    fname = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
                    if DISPATCH_RE.match(fname or ""):
                        setattr(node, name, val.args[0])
                        return True
    return False


def module_tokens(path: str, src_roots: Sequence[str], repo: Path | None = None) -> list[str]:
    p = Path(path)
    prefix: list[str] = []
    for root in src_roots:
        try:
            rel = p.relative_to(root)
            # The import name starts at the root's own package: backend/app/x.py -> app.x
            # ...only when the root is itself a package (src/ layouts are not).
            if ((repo or Path.cwd()) / root / "__init__.py").is_file():
                prefix = [Path(root).name]
            break
        except ValueError:
            continue
    else:
        rel = p
    parts = prefix + list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts)] if parts else []


DEFAULT_MAPPING = "scripts/mutation_test_map.json"


def load_test_map(repo: Path, mapping_path: str) -> dict[str, dict[str, list[str]]]:
    """Read a committed coverage-derived test map; absence degrades to {}."""
    path = repo / mapping_path
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _killers_first(files: Sequence[str], fn_name: str, repo: Path) -> list[str]:
    """Order test files so those that NAME the function run first.

    The gate runs pytest with ``-x``, so it stops at the first failure. A
    mutant is most likely killed by a test that references the function by
    name; running that file first means a killed mutant stops after one file
    instead of walking the whole alphabetical list to a late killer.
    """
    def key(t: str) -> tuple[int, str]:
        try:
            text = (repo / t).read_text("utf-8", "replace")
        except OSError:
            text = ""
        return (0 if re.search(rf"\b{re.escape(fn_name)}\b", text) else 1, t)

    return sorted(files, key=key)


def tests_for(path: str, fn_name: str, repo: Path, test_roots: Sequence[str], src_roots: Sequence[str], mapping: dict[str, dict[str, list[str]]] | None = None) -> list[str]:
    """Test files that can kill a mutant of ``fn_name``.

    Prefer the coverage-derived mapping: a test that never calls the function
    cannot kill its mutant, so dropping the rest weakens nothing. Fall back to
    the static module/name match for a function the mapping does not yet know.
    """
    if mapping:
        mapped = (mapping.get(path) or {}).get(fn_name)
        if mapped is not None:
            return _killers_first(mapped, fn_name, repo)
    toks = module_tokens(path, src_roots, repo)
    hits = []
    for root in test_roots:
        for t in sorted((repo / root).rglob("test_*.py")):
            text = t.read_text("utf-8", "replace")
            if any(tok and tok in text for tok in toks) and re.search(rf"\b{re.escape(fn_name)}\b", text) or any(tok and re.search(rf"import {re.escape(tok)}\b|from {re.escape(tok)} import", text) for tok in toks):
                hits.append(t.relative_to(repo).as_posix())
    return _killers_first(list(dict.fromkeys(hits)), fn_name, repo)


def is_test_file(path: str) -> bool:
    """Test modules are the killers, never the mutated."""
    name = Path(path).name
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


#: The only outcome that is green. Survived, uncovered and timeout are red.
GREEN_OUTCOMES = frozenset({"killed"})


def is_red(outcome: str) -> bool:
    return outcome not in GREEN_OUTCOMES


def exit_code(results: Sequence[MutantResult]) -> int:
    """Non-zero when ANY mutant result is red (survived, uncovered, timeout)."""
    return 1 if any(is_red(r.outcome) for r in results) else 0


@dataclass
class MutantResult:
    path: str
    function: str
    mutant: str
    outcome: str  # killed | survived | uncovered | timeout


def by_folder(paths: Sequence[str]) -> list[list[str]]:
    """One group per folder, in the order the folders first appear.

    pytest 9 drops the fixtures of a folder's conftest.py when one process is
    given files of that folder, then of its parent, then of it again: the test
    fails with "fixture not found", and a mutant would count as killed.
    """
    groups: dict[str, list[str]] = {}
    for path in paths:
        groups.setdefault(Path(path).parent.as_posix(), []).append(path)
    return list(groups.values())


def run_tests(repo: Path, tests: Sequence[str], workdir: str, pytest_args: Sequence[str]) -> str:
    """Outcome of the suite against a mutant: ``survived`` (suite passed),
    ``killed`` (suite failed) or ``timeout`` -- a hang proves nothing, so it
    is reported as its own red outcome, never counted as a kill. One process
    per folder; the first that does not pass ends the run."""
    for group in by_folder(tests):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *pytest_args, *group],
                check=False, cwd=repo / workdir, capture_output=True, text=True, timeout=TEST_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired as exc:
            print(f"mutation_gate: suite timed out after {exc.timeout}s: {group}", file=sys.stderr)
            return "timeout"
        if proc.returncode != 0:
            return "killed"
    return "survived"


def mutant_line(n: int, total: int, path: str, fname: str, kind: str, line: int) -> str:
    """One progress line naming a mutant: file, function, kind, line, done and left."""
    return f"mutant {n}/{total}: {path}::{fname} kind={kind} line={line} (done {n - 1}, left {total - n + 1})"


def planned_mutants(repo: Path, changed: Sequence[tuple[str, set[int]]]) -> int:
    """How many mutants the run below will make (same files, functions and kinds)."""
    total = 0
    for path, lines in changed:
        file = repo / path
        if not file.is_file() or is_test_file(path):
            continue
        tree = ast.parse(file.read_text("utf-8"))
        for fname in dict.fromkeys(f.name for f in functions_touching(tree, lines)):
            for kind in MUTANTS:
                fn = next(f for f in functions_touching(copy.deepcopy(tree), lines) if f.name == fname)
                total += mutate(fn, kind)
    return total


def mutation_gate(repo: Path, base: str, src_roots: Sequence[str], test_roots: Sequence[str], workdir: str, pytest_args: Sequence[str], mapping: dict[str, dict[str, list[str]]] | None = None) -> list[MutantResult]:
    results: list[MutantResult] = []
    changed = sorted(changed_lines(base, repo, src_roots).items())
    total = planned_mutants(repo, changed)
    for path, lines in changed:
        file = repo / path
        if not file.is_file() or is_test_file(path):
            continue
        original = file.read_text("utf-8")
        tree = ast.parse(original)
        targets = [f.name for f in functions_touching(tree, lines)]
        for fname in dict.fromkeys(targets):
            wd_rel = [str(Path(t).relative_to(workdir)) if workdir != "." else t for t in tests_for(path, fname, repo, test_roots, src_roots, mapping)]
            for kind in MUTANTS:
                mtree = copy.deepcopy(tree)
                fn = next(f for f in functions_touching(mtree, lines) if f.name == fname)
                if not mutate(fn, kind):
                    continue
                progress = mutant_line(len(results) + 1, total, path, fname, kind, fn.lineno)
                print(f"mutation_gate: {progress}", file=sys.stderr, flush=True)
                if not wd_rel:
                    results.append(MutantResult(path, fname, kind, "uncovered"))
                    continue
                try:
                    file.write_text(ast.unparse(ast.fix_missing_locations(mtree)) + "\n", "utf-8")
                    outcome = run_tests(repo, wd_rel, workdir, pytest_args)
                finally:
                    file.write_text(original, "utf-8")
                if outcome == "timeout":
                    print(f"mutation_gate: TIMEOUT on {progress}", file=sys.stderr, flush=True)
                results.append(MutantResult(path, fname, kind, outcome))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--src", action="append", required=True, help="source root(s) to mutate")
    ap.add_argument("--tests", action="append", required=True, help="test root(s)")
    ap.add_argument("--workdir", default=".", help="directory pytest runs from")
    ap.add_argument("--summary", default="")
    ap.add_argument("--mapping", default=DEFAULT_MAPPING, help="committed coverage-derived test map (repo-relative)")
    ap.add_argument("--pytest-arg", action="append", default=[])
    a = ap.parse_args(argv)
    repo = Path(git("rev-parse", "--show-toplevel", cwd=Path.cwd()).strip())
    mapping = load_test_map(repo, a.mapping)
    results = mutation_gate(repo, a.base, a.src, a.tests, a.workdir, a.pytest_arg, mapping)
    red = [r for r in results if is_red(r.outcome)]
    lines = ["## CI-M mutation gate", "", f"Mutants run: {len(results)}; killed: {len(results) - len(red)}; red: {len(red)}", ""]
    lines += [f"- {r.outcome.upper()}: `{r.path}::{r.function}` mutant `{r.mutant}`" for r in red]
    text = "\n".join(lines) + "\n"
    print(text)
    if a.summary:
        Path(a.summary).write_text(text, "utf-8")
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())

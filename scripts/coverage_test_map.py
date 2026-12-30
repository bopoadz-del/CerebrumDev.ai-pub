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

The same selection (``select_tests``) decides which test files a pull request
runs in the "Backend (pytest)" job (``scripts/targeted_pytest.py``): one rule,
two users. The whole suite runs, and its map is saved as the baseline, on
master after each merge (``.github/workflows/cim-map-baseline.yml``).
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
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from pathlib import Path

#: A raw execution triple: (test_file, source_path, function_name).
Execution = tuple[str, str, str]

#: A selection larger than this share of the test files runs in full instead:
#: the run then costs about the same and leaves no doubt.
FULL_RUN_SHARE = 0.6
#: The two files a full run saves as the next run's baseline.
MAP_FILE = "mutation_test_map.json"
FINGERPRINT_FILE = "fingerprint.json"

#: A change to one of these can change any test's result, or the selection
#: itself: nothing smaller than the whole suite answers for it.
RUNS_EVERYTHING = frozenset({"conftest.py", "pytest.ini", "store.pin"})
WORKFLOWS = ".github/workflows/"
SELECTION_SCRIPTS = frozenset(
    f"scripts/{n}.py" for n in ("coverage_test_map", "mutation_gate", "targeted_pytest", "two_input_lint")
)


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
    register a handler) or changing a default still counts. A cached function
    keeps its body: it runs once, so the trace knows only its first caller."""

    def visit_FunctionDef(self, node):
        if any("cache" in ast.unparse(d) for d in node.decorator_list):
            return node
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


def repo_files(repo: Path) -> dict[str, str]:
    """Blob id of every tracked file."""
    out = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=repo, check=True, capture_output=True, text=True).stdout
    files: dict[str, str] = {}
    for entry in out.split("\x00"):
        if "\t" in entry:
            meta, path = entry.split("\t", 1)
            files[path] = meta.split()[1]
    return files


def repo_texts(repo: Path, files: Iterable[str]) -> dict[str, str]:
    """The text of every tracked ``.py`` file that is in the tree."""
    return {p: (repo / p).read_text("utf-8", "replace") for p in sorted(files) if p.endswith(".py") and (repo / p).is_file()}


def fingerprint(files: Mapping[str, str], texts: Mapping[str, str], src_roots: Sequence[str]) -> dict:
    """Blob id of every tracked file, a source fingerprint of each ``.py``
    file under the source roots, and for each test module and each other ``.py``
    file outside those roots the ``.py`` files that name it (``uses``): a test
    can import helpers from another, or from a file they share. A source file
    that names one is not a user: it says where it is tested, it cannot run it."""
    prefixes = _prefixes(src_roots)
    sources = {p: source_fingerprint(t) for p, t in texts.items() if p.startswith(prefixes)}
    stems: dict[str, list[str]] = {}
    for p in texts:
        if is_test_module(p) or p not in sources:
            path = Path(p)
            stems.setdefault(path.parent.name if path.name == "__init__.py" else path.stem, []).append(p)
    uses: dict[str, list[str]] = {}
    for p, text in texts.items():
        if p in sources and not is_test_module(p):
            continue
        for word in set(re.findall(r"\w+", text)) & set(stems):
            for named in stems[word]:
                if named != p:
                    uses.setdefault(named, []).append(p)
    return {"files": dict(files), "sources": sources, "uses": uses}


def repo_fingerprint(repo: Path, src_roots: Sequence[str]) -> dict:
    files = repo_files(repo)
    return fingerprint(files, repo_texts(repo, files), src_roots)


def _prefixes(roots: Iterable[str]) -> tuple[str, ...]:
    return tuple(r.rstrip("/") + "/" for r in roots)


def _is_fingerprint(fp: object) -> bool:
    return isinstance(fp, dict) and isinstance(fp.get("files"), dict) and isinstance(fp.get("sources"), dict)


def full_run_reason(path: str) -> str | None:
    """Why a change to ``path`` needs the whole suite; ``None`` when it does not."""
    name = Path(path).name
    if path.startswith(WORKFLOWS) or path in SELECTION_SCRIPTS:
        return f"{path} changed and it decides what the checks run"
    if name in RUNS_EVERYTHING or name.startswith("requirements"):
        return f"{path} changed and every test can depend on it"
    return None


def names_file(path: str, unique: bool = True, script: bool = False) -> re.Pattern[str]:
    """Matches a text that imports the module at ``path`` or names the file.

    ``unique`` says no other tracked file has its name; otherwise the name
    counts only next to its folder (``"flow" / "grader.py"``). ``script`` is a
    ``.py`` file outside the source roots: a test loads it by its bare name.
    """
    p = Path(path)
    folder, name = re.escape(p.parent.name), re.escape(p.name)
    alts = [rf"(?<![\w.-]){name}(?![\w-])" if unique else rf"\b{folder}\b[^\w\n]{{1,8}}{name}(?![\w-])"]
    if p.suffix == ".py":
        package = p.name == "__init__.py"
        module = p.parent if package else p
        parent, leaf = re.escape(module.parent.name), re.escape(module.stem)
        alts += [
            rf"\b{parent}\.{leaf}\b" + (r"(?!\.\w)" if package else ""),
            rf"\b{parent}\s+import\s+(?:\([^)]*|[^\n(]*)\b{leaf}\b",
            rf"\bfrom\s+\.+{leaf}\s+import\b",
            rf"\bfrom\s+\.+\s+import\s+(?:\([^)]*|[^\n(]*)\b{leaf}\b",
        ]
        if script and not package:
            alts.append(rf"""["']{leaf}["']|^\s*(?:import|from)\s+{leaf}\b""")
    return re.compile("|".join(alts), re.MULTILINE)


_WALKS = re.compile(r"\b(?:rglob|glob|iterdir|scandir|listdir|ls-files)\b|(?<!\bast\.)\bwalk\b")


def walks_the_repository(text: str) -> bool:
    """True when a file lists folders of the repository itself (not of a
    product it built): it reads files it does not name. A folder is the
    repository's when it is worked out from ``__file__``, a repo root or a
    relative path written out (``Path("tests")``, ``os.walk(".")``)."""
    if not _WALKS.search(text):
        return False
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return True
    known = {"__file__"}

    def from_repo(node: ast.AST) -> bool:
        words = [n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute))]
        return any(w in known or "repo_root" in w.lower() for w in words) or any(
            isinstance(n, ast.Call)
            and getattr(n.func, "id", getattr(n.func, "attr", "")) in ("Path", "walk", "listdir", "scandir")
            and len(n.args) == 1
            and isinstance(n.args[0], ast.Constant)
            and not str(n.args[0].value).startswith("/")
            for n in ast.walk(node)
        )

    given: list[tuple[ast.AST, ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            given += [(t, node.value) for t in node.targets]
        elif isinstance(node, ast.AnnAssign) and node.value:
            given.append((node.target, node.value))
        elif isinstance(node, (ast.For, ast.comprehension)):
            given.append((node.target, node.iter))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.args.defaults:
            last = [*node.args.posonlyargs, *node.args.args][-len(node.args.defaults) :]
            given += [(ast.Name(a.arg), d) for a, d in zip(last, node.args.defaults, strict=True)]
    grew = True
    while grew:
        grew = False
        for target, value in given:
            new = {n.id for n in ast.walk(target) if isinstance(n, ast.Name)} - known
            if new and from_repo(value):
                known |= new
                grew = True
    return any(isinstance(n, ast.Call) and _WALKS.search(ast.unparse(n)) and from_repo(n) for n in ast.walk(tree))


def select_tests(
    baseline_map: dict,
    baseline_fp: object,
    head_fp: dict,
    gate_targets: Sequence[tuple[str, str]],
    test_files: Sequence[str],
    texts: Mapping[str, str] | None = None,
    test_roots: Sequence[str] = (),
    also: Iterable[str] = (),
) -> tuple[list[str] | None, str]:
    """The test files a change can affect, or ``None`` (with the reason) when
    that cannot be told and everything must run.

    ``texts`` holds the text of every ``.py`` file at head. A changed file
    picks: a test module or a helper the tests share, itself and the test
    modules that name it, straight or through another helper; a source
    function, the tests that ran it and those that import its module and name
    it; import-time code (a constant, an import, a new function), the tests
    that ran any function of that file, those that import or name it, and those
    that ran a function elsewhere which uses one of its constants or classes; any
    other file, the tests that name it and the tests of the source files that
    name it. A test that lists the repository's own folders, itself or
    through a script it names, reads files it does not name: it is picked by
    every change. ``also`` is picked as it stands.
    """
    if not baseline_map or not _is_fingerprint(baseline_fp):
        return None, "no usable baseline map"
    texts = texts or {}
    known = set(test_files)
    old_files, new_files = baseline_fp["files"], head_fp["files"]
    old_src, new_src = baseline_fp["sources"], head_fp["sources"]
    changed = [p for p in sorted(set(old_files) | set(new_files)) if old_files.get(p) != new_files.get(p)]
    for path in changed:
        reason = full_run_reason(path)
        if reason:
            return None, reason
    uses: dict[str, set[str]] = {}
    for fp in (baseline_fp, head_fp):
        for named, users in (fp.get("uses") or {}).items():
            uses.setdefault(named, set()).update(users)
    file_names = Counter(Path(p).name for p in new_files)
    sources = {p: t for p, t in texts.items() if p in new_src}

    def ran(path: str) -> set[str]:
        return {t for tests in (baseline_map.get(path) or {}).values() for t in tests}

    def naming(pattern: re.Pattern[str], word: str, among: Iterable[str]) -> set[str]:
        # The plain word first: it settles nearly every text and is far cheaper than the pattern.
        return {p for p in among if word in texts.get(p, "") and pattern.search(texts[p])}

    def names_of(path: str, among: Iterable[str]) -> set[str]:
        script = path not in old_src and path not in new_src
        p = Path(path)
        word = p.name if p.suffix != ".py" else p.parent.name if p.name == "__init__.py" else p.stem
        return naming(names_file(path, file_names[p.name] < 2, script), word, among)

    def of_file(path: str) -> set[str]:
        return ran(path) | names_of(path, known)

    def of_readers(readers: set[str], path: str) -> set[str]:
        return {t for reader in readers if reader != path for t in of_file(reader)}

    def of_value_users(path: str) -> set[str]:
        """The tests that ran a function of another source file which names a
        constant or a class of this one: the value reaches them with no
        function of this file in between."""
        values = _module_values(texts.get(path, ""))
        return {
            t
            for reader in names_of(path, sources) - {path}
            for fn in functions_naming(texts[reader], values)
            for t in (baseline_map.get(reader) or {}).get(fn) or []
        }

    # A test whose baseline run was red may have stopped before it ran the changed code.
    picked: set[str] = {*(baseline_fp.get("red") or []), *also}
    changed_tests: list[str] = []
    for path in changed:
        if is_test_module(path) or (path.endswith(".py") and path.startswith(_prefixes(test_roots))):
            changed_tests.append(path)
        elif path in old_src or path in new_src:
            before, after = old_src.get(path) or {}, new_src.get(path) or {}
            old_fns, new_fns = before.get("functions", {}), after.get("functions", {})
            fns = [n for n in set(old_fns) | set(new_fns) if old_fns.get(n) != new_fns.get(n)]
            tests_of = baseline_map.get(path) or {}
            if before.get("module") != after.get("module") or any(not tests_of.get(n) for n in fns):
                picked |= of_file(path) | of_value_users(path)
            else:
                picked.update(t for n in fns for t in tests_of[n])
                picked |= {t for t in names_of(path, known) if any(re.search(rf"\b{re.escape(n)}\b", texts[t]) for n in fns)}
        else:
            inside = path.startswith(_prefixes(test_roots)) or any(path.startswith(p) for p in _source_folders(new_src))
            hits = names_of(path, known) | of_readers(names_of(path, sources), path)
            if not hits and inside:
                folder = Path(path).parent.name
                quoted = re.compile(rf"""["'/]{re.escape(folder)}["'/]""")
                hits = naming(quoted, folder, known) | of_readers(naming(quoted, folder, sources), path)
                if not hits:
                    return None, f"{path} changed and nothing names it"
            picked |= hits
    seen: set[str] = set()
    while changed_tests:
        path = changed_tests.pop()
        if path in seen:
            continue
        seen.add(path)
        picked.add(path)
        for user in sorted(uses.get(path, ())):
            if Path(user).name in RUNS_EVERYTHING:
                return None, f"{user} names {path}, which changed, and every test can depend on it"
            if is_test_module(user) or not test_roots or user.startswith(_prefixes(test_roots)):
                changed_tests.append(user)
    if changed:
        for path, text in texts.items():
            if path in known:
                picked |= {path} if walks_the_repository(text) else set()
            elif path.startswith("scripts/") and _WALKS.search(text):
                picked |= names_of(path, known)
    for path, name in gate_targets:
        picked.update((baseline_map.get(path) or {}).get(name) or [])
    selected = sorted(picked & known)
    if len(selected) > FULL_RUN_SHARE * len(known):
        return None, f"{len(selected)} of {len(known)} test files selected, over {FULL_RUN_SHARE:.0%}"
    return selected, f"{len(selected)} of {len(known)} test files can differ from the baseline"


def _module_values(text: str) -> set[str]:
    """The names a module gives a value or a class to at its top level."""
    values: set[str] = set()
    for node in _parsed(text).body:
        if isinstance(node, ast.ClassDef):
            values.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            values |= {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return values


@cache
def _function_words(text: str) -> dict[str, set[str]]:
    """Every name each function of a file uses; read once a file, however many changes ask."""
    words: dict[str, set[str]] = {}
    for fn in ast.walk(_parsed(text)):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            words.setdefault(fn.name, set()).update(
                n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(fn) if isinstance(n, (ast.Name, ast.Attribute))
            )
    return words


def functions_naming(text: str, words: set[str]) -> set[str]:
    """The functions of a file whose own text uses one of the names."""
    return {fn for fn, used in _function_words(text).items() if used & words}


def _parsed(text: str) -> ast.Module:
    try:
        return ast.parse(text)
    except SyntaxError:
        return ast.Module(body=[], type_ignores=[])


def _source_folders(sources: Iterable[str]) -> set[str]:
    """The folders that hold source files: a file beside them is the code's own data."""
    return {p.rsplit("/", 1)[0] + "/" for p in sources if "/" in p}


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
        self.current = ""
        #: Test files with a failure: their trace may stop before its end.
        self.red: set[str] = set()

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.red.add(self.current)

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
        self.current = ctx
        self.cov.switch_context(ctx)


def collect(
    repo: Path, src_roots: Sequence[str], test_files: Sequence[str], pytest_args: Sequence[str], workdir: str = "."
) -> tuple[list[Execution], list[str], int]:
    """Run pytest once under coverage with per-FILE dynamic contexts: the
    executions, the test files with a failure, and pytest's exit code.

    ``switch_context(file)`` costs ~60 switches (one per test file), not the
    ~4400 per-test switches of ``--cov-context=test``, so this is ~1.1x instead
    of ~30x. A source line only has a context when a test FILE executed it, so
    a function's body maps to the files that actually ran it (not mere import).
    """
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
        code = pytest.main(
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
    return executions, sorted(plugin.red), int(code)


def plan_run(
    repo: Path,
    src_roots: Sequence[str],
    test_files: Sequence[str],
    gate_base: str | None,
    baseline_dir: str | None,
    head_fp: dict | None,
    test_roots: Sequence[str] = (),
) -> tuple[str, list[str], str]:
    """``(mode, test files to trace, reason)``; mode is ``full``, ``selective`` or ``unused``."""
    from mutation_gate import tests_for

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
    baseline_map = load_mapping(base, MAP_FILE)
    # A function the baseline does not know: the files the gate itself would fall back to.
    unknown = [(p, fn) for p, fn in targets if not (baseline_map.get(p) or {}).get(fn)]
    fallback = {t for p, fn in unknown for t in tests_for(p, fn, repo, test_roots, src_roots)}
    picked, why = select_tests(
        baseline_map, load_mapping(base, FINGERPRINT_FILE), head_fp, targets, test_files,
        repo_texts(repo, head_fp["files"]), test_roots, fallback,
    )
    if picked is None:
        return "full", list(test_files), why
    return "selective", picked, why


def answer_silent(
    mapping: dict[str, dict[str, list[str]]],
    targets: Sequence[tuple[str, str]],
    repo: Path,
    src_roots: Sequence[str],
    test_roots: Sequence[str],
    red: Sequence[str],
) -> list[tuple[str, str]]:
    """Give every function the gate will look up an entry; return those no
    traced test ran.

    For a function the map does not hold, the gate falls back to the files
    that import its module, and a file that fails with no mutant at all then
    "kills" every mutant. The entry is that same fallback without the files
    that were red in this trace, so silence can turn the gate red, never green.
    """
    from mutation_gate import tests_for

    silent = [(p, fn) for p, fn in targets if fn not in (mapping.get(p) or {})]
    for path, fn in silent:
        files = tests_for(path, fn, repo, test_roots, src_roots)
        mapping.setdefault(path, {})[fn] = [t for t in files if t not in red]
    return silent


def find_tests(repo: Path, test_roots: Sequence[str]) -> list[str]:
    """Every test file under the roots, the deepest folder first: pytest drops
    the fixtures of a folder's conftest.py when the files of its parent folder
    are collected before it."""
    found = {p.relative_to(repo).as_posix() for root in test_roots for p in (repo / root).rglob("test_*.py")}
    return sorted(found, key=lambda t: (-t.count("/"), t))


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
    ap.add_argument("--fail-on-red", action="store_true", help="this run is the full suite: a failed test fails it")
    ap.add_argument("--summary", default="", help="markdown file that names the test files with a failure")
    a = ap.parse_args(argv)

    repo = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip())
    test_files = find_tests(repo, a.tests)

    head_fp = repo_fingerprint(repo, a.src) if a.baseline_dir or a.save_dir else None
    mode, selected, reason = plan_run(repo, a.src, test_files, a.gate_base, a.baseline_dir, head_fp, a.tests)
    print(f"map mode: {mode} ({reason}); tracing {len(selected)} of {len(test_files)} test files", flush=True)
    # Everything: the roots themselves, collected as plain pytest does. A part: the deepest folder first.
    run = a.tests if mode == "full" else [t for t in test_files if t in set(selected)]
    executions, red, code = collect(repo, a.src, run, a.pytest_arg, workdir=a.workdir) if selected else ([], [], 0)
    mapping = build_mapping(executions)
    if mode == "selective":
        silent = answer_silent(mapping, gate_targets(repo, a.gate_base, a.src), repo, a.src, a.tests, red)
        for path, fn in silent:
            print(f"no traced test ran {path}::{fn}; the gate gets {len(mapping[path][fn])} file(s) that import it")
    out_path = repo / a.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(mapping, indent=2, sort_keys=True) + "\n", "utf-8")
    n_fns = sum(len(funcs) for funcs in mapping.values())
    print(f"mapping: {len(executions)} executions -> {len(mapping)} files, {n_fns} functions -> {out_path}")
    if mode == "full" and a.save_dir and head_fp is not None:
        save = Path(a.save_dir)
        save.mkdir(parents=True, exist_ok=True)
        head_fp["red"] = red
        (save / MAP_FILE).write_text(json.dumps(mapping, sort_keys=True), "utf-8")
        (save / FINGERPRINT_FILE).write_text(json.dumps(head_fp, sort_keys=True), "utf-8")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"mode={mode}\n")
    if a.summary:
        lines = ["## Full test suite", "", f"{len(test_files)} test files; pytest exit code {code}; files with a failure: {len(red)}", ""]
        Path(a.summary).write_text("\n".join([*lines, *(f"- `{t}`" for t in red)]) + "\n", "utf-8")
    return code if a.fail_on_red else 0


if __name__ == "__main__":
    sys.exit(main())

"""Selective coverage map for the mutation gate: fingerprints, the test
selection against a saved full map, and the run plan (full, selective or
unused)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "scripts" / "mutation_gate.py").is_file())


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cm = _load("coverage_test_map")
_load("mutation_gate")

SRC = "def fee(x):\n    return x + 1\n\n\ndef tax(x):\n    return x * 2\n"


# --- source_fingerprint -------------------------------------------------------


@pytest.mark.parametrize(
    "edited,changed_fn",
    [
        (SRC.replace("x + 1", "x + 2"), "fee"),
        (SRC.replace("x * 2", "x * 3"), "tax"),
    ],
)
def test_a_body_edit_changes_only_that_function(edited, changed_fn):
    before, after = cm.source_fingerprint(SRC), cm.source_fingerprint(edited)
    assert before["module"] == after["module"]
    diff = {n for n in before["functions"] if before["functions"][n] != after["functions"][n]}
    assert diff == {changed_fn}


@pytest.mark.parametrize(
    "edited",
    [
        "# a comment\n" + SRC,
        SRC.replace("    return x + 1\n", "    # why\n    return x + 1\n\n"),
    ],
)
def test_comments_and_blank_lines_change_nothing(edited):
    assert cm.source_fingerprint(edited) == cm.source_fingerprint(SRC)


@pytest.mark.parametrize(
    "edited",
    [
        "import os\n" + SRC,  # an import
        SRC + "\n\ndef extra():\n    return 0\n",  # a new name (can shadow)
        SRC.replace("def tax", "@register\ndef tax"),  # a decorator runs at import
        SRC.replace("def tax", "def levy"),  # a rename
        "class K:\n    def fee(self):\n        return 1\n",  # a method appears
        SRC.replace("def fee(x)", "def fee(x=1)"),  # a default is evaluated at import
        SRC.replace("def tax(x)", "def tax(x, *, k=[])"),  # a keyword-only default
        SRC.replace("def fee(x)", "def fee(x: int)"),  # an annotation can run at import
        SRC.replace("def tax(x)", "def tax(x) -> float"),  # so can the return one
    ],
)
def test_import_time_changes_change_the_module_hash(edited):
    assert cm.source_fingerprint(edited)["module"] != cm.source_fingerprint(SRC)["module"]


@pytest.mark.parametrize("default", ["1", "2"])
def test_a_default_change_changes_the_module_hash_and_a_body_change_does_not(default):
    with_default = SRC.replace("def fee(x)", f"def fee(x={default})")
    other = SRC.replace("def fee(x)", f"def fee(x={default}9)")
    body = with_default.replace("x + 1", "x + 7")
    assert cm.source_fingerprint(other)["module"] != cm.source_fingerprint(with_default)["module"]
    assert cm.source_fingerprint(body)["module"] == cm.source_fingerprint(with_default)["module"]


@pytest.mark.parametrize("decorator,counts", [("@lru_cache(maxsize=1)", True), ("@functools.cache", True), ("@app.get('/x')", False)])
def test_a_cached_functions_body_counts_as_import_time_code(decorator, counts):
    """It runs once a process, so the trace knows only its first caller."""
    text = SRC.replace("def tax", f"{decorator}\ndef tax")
    before, after = cm.source_fingerprint(text), cm.source_fingerprint(text.replace("x * 2", "x * 3"))
    assert (before["module"] != after["module"]) is counts


TWO_CLASSES = "class A:\n    def run(self):\n        return 1\n\n\nclass B:\n    def run(self):\n        return 2\n"


@pytest.mark.parametrize("old,new", [("return 1", "return 3"), ("return 2", "return 4")])
def test_either_of_two_same_named_methods_changes_the_function_hash(old, new):
    before, after = cm.source_fingerprint(TWO_CLASSES), cm.source_fingerprint(TWO_CLASSES.replace(old, new))
    assert before["functions"]["run"] != after["functions"]["run"]
    assert before["module"] == after["module"]


@pytest.mark.parametrize("text", ["def broken(:\n", "x = (\n"])
def test_an_unparsable_file_is_hashed_whole(text):
    fp = cm.source_fingerprint(text)
    assert fp["module"].startswith("text:") and fp["functions"] == {}
    assert cm.source_fingerprint(text + " ")["module"] != fp["module"]


# --- select_tests -------------------------------------------------------------

TESTS = [f"t/test_{c}.py" for c in "abcde"]
MAP = {
    "src/m.py": {"fee": ["t/test_a.py"], "tax": ["t/test_b.py", "t/test_c.py"]},
    "src/n.py": {"go": ["t/test_d.py"]},
}


def _fp(files: dict, sources: dict) -> dict:
    return {"files": dict(files), "sources": {p: cm.source_fingerprint(t) for p, t in sources.items()}}


BASE_FP = _fp(
    {"src/m.py": "b1", "src/n.py": "b2", "README.md": "b3", "store.pin": "b4", **{t: "x" for t in TESTS}},
    {"src/m.py": SRC, "src/n.py": "def go():\n    return 1\n"},
)


#: Head texts: what each file imports or names.
TEXTS = {
    "src/m.py": SRC,
    "src/n.py": "from src import m\n\ndef go():\n    return 1\n",
    "t/test_a.py": "from src.m import fee\n",
    "t/test_b.py": "from src import m\n\ndef test_b():\n    m.tax(1)\n",
    "t/test_c.py": "import src.m as mm\n",
    "t/test_d.py": "from src.n import go\n",
    "t/test_e.py": "PIN = 'rates.json'\n",
}
MANY = [*TESTS, *(f"t/test_z{i}.py" for i in range(20))]


def _pick(head, texts=None, targets=(), tests=MANY, mapping=MAP, base=None):
    return cm.select_tests(mapping, base or BASE_FP, head, targets, tests, TEXTS | (texts or {}), ["t"])


def _head(files: dict | None = None, sources: dict | None = None, drop: tuple = ()) -> dict:
    fp = json.loads(json.dumps(BASE_FP))
    fp["files"].update(files or {})
    fp["sources"].update({p: cm.source_fingerprint(t) for p, t in (sources or {}).items()})
    for p in drop:
        fp["files"].pop(p, None)
    return fp


@pytest.mark.parametrize(
    "edited,want",
    [
        (SRC.replace("x + 1", "x + 2"), ["t/test_a.py"]),
        (SRC.replace("x * 2", "x * 3"), ["t/test_b.py", "t/test_c.py"]),
    ],
)
def test_a_changed_function_picks_its_baseline_tests(edited, want):
    head = _head({"src/m.py": "new"}, {"src/m.py": edited})
    picked, why = cm.select_tests(MAP, BASE_FP, head, [], TESTS)
    assert picked == want
    assert f"{len(want)} of 5" in why


@pytest.mark.parametrize(
    "files,want",
    [
        ({"t/test_e.py": "y"}, ["t/test_e.py"]),  # a changed test file is traced
        ({"t/test_d.py": "y", "t/test_e.py": "y"}, ["t/test_d.py", "t/test_e.py"]),
        ({"backend/tests/test_elsewhere.py": "n"}, []),  # a test outside the roots
    ],
)
def test_changed_tests_are_picked(files, want):
    assert cm.select_tests(MAP, BASE_FP, _head(files), [], TESTS)[0] == want


@pytest.mark.parametrize(
    "uses,changed,want",
    [
        ({"t/test_e.py": ["t/test_a.py"]}, "t/test_e.py", ["t/test_a.py", "t/test_e.py"]),
        # followed through: e is named by b, b by c
        ({"t/test_e.py": ["t/test_b.py"], "t/test_b.py": ["t/test_c.py"]}, "t/test_e.py", ["t/test_b.py", "t/test_c.py", "t/test_e.py"]),
        # a helper outside the traced roots still pulls in the traced test that names it
        ({"x/test_helper.py": ["t/test_d.py"]}, "x/test_helper.py", ["t/test_d.py"]),
        # a module named by nothing pulls in nothing (the rule must not fire)
        ({"t/test_a.py": ["t/test_b.py"]}, "t/test_e.py", ["t/test_e.py"]),
    ],
)
def test_a_changed_test_module_picks_every_test_that_names_it(uses, changed, want):
    head = _head({changed: "new"}) | {"uses": uses}
    assert cm.select_tests(MAP, BASE_FP, head, [], TESTS)[0] == want


@pytest.mark.parametrize("on", ["baseline", "head"])
@pytest.mark.parametrize("user", ["t/test_a.py", "t/test_c.py"])
def test_who_names_a_test_module_is_read_from_both_fingerprints(on, user):
    """A helper deleted at head is still named in the baseline's record."""
    uses = {"t/test_e.py": [user]}
    base = BASE_FP | {"uses": uses} if on == "baseline" else BASE_FP
    head = _head({"t/test_e.py": "new"}) | ({"uses": uses} if on == "head" else {})
    assert cm.select_tests(MAP, base, head, [], TESTS)[0] == sorted([user, "t/test_e.py"])


@pytest.mark.parametrize("changed", ["t/test_e.py", "t/helpers.py"])
@pytest.mark.parametrize("user", ["t/conftest.py", "t/deep/conftest.py"])
def test_what_a_conftest_names_runs_full(user, changed):
    head = _head({changed: "new"}) | {"uses": {changed: ["t/test_a.py", user]}}
    picked, why = cm.select_tests(MAP, BASE_FP, head, [], TESTS, {}, ("t",))
    assert picked is None
    assert why == f"{user} names {changed}, which changed, and every test can depend on it"


@pytest.mark.parametrize("changed,uses,want", [
    # a test module that a helper names: the tests that name the helper, through a second one too
    ("t/test_e.py", {"t/test_e.py": ["t/helpers.py"], "t/helpers.py": ["t/test_a.py", "t/more.py"], "t/more.py": ["t/test_c.py"]},
     ["t/test_a.py", "t/test_c.py", "t/test_e.py"]),
    # the helper itself
    ("t/helpers.py", {"t/helpers.py": ["t/test_b.py", "t/test_d.py"]}, ["t/test_b.py", "t/test_d.py"]),
    # two that name each other come to an end
    ("t/helpers.py", {"t/helpers.py": ["t/more.py"], "t/more.py": ["t/helpers.py", "t/test_c.py"]}, ["t/test_c.py"]),
])
@pytest.mark.parametrize("roots", [(), ("t",)])
def test_a_shared_helper_picks_the_tests_that_reach_it_and_no_other(changed, uses, want, roots):
    head = _head({changed: "new"}) | {"uses": uses}
    assert cm.select_tests(MAP, BASE_FP, head, [], TESTS, {}, ("t",) if not cm.is_test_module(changed) else roots)[0] == want


@pytest.mark.parametrize("helper,importer", [("t/shared/build.py", "from t.shared.build import x\n"), ("t/shared/__init__.py", "from t.shared import x\n")])
def test_who_names_a_helper_is_recorded_and_code_outside_the_tests_is_not_a_user(helper, importer):
    texts = {helper: "x = 1\n", "t/test_a.py": importer, "src/m.py": "# see t.shared.build and shared\n"}
    assert cm.fingerprint({}, texts, ["src"])["uses"][helper] == ["t/test_a.py"]


@pytest.mark.parametrize(
    "path",
    [
        "store.pin",
        "t/conftest.py",
        "t/deep/conftest.py",
        "backend/requirements.txt",
        "backend/requirements.lock",
        "backend/pytest.ini",
        ".github/workflows/ci.yml",
        "scripts/coverage_test_map.py",
        "scripts/mutation_gate.py",
        "scripts/targeted_pytest.py",
    ],
)
def test_what_every_test_depends_on_runs_full(path):
    picked, why = _pick(_head({path: "new"}))
    assert picked is None
    assert why.startswith(f"{path} changed and ")


@pytest.mark.parametrize("path", ["README.md", "frontend/src/App.tsx", "docs/plan.md", "scripts/x.py"])
def test_a_file_nothing_names_outside_the_code_and_the_tests_picks_nothing(path):
    assert _pick(_head({path: "new"}))[0] == []


@pytest.mark.parametrize(
    "path,texts,want",
    [
        ("docs/rates.json", {}, ["t/test_e.py"]),  # a test names it, wherever it is
        # its reader is src/n.py: the tests that ran it or import it
        ("src/limits.json", {"src/n.py": "P = HERE / 'limits.json'\n\ndef go():\n    return 1\n"}, ["t/test_d.py"]),
        # read by a name made at run time: found by its folder
        ("src/cards/fire.json", {"src/n.py": "P = HERE / 'cards'\n"}, ["t/test_d.py"]),
        ("t/data/one.txt", {"t/test_c.py": "D = HERE / 'data'\n"}, ["t/test_c.py"]),
    ],
)
def test_a_data_file_picks_the_tests_that_reach_it(path, texts, want):
    assert _pick(_head({path: "new"}), texts)[0] == want


@pytest.mark.parametrize("path", ["src/cards/fire.json", "t/data/one.txt"])
def test_a_data_file_of_the_code_that_nothing_names_runs_full(path):
    picked, why = _pick(_head({path: "new"}))
    assert picked is None and why == f"{path} changed and nothing names it"


@pytest.mark.parametrize(
    "path,named,want",
    [
        ("one/x.json", "D = R / 'one' / 'x.json'\n", ["t/test_a.py"]),
        ("two/x.json", "D = R / 'one' / 'x.json'\n", []),  # another file of that name
    ],
)
def test_a_file_name_two_files_share_counts_only_beside_its_folder(path, named, want):
    head = _head({"one/x.json": "a", "two/x.json": "b"})
    base = json.loads(json.dumps(head))
    base["files"][path] = "old"
    assert _pick(head, {"t/test_a.py": named}, base=base)[0] == want


NEW_FN = SRC + "\n\ndef extra():\n    return 0\n"


@pytest.mark.parametrize(
    "path,text,want",
    [
        # import-time code of m.py: every test that ran any of its functions
        ("src/m.py", "import os\n" + SRC, ["t/test_a.py", "t/test_b.py", "t/test_c.py"]),
        ("src/m.py", NEW_FN, ["t/test_a.py", "t/test_b.py", "t/test_c.py"]),
        ("src/n.py", "LIMIT = 2\n\ndef go():\n    return 1\n", ["t/test_d.py"]),
        # a new file: who imports it
        ("src/o.py", "def z():\n    return 0\n", ["t/test_e.py"]),
    ],
)
def test_import_time_code_picks_the_files_tests_and_its_importers(path, text, want):
    head = _head({path: "new"}, {path: text})
    picked, why = _pick(head, {path: text, "t/test_e.py": "from src.o import z\n"})
    assert picked == want
    assert f"{len(want)} of 25" in why


@pytest.mark.parametrize("imports,want", [("from src.o import z\n", ["t/test_e.py"]), ("import json\n", [])])
def test_a_test_that_imports_a_changed_module_is_picked_though_the_map_is_silent(imports, want):
    base = json.loads(json.dumps(BASE_FP))
    base["files"]["src/o.py"], base["sources"]["src/o.py"] = "b", cm.source_fingerprint("def z():\n    return 0\n")
    head = _head({"src/o.py": "new"}, {"src/o.py": "def z():\n    return 9\n"})
    assert _pick(head, {"src/o.py": "", "t/test_e.py": imports}, base=base)[0] == want


@pytest.mark.parametrize("path,want", [("src/values.py", ["t/test_d.py"]), ("src/other.py", [])])
def test_a_file_of_values_picks_the_tests_of_the_code_that_imports_it(path, want):
    text = "LIMIT = 3\n"
    head = _head({path: "new"}, {path: text})
    texts = {path: text, "src/n.py": "from .values import LIMIT\n\ndef go():\n    return LIMIT\n"}
    assert _pick(head, texts)[0] == want


@pytest.mark.parametrize("body,want", [("return Card(1)", ["t/test_d.py"]), ("return 1", [])])
def test_only_a_function_that_uses_the_value_brings_its_tests(body, want):
    text = "class Card:\n    pass\n\n\nRATE: int = 4\n"
    head = _head({"src/o.py": "new"}, {"src/o.py": text})
    texts = {"src/o.py": text, "src/n.py": f"from src.o import Card\n\ndef go():\n    {body}\n"}
    assert _pick(head, texts)[0] == want


@pytest.mark.parametrize(
    "fn_edit,want",
    [
        # test_c imports the module and names the function in another file than the map's
        (("x + 1", "x + 2"), ["t/test_a.py", "t/test_c.py"]),
        (("x * 2", "x * 3"), ["t/test_b.py", "t/test_c.py"]),
    ],
)
def test_a_changed_function_also_picks_the_tests_that_import_and_name_it(fn_edit, want):
    head = _head({"src/m.py": "new"}, {"src/m.py": SRC.replace(*fn_edit)})
    assert _pick(head, {"t/test_c.py": "import src.m as mm\nmm.fee\nmm.tax\n"})[0] == want


@pytest.mark.parametrize("gone", ["src/m.py", "src/n.py"])
def test_a_removed_source_file_picks_the_tests_that_ran_it(gone):
    head = _head(drop=(gone,))
    head["sources"].pop(gone)
    want = {"src/m.py": ["t/test_a.py", "t/test_b.py", "t/test_c.py"], "src/n.py": ["t/test_d.py"]}[gone]
    assert _pick(head)[0] == want


@pytest.mark.parametrize("red,want", [(["t/test_c.py"], ["t/test_c.py"]), ([], [])])
def test_a_test_file_that_was_red_in_the_baseline_is_always_picked(red, want):
    assert _pick(_head(), base=BASE_FP | {"red": red})[0] == want


LISTS_REPO = "ROOT = Path(__file__).parents[1]\n\ndef test_a():\n    list((ROOT / 'src').rglob('*.py'))\n"


@pytest.mark.parametrize(
    "text,walks",
    [
        (LISTS_REPO, True),
        ("def tracked(root=ROOT):\n    run(['git', 'ls-files'], cwd=root)\n\nROOT = Path(__file__).parent\n", True),
        ("for d in (Path(__file__).parent, X):\n    d.iterdir()\n", True),
        ("tests_dir = Path('tests')\nfor p in tests_dir.rglob('*.py'):\n    pass\n", True),  # a relative path
        ("import os\nfor r, d, f in os.walk('.'):\n    pass\n", True),
        ("def test_a(tmp_path):\n    list(tmp_path.rglob('*'))\n", False),  # a folder it made
        ("def test_a(tmp_path):\n    p = Path('a.txt')\n    list(tmp_path.iterdir())\n", False),
        ("import ast\nT = ast.parse(Path(__file__).read_text())\nN = list(ast.walk(T))\n", False),
        ("ROOT = Path(__file__).parent\n(ROOT / 'a.py').read_text()\n", False),
    ],
)
def test_which_tests_list_the_repositorys_own_folders(text, walks):
    assert cm.walks_the_repository(text) is walks


@pytest.mark.parametrize(
    "changed,want",
    [
        ({"src/data/x.json": "n"}, ["t/test_a.py", "t/test_b.py", "t/test_d.py"]),
        ({"t/test_e.py": "n"}, ["t/test_a.py", "t/test_b.py", "t/test_e.py"]),  # they may list the tests too
        ({}, []),
    ],
)
def test_a_test_that_lists_the_repository_is_picked_by_any_change(changed, want):
    """Itself (a), or through a script it names (b)."""
    texts = {
        "t/test_a.py": LISTS_REPO,
        "t/test_b.py": "load('scan')\n",
        "scripts/scan.py": "import os\nfor r, d, f in os.walk('.'):\n    pass\n",
        "src/n.py": "D = HERE / 'data'\n",
    }
    assert _pick(_head(changed), texts)[0] == want


@pytest.mark.parametrize(
    "text,named",
    [
        ("from app.flow import grader\n", True),
        ("from app.flow import (\n    chat,\n    grader,\n)\n", True),  # over several lines
        ("import app.flow.grader as g\n", True),
        ("monkeypatch.setattr('app.flow.grader.run', x)\n", True),
        ("P = ROOT / 'flow' / 'grader.py'\n", True),
        ("role = 'grader'\n", False),  # a word, not the module
        ("from app.build import grader_notes\n", False),
        ("from app.flow import (\n    chat,\n)\ngrader = 1\n", False),
    ],
)
def test_what_names_a_module(text, named):
    assert bool(cm.names_file("backend/app/flow/grader.py").search(text)) is named


@pytest.mark.parametrize("text,named", [("load('scan')\n", True), ("import scan\n", True), ("we scan it\n", False)])
def test_a_script_is_named_by_its_bare_name(text, named):
    assert bool(cm.names_file("scripts/scan.py", True, True).search(text)) is named


@pytest.mark.parametrize(
    "targets,want",
    [
        ([("src/n.py", "go")], ["t/test_d.py"]),
        ([("src/m.py", "fee"), ("src/n.py", "go")], ["t/test_a.py", "t/test_d.py"]),
    ],
)
def test_a_gate_target_with_no_code_change_still_gets_its_baseline_tests(targets, want):
    """A comment-only edit leaves the AST unchanged, yet the gate mutates the
    function: its baseline tests must be in the map."""
    assert cm.select_tests(MAP, BASE_FP, _head(), targets, TESTS)[0] == want


@pytest.mark.parametrize(
    "baseline_map,baseline_fp",
    [
        ({}, BASE_FP),  # no map
        (MAP, {}),  # no fingerprint
        (MAP, {"files": [], "sources": {}}),  # wrong shape
    ],
)
def test_no_usable_baseline_runs_full(baseline_map, baseline_fp):
    picked, why = cm.select_tests(baseline_map, baseline_fp, _head(), [("src/m.py", "fee")], TESTS)
    assert picked is None and why == "no usable baseline map"


@pytest.mark.parametrize(
    "n_tests,full",
    [
        (5, False),  # 3 of 5 = 60%: at the line, still selective
        (4, True),  # 3 of 4 = 75%: over it
    ],
)
def test_a_selection_over_the_share_runs_full(n_tests, full):
    tests = TESTS[:n_tests]
    picked, why = cm.select_tests(MAP, BASE_FP, _head(), [("src/m.py", "fee"), ("src/m.py", "tax")], tests)
    assert (picked is None) is full
    if full:
        assert "over 60%" in why
    else:
        assert picked == ["t/test_a.py", "t/test_b.py", "t/test_c.py"]


@pytest.mark.parametrize("known", [TESTS[1:], [t for t in TESTS if t != "t/test_c.py"]])
def test_a_test_file_gone_at_head_is_not_traced(known):
    picked, _ = cm.select_tests(MAP, BASE_FP, _head(), [("src/m.py", "fee"), ("src/m.py", "tax")], known)
    assert set(picked) <= set(known)
    assert picked == sorted({"t/test_a.py", "t/test_b.py", "t/test_c.py"} & set(known))


# --- plan_run and main, on a real git repository -------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "t").mkdir()
    (tmp_path / "src" / "m.py").write_text(SRC, "utf-8")
    (tmp_path / "t" / "test_a.py").write_text("def test_a():\n    pass\n", "utf-8")
    (tmp_path / "t" / "test_b.py").write_text("def test_b():\n    pass\n", "utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def _save_baseline(repo: Path, mapping: dict) -> Path:
    d = repo.parent / "baseline"
    d.mkdir(exist_ok=True)
    (d / cm.MAP_FILE).write_text(json.dumps(mapping), "utf-8")
    (d / cm.FINGERPRINT_FILE).write_text(json.dumps(cm.repo_fingerprint(repo, ["src"])), "utf-8")
    return d


def _commit(repo: Path, path: str, text: str) -> None:
    (repo / path).write_text(text, "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")


TEST_FILES = ["t/test_a.py", "t/test_b.py"]
REPO_MAP = {"src/m.py": {"fee": ["t/test_a.py"], "tax": ["t/test_b.py"]}}


@pytest.mark.parametrize(
    "edited,want",
    [(SRC.replace("x + 1", "x + 2"), ["t/test_a.py"]), (SRC.replace("x * 2", "x * 3"), ["t/test_b.py"])],
)
def test_plan_is_selective_for_a_changed_body(repo, edited, want):
    base = _git(repo, "rev-parse", "HEAD")
    baseline = _save_baseline(repo, REPO_MAP)
    _commit(repo, "src/m.py", edited)
    head_fp = cm.repo_fingerprint(repo, ["src"])
    mode, selected, _ = cm.plan_run(repo, ["src"], TEST_FILES, base, str(baseline), head_fp)
    assert (mode, selected) == ("selective", want)


@pytest.mark.parametrize("path", ["t/test_a.py", "NOTES.md"])
def test_plan_is_unused_when_no_source_function_changed(repo, path):
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, path, "def test_a():\n    assert 1\n")
    mode, selected, why = cm.plan_run(repo, ["src"], TEST_FILES, base, None, None)
    assert (mode, selected) == ("unused", [])
    assert "no changed function" in why


@pytest.mark.parametrize(
    "gate_base,baseline,reason",
    [
        (None, True, "no gate base given"),
        ("HEAD", False, "no baseline given"),
        ("0" * 40, True, "the gate's diff could not be read"),
    ],
)
def test_plan_runs_full_without_what_selection_needs(repo, gate_base, baseline, reason):
    base = _git(repo, "rev-parse", "HEAD")
    bdir = str(_save_baseline(repo, REPO_MAP)) if baseline else None
    _commit(repo, "src/m.py", SRC.replace("x + 1", "x + 5"))
    gb = base if gate_base == "HEAD" else gate_base
    mode, selected, why = cm.plan_run(repo, ["src"], TEST_FILES, gb, bdir, cm.repo_fingerprint(repo, ["src"]))
    assert (mode, selected) == ("full", TEST_FILES)
    assert why.startswith(reason)


@pytest.mark.parametrize("save", [True, False])
def test_main_saves_a_baseline_only_from_a_full_run(repo, tmp_path_factory, monkeypatch, save):
    """A full run writes map + fingerprint to --save-dir and says mode=full;
    an unused run writes neither and says mode=unused."""
    out_dir = tmp_path_factory.mktemp("out")
    gh_out = out_dir / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(cm, "collect", lambda repo, src, tests, args, workdir=".": ([("t/test_a.py", "src/m.py", "fee")], [], 0))
    base = _git(repo, "rev-parse", "HEAD")
    args = ["--src", "src", "--tests", "t", "--out", str(out_dir / "map.json"), "--save-dir", str(out_dir / "save")]
    if save:
        want_mode = "full"  # no --gate-base: nothing to select against
    else:
        _commit(repo, "t/test_b.py", "def test_b():\n    assert 2\n")
        args += ["--gate-base", base]
        want_mode = "unused"
    assert cm.main(args) == 0
    assert gh_out.read_text("utf-8") == f"mode={want_mode}\n"
    assert (out_dir / "save" / cm.MAP_FILE).is_file() is save
    if save:
        saved = json.loads((out_dir / "save" / cm.FINGERPRINT_FILE).read_text("utf-8"))
        assert "src/m.py" in saved["sources"] and "t/test_a.py" in saved["files"]
        assert json.loads((out_dir / "map.json").read_text("utf-8")) == {"src/m.py": {"fee": ["t/test_a.py"]}}
    else:
        assert json.loads((out_dir / "map.json").read_text("utf-8")) == {}


@pytest.mark.parametrize("body,code,red", [("assert 1", 0, []), ("assert 0", 1, ["t/test_b.py"])])
def test_a_full_suite_run_fails_on_a_red_test_and_still_saves_its_map(repo, tmp_path_factory, body, code, red):
    """The real tracer, in its own process (this one may be traced itself)."""
    out = tmp_path_factory.mktemp("out")
    _commit(repo, "t/test_b.py", f"import sys\nsys.path.insert(0, 'src')\nfrom m import tax\n\n\ndef test_b():\n    tax(1)\n    {body}\n")
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "coverage_test_map.py"), "--src", "src", "--tests", "t", "--out", str(out / "map.json"),
         "--save-dir", str(out / "save"), "--fail-on-red", "--summary", str(out / "s.md")],
        cwd=repo, capture_output=True, text=True, check=False, env={k: v for k, v in os.environ.items() if k != "GITHUB_OUTPUT"},
    )
    assert done.returncode == code, done.stdout + done.stderr
    assert json.loads((out / "save" / cm.MAP_FILE).read_text("utf-8"))["src/m.py"]["tax"] == ["t/test_b.py"]
    assert json.loads((out / "save" / cm.FINGERPRINT_FILE).read_text("utf-8"))["red"] == red
    assert [ln for ln in (out / "s.md").read_text("utf-8").splitlines() if ln.startswith("- ")] == [f"- `{t}`" for t in red]


# --- the faults a selection must not hide, on a real git repository ------------


@pytest.mark.parametrize(
    "helper_text,users",
    [
        ("from t.test_b import helper\n\ndef test_a():\n    helper()\n", {"t/test_b.py": ["t/test_a.py"]}),
        ("import t.test_b as tb\n\ndef test_a():\n    tb.helper()\n", {"t/test_b.py": ["t/test_a.py"]}),
        ("def test_a():\n    assert 1\n", {}),  # names nothing: nothing recorded
    ],
)
def test_repo_fingerprint_records_who_names_a_test_module(repo, helper_text, users):
    _commit(repo, "t/test_a.py", helper_text)
    assert cm.repo_fingerprint(repo, ["src"])["uses"] == users


@pytest.mark.parametrize("gone", ["src/m.py", "t/test_a.py"])
def test_a_tracked_file_missing_from_the_tree_is_not_read(repo, gone):
    (repo / gone).unlink()
    fp = cm.repo_fingerprint(repo, ["src"])
    assert gone in fp["files"]  # still tracked
    assert gone not in fp["sources"]


@pytest.mark.parametrize("name", ["test_m.py", "m_test.py"])
def test_a_test_module_under_a_source_root_is_not_a_gate_target(repo, name):
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "src" / name).write_text("def check():\n    return 1\n", "utf-8")
    _commit(repo, "src/m.py", SRC.replace("x + 1", "x + 9"))
    assert cm.gate_targets(repo, base, ["src"]) == [("src/m.py", "fee")]


@pytest.mark.parametrize("broken", ["def fee(x:\n    return x\n", "def fee(x):\n    return (x\n"])
def test_plan_runs_full_when_a_changed_source_does_not_parse(repo, broken):
    base = _git(repo, "rev-parse", "HEAD")
    bdir = str(_save_baseline(repo, REPO_MAP))
    _commit(repo, "src/m.py", broken)
    mode, selected, why = cm.plan_run(repo, ["src"], TEST_FILES, base, bdir, cm.repo_fingerprint(repo, ["src"]))
    assert (mode, selected) == ("full", TEST_FILES)
    assert why == "the gate's diff could not be read (SyntaxError)"


@pytest.mark.parametrize("edit", ["x + 1", "x * 2"])
def test_plan_runs_full_with_a_baseline_but_no_head_fingerprint(repo, edit):
    base = _git(repo, "rev-parse", "HEAD")
    bdir = str(_save_baseline(repo, REPO_MAP))
    _commit(repo, "src/m.py", SRC.replace(edit, edit + " + 0"))
    mode, selected, why = cm.plan_run(repo, ["src"], TEST_FILES, base, bdir, None)
    assert (mode, selected, why) == ("full", TEST_FILES, "no baseline given")


@pytest.mark.parametrize(
    "a_names_b,want",
    [
        (True, ["t/test_a.py", "t/test_b.py"]),  # test_a uses test_b's helper: both
        (False, ["t/test_b.py"]),  # nobody names test_b: only itself
    ],
)
def test_plan_traces_the_tests_that_use_a_changed_helper(repo, a_names_b, want):
    """The helper change reroutes test_a into ``tax``; the baseline listed only
    test_b under ``tax``, so test_a must be traced too."""
    if a_names_b:
        _commit(repo, "t/test_a.py", "from t.test_b import helper\n\n\ndef test_a():\n    helper()\n")
    base = _git(repo, "rev-parse", "HEAD")
    baseline = _save_baseline(repo, REPO_MAP)
    (repo / "t" / "test_b.py").write_text("def helper():\n    return 2\n\n\ndef test_b():\n    pass\n", "utf-8")
    _commit(repo, "src/m.py", SRC.replace("x * 2", "x * 4"))
    known = [*TEST_FILES, "t/test_c.py", "t/test_d.py"]  # 2 of 4 stays under the full-run share
    mode, selected, _ = cm.plan_run(repo, ["src"], known, base, str(baseline), cm.repo_fingerprint(repo, ["src"]))
    assert (mode, selected) == ("selective", want)


@pytest.mark.parametrize("data", ["src/flag.md", "src/rates.json"])
def test_plan_runs_full_when_the_codes_own_data_changes_and_nothing_names_it(repo, data):
    base = _git(repo, "rev-parse", "HEAD")
    baseline = _save_baseline(repo, REPO_MAP)
    (repo / data).write_text("on\n", "utf-8")
    _commit(repo, "src/m.py", SRC.replace("x + 1", "x + 3"))
    mode, selected, why = cm.plan_run(repo, ["src"], TEST_FILES, base, str(baseline), cm.repo_fingerprint(repo, ["src"]), ["t"])
    assert (mode, selected) == ("full", TEST_FILES)
    assert why == f"{data} changed and nothing names it"


@pytest.mark.parametrize("importer,want", [("t/test_a.py", ["t/test_a.py"]), ("t/test_b.py", ["t/test_b.py"])])
def test_plan_traces_the_files_the_gate_would_fall_back_to_for_a_new_function(repo, importer, want):
    base = _git(repo, "rev-parse", "HEAD")
    baseline = _save_baseline(repo, {"src/other.py": {"x": []}})
    (repo / importer).write_text("from m import extra\n\n\ndef test_x():\n    extra()\n", "utf-8")
    _commit(repo, "src/m.py", NEW_FN)
    known = [*TEST_FILES, "t/test_c.py", "t/test_d.py"]
    mode, selected, _ = cm.plan_run(repo, ["src"], known, base, str(baseline), cm.repo_fingerprint(repo, ["src"]), ["t"])
    assert (mode, selected) == ("selective", want)


@pytest.mark.parametrize(
    "red,want",
    [
        ([], ["t/test_a.py", "t/test_b.py"]),
        # test_b fails with no mutant at all: it would "kill" any mutant
        (["t/test_b.py"], ["t/test_a.py"]),
        (["t/test_a.py", "t/test_b.py"], []),  # nobody is left: the gate says uncovered, red
    ],
)
def test_a_silent_function_gets_the_healthy_files_that_import_its_module(repo, red, want):
    for t in ("a", "b"):
        (repo / "t" / f"test_{t}.py").write_text("from m import fee, tax\n", "utf-8")
    mapping = {"src/m.py": {"fee": ["t/test_b.py"]}}
    silent = cm.answer_silent(mapping, [("src/m.py", "fee"), ("src/m.py", "tax")], repo, ["src"], ["t"], red)
    assert silent == [("src/m.py", "tax")]
    assert mapping == {"src/m.py": {"fee": ["t/test_b.py"], "tax": want}}
    gate = _load("mutation_gate")
    assert gate.tests_for("src/m.py", "tax", repo, ["t"], ["src"], mapping) == want


@pytest.mark.parametrize("roots,want", [
    (["t"], ["t/deep/test_z.py", "t/test_a.py", "t/test_b.py"]),
    (["t/deep"], ["t/deep/test_z.py"]),
])
def test_the_deepest_test_folder_comes_first(repo, roots, want):
    (repo / "t" / "deep").mkdir()
    (repo / "t" / "deep" / "test_z.py").write_text("", "utf-8")
    assert cm.find_tests(repo, roots) == want


@pytest.mark.parametrize("other_dir", ["t2", "t/deep"])
def test_two_test_modules_with_one_name_are_both_recorded(repo, other_dir):
    (repo / other_dir).mkdir(parents=True)
    (repo / other_dir / "test_b.py").write_text("def test_b2():\n    pass\n", "utf-8")
    _commit(repo, "t/test_a.py", "import test_b\n\n\ndef test_a():\n    pass\n")
    uses = cm.repo_fingerprint(repo, ["src"])["uses"]
    # t/test_b.py says "test_b" too, so it may import the other one: recorded (more, never fewer)
    assert uses == {"t/test_b.py": ["t/test_a.py"], f"{other_dir}/test_b.py": ["t/test_a.py", "t/test_b.py"]}

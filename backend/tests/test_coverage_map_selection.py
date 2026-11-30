"""Selective coverage map for the mutation gate: fingerprints, the test
selection against a saved full map, and the run plan (full, selective or
unused)."""

from __future__ import annotations

import importlib.util
import json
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


@pytest.mark.parametrize("user", ["src/m.py", "t/conftest.py"])
def test_a_test_module_named_by_a_non_test_runs_full(user):
    head = _head({"t/test_e.py": "new"}) | {"uses": {"t/test_e.py": ["t/test_a.py", user]}}
    picked, why = cm.select_tests(MAP, BASE_FP, head, [], TESTS)
    assert picked is None
    assert why == f"{user} names the changed test module t/test_e.py"


@pytest.mark.parametrize(
    "head",
    [
        _head({"store.pin": "new"}),  # a data / pin file
        _head({"README.md": "new"}),  # product code can read a .md
        _head({"t/test_e.py": "y", "src/BRIEF.md": "z"}),  # next to a test change
        _head({"t/conftest.py": "new"}),  # a conftest is not a test file
        _head({"scripts/x.py": "new"}),  # a .py outside the source roots
    ],
)
def test_a_change_the_selection_cannot_follow_runs_full(head):
    picked, why = cm.select_tests(MAP, BASE_FP, head, [], TESTS)
    assert picked is None
    assert "is not a source function or a test module" in why


@pytest.mark.parametrize(
    "head",
    [
        _head({"src/m.py": "new"}, {"src/m.py": "import os\n" + SRC}),  # import added
        _head({"src/o.py": "new"}, {"src/o.py": "def z():\n    return 0\n"}),  # new source file
        _head(drop=("src/n.py",)) | {"sources": {"src/m.py": BASE_FP["sources"]["src/m.py"]}},  # removed
    ],
)
def test_import_time_change_in_a_source_runs_full(head):
    picked, why = cm.select_tests(MAP, BASE_FP, head, [], TESTS)
    assert picked is None
    assert "import-time code of src/" in why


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
    monkeypatch.setattr(cm, "collect", lambda repo, src, tests, args, workdir=".": [(tests[0], "src/m.py", "fee")])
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
def test_plan_runs_full_when_a_data_file_changes_with_a_function(repo, data):
    base = _git(repo, "rev-parse", "HEAD")
    baseline = _save_baseline(repo, REPO_MAP)
    (repo / data).write_text("on\n", "utf-8")
    _commit(repo, "src/m.py", SRC.replace("x + 1", "x + 3"))
    mode, selected, why = cm.plan_run(repo, ["src"], TEST_FILES, base, str(baseline), cm.repo_fingerprint(repo, ["src"]))
    assert (mode, selected) == ("full", TEST_FILES)
    assert why == f"{data} changed and is not a source function or a test module"


@pytest.mark.parametrize("other_dir", ["t2", "t/deep"])
def test_two_test_modules_with_one_name_are_both_recorded(repo, other_dir):
    (repo / other_dir).mkdir(parents=True)
    (repo / other_dir / "test_b.py").write_text("def test_b2():\n    pass\n", "utf-8")
    _commit(repo, "t/test_a.py", "import test_b\n\n\ndef test_a():\n    pass\n")
    uses = cm.repo_fingerprint(repo, ["src"])["uses"]
    # t/test_b.py says "test_b" too, so it may import the other one: recorded (more, never fewer)
    assert uses == {"t/test_b.py": ["t/test_a.py"], f"{other_dir}/test_b.py": ["t/test_a.py", "t/test_b.py"]}

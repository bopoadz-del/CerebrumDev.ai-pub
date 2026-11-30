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
    ],
)
def test_import_time_changes_change_the_module_hash(edited):
    assert cm.source_fingerprint(edited)["module"] != cm.source_fingerprint(SRC)["module"]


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
        ({"t/test_e.py": "y", "README.md": "z"}, ["t/test_e.py"]),  # a .md is not
        ({"README.md": "z"}, []),
        ({"backend/tests/test_elsewhere.py": "n"}, []),  # a test outside the roots
    ],
)
def test_changed_tests_are_picked_and_docs_are_not(files, want):
    assert cm.select_tests(MAP, BASE_FP, _head(files), [], TESTS)[0] == want


@pytest.mark.parametrize(
    "head",
    [
        _head({"store.pin": "new"}),  # a data / pin file
        _head({"t/conftest.py": "new"}),  # a conftest is not a test file
        _head({"scripts/x.py": "new"}),  # a .py outside the source roots
    ],
)
def test_a_change_the_selection_cannot_follow_runs_full(head):
    picked, why = cm.select_tests(MAP, BASE_FP, head, [], TESTS)
    assert picked is None
    assert "is not a source function" in why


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

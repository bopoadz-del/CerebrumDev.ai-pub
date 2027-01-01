"""A pull request runs the tests its change can affect, and says what it left
out: scripts/targeted_pytest.py, scripts/changed_paths.py and the two
workflows that use them."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "scripts" / "mutation_gate.py").is_file())


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_load("mutation_gate")
cm = _load("coverage_test_map")
tp = _load("targeted_pytest")
cp = _load("changed_paths")

SRC = "def fee(x):\n    return x + 1\n\n\ndef tax(x):\n    return x * 2\n"
TESTS = {
    "b/t/test_fee.py": "from s.m import fee\n\n\ndef test_fee():\n    assert fee(1) == 2\n",
    "b/t/test_tax.py": "from s.m import tax\n\n\ndef test_tax():\n    assert tax(2) == 4\n",
    "b/t/deep/test_other.py": "def test_other():\n    assert True\n",
    "b/t/deep/test_image.py": "D = 'docker-entrypoint.sh'\n\n\ndef test_image():\n    assert D\n",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(repo: Path, files: dict) -> None:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with one source file, four test files and a saved baseline."""
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    _write(r, {"b/s/__init__.py": "", "b/s/m.py": SRC, "b/pytest.ini": "[pytest]\npythonpath = .\n", "README.md": "x\n", **TESTS})
    base = tmp_path / "base"
    base.mkdir()
    (base / cm.MAP_FILE).write_text(json.dumps({"b/s/m.py": {"fee": ["b/t/test_fee.py"], "tax": ["b/t/test_tax.py"]}}), "utf-8")
    (base / cm.FINGERPRINT_FILE).write_text(json.dumps(cm.repo_fingerprint(r, ["b/s"])), "utf-8")
    monkeypatch.chdir(r)
    return r


def _run(repo: Path, *extra: str) -> tuple[int, str]:
    out = repo.parent / "summary.md"
    out.unlink(missing_ok=True)
    code = tp.main(["--baseline-dir", str(repo.parent / "base"), "--src", "b/s", "--tests", "b/t", "--workdir", "b", "--summary", str(out), *extra])
    return code, out.read_text("utf-8")


@pytest.mark.parametrize(
    "edit,code,ran",
    [
        (("x + 1", "1 + x"), 0, "b/t/test_fee.py"),
        (("x + 1", "x + 5"), 1, "b/t/test_fee.py"),  # broken: its test runs and is red
        (("x * 2", "x * 3"), 1, "b/t/test_tax.py"),
    ],
)
def test_a_changed_function_runs_its_own_test_and_a_break_is_red(repo, edit, code, ran):
    _write(repo, {"b/s/m.py": SRC.replace(*edit)})
    got, text = _run(repo)
    assert got == code
    assert "## Backend tests: 1 of 4 files" in text
    files_run = text.split("Files run")[1]
    assert f"- `{ran}`" in files_run and files_run.count("- `") == 1


@pytest.mark.parametrize(
    "files,why",
    [
        ({"b/t/conftest.py": ""}, "b/t/conftest.py changed and every test can depend on it"),
        ({"store.pin": "1"}, "store.pin changed and every test can depend on it"),
        ({".github/workflows/ci.yml": "a: 1"}, ".github/workflows/ci.yml changed and it decides what the checks run"),
    ],
)
def test_the_whole_suite_runs_and_says_why(repo, monkeypatch, files, why):
    _write(repo, files)
    calls = []
    real = subprocess.run
    monkeypatch.setattr(tp.subprocess, "run", lambda cmd, **k: calls.append(cmd) or type("P", (), {"returncode": 0, "stdout": ""}) if "pytest" in cmd else real(cmd, **k))
    code, text = _run(repo)
    assert code == 0 and text == f"## Backend tests: all 4 files\n\nWhy all: {why}.\n"
    ran = [arg for c in calls for arg in c if arg.endswith(".py")]
    assert sorted(ran) == sorted(t.removeprefix("b/") for t in TESTS)


@pytest.mark.parametrize("count,parts,sizes", [(7, 3, [3, 2, 2]), (2, 3, [1, 1]), (0, 3, [])])
def test_every_test_file_is_in_exactly_one_part(count, parts, sizes):
    tests = [f"t{n}.py" for n in range(count)]
    got = tp.split(tests, parts)
    assert [len(p) for p in got] == sizes
    assert sorted(t for p in got for t in p) == tests


@pytest.mark.parametrize("broken", [None, *sorted(TESTS)])
def test_the_whole_suite_is_red_when_any_one_file_is(repo, broken):
    _write(repo, {"store.pin": "1", **({broken: "def test_x():\n    assert False\n"} if broken else {})})
    assert _run(repo)[0] == (1 if broken else 0)


@pytest.mark.parametrize("emptied,code", [(["b/t/test_fee.py"], 0), (sorted(TESTS), 5)])
def test_a_file_without_a_test_passes_and_a_suite_without_one_does_not(repo, emptied, code):
    _write(repo, {"store.pin": "1", **dict.fromkeys(emptied, "X = 1\n")})
    assert _run(repo)[0] == code


@pytest.mark.parametrize("where", ["Path('left.txt')", "Path(tempfile.gettempdir()) / 'left.txt'"])
def test_the_parts_do_not_see_each_others_files(repo, where):
    """Each of the three parts writes the same file and must be the first to."""
    body = f"import tempfile\nfrom pathlib import Path\n\n\ndef test_x():\n    with ({where}).open('x') as fh:\n        fh.write('x')\n"
    _write(repo, {"store.pin": "1", **dict.fromkeys(sorted(TESTS)[:3], body)})
    assert _run(repo)[0] == 0
    assert not (repo / "b" / "left.txt").exists()


@pytest.mark.parametrize("missing", [cm.MAP_FILE, cm.FINGERPRINT_FILE])
def test_no_baseline_selects_everything(repo, missing):
    (repo.parent / "base" / missing).unlink()
    tests, selected, why, _ = tp.choose(repo, ["b/s"], ["b/t"], str(repo.parent / "base"))
    assert selected is None and why == "no usable baseline map" and len(tests) == 4


@pytest.mark.parametrize("path", ["README.md", "docs/a.md"])
def test_a_change_no_test_reads_runs_nothing_and_is_green(repo, path):
    _write(repo, {path: "new\n"})
    code, text = _run(repo)
    assert code == 0 and "## Backend tests: 0 of 4 files" in text


@pytest.mark.parametrize("only,code", [("b/t/test_fee.py", 1), ("b/t/test_tax.py", 0)])
def test_only_runs_a_named_file_when_it_is_selected(repo, only, code):
    _write(repo, {"b/s/m.py": SRC.replace("x + 1", "x + 5")})
    assert _run(repo, "--only", only)[0] == code


@pytest.mark.parametrize("picked,ran,left", [(["b/t/deep/test_image.py"], 1, 0), (["b/t/test_fee.py"], 0, 1)])
def test_the_summary_names_the_tests_a_deploy_depends_on(picked, ran, left):
    text = tp.summary(sorted(TESTS), picked, "why", TESTS)
    assert f"run here ({ran}):" in text and f"left to master ({left}):" in text
    assert text.split("<details>")[0].count("`b/t/deep/test_image.py`") == 1


# --- changed_paths ------------------------------------------------------------


@pytest.mark.parametrize(
    "changed,hits",
    [
        (["frontend/src/a.tsx"], ["frontend/src/a.tsx"]),
        (["frontend_notes.md", "docs/frontend/x"], []),
        (["Dockerfile"], ["Dockerfile"]),
        (["infra/Dockerfile"], []),
        ([".github/workflows/ci.yml"], [".github/workflows/ci.yml"]),
        (["scripts/changed_paths.py"], ["scripts/changed_paths.py"]),
    ],
)
def test_what_a_job_reads(changed, hits):
    assert cp.touched(changed, ["frontend/", "Dockerfile"]) == hits


@pytest.mark.parametrize(
    "reads,base,want",
    [("b/", "HEAD^1", "true"), ("frontend/", "HEAD^1", "false"), ("frontend/", "nowhere", "true")],
)
def test_the_answer_is_written_and_an_unreadable_diff_runs_the_job(repo, monkeypatch, reads, base, want):
    _write(repo, {"b/s/m.py": SRC + "\n"})
    out = repo.parent / "gh"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert cp.main(["--base", base, reads]) == 0
    assert out.read_text("utf-8") == f"run={want}\n"


@pytest.mark.parametrize("old,reads", [("b/s/m.py", "b/"), ("README.md", "README.md")])
def test_a_file_moved_away_counts_where_it_was(repo, old, reads):
    _git(repo, "mv", old, "elsewhere.txt")
    _git(repo, "commit", "-qm", "mv")
    assert old in cp.touched(cp.changed_files("HEAD^1", repo), [reads])


# --- the workflows ------------------------------------------------------------


def _jobs(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text("utf-8"))["jobs"]


#: The checks branch protection requires on master. A job that does not report blocks every merge.
REQUIRED = [
    "Backend (pytest)", "Backend dependency audit (pip-audit)", "Backend typecheck (mypy, scoped)",
    "Frontend (build + lint)", "Frontend Playwright (mocked)", "Frontend dependency audit (npm audit)",
    "Lockfile consistency", "Mutation gate (CI-M)", "Windows cp1252 encoding parity (F13/F26)",
]


@pytest.mark.parametrize("name", REQUIRED)
def test_every_required_check_is_a_job_that_always_starts(name):
    job = next(j for j in _jobs("ci.yml").values() if j["name"] == name)
    assert job.get("if") in (None, "${{ github.event.pull_request.draft == false }}")


@pytest.mark.parametrize("job", ["backend-dep-audit", "windows-cp1252-parity", "frontend", "frontend-dep-audit", "frontend-e2e", "docker"])
def test_a_job_that_can_skip_its_work_skips_all_of_it_by_one_answer(job):
    steps = _jobs("ci.yml")[job]["steps"]
    checkout, asks, *work = steps
    assert checkout["with"]["fetch-depth"] == 2  # HEAD^1, the base, is there to compare with
    assert asks["id"] == "reads" and "scripts/changed_paths.py --base HEAD^1" in asks["run"] and "if" not in asks
    assert work and {s.get("if") for s in work} == {"steps.reads.outputs.run == 'true'"}


@pytest.mark.parametrize("workflow,job,script", [
    ("ci.yml", "backend", "scripts/targeted_pytest.py"),
    ("cim-map-baseline.yml", "baseline", "scripts/coverage_test_map.py"),
])
def test_the_step_that_runs_the_tests_has_no_way_round_it(workflow, job, script):
    steps = [s for s in _jobs(workflow)[job]["steps"] if script in str(s.get("run") or "")]
    assert steps
    for step in steps:
        assert "if" not in step and not step.get("continue-on-error")
        assert "|| true" not in step["run"]


@pytest.mark.parametrize("flag", ["--fail-on-red", "--tests backend/tests "])
def test_master_runs_the_whole_suite_and_a_red_one_fails(flag):
    run = next(s["run"] for s in _jobs("cim-map-baseline.yml")["baseline"]["steps"] if s.get("id") == "cim_map")
    assert flag in run and "--gate-base" not in run


@pytest.mark.parametrize("field", ["key", "restore-keys"])
def test_the_backend_job_reads_only_a_baseline_saved_on_master(field):
    """A map this pull request saved itself would hide what its earlier push broke."""
    restore = next(s for s in _jobs("ci.yml")["backend"]["steps"] if str(s.get("uses")).startswith("actions/cache/restore@"))
    saved = next(s for s in _jobs("cim-map-baseline.yml")["baseline"]["steps"] if str(s.get("uses")).startswith("actions/cache/save@"))
    own = next(s for s in _jobs("ci.yml")["mutation-gate"]["steps"] if str(s.get("uses")).startswith("actions/cache/save@"))
    prefix = restore["with"][field].split("${{")[0]
    assert saved["with"]["key"].startswith(prefix) and not own["with"]["key"].startswith(prefix)

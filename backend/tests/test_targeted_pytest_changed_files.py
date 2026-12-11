"""The draft fast path's changed-file list (``scripts/targeted_pytest.py``):
a path the change deletes is not handed to pytest, every other changed path
is."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "scripts" / "targeted_pytest.py").is_file())


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


tp = _load("targeted_pytest")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "t").mkdir()
    for name in ("test_a.py", "test_b.py", "test_c.py"):
        (tmp_path / "t" / name).write_text(f"def {name[:-3]}():\n    pass\n", "utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "branch", "base")
    return tmp_path


@pytest.mark.parametrize(
    "deleted,edited,added,want",
    [
        (["t/test_a.py"], ["t/test_b.py"], [], ["t/test_b.py"]),
        (["t/test_b.py", "t/test_c.py"], ["t/test_a.py"], ["t/test_d.py"], ["t/test_a.py", "t/test_d.py"]),
        ([], ["t/test_a.py", "t/test_c.py"], [], ["t/test_a.py", "t/test_c.py"]),
        (["t/test_c.py"], [], ["t/test_e.py"], ["t/test_e.py"]),
    ],
)
def test_a_deleted_path_is_left_out_and_every_other_change_is_kept(repo, deleted, edited, added, want):
    for path in added:
        (repo / path).write_text("def test_new():\n    pass\n", "utf-8")
    for path in deleted:
        (repo / path).unlink()
    for path in edited:
        (repo / path).write_text((repo / path).read_text("utf-8") + "\n\ndef test_more():\n    pass\n", "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")

    got = tp.changed_files(repo, "base")

    assert sorted(got) == want
    assert all((repo / p).is_file() for p in got)


@pytest.mark.parametrize("deleted", ["t/test_a.py", "t/test_c.py"])
def test_a_change_that_only_deletes_selects_nothing_to_run(repo, deleted):
    (repo / deleted).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "delete")

    changed = tp.changed_files(repo, "base")

    assert changed == []
    assert tp.select_tests(repo, ["src"], ["t"], changed, {}) == []

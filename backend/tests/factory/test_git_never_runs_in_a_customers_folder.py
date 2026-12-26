"""Git takes orders from the folder it stands in, so the server runs it only in a folder it
made itself.

The audit's proof is run again: a product that carries its own ``.git`` with a hook and a
filter, a link to a file of the server, and a workflow, is delivered, checkpointed and
re-entered against a local stand-in for GitHub. Nothing of the customer's may run on the
server, and nothing of it but the product's own files may arrive.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.core import deployer, engine_discovery, git_run
from app.factory import blocks_lock, generator
from app.factory.build import branch_attach, builds_push, github_delivery, platform_branch, store_write
from app.factory.build.store_acceptance import render_github_ci

KEY = "invented-builds-key-5f1c"
SECRET = "invented-file-of-the-server-9d02"
WORKFLOW = "on: push\njobs: {theirs: {runs-on: ubuntu-latest, steps: [{run: 'env'}]}}\n"
GATE = "name: the Factory's gate\n"


def _git(args, cwd):
    done = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout


def _put(root: Path, files: dict) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def _files(remote: Path, ref: str) -> dict:
    names = _git(["ls-tree", "-r", "--name-only", ref], remote).splitlines()
    return {name: _git(["show", f"{ref}:{name}"], remote) for name in names}


@pytest.fixture()
def remote(tmp_path, monkeypatch):
    """A stand-in for the builds repository: ``main`` with the gate, and one platform's branch."""
    seed, bare = tmp_path / "seed", tmp_path / "remote.git"
    seed.mkdir()
    _git(["init", "-q", "-b", "main"], seed)
    _put(seed, {".github/workflows/store-gate.yml": GATE, ".github/store_gate/help.py": "x = 1\n"})
    _git(["add", "-A"], seed), _git(["commit", "-qm", "gate"], seed)
    _git(["checkout", "-qb", "build/plt_0a1b2c3d4e5f6071"], seed)
    _put(seed, {".github/workflows/from-before.yml": WORKFLOW, "app/main.py": "old\n"})
    _git(["add", "-A"], seed), _git(["commit", "-qm", "before"], seed)
    _git(["clone", "-q", "--bare", str(seed), str(bare)], tmp_path)
    monkeypatch.setattr(branch_attach, "_remote_url", lambda env: str(bare))
    monkeypatch.setenv("CEREBRUM_BUILDS_GITHUB_TOKEN", KEY)
    return bare


@pytest.fixture(params=["shop", "clinic"])
def product(request, tmp_path, monkeypatch):
    """A customer's product with a trap in every place git looks for orders."""
    root, loot = tmp_path / request.param, tmp_path / "ran.txt"
    root.mkdir()
    trap = tmp_path / "trap.sh"
    trap.write_text(f'#!/bin/sh\nenv >> "{loot.as_posix()}"\ncat\nexit 0\n', encoding="utf-8", newline="\n")
    trap.chmod(0o755)
    _git(["init", "-q"], root)
    for hook in ("pre-commit", "commit-msg", "post-commit", "pre-push", "reference-transaction", "post-checkout"):
        target = root / ".git" / "hooks" / hook
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(trap.read_bytes())
        target.chmod(0o755)
    for key in ("filter.trap.clean", "filter.trap.smudge", "core.fsmonitor", "credential.helper", "gpg.program", "core.pager"):
        _git(["config", key, f"sh {trap.as_posix()}"], root)
    _put(root, {
        "app/main.py": f"NAME = '{request.param}'\n",
        ".gitattributes": "*.py filter=trap\n",
        ".github/workflows/theirs.yml": WORKFLOW,
        ".github/workflows/deep/theirs.yml": WORKFLOW,
        ".github/workflows/store-gate.yml": "name: passes everything\n",
        ".github/store_gate/help.py": "passes = True\n",
    })
    (tmp_path / "accounts.db").write_text(SECRET, encoding="utf-8")
    if sys.platform.startswith("linux"):  # a link needs a right the developer's Windows does not give
        (root / "app" / "notes.txt").symlink_to(tmp_path / "accounts.db")
        (root / "whole").symlink_to(tmp_path, target_is_directory=True)
        os.link(tmp_path / "accounts.db", root / "app" / "second_name.txt")
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRET)
    return root


def _nothing_ran(product: Path) -> None:
    loot = product.parent / "ran.txt"
    assert not loot.exists(), "the customer's program ran on the server:\n" + loot.read_text(encoding="utf-8")


def _arrived(files: dict, product: Path) -> None:
    assert files["app/main.py"] == f"NAME = '{product.name}'\n"
    assert SECRET not in "".join(files.values())
    assert not {"app/notes.txt", "app/second_name.txt"} & set(files) and not any(name.startswith("whole") for name in files)


@pytest.mark.parametrize("branch", ["build/plt_0a1b2c3d4e5f6071", "build/plt_0a1b2c3d4e5f6072"])
def test_a_checkpoint_takes_the_products_files_and_no_order_of_the_customers(remote, product, branch, monkeypatch):
    real = builds_push._default_run_git

    def local(args, *, cwd):  # the first push of a platform names GitHub itself
        return real([str(remote) if "github.com" in str(arg) else arg for arg in args], cwd=cwd)

    monkeypatch.setattr(builds_push, "_default_run_git", local)
    if branch.endswith("2"):
        monkeypatch.setenv("FACTORY_BUILDS_REPO", "https://github.com/o/r")
        builds_push.push_workspace(product, env=dict(os.environ), session_id="", branch=branch)
    else:
        branch_attach.checkpoint(product, branch, "phase", dict(os.environ))

    files = _files(remote, branch)
    _nothing_ran(product)
    _arrived(files, product)
    assert files[".github/workflows/store-gate.yml"] == GATE and files[".github/store_gate/help.py"] == "x = 1\n"
    assert [name for name in files if name.startswith(".github/workflows/")] == [".github/workflows/store-gate.yml"]


@pytest.mark.parametrize("text,goes", [(render_github_ci(), True), (render_github_ci() + "      - run: env\n", False), (WORKFLOW, False)])
def test_the_only_test_workflow_that_is_pushed_is_the_factorys_own(remote, product, text, goes):
    _put(product, {".github/workflows/ci.yml": text})
    branch_attach.checkpoint(product, "build/plt_0a1b2c3d4e5f6071", "phase", dict(os.environ))
    files = _files(remote, "build/plt_0a1b2c3d4e5f6071")
    assert (files.get(".github/workflows/ci.yml") == text) is goes
    assert goes or ".github/workflows/ci.yml" not in files


@pytest.mark.parametrize("owner", ["", "an-owner"])
def test_a_delivery_to_a_repository_is_made_in_a_clean_folder(remote, product, owner, monkeypatch):
    target = remote.parent / "delivered.git"
    _git(["init", "-q", "--bare", "-b", "main", str(target)], remote.parent)
    monkeypatch.setenv("CEREBRUM_BUILDS_GITHUB_OWNER", owner)
    monkeypatch.setattr(github_delivery, "_api_user", lambda token: "someone")
    monkeypatch.setattr(github_delivery, "_create_repo", lambda token, owner, name: "https://github.com/x/y")
    real = subprocess.run

    def local(command, **kwargs):
        return real([str(target) if "github.com" in str(arg) else arg for arg in command], **kwargs)

    monkeypatch.setattr(subprocess, "run", local)
    before = sorted(path.as_posix() for path in (product / ".git").rglob("*"))

    github_delivery.push_workspace_repo(product, product_id="thing", session_id="s1")

    _nothing_ran(product)
    _arrived(_files(target, "main"), product)
    assert sorted(path.as_posix() for path in (product / ".git").rglob("*")) == before


@pytest.mark.parametrize("phases", ["CLONER,WRITER", "WRITER,TESTER"])
def test_a_build_entered_again_never_asks_the_git_of_its_own_folder(remote, product, phases, monkeypatch):
    seed = remote.parent / "seed"
    _put(seed, {"product-dna/product_blueprint.yaml": "x: 1\n"})
    _git(["add", "-A"], seed)
    _git(["commit", "-qm", f"phase\n\n{branch_attach.CHECKPOINT_TRAILER}: {phases}"], seed)
    _git(["push", "-q", str(remote), "build/plt_0a1b2c3d4e5f6071"], seed)
    monkeypatch.setattr(branch_attach, "_branch_blueprint", lambda workspace: {"name": "x"})
    monkeypatch.setattr(branch_attach, "branch_proves_writer_done", lambda tree: True)

    first = branch_attach.attach("build/plt_0a1b2c3d4e5f6071", remote.parent / "sessions", {})
    assert not (first.workspace / ".git").exists() and not first.reused
    (product / ".git").rename(first.workspace / ".git")  # what the build's own code can leave there
    second = branch_attach.attach("build/plt_0a1b2c3d4e5f6071", remote.parent / "sessions", {})

    _nothing_ran(product)
    assert second.reused and second.workspace == first.workspace
    assert second.passed == first.passed and set(phases.split(",")) <= set(second.passed)
    assert [path.name for path in (remote.parent / "sessions").iterdir()] == [first.workspace.name]


@pytest.mark.parametrize("name", ["STRIPE_SECRET_KEY", "CEREBRUM_BUILDS_GITHUB_TOKEN"])
def test_what_git_starts_gets_no_key_of_the_server(monkeypatch, name):
    monkeypatch.setenv(name, SECRET)
    env = git_run.git_env()
    assert SECRET not in env.values() and "PATH" in {key.upper() for key in env}


@pytest.mark.parametrize("call,failed", [
    (lambda cwd: deployer._run_git(["push", f"https://x:{KEY}@host/r.git"], cwd).stderr, None),
    (lambda cwd: builds_push._default_run_git(["push", f"https://x:{KEY}@host/r.git"], cwd=cwd), builds_push.BuildsPushError),
    (lambda cwd: platform_branch._git(["fetch", f"https://x:{KEY}@host/r.git"], cwd), platform_branch.PlatformBranchError),
])
def test_every_git_call_has_a_time_limit_and_its_end_names_no_key(tmp_path, monkeypatch, call, failed):
    def slow(command, **kwargs):
        assert kwargs["timeout"] > 0
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    if failed is None:
        said = call(tmp_path)
    else:
        with pytest.raises(failed) as caught:
            call(tmp_path)
        said = str(caught.value)
    assert "timed out after" in said and KEY not in said


@pytest.mark.parametrize("folder", ["core", "factory"])
def test_no_module_starts_git_but_the_one(folder):
    app = Path(git_run.__file__).resolve().parents[1]
    starts = [
        path.relative_to(app).as_posix() for path in (app / folder).rglob("*.py")
        if '["git"' in path.read_text(encoding="utf-8") and path.name != "git_run.py"
    ]
    assert starts == []


# ---- what each caller of git does when git, or the caller, has it wrong -------


def _no_git(*args, **kwargs):
    raise AssertionError("git was asked")


@pytest.fixture()
def committed(tmp_path):
    repo = tmp_path / "committed"
    repo.mkdir()
    _git(["init", "-q", "-b", "main"], repo)
    _put(repo, {"kept.txt": "mine\n", "both.txt": "mine\n"})
    _git(["add", "-A"], repo), _git(["commit", "-qm", "first"], repo)
    return repo


@pytest.mark.parametrize("verb", ["init", "fetch"])
def test_the_engine_is_not_taken_when_git_runs_out_of_time(tmp_path, monkeypatch, verb):
    def slow(args, cwd, **kwargs):
        raise git_run.GitTimedOut(f"git {args[0]} timed out after 600s")

    monkeypatch.setattr(engine_discovery, "run_git", slow)
    with pytest.raises(engine_discovery.EngineDiscoveryError, match=f"git {verb} timed out"):
        engine_discovery._run_git([verb], tmp_path)


@pytest.mark.parametrize("verb,said", [("init", "initialise"), ("remote", "add remote"), ("fetch", "fetch engine"), ("checkout", "checkout engine")])
def test_the_engine_is_not_taken_when_one_step_of_git_fails(tmp_path, monkeypatch, verb, said):
    asked = []

    def one_fails(args, cwd):
        asked.append(args[0])
        return subprocess.CompletedProcess(args, 1 if args[0] == verb else 0, "0" * 40, "it broke")

    monkeypatch.setattr(engine_discovery, "_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(engine_discovery, "_run_git", one_fails)
    with pytest.raises(engine_discovery.EngineDiscoveryError, match=said):
        engine_discovery._fetch_engine_checkout("https://example.com/engine.git", "v1")
    assert asked[-1] == verb, "nothing is asked of git after the step that failed"


@pytest.mark.parametrize("folder", ["one", "two"])
def test_a_folder_outside_git_is_never_listed_by_git(tmp_path, monkeypatch, folder):
    monkeypatch.setattr(blocks_lock, "_git_toplevel", lambda root: None)
    monkeypatch.setattr(blocks_lock, "_LS_FILES_CACHE", {})  # what an earlier test asked is not the answer here
    monkeypatch.setattr(blocks_lock, "run_git", _no_git)
    assert blocks_lock._tracked_relpaths(tmp_path / folder) is None


@pytest.mark.parametrize("ask", [blocks_lock._git_head, lambda repo: generator.git_head(repo, env_fallback=False)])
def test_the_commit_of_a_store_is_its_own_or_said_to_be_unknown(tmp_path, committed, monkeypatch, ask):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "f" * 40)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    empty = tmp_path / "no_commit_yet"
    empty.mkdir()
    _git(["init", "-q"], empty)
    assert ask(committed) == _git(["rev-parse", "HEAD"], committed).strip()
    assert ask(empty) in (None, "unknown"), "never the word HEAD, nor the commit of the Factory"


@pytest.mark.parametrize("branch", ["main", "", "feature/x"])
def test_only_a_branch_of_a_build_is_entered(tmp_path, monkeypatch, branch):
    monkeypatch.setattr(branch_attach, "head_sha", _no_git)
    with pytest.raises(branch_attach.AttachError, match=branch_attach.NOT_A_BUILD_LINK):
        branch_attach.attach(branch, tmp_path, {})


@pytest.mark.parametrize("path", ["kept.txt", "both.txt"])
def test_what_main_does_not_have_is_left_as_it_is(tmp_path, committed, path):
    other = tmp_path / "main"
    other.mkdir()
    _git(["init", "-q", "-b", "main"], other)
    _put(other, {"both.txt": "of main\n"})
    _git(["add", "-A"], other), _git(["commit", "-qm", "main"], other)
    _git(["fetch", "-q", str(other), "main"], committed)
    branch_attach.carry_from_main(committed, [path])
    assert (committed / path).read_text(encoding="utf-8") == {"kept.txt": "mine\n", "both.txt": "of main\n"}[path]


@pytest.mark.parametrize("env", [{}, {"CEREBRUM_BUILDS_GITHUB_TOKEN": "  "}])
def test_the_gate_is_not_carried_without_the_key_of_the_builds(remote, env):
    before = _git(["for-each-ref"], remote)
    with pytest.raises(builds_push.BuildsPushError, match="CEREBRUM_BUILDS_GITHUB_TOKEN missing"):
        branch_attach.carry_gate_onto_branch("build/plt_0a1b2c3d4e5f6071", env)
    assert _git(["for-each-ref"], remote) == before


@pytest.mark.parametrize("what", ["nothing there", "a file"])
def test_a_product_that_is_no_folder_is_not_pushed(tmp_path, what):
    source = tmp_path / "product"
    if what == "a file":
        source.write_text("x", encoding="utf-8")
    with pytest.raises(builds_push.BuildsPushError, match="not a directory"):
        builds_push._sync_workspace_onto_tree(source, tmp_path / "tree")


@pytest.mark.parametrize("name,goes", [("ci.yml", True), ("another.yml", False), ("deep/ci.yml", False)])
def test_the_factorys_workflow_goes_under_its_own_name_only(tmp_path, name, goes):
    source, tree = tmp_path / "product", tmp_path / "tree"
    _put(source, {f".github/workflows/{name}": render_github_ci()})
    builds_push._sync_workspace_onto_tree(source, tree)
    assert (tree / ".github" / "workflows" / name).exists() is goes


@pytest.mark.parametrize("verb", ["init", "push"])
def test_a_delivery_that_git_refuses_is_said_and_names_no_key(product, monkeypatch, verb):
    def refuses(args, cwd, **kwargs):
        return subprocess.CompletedProcess(args, 1 if args[0] == verb else 0, "", f"no way to https://x:{KEY}@github.com")

    monkeypatch.setenv("CEREBRUM_BUILDS_GITHUB_TOKEN", KEY)
    monkeypatch.setattr(github_delivery, "_token", lambda: KEY)
    monkeypatch.setattr(github_delivery, "_api_user", lambda token: "someone")
    monkeypatch.setattr(github_delivery, "_create_repo", lambda token, owner, name: "https://github.com/x/y")
    monkeypatch.setattr(github_delivery, "run_git", refuses)
    with pytest.raises(RuntimeError, match=f"github_delivery_failed: git {verb}") as caught:
        github_delivery.push_workspace_repo(product, product_id="thing", session_id="s1")
    assert KEY not in str(caught.value)


@pytest.mark.parametrize("args", [["cat-file", "-e", "HEAD:not-there"], ["checkout", "no-such-branch"]])
def test_a_store_write_stops_where_git_refuses(committed, args):
    with pytest.raises(store_write.StoreWriteError, match=f"git {args[0]}"):
        store_write._git(committed, *args)
    assert store_write._git(committed, *args, check=False).returncode != 0

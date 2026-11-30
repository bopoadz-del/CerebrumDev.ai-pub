"""The writer's temp root and run data live off the checkout's disk.

Live 2026-11-30: the checkout sits on the shared build volume. The writer's
TMPDIR was the CLI home inside the checkout, and the product's run database
(SQLite in WAL mode) was written beside it. A writer command that ran the
migrations there printed its last line at 08:29:11Z and never returned; the
stall watchdog ended the pass at 08:37:14Z. Each pass now gets its own
scratch directory under the server's temp root, on another filesystem,
granted read-write by the confinement, and removed when the pass ends. When
no other filesystem is observed, nothing moves and the reason is reported.
"""

from __future__ import annotations

import functools
import subprocess
from pathlib import Path

import pytest

from app.factory.build import agent_confine, codewhale_worker
from app.factory.build.agent_confine import narrow_rw_roots
from app.factory.build.codewhale_worker import (
    WORKER_CLI_HOME_DIR,
    WorkerError,
    local_scratch,
    scratch_env,
)


def _devices(mapping):
    """A device reader that answers from ``mapping`` by path prefix."""

    def read(path):
        for prefix, dev in mapping.items():
            if str(path).startswith(str(prefix)):
                return dev
        raise OSError(f"no device for {path}")

    return read


@pytest.mark.parametrize("dev_root,dev_cwd", [(1, 2), (70, 9)])
def test_scratch_is_made_on_another_filesystem(tmp_path, dev_root, dev_cwd):
    root, cwd = tmp_path / "local", tmp_path / "volume"
    root.mkdir()
    cwd.mkdir()
    made, reason = local_scratch(
        cwd, str(root), device_of=_devices({root: dev_root, cwd: dev_cwd})
    )
    assert reason == ""
    assert made.parent == root and made.is_dir()
    assert (made / "storage").is_dir()
    assert cwd not in made.parents


@pytest.mark.parametrize("dev", [3, 41])
def test_same_filesystem_moves_nothing_and_says_why(tmp_path, dev):
    root, cwd = tmp_path / "local", tmp_path / "volume"
    root.mkdir()
    cwd.mkdir()
    made, reason = local_scratch(cwd, str(root), device_of=_devices({root: dev, cwd: dev}))
    assert made is None
    assert reason == f"scratch root {root} is on the checkout's filesystem"
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("missing", ["root", "cwd"])
def test_an_unreadable_side_is_reported_not_guessed(tmp_path, missing):
    root, cwd = tmp_path / "local", tmp_path / "volume"
    devices = {root: 1, cwd: 2}
    devices.pop(root if missing == "root" else cwd)
    made, reason = local_scratch(cwd, str(root), device_of=_devices(devices))
    assert made is None
    assert reason.startswith(f"scratch root {root} unreadable:")


@pytest.mark.parametrize("name", ["absent", "deeper/absent"])
def test_an_unwritable_root_is_reported(tmp_path, name):
    root, cwd = tmp_path / name, tmp_path / "volume"
    made, reason = local_scratch(cwd, str(root), device_of=_devices({root: 1, cwd: 2}))
    assert made is None
    assert reason.startswith(f"scratch root {root} unwritable:")


@pytest.mark.parametrize("name", ["s1", "other"])
def test_scratch_env_points_temp_and_storage_at_the_scratch(tmp_path, name):
    scratch = tmp_path / name
    env = scratch_env(scratch)
    assert env == {
        "TMPDIR": str(scratch),
        "TMP": str(scratch),
        "TEMP": str(scratch),
        "STORAGE_PATH": str(scratch / "storage"),
    }


# -- the confinement grants the scratch, and only a safe one ------------------


@pytest.mark.parametrize("name", ["scratch-a", "scratch-b"])
def test_confinement_grants_the_scratch(tmp_path, name):
    cwd = tmp_path / "vol" / "build"
    scratch = tmp_path / "local" / name
    cwd.mkdir(parents=True)
    scratch.mkdir(parents=True)
    roots = narrow_rw_roots(cwd, scratch=scratch)
    assert roots == [str(cwd.resolve()), str(scratch.resolve())]
    assert narrow_rw_roots(cwd) == [str(cwd.resolve())]


@pytest.mark.parametrize("where", ["inside", "above", "missing", "same"])
def test_confinement_refuses_a_scratch_that_is_not_its_own(tmp_path, where):
    cwd = tmp_path / "vol" / "build"
    cwd.mkdir(parents=True)
    scratch = {
        "inside": cwd / "tmp",
        "above": tmp_path / "vol",
        "missing": tmp_path / "local" / "gone",
        "same": cwd,
    }[where]
    if where == "inside":
        scratch.mkdir()
    assert narrow_rw_roots(cwd, scratch=scratch) == [str(cwd.resolve())]


@pytest.mark.parametrize("name", ["local", "shared-tmp"])
def test_confinement_refuses_a_broad_scratch(tmp_path, monkeypatch, name):
    cwd = tmp_path / "vol" / "build"
    broad = tmp_path / name
    cwd.mkdir(parents=True)
    broad.mkdir()
    monkeypatch.setattr(
        agent_confine, "_BROAD_RW", frozenset({agent_confine._real(broad)})
    )
    assert narrow_rw_roots(cwd, scratch=broad) == [str(cwd.resolve())]


# -- the public dispatch path hands the CLI the scratch, then removes it ------


class _NullSlot:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


def _dispatch(tmp_path, monkeypatch, *, dev_root, dev_cwd, popen):
    local = tmp_path / "local"
    local.mkdir()
    out = tmp_path / "out"
    seen = {}

    def confine(cwd, cli, scratch=None):
        seen["scratch"] = scratch
        return {}

    def fake_popen(argv, **kw):
        seen["env"] = dict(kw.get("env") or {})
        seen["scratch_existed"] = Path(seen["env"].get("TMPDIR", "")).is_dir()
        return popen()

    monkeypatch.delenv("CODWHALE_HOME", raising=False)
    monkeypatch.setattr(
        codewhale_worker,
        "local_scratch",
        functools.partial(
            local_scratch, root=str(local), device_of=_devices({local: dev_root, out: dev_cwd})
        ),
    )
    monkeypatch.setattr(codewhale_worker, "worker_cli_path", lambda: str(tmp_path / "cw"))
    monkeypatch.setattr(codewhale_worker, "_require_bound_tenant", lambda t: None)
    monkeypatch.setattr(agent_confine, "confinement_popen_kwargs", confine)
    monkeypatch.setattr(codewhale_worker, "_dns_probe", lambda *a, **k: {})
    monkeypatch.setattr(codewhale_worker, "worker_job_slot", lambda *a, **k: _NullSlot())
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    notes = []
    with pytest.raises(WorkerError):
        codewhale_worker.run_worker_job(
            "brief", out, timeout_s=60.0, progress=lambda line, f: notes.append(line)
        )
    return seen, local, out, notes


def _no_start():
    raise OSError("exec format error")


@pytest.mark.parametrize("dev_root,dev_cwd", [(1, 2), (8, 5)])
def test_dispatch_runs_the_writer_on_the_scratch_and_removes_it(
    tmp_path, monkeypatch, dev_root, dev_cwd
):
    seen, local, out, notes = _dispatch(
        tmp_path, monkeypatch, dev_root=dev_root, dev_cwd=dev_cwd, popen=_no_start
    )
    scratch = Path(seen["env"]["TMPDIR"])
    assert scratch.parent == local
    assert seen["scratch_existed"] is True
    assert seen["env"]["STORAGE_PATH"] == str(scratch / "storage")
    assert seen["env"]["TMP"] == seen["env"]["TEMP"] == str(scratch)
    assert Path(seen["scratch"]) == scratch
    assert out not in scratch.parents
    assert f"writer scratch: local {scratch}" in notes
    # The pass ended (the CLI could not start): its scratch is gone.
    assert not scratch.exists() and list(local.iterdir()) == []


@pytest.mark.parametrize("dev", [4, 12])
def test_dispatch_on_one_filesystem_keeps_the_cli_home_and_reports(
    tmp_path, monkeypatch, dev
):
    seen, local, out, notes = _dispatch(
        tmp_path, monkeypatch, dev_root=dev, dev_cwd=dev, popen=_no_start
    )
    assert seen["env"]["TMPDIR"] == str(out / WORKER_CLI_HOME_DIR)
    assert "STORAGE_PATH" not in seen["env"]
    assert seen["scratch"] is None
    assert f"writer scratch not moved: scratch root {local} is on the checkout's filesystem" in notes


# The second writer path: the compiled-brief coding CLI (coder_session).


class _ExitedProc:
    """A coding CLI that has already exited 0 with no output."""

    pid = 0
    stdout = None
    stdin = None
    returncode = 0

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


def _session(tmp_path, monkeypatch, *, dev_root, dev_cwd, popen, confine_raises=False):
    from app.factory.build import coder_session
    from app.factory.build.brief_compiler import compile_brief
    from tests.factory.test_coder_session import _ctx

    local = tmp_path / "local"
    local.mkdir()
    cli = tmp_path / "coder-cli"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    monkeypatch.setenv("FACTORY_CODE_CLI", str(cli))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(
        "app.factory.code_cli.kimi_prompt_argv",
        lambda c, brief, model=None: [c, "--prompt", "x"],
    )
    monkeypatch.setattr(
        "app.factory.code_cli.kimi_prompt_log_argv",
        lambda c, n, model=None: ["$", c],
    )
    ctx = _ctx(tmp_path)
    root = coder_session._workspace_root(ctx)
    monkeypatch.setattr(
        codewhale_worker,
        "local_scratch",
        functools.partial(
            local_scratch, root=str(local), device_of=_devices({local: dev_root, root: dev_cwd})
        ),
    )
    seen = {}

    def confine(cwd, cli, extras=(), scratch=None):
        seen["scratch"] = scratch
        if confine_raises:
            raise agent_confine.ConfinementUnavailable("no landlock in test")
        return {}

    def fake_popen(argv, **kw):
        seen["env"] = dict(kw.get("env") or {})
        seen["scratch_existed"] = Path(seen["env"].get("TMPDIR", "")).is_dir()
        return popen()

    monkeypatch.setattr(agent_confine, "confinement_popen_kwargs", confine)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    compiled = compile_brief(ctx.blueprint, ctx.plan, store_ids={"analytics"})
    ctx.workspace.write_text(Path("docs") / "coder_brief.md", compiled.text)
    ctx.workspace.write_text(Path("docs") / "coder_session.log", "")
    result = coder_session._run_cli_session_on_scratch(ctx, compiled, timeout_s=60.0)
    log = (root / coder_session.LOG_REL).read_text(encoding="utf-8")
    return seen, local, root, log, result


def _not_found():
    raise FileNotFoundError("coder-cli")


@pytest.mark.parametrize(
    "dev_root,dev_cwd,popen",
    [(1, 2, _not_found), (8, 5, _ExitedProc)],
)
def test_coding_cli_runs_on_the_scratch_and_removes_it(
    tmp_path, monkeypatch, dev_root, dev_cwd, popen
):
    seen, local, root, log, _ = _session(
        tmp_path, monkeypatch, dev_root=dev_root, dev_cwd=dev_cwd, popen=popen
    )
    scratch = Path(seen["env"]["TMPDIR"])
    assert scratch.parent == local
    assert seen["scratch_existed"] is True
    assert seen["env"]["STORAGE_PATH"] == str(scratch / "storage")
    assert seen["env"]["TMP"] == seen["env"]["TEMP"] == str(scratch)
    assert Path(seen["scratch"]) == scratch
    assert root not in scratch.parents
    assert not (root / ".agent-tmp").exists()
    assert f"writer scratch: local {scratch}" in log
    # The session ended (could not start, or exited): its scratch is gone.
    assert not scratch.exists() and list(local.iterdir()) == []


@pytest.mark.parametrize("dev", [4, 12])
def test_coding_cli_on_one_filesystem_keeps_the_old_scratch_and_reports(
    tmp_path, monkeypatch, dev
):
    seen, local, root, log, _ = _session(
        tmp_path, monkeypatch, dev_root=dev, dev_cwd=dev, popen=_not_found
    )
    assert seen["env"]["TMPDIR"] == str(root / ".agent-tmp")
    assert "STORAGE_PATH" not in seen["env"]
    assert seen["scratch"] is None
    assert (
        f"writer scratch not moved: scratch root {local} is on the checkout's filesystem"
        in log
    )
    assert list(local.iterdir()) == []


@pytest.mark.parametrize("dev_root,dev_cwd", [(1, 2), (30, 6)])
def test_coding_cli_refused_by_confinement_removes_the_scratch(
    tmp_path, monkeypatch, dev_root, dev_cwd
):
    seen, local, _, _, result = _session(
        tmp_path,
        monkeypatch,
        dev_root=dev_root,
        dev_cwd=dev_cwd,
        popen=_not_found,
        confine_raises=True,
    )
    assert result.ok is False and "no landlock" in result.detail
    assert Path(seen["scratch"]).parent == local
    assert list(local.iterdir()) == []

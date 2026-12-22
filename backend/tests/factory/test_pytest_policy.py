"""F-S2a: the writer's pytest tool policy -- a refusal mechanism, not a prompt line.

Every rule is pinned by two inputs that must disagree: the targeted file vs
the whole tests/ tree, the writer's env vs no policy env, zero logged
refusals vs two, a readable denial log vs a missing one.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.factory.flow import codewhale_worker as worker_mod
from app.factory.flow.codewhale_worker import (
    POLICY_NOT_ENGAGED,
    policy_not_engaged,
    rounds_summary_line,
    suite_denied_count,
)
from app.factory.flow.pytest_policy import (
    DENIALS_FILE,
    PLUGIN_MODULE,
    POLICY_DIR_NAME,
    ROOT_ENV,
    read_denials,
    stamp_policy,
)
from app.factory.flow.writer_behaviour import SELF_CHECK_REL, render_self_check


def _workspace(root: Path) -> None:
    """One changed source with a test that names it, and one unrelated test."""
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "test_widget.py").write_text(
        "def test_widget():\n    assert 'widget'\n", encoding="utf-8"
    )
    (root / "tests" / "test_other.py").write_text(
        "def test_other():\n    assert True\n", encoding="utf-8"
    )
    stamp = root / SELF_CHECK_REL
    stamp.parent.mkdir(parents=True)
    stamp.write_text(render_self_check(), encoding="utf-8")
    past = time.time() - 600
    os.utime(stamp, (past, past))
    for rel in ("app/__init__.py", "tests/test_widget.py", "tests/test_other.py"):
        os.utime(root / rel, (past - 60, past - 60))
    # The pass's edit: newer than the stamp.
    (root / "app" / "widget.py").write_text("VALUE = 1\n", encoding="utf-8")


def _run_pytest(root: Path, env_extra: dict, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_ADDOPTS", ROOT_ENV)}
    env.update(env_extra)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (env_extra.get("PYTHONPATH"), str(root)) if p
    )
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    "selection,refused",
    [(["tests/test_widget.py"], False), (["tests"], True), ([], True)],
)
def test_writer_pytest_outside_targeted_set_is_refused_and_logged(
    tmp_path, selection, refused
):
    _workspace(tmp_path)
    home = tmp_path / ".codewhale-home"
    env = stamp_policy(home, tmp_path)
    proc = _run_pytest(tmp_path, env, *selection)
    denials = read_denials(home)
    if refused:
        assert proc.returncode == 4, proc.stdout + proc.stderr
        assert "factory policy" in proc.stderr
        assert "tests/test_widget.py" in proc.stderr
        assert len(denials) == 1
        assert denials[0]["targeted"] == ["tests/test_widget.py"]
    else:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert denials == []


@pytest.mark.parametrize("with_root,refused", [(True, True), (False, False)])
def test_policy_binds_only_where_the_writer_env_names_a_root(
    tmp_path, with_root, refused
):
    """The Factory's own suite runs carry no policy root and are never refused."""
    _workspace(tmp_path)
    home = tmp_path / ".codewhale-home"
    env = stamp_policy(home, tmp_path)
    if not with_root:
        env.pop(ROOT_ENV)
    proc = _run_pytest(tmp_path, env, "tests")
    assert (proc.returncode == 4) is refused, proc.stdout + proc.stderr
    assert len(read_denials(home)) == (1 if refused else 0)


@pytest.mark.parametrize("prior_denials", [1, 3])
def test_stamp_wires_the_plugin_and_resets_this_pass_log(tmp_path, prior_denials):
    """A later pass starts from an empty log whatever the previous pass left."""
    home = tmp_path / "home"
    env = stamp_policy(home, tmp_path)
    policy = home / POLICY_DIR_NAME
    assert env["PYTEST_ADDOPTS"] == f"-p {PLUGIN_MODULE}"
    assert env["PYTHONPATH"] == str(policy)
    assert env[ROOT_ENV] == str(tmp_path)
    assert (policy / f"{PLUGIN_MODULE}.py").is_file()
    (policy / DENIALS_FILE).write_text(
        '{"selection": []}\n' * prior_denials, encoding="utf-8"
    )
    assert len(read_denials(home)) == prior_denials
    stamp_policy(home, tmp_path)
    assert read_denials(home) == []


@pytest.mark.parametrize(
    "text,count",
    [(None, None), ("", 0), ('{"a": 1}\n\nnot json\n', 2)],
)
def test_denial_log_unreadable_is_not_zero(tmp_path, text, count):
    if text is not None:
        (tmp_path / POLICY_DIR_NAME).mkdir()
        (tmp_path / POLICY_DIR_NAME / DENIALS_FILE).write_text(text, encoding="utf-8")
    assert suite_denied_count(read_denials(tmp_path)) == count
    shown = "-" if count is None else str(count)
    assert f"suite_denied={shown}" in rounds_summary_line({"suite_denied": count})


@pytest.mark.parametrize(
    "line,entry",
    [('{"selection": []}', {"selection": []}), ("[1]", {"unparsed": "[1]"})],
)
def test_denial_entries_are_always_objects(tmp_path, line, entry):
    (tmp_path / POLICY_DIR_NAME).mkdir()
    (tmp_path / POLICY_DIR_NAME / DENIALS_FILE).write_text(
        line + "\n", encoding="utf-8"
    )
    assert read_denials(tmp_path) == [entry]


# --- F-G6 step 2: the receipt names a policy that did not engage -----------


@pytest.mark.parametrize(
    "suite_denied,expected",
    # armed (the stamped log read back, nothing refused) vs not armed / unread
    [(0, True), (None, None)],
)
def test_not_engaged_needs_an_armed_policy(suite_denied, expected):
    assert policy_not_engaged(2, suite_denied) is expected


@pytest.mark.parametrize(
    "suite_runs,suite_denied,flagged",
    [(3, 1, True), (2, 2, False), (0, 0, False), (None, 0, False), (2, None, False)],
)
def test_summary_line_names_runs_the_policy_did_not_refuse(
    suite_runs, suite_denied, flagged
):
    stats = {"rounds": 4, "suite_runs": suite_runs, "suite_denied": suite_denied}
    assert (POLICY_NOT_ENGAGED in rounds_summary_line(stats)) is flagged


def _run_job(monkeypatch, checkout: Path, command: str, **kwargs):
    """One writer job against a fake CLI that runs ``command``."""
    from app.factory.build.tenant_bind import TenantStoreBinding

    seen_env: dict = {}
    meta = {
        "type": "metadata",
        "schema": worker_mod.EXEC_STREAM_SCHEMA,
        "schema_version": 1,
        "meta": {
            "receipt_kind": "terminal",
            "provider": "prov",
            "model": "mdl",
            "status": "completed",
            "termination_reason": "resolved",
            "error_category": None,
            "error": None,
        },
    }
    tool = {
        "type": "tool_use",
        "schema": worker_mod.EXEC_STREAM_SCHEMA,
        "schema_version": 1,
        "name": "bash",
        "input": {"command": command},
    }
    stdout = json.dumps(tool) + "\n" + json.dumps(meta) + "\n"

    class _FakePopen:
        def __init__(self, argv, **kw):
            env = kw.get("env") or {}
            seen_env.update(env)
            self.stdout = io.StringIO(stdout)
            self.stderr = io.StringIO("")
            self.returncode = 0

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = 9

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(worker_mod, "worker_cli_path", lambda: "/nonexistent/codewhale")
    monkeypatch.setattr(worker_mod, "_dns_probe", lambda *a, **k: {})
    binding = TenantStoreBinding(
        tenant_key="key_fg6", store_dir=Path("/tmp/tenant-fg6"), bound_at=0.0
    )
    receipt = worker_mod.run_worker_job("build it", checkout, tenant_store=binding, **kwargs)
    return receipt, seen_env


@pytest.mark.parametrize("command,runs", [('python -m pytest -m "not pilot" -q', 1), ("pytest && pytest tests", 2), ("ls", 0)])
@pytest.mark.parametrize("role", ["parent", "specialist"])
def test_the_writer_runs_his_own_tests_with_no_policy_in_the_way(monkeypatch, tmp_path, command, runs, role):
    """The Writer is told to test what he builds. No policy is stamped into his
    environment, nor into a helper's that runs under the slot he holds; his runs
    are counted, and the receipt reports no refusal count and no fault."""
    from contextlib import nullcontext

    checkout = tmp_path / role
    kwargs = {"slot_scope": lambda: nullcontext({})} if role == "specialist" else {}
    receipt, env = _run_job(monkeypatch, checkout, command, **kwargs)
    assert PLUGIN_MODULE not in env.get("PYTEST_ADDOPTS", "") and ROOT_ENV not in env
    assert POLICY_DIR_NAME not in env.get("PYTHONPATH", "")
    assert not list(checkout.rglob(f"{PLUGIN_MODULE}.py"))
    assert (receipt.rounds["suite_runs"], receipt.rounds["suite_denied"]) == (runs, None)
    line = rounds_summary_line(receipt.rounds)
    assert "suite_denied=-" in line and POLICY_NOT_ENGAGED not in line

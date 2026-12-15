"""``app.factory.flow.codewhale_worker.run_worker_job`` reads the owner's stop
from the run record and writes model-call liveness into it."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from app.factory.build.tenant_bind import TenantStoreBinding
from app.factory.flow import agent_confine, build_receipt, codewhale_worker


def _fake_cli(monkeypatch, root: Path, returncode: int) -> list:
    """A CLI that records the liveness it sees while it runs."""
    seen: list = []

    class _FakePopen:
        def __init__(self, argv, **kwargs):
            self.argv = argv
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
            self.returncode = returncode

        def wait(self, timeout=None):
            seen.append(build_receipt.model_call_open(root))
            return self.returncode

        def kill(self):
            self.returncode = 9

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(codewhale_worker, "worker_cli_path", lambda: "/nonexistent/codewhale")
    monkeypatch.setattr(agent_confine, "confinement_popen_kwargs", lambda *a, **k: {})
    return seen


def _run(root: Path):
    binding = TenantStoreBinding(
        tenant_key="key_record", store_dir=root / "tenant", bound_at=0.0
    )
    return codewhale_worker.run_worker_job("build it", root, tenant_store=binding)


@pytest.mark.parametrize("returncode", [0, 3])
def test_model_call_is_open_while_the_cli_runs_and_closed_after(
    monkeypatch, tmp_path, returncode
):
    root = tmp_path / "product"
    root.mkdir()
    seen = _fake_cli(monkeypatch, root, returncode)
    # An empty stream is a worker failure at either exit code; liveness closes anyway.
    with pytest.raises(codewhale_worker.WorkerError):
        _run(root)
    assert seen and all(seen)
    assert build_receipt.model_call_open(root) is False
    # The progress log opens the call once and closes it once, in that order.
    log = (root / "docs" / "writer_progress.jsonl").read_text(encoding="utf-8")
    calls = [row["model_call"] for row in map(json.loads, log.splitlines()) if "model_call" in row]
    assert calls == [True, False]


@pytest.mark.parametrize("by", ["owner", "admin"])
def test_a_stop_in_the_run_record_starts_no_cli(monkeypatch, tmp_path, by):
    root = tmp_path / "product"
    root.mkdir()
    seen = _fake_cli(monkeypatch, root, 0)
    build_receipt.request_stop(root, by=by)
    with pytest.raises(build_receipt.OwnerStopped, match=by):
        _run(root)
    assert seen == []
    assert build_receipt.model_call_open(root) is False

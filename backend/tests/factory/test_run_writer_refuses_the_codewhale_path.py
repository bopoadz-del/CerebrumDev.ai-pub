"""PR 6: the old build-kernel Writer refuses the CodeWhale worker path.

The CodeWhale worker moved to ``app.factory.flow.codewhale_worker`` (engine59
Writer move). The old ``roles_handlers.run_writer`` must refuse the one path
that started it -- ``if writer_uses_codewhale(env)`` -- as a hard typed stop
that never falls through to the compiled-brief / template path, and no module
under ``app.factory.build`` may start the moved worker any more.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.factory.build import roles_handlers, writer_control
from app.factory.build.roles_handlers import run_writer
from app.factory.build.roles_models import RoleError

BACKEND = Path(__file__).resolve().parents[2]
BUILD_DIR = BACKEND / "app" / "factory" / "build"
WORKER_STARTERS = {"run_worker_job", "run_worker_job_with_stall_retry"}


def worker_start_calls(source: str) -> list[int]:
    """Line numbers in *source* that CALL a moved-worker entry point.

    Parsed with ast, so a mention of the name in a comment or docstring is
    not a hit -- only a real call is.
    """
    out: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            if name in WORKER_STARTERS:
                out.append(node.lineno)
    return out


def test_no_module_under_build_starts_the_moved_worker():
    """The hard line: nothing in app.factory.build starts the moved worker,
    and the deleted glue symbol is gone. Put a caller back and this fails
    (see test_the_scanner_flags_a_planted_caller for the scanner proof)."""
    offenders: list[str] = []
    for path in sorted(BUILD_DIR.rglob("*.py")):
        src = path.read_text(encoding="utf-8-sig")
        rel = path.relative_to(BACKEND).as_posix()
        for line in worker_start_calls(src):
            offenders.append(f"{rel}:{line}")
    assert not offenders, (
        "app.factory.build must not start the moved worker "
        "(app.factory.flow.codewhale_worker); callers found:\n" + "\n".join(offenders)
    )
    assert not hasattr(roles_handlers, "_run_writer_via_codewhale_worker"), (
        "the old CodeWhale glue must be gone from roles_handlers"
    )


@pytest.mark.parametrize(
    "snippet,hits",
    [
        ("run_worker_job(prompt, checkout)\n", [1]),  # a direct caller is seen
        ("mod.run_worker_job_with_stall_retry(p, d)\n", [1]),  # an attribute caller too
        ("x = 'run_worker_job'  # run_worker_job in text is not a call\n", []),  # mentions are not calls
    ],
)
def test_the_scanner_flags_a_planted_caller(snippet, hits):
    assert worker_start_calls(snippet) == hits


@pytest.fixture
def _no_pre_writer_side_effects(monkeypatch):
    """run_writer stamps money / self-check / acceptance before the dispatch
    branch; make those no-ops so the test exercises only the branch."""
    monkeypatch.setattr("app.factory.build.money_contract.emit_money_artifacts", lambda *a, **k: None)
    monkeypatch.setattr("app.factory.build.writer_behaviour.emit_self_check", lambda *a, **k: None)
    monkeypatch.setattr("app.factory.build.store_acceptance.stamp_acceptance_harness", lambda *a, **k: None)


def _ctx(product_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        workspace=SimpleNamespace(),
        blueprint=SimpleNamespace(product_id=product_id),
        state={},
        work_list=[],
    )


@pytest.mark.parametrize("product_id,switch", [("alpha", "1"), ("beta", "on")])
def test_run_writer_refuses_when_the_codewhale_switch_is_on(
    monkeypatch, _no_pre_writer_side_effects, product_id, switch
):
    """Switch on, two different blueprints: run_writer raises the typed refusal
    naming the new engine, and no worker process is started."""
    monkeypatch.setenv(writer_control.CODEWHALE_WRITER_ENV, switch)
    started: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append((a, k)))

    with pytest.raises(RoleError) as exc:
        run_writer(_ctx(product_id))

    assert "CodeWhale path" in str(exc.value)
    assert "app.factory.flow.codewhale_worker" in str(exc.value)
    assert started == [], "the refused path must not start a worker process"


@pytest.mark.parametrize("off", ["delenv", "zero"])
def test_the_switch_off_path_is_unchanged(monkeypatch, _no_pre_writer_side_effects, off):
    """Switch off: run_writer does NOT take the CodeWhale refusal; it enters
    the old template path (proven by reaching _writer_block_roster)."""
    if off == "delenv":
        monkeypatch.delenv(writer_control.CODEWHALE_WRITER_ENV, raising=False)
    else:
        monkeypatch.setenv(writer_control.CODEWHALE_WRITER_ENV, "0")

    sentinel = RuntimeError("reached the template path")

    def boom(*a, **k):
        raise sentinel

    monkeypatch.setattr(roles_handlers, "_writer_block_roster", boom)

    with pytest.raises(RuntimeError) as exc:
        run_writer(_ctx("gamma"))
    assert exc.value is sentinel

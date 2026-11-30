"""The compiled-brief dispatch announces its start only when the coder CLI is ready.

The start line names the command, the gap / work / REUSE ids and the time
limit, so a stalled session can be read back to what it was handed. It is
written before any branch is taken; with no ready CLI there is nothing to
announce and the line must not appear.
"""

from __future__ import annotations

import logging

import pytest

from app.factory.build import coder_session
from app.factory.build.authority import BuildRole
from app.factory.build.brief_compiler import compile_brief
from app.factory.build.coder_session import dispatch_compiled_brief
from app.factory.build.roles import RoleContext
from app.factory.build.workspace import RoleWorkspace

START = "C-BRIEF dispatch starting"


class _Cap:
    def __init__(self, cid):
        self.capability_id = cid
        self.block_ids = []
        self.strategy = "GENERATE"
        self.notes = cid


class _Plan:
    def __init__(self, *caps):
        self.capabilities = caps


class _Blueprint:
    product_name = "Sample"
    product_id = "sample"
    vertical = "sample"
    summary = "test data only"


def _dispatch(tmp_path, gaps):
    plan = _Plan(*(_Cap(g) for g in gaps))
    ctx = RoleContext(
        role=BuildRole.WRITER,
        workspace=RoleWorkspace(BuildRole.WRITER, tmp_path / "build"),
        blueprint=_Blueprint(),
        plan=plan,
        state={},
    )
    compiled = compile_brief(_Blueprint(), plan, store_ids=set())
    return dispatch_compiled_brief(ctx, compiled)


def _arm(monkeypatch, *, ready, command):
    """Ready-or-not CLI whose credentials are missing, so no session opens."""
    monkeypatch.setattr(coder_session, "deepseek_cli_ready", lambda *a, **k: ready)
    monkeypatch.setattr(coder_session, "resolve_code_cli", lambda *a, **k: command)
    monkeypatch.setattr(coder_session, "cli_available", lambda *a, **k: True)
    monkeypatch.setattr(coder_session, "brief_requires_cli", lambda: True)
    monkeypatch.setattr(coder_session, "cli_credentials_ok", lambda *a, **k: False)
    monkeypatch.setattr(coder_session, "cli_credentials_missing_detail", lambda *a, **k: "no key")


def _start_lines(caplog):
    return [r.getMessage() for r in caplog.records if START in r.getMessage()]


@pytest.mark.parametrize(
    "command,gaps",
    [("deepseek-code", ["gap_one"]), ("other-cli", ["gap_a", "gap_b"])],
)
def test_ready_cli_announces_the_dispatch_with_what_it_was_handed(
    tmp_path, monkeypatch, caplog, command, gaps
):
    _arm(monkeypatch, ready=True, command=command)
    caplog.set_level(logging.INFO, logger=coder_session.logger.name)

    result = _dispatch(tmp_path, gaps)

    lines = _start_lines(caplog)
    assert len(lines) == 1, lines
    assert f"command={command}" in lines[0]
    assert f"gaps={gaps}" in lines[0]
    assert result.ok is False


@pytest.mark.parametrize("command", ["deepseek-code", "other-cli"])
def test_cli_not_ready_writes_no_start_line(tmp_path, monkeypatch, caplog, command):
    _arm(monkeypatch, ready=False, command=command)
    caplog.set_level(logging.INFO, logger=coder_session.logger.name)

    result = _dispatch(tmp_path, ["gap_one"])

    assert _start_lines(caplog) == []
    assert result.ok is False

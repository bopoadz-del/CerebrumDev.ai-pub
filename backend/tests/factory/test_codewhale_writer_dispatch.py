"""Phase 5 dispatch wiring: the CodeWhale worker as the WRITER target."""

from __future__ import annotations

import json

import pytest

from app.factory.flow.codewhale_worker import (
    WorkerError,
    _dns_probe,
    _fmt_dns_probe,
    _parse_writer_receipt,
)
from app.factory.build.roles_handlers import writer_uses_codewhale
from app.factory.build.writer_prompt import render_writer_prompt


def test_writer_uses_codewhale_is_opt_in():
    assert writer_uses_codewhale({}) is False
    assert writer_uses_codewhale({"FACTORY_CODEWHALE_WRITER": "0"}) is False
    assert writer_uses_codewhale({"FACTORY_CODEWHALE_WRITER": "1"}) is True


def test_prompt_instructs_the_author_stamp():
    text = render_writer_prompt(
        type("B", (), {"product_id": "p", "product_name": "n", "vertical": "v", "summary": "s"})(),
        brief="probe",
    )
    # The prompt tells the writer to set the machine-read marker the gate
    # counts, not to write a sentence.
    from app.factory.build.authorship import authorship_marker_line

    assert authorship_marker_line("codewhale exec").replace("'", '"') in text


def _ctx(tmp_path):
    from app.factory.build.authority import BuildRole
    from app.factory.build.roles import RoleContext
    from app.factory.build.workspace import RoleWorkspace

    ws = RoleWorkspace(BuildRole.WRITER, tmp_path / "build")
    return RoleContext(
        role=BuildRole.WRITER,
        workspace=ws,
        blueprint=type(
            "B",
            (),
            {"product_id": "p", "product_name": "n", "vertical": "v", "summary": "s"},
        )(),
        plan=None,
        state={},
    )


def _receipt(tools, **kw):
    base = {
        "status": "completed",
        "termination_reason": "resolved",
        "provider": "deepseek",
        "model": "deepseek-v4-pro",
        "output": "built",
        "tools": tools,
        "error": None,
        "error_category": None,
    }
    base.update(kw)
    base["to_dict"] = lambda self: {
        k: v
        for k, v in type(self).__dict__.items()
        if k != "to_dict" and not k.startswith("__")
    }
    return type("R", (), base)()


def _plant_authored_handler(root):
    actions = root / "app" / "actions"
    actions.mkdir(parents=True, exist_ok=True)
    (actions / "cap.py").write_text(
        '"""Handler for capability cap.\n\n'
        'Written by the factory WRITER role (codewhale exec).\n'
        '"""\n'
        'AUTHORED_BY = "codewhale exec"\n',
        encoding="utf-8",
    )


def _ctx_with_budget(tmp_path, seconds_left):
    """A writer ctx whose phase budget has ``seconds_left`` remaining."""
    import time as _time

    ctx = _ctx(tmp_path)
    _plant_authored_handler(tmp_path / "build")
    now = _time.monotonic()
    ctx.deadline_box = {"at": now + float(seconds_left), "clock": _time.monotonic}
    return ctx


def test_stage_1_inspect_bumps_an_in_flight_writer_instead_of_stopping(tmp_path):
    """The interaction that IS the incident: once the writer wall outlives
    the stage-1 boundary, the budget inspector sees the CLI still in flight
    and BUMPS the wall (continue_stage_2) rather than hard-stopping a corpse.
    Pins budget_inspect.py:400-409 so the D1 fix cannot be undone from the
    inspector side."""
    from app.factory.build.budget_inspect import STAGE_1_S, STAGE_2_S, inspect_decision

    out = inspect_decision(
        stage="stage_1",
        snapshot={
            "cli_in_flight": True,
            "model_call_deadline_s": 5400.0,
            "agent_written": 3,
            "stub_rate": 0.4,
        },
        elapsed_s=STAGE_1_S,
        current_wall_s=STAGE_1_S,
        state={},
        workspace=tmp_path,
    )
    assert out["decision"] == "continue_stage_2", out
    assert out["next_wall_s"] == STAGE_2_S
    assert "not FACTORY_CODE_CLI_UNUSED" in out["reason"]


def test_codewhale_stamp_counts_as_agent_output(tmp_path):
    """The worker's stamped handlers satisfy the Phase 0.5 artifact gate."""
    from app.factory.build.authorship import agent_written_handler_ids_in_workspace

    actions = tmp_path / "app" / "actions"
    actions.mkdir(parents=True)
    (actions / "cap.py").write_text(
        '"""Handler for capability cap.\n\n'
        "Written by the factory WRITER role (codewhale exec).\n"
        '"""\n'
        'AUTHORED_BY = "codewhale exec"\n',
        encoding="utf-8",
    )
    assert agent_written_handler_ids_in_workspace(tmp_path) == ["cap"]


def test_slot_wait_bound_is_the_run_ceiling(tmp_path):
    """The writer's slot-wait reader returns the run's own remaining ceiling
    (deadline_box['ceiling_at']) -- not a separate, shorter timeout.
    (Was: FACTORY_WORKER_SLOT_WAIT_S, a 900s knob, now gone.)"""
    from app.factory.build.roles_handlers import _writer_slot_wait_left

    now = {"t": 1000.0}
    ctx = _ctx(tmp_path)
    ctx.deadline_box = {"ceiling_at": 1000.0 + 7200.0, "clock": lambda: now["t"]}
    left = _writer_slot_wait_left(ctx)
    assert left() == pytest.approx(7200.0)
    now["t"] = 1000.0 + 7200.0
    assert left() == pytest.approx(0.0)
    ctx.deadline_box = {}
    assert _writer_slot_wait_left(ctx)() is None


# -- Writer network retry (Advisor 13:12Z) ------------------------------------


def _fake_worker_with_receipts(receipts, calls):
    """A run_worker_job fake that returns the given receipts in order."""

    def fake(
        prompt,
        dest,
        tenant_store=None,
        session_id="",
        product_id="",
        progress=None,
        timeout_s=None,
        live_time_left=None,
        slot_wait_left=None,
        on_slot_wait=None,
    ):
        calls.append(dict(dest=dest))
        return receipts[min(len(calls) - 1, len(receipts) - 1)]

    return fake


def _network_failure_receipt(error: str):
    """A returned (not raised) receipt for the DNS/model_error abort."""
    return _receipt(
        [],
        status="failed",
        termination_reason="model_error",
        error_category="network",
        error=error,
    )


def _network_receipt_line(error: str) -> str:
    """A receipt the CLI prints on a DNS failure before exiting 75."""
    return json.dumps(
        {
            "status": "failed",
            "termination_reason": "model_error",
            "provider": "deepseek",
            "model": "deepseek-v4-pro",
            "output": "",
            "tools": [],
            "error": f"error sending request for url (https://api.deepseek.com/v1/chat/completions): client error (Connect): {error}",
            "error_category": "network",
        }
    )


@pytest.mark.parametrize(
    "error",
    [
        "dns error: failed to lookup address information: Try again",
        "dns error: failed to lookup address information: Temporary failure in name resolution",
    ],
)
def test_parse_writer_receipt_returns_receipt_on_nonzero_exit(error):
    """A DNS/model failure exits the CLI 75 while STILL printing its receipt.
    The receipt must be returned (not raised as exit 75) so the caller's
    retry loop sees error_category=network. Two inputs (two error strings)."""
    receipt = _parse_writer_receipt([_network_receipt_line(error)], 75)
    assert receipt.status == "failed"
    assert receipt.error_category == "network"
    assert receipt.termination_reason == "model_error"


@pytest.mark.parametrize(
    "stdout_lines",
    [
        ["a plain stderr-style line", "no receipt json here"],
        [],
    ],
)
def test_parse_writer_receipt_raises_exit_on_nonzero_without_receipt(stdout_lines):
    """With no parseable receipt, a non-zero exit still raises exit N (the
    pre-fix behaviour is preserved). Two inputs (garbage lines, no lines)."""
    with pytest.raises(WorkerError, match="exit 75"):
        _parse_writer_receipt(stdout_lines, 75)


def test_parse_writer_receipt_raises_non_json_on_zero_exit():
    """A clean exit with no receipt JSON is still a named failure."""
    with pytest.raises(WorkerError, match="non-JSON summary"):
        _parse_writer_receipt(["no receipt"], 0)


@pytest.mark.parametrize(
    "status,model,tool_count",
    [
        ("completed", "deepseek-v4-pro", 0),
        ("completed", "deepseek-v4-pro", 2),
    ],
)
def test_parse_writer_receipt_returns_success_receipt_on_zero_exit(
    status, model, tool_count
):
    """Regression: a zero exit with a normal receipt still parses. Two inputs."""
    tools = [{"name": f"t{i}"} for i in range(tool_count)]
    receipt = _parse_writer_receipt(
        [json.dumps({"status": status, "termination_reason": "resolved",
                     "provider": "deepseek", "model": model, "output": "ok",
                     "tools": tools, "error": None, "error_category": None})],
        0,
    )
    assert receipt.status == status
    assert receipt.model == model
    assert len(receipt.tools) == tool_count
    assert receipt.error_category is None


class _FakeCompleted:
    returncode = 0
    stderr = ""

    def __init__(self, stdout: str):
        self.stdout = stdout


@pytest.mark.parametrize(
    "stdout_json,key",
    [
        (
            '{"api.deepseek.com": {"resolved": ["1.2.3.4"], "elapsed_ms": 2.1}, '
            '"api.github.com": {"resolved": ["5.6.7.8"], "elapsed_ms": 1.9}}',
            "resolved",
        ),
        (
            '{"api.deepseek.com": {"error": "gaierror: [Errno -3] Try again", '
            '"elapsed_ms": 8000.0}}',
            "error",
        ),
    ],
)
def test_dns_probe_parses_resolved_and_error(tmp_path, monkeypatch, stdout_json, key):
    """The DNS probe (Advisor 14:42Z step a) reports either a resolved host or
    the getaddrinfo error text, each with elapsed_ms. Two inputs."""
    import subprocess

    monkeypatch.setattr(
        "app.factory.flow.agent_confine.confinement_popen_kwargs",
        lambda cwd, exe: {},
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: _FakeCompleted(stdout_json),
    )
    result = _dns_probe(tmp_path, {"PATH": "/usr/bin"})
    host = next(h for h in result if not h.startswith("_"))
    assert key in result[host]
    assert "elapsed_ms" in result[host]


@pytest.mark.parametrize(
    "value,needle",
    [
        ({"resolved": ["1.2.3.4", "5.6.7.8"], "elapsed_ms": 2.1}, "resolved 1.2.3.4,5.6.7.8"),
        ({"error": "gaierror: Try again", "elapsed_ms": 8000.0}, "error gaierror: Try again"),
        ("a plain string", "a plain string"),
    ],
)
def test_fmt_dns_probe_resolved_error_and_scalar(value, needle):
    """Each probe result shape formats differently (kills constant_return)."""
    assert needle in _fmt_dns_probe(value)


def test_dns_probe_records_a_generic_spawn_failure(monkeypatch, tmp_path):
    """Any unexpected subprocess failure is recorded as _probe_error, never
    raised (kills the drop_rule mutant on the except Exception branch)."""
    import subprocess

    monkeypatch.setattr(
        "app.factory.flow.agent_confine.confinement_popen_kwargs",
        lambda cwd, exe: {},
    )

    def _boom(*a, **k):
        raise TypeError("no context manager")

    monkeypatch.setattr(subprocess, "run", _boom)
    result = _dns_probe(tmp_path, {"PATH": "/usr/bin"})
    assert "_probe_error" in result
    assert "TypeError" in result["_probe_error"]


def _fake_run_raiser(exc):
    def _raise(*a, **k):
        raise exc

    return _raise


class _NonZeroProc:
    returncode = 75
    stdout = ""
    stderr = "exit 75 tail"


class _NonJsonProc:
    returncode = 0
    stdout = "not json at all"
    stderr = ""


@pytest.mark.parametrize(
    "patch,needle",
    [
        # Confinement unavailable (no Landlock) -> recorded, never raised.
        ("confinement", "confinement unavailable"),
        # subprocess timeout -> recorded.
        ("timeout", "timeout"),
        # OSError on spawn -> recorded.
        ("oserror", "spawn failed"),
        # non-zero exit with no parseable receipt -> recorded.
        ("nonzero", "exit 75"),
        # zero exit, non-JSON stdout -> recorded.
        ("nonjson", "non-JSON"),
    ],
)
def test_dns_probe_records_every_failure_shape(monkeypatch, tmp_path, patch, needle):
    """Each failure branch of _dns_probe returns a typed _probe_error instead of
    raising (kills drop_rule mutants on every branch)."""
    import subprocess

    from app.factory.flow.agent_confine import ConfinementUnavailable

    if patch == "confinement":
        monkeypatch.setattr(
            "app.factory.flow.agent_confine.confinement_popen_kwargs",
            lambda cwd, exe: (_ for _ in ()).throw(ConfinementUnavailable("no landlock")),
        )
    else:
        monkeypatch.setattr(
            "app.factory.flow.agent_confine.confinement_popen_kwargs",
            lambda cwd, exe: {},
        )
    if patch == "timeout":
        monkeypatch.setattr(
            subprocess, "run", _fake_run_raiser(subprocess.TimeoutExpired("x", 1))
        )
    elif patch == "oserror":
        monkeypatch.setattr(subprocess, "run", _fake_run_raiser(OSError("spawn")))
    elif patch == "nonzero":
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: _NonZeroProc())
    elif patch == "nonjson":
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: _NonJsonProc())

    result = _dns_probe(tmp_path, {"PATH": "/usr/bin"})
    assert "_probe_error" in result
    assert needle in result["_probe_error"]



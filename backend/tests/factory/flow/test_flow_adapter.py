"""Tests for the flow adapter: the call-site switch onto the new engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.flow_adapter import (
    MissingFlowRole,
    chat_brief_from_blueprint,
    chat_llm,
    flow_build_status,
    flow_chat_session_from_state,
    flow_chat_turn,
    flow_engine_selected,
    flow_role_env,
    history_entry,
    missing_flow_roles,
    qa_root_for,
    read_flow_run,
    reply_payload,
    turns_to_history,
    valid_level,
)

# CI exports LLM_PROVIDER=kimi and CEREBRUM_LLM_API_KEY (stub). The missing-role
# tests must clear every key the adapter maps from — not just the role-specific
# ones — or CI resolves roles the test says are absent.
_LLM_ENV_NAMES = (
    "LLM_PROVIDER",
    "CEREBRUM_LLM_API_KEY",
    "CEREBRUM_LLM_BASE_URL",
    "CEREBRUM_LLM_MODEL",
    "CEREBRUM_CHAT_LLM_API_KEY",
    "CEREBRUM_CHAT_LLM_BASE_URL",
    "CEREBRUM_CHAT_LLM_MODEL",
    "CEREBRUM_FACTORY_LLM_API_KEY",
    "CEREBRUM_FACTORY_LLM_BASE_URL",
    "CEREBRUM_FACTORY_LLM_MODEL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "CLAUDE_API_KEY",
    "CLAUDE_MODEL",
    "DEEPSEEK_API_KEY",
    "KIMI_API_KEY",
    "OPENROUTER_API_KEY",
)


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _LLM_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_flow_live_proof_sse_parser() -> None:
    import importlib.util

    script = Path(__file__).resolve().parents[4] / "scripts" / "flow_live_proof.py"
    spec = importlib.util.spec_from_file_location("flow_live_proof", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = (
        'event: info\ndata: {"summary": "hi", "controls": ["approve"]}\n\n'
        'event: done\ndata: ""\n\n'
    )
    assert mod._summary(raw) == "hi"
    assert mod._controls(raw) == ["approve"]


def test_reply_payload_carries_controls_and_brief() -> None:
    from types import SimpleNamespace
    from app.factory.flow.chat import Control, ReplyKind

    reply = SimpleNamespace(
        message="Draft ready",
        kind=ReplyKind.brief,
        controls=[Control.approve, Control.set_build_level],
        chat_brief={"schema": "chat_brief.v1"},
    )
    payload = reply_payload(reply)
    assert payload["summary"] == "Draft ready"
    assert payload["kind"] == "brief"
    assert payload["controls"] == ["approve", "set_build_level"]
    assert payload["chat_brief"]["schema"] == "chat_brief.v1"


def test_reply_payload_without_controls() -> None:
    from types import SimpleNamespace
    from app.factory.flow.chat import ReplyKind

    payload = reply_payload(SimpleNamespace(message="hi", kind=ReplyKind.reply, controls=None, chat_brief=None))
    assert payload["controls"] == []
    assert "chat_brief" not in payload


def test_inflight_legacy_builds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.factory.build_jobs as build_jobs
    from app.factory.flow_adapter import inflight_legacy_builds

    states = {}
    for name, state in (("a", "building"), ("b", "succeeded"), ("c", "failed"), ("d", "waiting")):
        d = tmp_path / name
        d.mkdir()
        (d / "build_ledger.jsonl").write_text("", encoding="utf-8")
        states[str(d)] = {"state": state}
    (tmp_path / "no_ledger").mkdir()  # not a legacy build workspace
    monkeypatch.setattr(build_jobs, "build_status", lambda out, **k: states[str(out)])
    got = inflight_legacy_builds(tmp_path)
    assert [g["output_dir"] for g in got] == [str(tmp_path / "a"), str(tmp_path / "d")]
    assert [g["state"] for g in got] == ["building", "waiting"]
    assert inflight_legacy_builds(tmp_path / "does_not_exist") == []


def test_chat_brief_from_blueprint() -> None:
    from types import SimpleNamespace
    from app.factory.flow import levels

    level_id = levels.level_ids()[0]
    bp = SimpleNamespace(
        build_level=level_id,
        product_name="Bakery Ops",
        capabilities=[SimpleNamespace(id="cap_a", description="Manage orders")],
    )
    brief = chat_brief_from_blueprint(bp, "build a bakery app")
    assert brief["schema"] == "chat_brief.v1"
    assert brief["level"] == level_id
    assert brief["user_turns"][0]["text"] == "build a bakery app"
    assert brief["features"][0]["text"] == "Manage orders"


def test_chat_llm_unconfigured_names_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    with pytest.raises(MissingFlowRole):
        chat_llm()


def test_chat_llm_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_API_KEY", "sk-chat")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", "deepseek-flash")
    llm = chat_llm()
    assert llm.config["provider"] == "deepseek"
    assert llm.config["model"] == "deepseek-flash"


def test_flow_chat_session_from_state() -> None:
    from types import SimpleNamespace
    from app.factory.flow import levels

    level_id = levels.level_ids()[0]

    class PD:
        build_level = level_id

    state = SimpleNamespace(
        chat_history=[
            {"role": "user", "content": "I need a bakery app"},
            {"role": "assistant", "content": "Which level?"},
        ],
        product_design=PD(),
    )
    session = flow_chat_session_from_state(state)
    assert session.level == level_id
    assert [t.text for t in session.conversation] == ["I need a bakery app", "Which level?"]
    assert session.conversation[0].role is Role.user
    assert session.conversation[1].role is Role.floor


def test_valid_level() -> None:
    from app.factory.flow import levels

    ids = levels.level_ids()
    assert valid_level(ids[0]) == ids[0]
    assert valid_level("not-a-level") is None
    assert valid_level(None) is None
    assert valid_level("") is None
from app.factory.flow.chat_session import ChatSession, Role, Turn


def test_flow_chat_turn_writes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.factory.flow.chat as flow_chat_mod
    from types import SimpleNamespace

    monkeypatch.setattr(flow_chat_mod, "chat_enabled", lambda: True)
    session = ChatSession()
    llm = lambda messages: {"action": "reply", "message": "ok"}

    class PD:
        build_level = None

    pd = PD()
    state = SimpleNamespace(chat_history=[], product_design=pd)
    flow_chat_turn(state, session, "hello", llm)
    assert state.chat_history == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "ok"},
    ]
    assert pd.build_level is None


def test_flow_chat_turn_mirrors_level(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.factory.flow.chat as flow_chat_mod
    from types import SimpleNamespace

    monkeypatch.setattr(flow_chat_mod, "chat_enabled", lambda: True)
    session = ChatSession()
    session.level = "prototype"
    llm = lambda messages: {"action": "reply", "message": "ok"}

    class PD:
        build_level = None

    pd = PD()
    state = SimpleNamespace(chat_history=[], product_design=pd)
    flow_chat_turn(state, session, "hello", llm)
    assert pd.build_level == "prototype"


def test_history_entry_role_mapping() -> None:
    assert history_entry(Role.user, "hi") == {"role": "user", "content": "hi"}
    assert history_entry(Role.floor, "hello") == {"role": "assistant", "content": "hello"}


def test_turns_to_history() -> None:
    turns = [Turn(Role.user, "build a bakery"), Turn(Role.floor, "which level?")]
    assert turns_to_history(turns) == [
        {"role": "user", "content": "build a bakery"},
        {"role": "assistant", "content": "which level?"},
    ]


def test_qa_root_is_outside_product_root() -> None:
    out = Path("C:/workspaces/plt_abc")
    qa = qa_root_for(out)
    assert qa == Path("C:/workspaces/plt_abc.qa")
    assert qa != out
    assert str(out) not in str(qa) or str(out) + ".qa" == str(qa)


def test_flow_config_defaults_read_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.factory.flow_adapter import flow_config_defaults

    monkeypatch.delenv("FACTORY_FLOW_TIMEOUT_S", raising=False)
    monkeypatch.delenv("FACTORY_FLOW_EVIDENCE_MAX_BYTES", raising=False)
    cfg = flow_config_defaults()
    assert cfg["timeout_s"] == 3600.0
    assert cfg["evidence_max_bytes"] == 1_000_000
    monkeypatch.setenv("FACTORY_FLOW_TIMEOUT_S", "120")
    monkeypatch.setenv("FACTORY_FLOW_EVIDENCE_MAX_BYTES", "5000")
    cfg = flow_config_defaults()
    assert cfg["timeout_s"] == 120.0
    assert cfg["evidence_max_bytes"] == 5000


def test_run_new_engine_sequence(tmp_path: Path, role_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """run_new_engine drives: start_run -> runner.run (2-4) -> record_planned -> run_flow (5-9)."""
    from app.factory.flow_adapter import run_new_engine
    import app.factory.flow.flow_run as flow_run_mod
    import app.factory.flow.run_flow as run_flow_mod
    import app.factory.flow.runner as runner_mod

    order: list[str] = []
    monkeypatch.setattr(runner_mod, "run", lambda *a, **k: order.append("runner.run"))
    monkeypatch.setattr(flow_run_mod, "start_run", lambda p: order.append("start_run"))
    monkeypatch.setattr(flow_run_mod, "record_planned", lambda p: order.append("record_planned"))
    monkeypatch.setattr(
        run_flow_mod,
        "run_flow",
        lambda *a, **k: order.append("run_flow") or {"build_id": "b", "outcome": "store_green", "steps": []},
    )
    run_new_engine(
        {"level": "prototype"},
        workspace=tmp_path / "product",
        store_root=tmp_path / "store",
        qa_root=tmp_path / "qa",
        timeout_s=60.0,
        evidence_max_bytes=1_000,
    )
    assert order == ["start_run", "runner.run", "record_planned", "run_flow"]


def test_run_new_engine_run_started_skips_mint(tmp_path: Path, role_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """With run_started=True the caller already minted the record; no second start_run."""
    from app.factory.flow_adapter import run_new_engine
    import app.factory.flow.flow_run as flow_run_mod
    import app.factory.flow.run_flow as run_flow_mod
    import app.factory.flow.runner as runner_mod

    order: list[str] = []
    monkeypatch.setattr(runner_mod, "run", lambda *a, **k: order.append("runner.run"))
    monkeypatch.setattr(flow_run_mod, "start_run", lambda p: order.append("start_run"))
    monkeypatch.setattr(flow_run_mod, "record_planned", lambda p: order.append("record_planned"))
    monkeypatch.setattr(
        run_flow_mod,
        "run_flow",
        lambda *a, **k: order.append("run_flow") or {"build_id": "b", "outcome": "store_green", "steps": []},
    )
    run_new_engine(
        {"level": "prototype"},
        workspace=tmp_path / "product",
        store_root=tmp_path / "store",
        qa_root=tmp_path / "qa",
        timeout_s=60.0,
        evidence_max_bytes=1_000,
        run_started=True,
    )
    assert order == ["runner.run", "record_planned", "run_flow"]



@pytest.fixture
def role_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete role configuration so the flow can resolve all three roles."""
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_API_KEY", "sk-chat")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("CEREBRUM_FACTORY_LLM_API_KEY", "sk-factory")
    monkeypatch.setenv("CEREBRUM_FACTORY_LLM_MODEL", "deepseek-v4-pro")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")


def test_flow_engine_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORY_BUILD_ENGINE", "flow")
    assert flow_engine_selected() is True
    monkeypatch.setenv("FACTORY_BUILD_ENGINE", "runner")
    assert flow_engine_selected() is False


def test_flow_role_env_maps_ladder(role_env: None) -> None:
    env = flow_role_env()
    assert env["FLOW_ARCHITECT_LLM_PROVIDER"] == "deepseek"
    assert env["FLOW_ARCHITECT_LLM_MODEL"] == "deepseek-v4-pro"
    assert env["FLOW_WRITER_LLM_MODEL"] == "deepseek-v4-pro"
    assert env["FLOW_GRADER_LLM_PROVIDER"] == "claude"
    assert env["FLOW_GRADER_LLM_MODEL"] == "claude-sonnet-4-5"
    assert missing_flow_roles() == []


def test_flow_role_override_wins(role_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_WRITER_LLM_PROVIDER", "openai")
    monkeypatch.setenv("FLOW_WRITER_LLM_BASE_URL", "https://override.example/v1")
    monkeypatch.setenv("FLOW_WRITER_LLM_MODEL", "writer-pro")
    monkeypatch.setenv("FLOW_WRITER_LLM_API_KEY", "sk-writer")
    env = flow_role_env()
    assert env["FLOW_WRITER_LLM_PROVIDER"] == "openai"
    assert env["FLOW_WRITER_LLM_MODEL"] == "writer-pro"


def test_missing_roles_named(monkeypatch: pytest.MonkeyPatch) -> None:
    # No LLM keys at all: every flow role is missing.
    _clear_llm_env(monkeypatch)
    assert set(missing_flow_roles()) == {"architect", "writer", "grader"}


def test_flow_build_status_reads_record(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    steps = [
        {"step": i, "status": "done", "files": [{"file": f"STEP{i}.json", "sha256": "a" * 64}]}
        for i in range(2, 10)
    ]
    record = {"schema": "flow_run.v1", "build_id": "b123", "outcome": "store_green", "steps": steps}
    (docs / "FLOW_RUN.json").write_text(json.dumps(record), encoding="utf-8")
    status = flow_build_status(tmp_path)
    assert status["build_id"] == "b123"
    assert status["outcome"] == "store_green"
    assert status["current_step"] == 9
    assert len(status["steps"]) == 8


def test_flow_build_status_not_started(tmp_path: Path) -> None:
    assert read_flow_run(tmp_path) == {"build_id": "", "outcome": "not_started", "steps": []}
    assert flow_build_status(tmp_path)["outcome"] == "not_started"


def test_missing_flow_role_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.factory.flow_adapter import run_new_engine

    _clear_llm_env(monkeypatch)
    with pytest.raises(MissingFlowRole):
        run_new_engine(
            {"level": "prototype"},
            workspace=tmp_path,
            store_root=tmp_path / "store",
            qa_root=tmp_path / "qa",
            timeout_s=60.0,
            evidence_max_bytes=1_000_000,
        )


def _write_run(workspace: Path, outcome: str, steps: list[dict]) -> None:
    docs = workspace / "docs"
    docs.mkdir(exist_ok=True)
    record = {"schema": "flow_run.v1", "build_id": "b123", "outcome": outcome, "steps": steps}
    (docs / "FLOW_RUN.json").write_text(json.dumps(record), encoding="utf-8")


def _step(step: int) -> dict:
    return {"step": step, "status": "done", "files": [{"file": f"STEP{step}.json", "sha256": "a" * 64}]}


def test_flow_build_status_plan_blocked(tmp_path: Path) -> None:
    _write_run(tmp_path, "plan_blocked", [_step(i) for i in (2, 3, 4, 5)])
    (tmp_path / "docs" / "PLAN_REVIEW.json").write_text(
        json.dumps(
            {
                "schema": "plan_review.v1",
                "build_id": "b123",
                "level": "prototype",
                "decision": "plan_blocked",
                "blocked_reason": "off_track",
                "restart_suggestion": "describe the bakery again",
                "coder_trace": "absent",
                "rounds": [],
            }
        ),
        encoding="utf-8",
    )
    status = flow_build_status(tmp_path)
    assert status["outcome"] == "plan_blocked"
    assert status["level"] == "prototype"
    assert status["blocked_reason"] == "off_track"
    assert status["restart_suggestion"] == "describe the bakery again"


def test_flow_build_status_held_qa_with_receipts(tmp_path: Path) -> None:
    _write_run(tmp_path, "held_qa", [_step(i) for i in range(2, 10)])
    qa = tmp_path / "qa"
    qa.mkdir()
    (qa / "TESTER_RECEIPT.json").write_text(
        json.dumps(
            {
                "schema": "qa_receipt.v1",
                "role": "tester",
                "build_id": "b123",
                "fingerprint": "fp",
                "status": "FAIL",
                "results": [{"item_id": "t1", "ran": True, "observation": "x", "unmet": ["bad"]}],
                "reason": "one probe failed",
            }
        ),
        encoding="utf-8",
    )
    (qa / "GRADER_RECEIPT.json").write_text(
        json.dumps(
            {
                "schema": "qa_receipt.v1",
                "role": "grader",
                "build_id": "b123",
                "fingerprint": "fp",
                "level": "prototype",
                "status": "FAIL",
                "verdicts": [{"item_id": "g1", "verdict": "not_met", "evidence": "", "why": "nope"}],
                "level_breaches": [],
                "reason": "one item not met",
            }
        ),
        encoding="utf-8",
    )
    status = flow_build_status(tmp_path, qa_root=qa)
    assert status["outcome"] == "held_qa"
    assert status["qa_round"]["status"] == "HOLD"
    assert status["qa_round"]["tester"] == "FAIL"
    assert status["qa_round"]["grader"] == "FAIL"
    assert status["receipts"]["tester"].endswith("TESTER_RECEIPT.json")


def test_flow_build_status_store_green(tmp_path: Path) -> None:
    _write_run(tmp_path, "store_green", [_step(i) for i in range(2, 10)])
    (tmp_path / "docs" / "STORE_GATE.json").write_text(
        json.dumps(
            {
                "schema": "store_gate.v1",
                "build_id": "b123",
                "level": "prototype",
                "status": "STORE_GREEN",
                "checks": [{"check": "qa_receipts", "state": "passed", "reasons": [], "advisory": []}],
            }
        ),
        encoding="utf-8",
    )
    status = flow_build_status(tmp_path)
    assert status["outcome"] == "store_green"
    assert status["gate"]["status"] == "STORE_GREEN"
    assert status["qa_round"] is None or status["qa_round"]["status"] == "PASS"

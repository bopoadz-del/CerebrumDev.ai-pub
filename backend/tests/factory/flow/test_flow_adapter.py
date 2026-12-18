"""Tests for the flow adapter: the call-site switch onto the new engine.

New value tests are parametrized with >= 2 distinct inputs (CI-M-b two-input
lint); the @parametrize cases are genuine variations of the input.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.factory.flow import levels
from app.factory.flow.chat import Control, ReplyKind
from app.factory.flow.chat_session import ChatSession, Role, Turn
from app.factory.flow_adapter import (
    MissingFlowRole,
    chat_brief_from_blueprint,
    chat_llm,
    flow_build_status,
    flow_chat_session_from_state,
    flow_chat_turn,
    flow_engine_selected,
    flow_role_env,
    flow_build_in_flight,
    history_entry,
    inflight_legacy_builds,
    missing_flow_roles,
    qa_root_for,
    read_flow_run,
    reply_payload,
    run_new_engine,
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


def _write_run(workspace: Path, outcome: str, steps: list[dict], build_id: str = "b123") -> None:
    docs = workspace / "docs"
    docs.mkdir(exist_ok=True)
    record = {"schema": "flow_run.v1", "build_id": build_id, "outcome": outcome, "steps": steps}
    (docs / "FLOW_RUN.json").write_text(json.dumps(record), encoding="utf-8")


def _step(step: int) -> dict:
    return {"step": step, "status": "done", "files": [{"file": f"STEP{step}.json", "sha256": "a" * 64}]}


@pytest.mark.parametrize("summary", ["hi", "hello"])
def test_flow_live_proof_sse_parser(summary: str) -> None:
    script = Path(__file__).resolve().parents[4] / "scripts" / "flow_live_proof.py"
    spec = importlib.util.spec_from_file_location("flow_live_proof", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = (
        f'event: info\ndata: {{"summary": "{summary}", "controls": ["approve"]}}\n\n'
        'event: done\ndata: ""\n\n'
    )
    assert mod._summary(raw) == summary
    assert mod._controls(raw) == ["approve"]


@pytest.mark.parametrize(
    "controls",
    [[Control.approve, Control.set_build_level], [Control.confirm_level]],
)
def test_reply_payload_carries_controls_and_brief(controls: list) -> None:
    reply = SimpleNamespace(
        message="Draft ready",
        kind=ReplyKind.brief,
        controls=controls,
        chat_brief={"schema": "chat_brief.v1"},
    )
    payload = reply_payload(reply)
    assert payload["summary"] == "Draft ready"
    assert payload["kind"] == "brief"
    assert payload["controls"] == [c.value for c in controls]
    assert payload["chat_brief"]["schema"] == "chat_brief.v1"


@pytest.mark.parametrize("message", ["hi", "hello"])
def test_reply_payload_without_controls(message: str) -> None:
    payload = reply_payload(
        SimpleNamespace(message=message, kind=ReplyKind.reply, controls=None, chat_brief=None)
    )
    assert payload["summary"] == message
    assert payload["controls"] == []
    assert "chat_brief" not in payload


@pytest.mark.parametrize("inflight_state", ["building", "waiting"])
def test_inflight_legacy_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inflight_state: str
) -> None:
    import app.factory.build_jobs as build_jobs

    states = {}
    for name, state in (("a", inflight_state), ("b", "succeeded"), ("c", "failed")):
        d = tmp_path / name
        d.mkdir()
        (d / "build_ledger.jsonl").write_text("", encoding="utf-8")
        states[str(d)] = {"state": state}
    (tmp_path / "no_ledger").mkdir()  # not a legacy build workspace
    monkeypatch.setattr(build_jobs, "build_status", lambda out, **k: states[str(out)])
    got = inflight_legacy_builds(tmp_path)
    assert [g["output_dir"] for g in got] == [str(tmp_path / "a")]
    assert [g["state"] for g in got] == [inflight_state]
    assert inflight_legacy_builds(tmp_path / "does_not_exist") == []


@pytest.mark.parametrize("description", ["Manage orders", "Track stock"])
@pytest.mark.parametrize("cap_kind", ["dict", "object"])
def test_chat_brief_from_blueprint(description: str, cap_kind: str) -> None:
    level_id = levels.level_ids()[0]
    cap = (
        {"id": "cap_a", "description": description}
        if cap_kind == "dict"
        else SimpleNamespace(id="cap_a", description=description)
    )
    bp = SimpleNamespace(
        build_level=level_id,
        product_name="Bakery Ops",
        capabilities=[cap],
    )
    brief = chat_brief_from_blueprint(bp, "build a bakery app")
    assert brief["schema"] == "chat_brief.v1"
    assert brief["level"] == level_id
    assert brief["user_turns"][0]["text"] == "build a bakery app"
    assert brief["features"][0]["text"] == description


def test_chat_llm_unconfigured_names_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    with pytest.raises(MissingFlowRole):
        chat_llm()


@pytest.mark.parametrize("model", ["deepseek-v4-pro", "deepseek-v4-mini"])
def test_chat_llm_configured(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    """The flow chat reads the architect/factory slot (owner ruling), not the chat slot."""
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("CEREBRUM_FACTORY_LLM_API_KEY", "sk-factory")
    monkeypatch.setenv("CEREBRUM_FACTORY_LLM_MODEL", model)
    # The chat slot differs, so a chat model that wrongly read it fails here.
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_API_KEY", "sk-chat")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", "deepseek-flash")
    llm = chat_llm()
    assert llm.config["provider"] == "deepseek"
    assert llm.config["model"] == model


@pytest.mark.parametrize("level_index", [0, 1])
def test_flow_chat_session_from_state(level_index: int) -> None:
    level_id = levels.level_ids()[level_index]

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


@pytest.mark.parametrize("level_index", [0, 1])
def test_valid_level(level_index: int) -> None:
    ids = levels.level_ids()
    assert valid_level(ids[level_index]) == ids[level_index]
    assert valid_level("not-a-level") is None
    assert valid_level(None) is None
    assert valid_level("") is None


@pytest.mark.parametrize("message", ["hello", "build a bakery"])
def test_flow_chat_turn_writes_through(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    import app.factory.flow.chat as flow_chat_mod

    monkeypatch.setattr(flow_chat_mod, "chat_enabled", lambda: True)
    session = ChatSession()
    llm = lambda messages: {"action": "reply", "message": "ok"}

    class PD:
        build_level = None

    pd = PD()
    state = SimpleNamespace(chat_history=[], product_design=pd)
    flow_chat_turn(state, session, message, llm)
    assert state.chat_history == [
        {"role": "user", "content": message},
        {"role": "assistant", "content": "ok"},
    ]
    assert pd.build_level is None


@pytest.mark.parametrize("level_index", [0, 1])
def test_flow_chat_turn_mirrors_level(monkeypatch: pytest.MonkeyPatch, level_index: int) -> None:
    import app.factory.flow.chat as flow_chat_mod

    level = levels.level_ids()[level_index]
    monkeypatch.setattr(flow_chat_mod, "chat_enabled", lambda: True)
    session = ChatSession()
    session.level = level
    llm = lambda messages: {"action": "reply", "message": "ok"}

    class PD:
        build_level = None

    pd = PD()
    state = SimpleNamespace(chat_history=[], product_design=pd)
    flow_chat_turn(state, session, "hello", llm)
    assert pd.build_level == level


@pytest.mark.parametrize(
    "role,expected",
    [(Role.user, "user"), (Role.floor, "assistant")],
)
def test_history_entry_role_mapping(role: Role, expected: str) -> None:
    assert history_entry(role, "hi") == {"role": expected, "content": "hi"}


@pytest.mark.parametrize(
    "turns,expected",
    [
        (
            [Turn(Role.user, "build a bakery"), Turn(Role.floor, "which level?")],
            [
                {"role": "user", "content": "build a bakery"},
                {"role": "assistant", "content": "which level?"},
            ],
        ),
        ([Turn(Role.floor, "hi")], [{"role": "assistant", "content": "hi"}]),
    ],
)
def test_turns_to_history(turns: list, expected: list) -> None:
    assert turns_to_history(turns) == expected


@pytest.mark.parametrize(
    "output_dir,expected",
    [
        ("C:/workspaces/plt_abc", "C:/workspaces/plt_abc.qa"),
        ("/tmp/plt_xyz", "/tmp/plt_xyz.qa"),
    ],
)
def test_qa_root_is_outside_product_root(output_dir: str, expected: str) -> None:
    out = Path(output_dir)
    qa = qa_root_for(out)
    assert qa == Path(expected)
    assert qa != out


@pytest.mark.parametrize("timeout,evidence", [("120", "5000"), ("30", "250")])
def test_flow_config_defaults_read_env(
    monkeypatch: pytest.MonkeyPatch, timeout: str, evidence: str
) -> None:
    from app.factory.flow_adapter import flow_config_defaults

    monkeypatch.delenv("FACTORY_FLOW_TIMEOUT_S", raising=False)
    monkeypatch.delenv("FACTORY_FLOW_EVIDENCE_MAX_BYTES", raising=False)
    cfg = flow_config_defaults()
    assert cfg["timeout_s"] == 3600.0
    assert cfg["evidence_max_bytes"] == 1_000_000
    monkeypatch.setenv("FACTORY_FLOW_TIMEOUT_S", timeout)
    monkeypatch.setenv("FACTORY_FLOW_EVIDENCE_MAX_BYTES", evidence)
    cfg = flow_config_defaults()
    assert cfg["timeout_s"] == float(timeout)
    assert cfg["evidence_max_bytes"] == int(evidence)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_run_new_engine_sequence(
    tmp_path: Path, role_env: None, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    """run_new_engine drives: start_run -> runner.run (2-4) -> record_planned -> run_flow (5-9)."""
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
        lambda *a, **k: order.append("run_flow")
        or {"build_id": "b", "outcome": "store_green", "steps": []},
    )
    run_new_engine(
        {"level": level},
        workspace=tmp_path / "product",
        store_root=tmp_path / "store",
        qa_root=tmp_path / "qa",
        timeout_s=60.0,
        evidence_max_bytes=1_000,
    )
    assert order == ["start_run", "runner.run", "record_planned", "run_flow"]


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_run_new_engine_run_started_skips_mint(
    tmp_path: Path, role_env: None, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    """With run_started=True the caller already minted the record; no second start_run."""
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
        lambda *a, **k: order.append("run_flow")
        or {"build_id": "b", "outcome": "store_green", "steps": []},
    )
    run_new_engine(
        {"level": level},
        workspace=tmp_path / "product",
        store_root=tmp_path / "store",
        qa_root=tmp_path / "qa",
        timeout_s=60.0,
        evidence_max_bytes=1_000,
        run_started=True,
    )
    assert order == ["runner.run", "record_planned", "run_flow"]


def test_flow_engine_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORY_BUILD_ENGINE", "flow")
    assert flow_engine_selected() is True
    monkeypatch.setenv("FACTORY_BUILD_ENGINE", "runner")
    assert flow_engine_selected() is False


@pytest.mark.parametrize("architect_model", ["deepseek-v4-pro", "deepseek-v4-mini"])
def test_flow_role_env_maps_ladder(
    role_env: None, monkeypatch: pytest.MonkeyPatch, architect_model: str
) -> None:
    monkeypatch.setenv("CEREBRUM_FACTORY_LLM_MODEL", architect_model)
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", "deepseek-flash")
    env = flow_role_env()
    assert env["FLOW_ARCHITECT_LLM_PROVIDER"] == "deepseek"
    assert env["FLOW_ARCHITECT_LLM_MODEL"] == architect_model
    assert env["FLOW_WRITER_LLM_MODEL"] == "deepseek-flash"
    assert env["FLOW_GRADER_LLM_PROVIDER"] == "claude"
    assert env["FLOW_GRADER_LLM_MODEL"] == "claude-sonnet-4-5"
    assert missing_flow_roles() == []


@pytest.mark.parametrize(
    "factory_model, chat_model",
    [("deepseek-v4-pro", "deepseek-flash"), ("deepseek-v4-mini", "deepseek-flash-lite")],
)
def test_flow_writer_seat_is_the_chat_slot(
    role_env: None, monkeypatch: pytest.MonkeyPatch, factory_model: str, chat_model: str
) -> None:
    """Owner ruling: architect = factory slot (pro); writer = chat slot (flash)."""
    monkeypatch.setenv("CEREBRUM_FACTORY_LLM_MODEL", factory_model)
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", chat_model)
    env = flow_role_env()
    assert env["FLOW_ARCHITECT_LLM_MODEL"] == factory_model
    assert env["FLOW_ARCHITECT_LLM_API_KEY"] == "sk-factory"
    assert env["FLOW_WRITER_LLM_MODEL"] == chat_model
    assert env["FLOW_WRITER_LLM_API_KEY"] == "sk-chat"
    assert env["FLOW_GRADER_LLM_MODEL"] == "claude-sonnet-4-5"


@pytest.mark.parametrize("pro_model", ["deepseek-v4-pro", "deepseek-v4-max"])
def test_setting_the_chat_slot_to_pro_promotes_the_writer(
    role_env: None, monkeypatch: pytest.MonkeyPatch, pro_model: str
) -> None:
    """The coupling is named, not silent: the writer follows CEREBRUM_CHAT_LLM_MODEL.
    That is why the deploy list leaves the chat slot at deepseek-flash (no 0.4/0.5)."""
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", pro_model)
    env = flow_role_env()
    assert env["FLOW_WRITER_LLM_MODEL"] == pro_model


@pytest.mark.parametrize(
    "provider,model",
    [("openai", "writer-pro"), ("deepseek", "writer-pro-2")],
)
def test_flow_role_override_wins(
    role_env: None, monkeypatch: pytest.MonkeyPatch, provider: str, model: str
) -> None:
    monkeypatch.setenv("FLOW_WRITER_LLM_PROVIDER", provider)
    monkeypatch.setenv("FLOW_WRITER_LLM_BASE_URL", "https://override.example/v1")
    monkeypatch.setenv("FLOW_WRITER_LLM_MODEL", model)
    monkeypatch.setenv("FLOW_WRITER_LLM_API_KEY", "sk-writer")
    env = flow_role_env()
    assert env["FLOW_WRITER_LLM_PROVIDER"] == provider
    assert env["FLOW_WRITER_LLM_MODEL"] == model


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_flow_role_env_accepts_explicit_env(role_env: None, provider: str) -> None:
    override = {
        "FLOW_WRITER_LLM_PROVIDER": provider,
        "FLOW_WRITER_LLM_BASE_URL": "https://ex.example/v1",
        "FLOW_WRITER_LLM_MODEL": "m1",
        "FLOW_WRITER_LLM_API_KEY": "k1",
    }
    env = flow_role_env(override)
    assert env["FLOW_WRITER_LLM_PROVIDER"] == provider


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-sonnet-4-5"])
def test_grader_reads_cerebrum_grader_slot(
    role_env: None, monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    """The grader resolves from the app's own grader slot (CEREBRUM_GRADER_LLM_*),
    the same one the old kernel's product grader reads — not only ANTHROPIC_*."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CEREBRUM_GRADER_LLM_API_KEY", "sk-grader")
    monkeypatch.setenv("CEREBRUM_GRADER_LLM_BASE_URL", "https://api.anthropic.com/v1")
    monkeypatch.setenv("CEREBRUM_GRADER_LLM_MODEL", model)
    env = flow_role_env()
    assert env["FLOW_GRADER_LLM_PROVIDER"] == "claude"
    assert env["FLOW_GRADER_LLM_MODEL"] == model
    assert missing_flow_roles() == []

@pytest.mark.parametrize("noise_name", ["LLM_PROVIDER", "CEREBRUM_LLM_MODEL"])
def test_missing_roles_named(monkeypatch: pytest.MonkeyPatch, noise_name: str) -> None:
    # No LLM keys at all: every flow role is missing, even with a stray
    # provider/model chosen and no key to reach it.
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv(noise_name, "kimi" if noise_name == "LLM_PROVIDER" else "some-model")
    assert set(missing_flow_roles()) == {"architect", "writer", "grader"}


@pytest.mark.parametrize("outcome,in_flight", [("running", True), ("store_green", False)])
def test_flow_build_in_flight(tmp_path: Path, outcome: str, in_flight: bool) -> None:
    steps = [_step(2)] if outcome == "running" else [_step(i) for i in range(2, 10)]
    _write_run(tmp_path, outcome, steps)
    assert flow_build_in_flight(tmp_path) is in_flight


@pytest.mark.parametrize("marker,in_flight", [("FLOW_ERROR.json", False), ("other.json", True)])
def test_flow_build_in_flight_ignores_errored_start(
    tmp_path: Path, marker: str, in_flight: bool
) -> None:
    _write_run(tmp_path, "running", [_step(2)])
    (tmp_path / "docs" / marker).write_text("{}", encoding="utf-8")
    assert flow_build_in_flight(tmp_path) is in_flight


@pytest.mark.parametrize("build_id,outcome", [("b123", "store_green"), ("b456", "running")])
def test_flow_build_status_reads_record(tmp_path: Path, build_id: str, outcome: str) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    steps = [
        {"step": i, "status": "done", "files": [{"file": f"STEP{i}.json", "sha256": "a" * 64}]}
        for i in range(2, 10)
    ]
    record = {"schema": "flow_run.v1", "build_id": build_id, "outcome": outcome, "steps": steps}
    (docs / "FLOW_RUN.json").write_text(json.dumps(record), encoding="utf-8")
    status = flow_build_status(tmp_path)
    assert status["build_id"] == build_id
    assert status["outcome"] == outcome
    assert status["current_step"] == 9
    assert len(status["steps"]) == 8


@pytest.mark.parametrize("dirname", ["empty", "fresh"])
def test_flow_build_status_not_started(tmp_path: Path, dirname: str) -> None:
    root = tmp_path / dirname
    root.mkdir()
    assert read_flow_run(root) == {"build_id": "", "outcome": "not_started", "steps": []}
    assert flow_build_status(root)["outcome"] == "not_started"


def test_missing_flow_role_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.mark.parametrize("blocked_reason", ["off_track", "round2_fail"])
def test_flow_build_status_plan_blocked(tmp_path: Path, blocked_reason: str) -> None:
    _write_run(tmp_path, "plan_blocked", [_step(i) for i in (2, 3, 4, 5)])
    (tmp_path / "docs" / "PLAN_REVIEW.json").write_text(
        json.dumps(
            {
                "schema": "plan_review.v1",
                "build_id": "b123",
                "level": "prototype",
                "decision": "plan_blocked",
                "blocked_reason": blocked_reason,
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
    assert status["blocked_reason"] == blocked_reason
    assert status["restart_suggestion"] == "describe the bakery again"


@pytest.mark.parametrize("build_id", ["b123", "b456"])
def test_flow_build_status_held_qa_with_receipts(tmp_path: Path, build_id: str) -> None:
    _write_run(tmp_path, "held_qa", [_step(i) for i in range(2, 10)], build_id=build_id)
    qa = tmp_path / "qa"
    qa.mkdir()
    (qa / "TESTER_RECEIPT.json").write_text(
        json.dumps(
            {
                "schema": "qa_receipt.v1",
                "role": "tester",
                "build_id": build_id,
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
                "build_id": build_id,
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


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_flow_build_status_store_green(tmp_path: Path, level: str) -> None:
    _write_run(tmp_path, "store_green", [_step(i) for i in range(2, 10)])
    (tmp_path / "docs" / "STORE_GATE.json").write_text(
        json.dumps(
            {
                "schema": "store_gate.v1",
                "build_id": "b123",
                "level": level,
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

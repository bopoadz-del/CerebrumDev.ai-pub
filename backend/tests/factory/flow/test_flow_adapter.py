"""Tests for the flow adapter: the call-site switch onto the new engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.flow_adapter import (
    MissingFlowRole,
    flow_build_status,
    flow_engine_selected,
    flow_role_env,
    missing_flow_roles,
    read_flow_run,
)


@pytest.fixture
def role_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete role configuration so the flow can resolve all three roles."""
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
    for name in ("LLM_PROVIDER", "CEREBRUM_CHAT_LLM_API_KEY", "CEREBRUM_FACTORY_LLM_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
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

    for name in ("LLM_PROVIDER", "CEREBRUM_CHAT_LLM_API_KEY", "CEREBRUM_FACTORY_LLM_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(MissingFlowRole):
        run_new_engine(
            {"level": "prototype"},
            workspace=tmp_path,
            store_root=tmp_path / "store",
            qa_root=tmp_path / "qa",
            timeout_s=60.0,
            evidence_max_bytes=1_000_000,
        )

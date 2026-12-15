"""``app.factory.flow.code_cli``: which model a code CLI is started with, what
it is told, and what its log line shows."""

from __future__ import annotations

import pytest

from app.core import runtime_settings
from app.factory.flow import code_cli

MODEL_SETTINGS = (
    code_cli.DEEPSEEK_CODE_MODEL_ENV,
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)


@pytest.fixture(autouse=True)
def _no_model_settings(monkeypatch):
    for name in MODEL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(runtime_settings, "get", lambda *a, **k: None)


@pytest.mark.parametrize("chosen,env", [("deepseek-a", "deepseek-b"), ("deepseek-c", "deepseek-d")])
def test_deepseek_code_model_takes_the_operators_choice_before_the_environment(monkeypatch, chosen, env):
    monkeypatch.setenv(code_cli.DEEPSEEK_CODE_MODEL_ENV, env)
    assert code_cli.deepseek_code_model() == code_cli.normalize_deepseek_model(env)
    monkeypatch.setattr(runtime_settings, "get", lambda *a, **k: chosen)
    assert code_cli.deepseek_code_model() == code_cli.normalize_deepseek_model(chosen)


@pytest.mark.parametrize("setting,value", [
    ("ANTHROPIC_DEFAULT_HAIKU_MODEL", "deepseek-a"),
    ("CLAUDE_CODE_SUBAGENT_MODEL", "deepseek-b"),
])
def test_deepseek_flash_model_takes_the_setting_else_the_default(monkeypatch, setting, value):
    assert code_cli.deepseek_flash_model() == code_cli.DEFAULT_DEEPSEEK_FLASH_MODEL
    monkeypatch.setenv(setting, value)
    assert code_cli.deepseek_flash_model() == code_cli.normalize_deepseek_model(value)


@pytest.mark.parametrize("text,bare", [
    ("@docs/brief.md", True),
    ("@docs/brief.md write the routes", False),
    ("write @docs/brief.md", False),
    ("@docs/brief.md\nwrite the routes", False),
])
def test_is_bare_at_mention_is_a_lone_file_token(text, bare):
    assert code_cli._is_bare_at_mention(text) is bare


@pytest.mark.parametrize("model", ["deepseek-a", "deepseek-b"])
@pytest.mark.parametrize("build", ["kimi_prompt_log_argv", "claude_print_log_argv"])
def test_a_log_line_names_the_brief_by_size_and_the_model_when_there_is_one(build, model):
    argv = getattr(code_cli, build)("/bin/cli", 4321)
    assert argv[0] == "/bin/cli" and "<docs/coder_brief.md 4321 bytes>" in argv
    assert "--model" not in argv
    named = getattr(code_cli, build)("/bin/cli", 4321, model=model)
    assert named == argv + ["--model", model]


@pytest.mark.parametrize("brief,model", [("write the routes", "deepseek-a"), ("write the models", "deepseek-b")])
def test_claude_print_argv_passes_the_brief_and_the_model_when_there_is_one(brief, model):
    argv = code_cli.claude_print_argv("/bin/cli", brief)
    assert argv[:3] == ["/bin/cli", "--print", brief] and "--model" not in argv
    assert code_cli.claude_print_argv("/bin/cli", brief, model=model) == argv + ["--model", model]


@pytest.mark.parametrize("extra", [1, 500])
def test_claude_print_argv_sends_a_long_brief_on_standard_input(extra):
    brief = "x" * (code_cli.CLAUDE_PRINT_ARGV_MAX + extra)
    assert code_cli.claude_print_argv("/bin/cli", brief)[2] == code_cli.CLAUDE_PRINT_STDIN_INSTRUCTION

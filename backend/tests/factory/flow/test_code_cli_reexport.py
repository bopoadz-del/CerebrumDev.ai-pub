"""The moved ``code_cli`` resolves to the same objects through both paths.

``app.factory.flow.code_cli`` is the real module; ``app.factory.code_cli`` is
a re-export shim kept for the importers that still use the old path:
``build/coder_session.py``, ``build/grader.py``, ``factory/coder.py`` (which
re-exports to ``workbench/agent.py``) and ``routers/admin_ops.py``.
"""

from __future__ import annotations

import importlib

import pytest

NEW_PATH = "app.factory.flow.code_cli"
OLD_PATH = "app.factory.code_cli"

#: Names the five importers use (see module docstring).
IMPORTER_NAMES = [
    "code_cli_command",
    "code_provider_setting_error",
    "deepseek_code_model",
    "deepseek_model_configured",
    "factory_code_provider",
    "is_claude_code_cli",
    "provider_setting_refusal",
    "DEFAULT_DEEPSEEK_MODEL",
    "DEEPSEEK_CODE_MODEL_ENV",
    "PROVIDER_DEEPSEEK",
]


@pytest.mark.parametrize("name", IMPORTER_NAMES)
def test_importer_name_resolves_to_the_same_object_through_both_paths(name: str) -> None:
    old = importlib.import_module(OLD_PATH)
    new = importlib.import_module(NEW_PATH)
    assert getattr(old, name) is getattr(new, name)


#: The three worker-tool modules moved beside ``code_cli`` carry the same
#: old-path re-export shim for their remaining importers (live surfaces among
#: them: ``app/main.py``, ``app/core/event_scrub.py``, ``routers/accounts.py``,
#: ``routers/session_product.py``).
MOVED_TOOL_SHIMS = [
    ("app.factory.flow.agent_process", "app.factory.flow.agent_process", "kill_agent_tree"),
    ("app.factory.flow.agent_process", "app.factory.flow.agent_process", "guard_exit_signals"),
    ("app.factory.flow.agent_confine", "app.factory.flow.agent_confine", "scoped_child_env"),
    ("app.factory.flow.agent_confine", "app.factory.flow.agent_confine", "confinement_popen_kwargs"),
    ("app.factory.flow.sanitize", "app.factory.flow.sanitize", "sanitize_for_status"),
    ("app.factory.flow.sanitize", "app.factory.flow.sanitize", "PATTERNS_PATH"),
]


@pytest.mark.parametrize("old_path, new_path, name", MOVED_TOOL_SHIMS)
def test_moved_tool_name_resolves_to_the_same_object_through_both_paths(
    old_path: str, new_path: str, name: str
) -> None:
    old = importlib.import_module(old_path)
    new = importlib.import_module(new_path)
    assert getattr(old, name) is getattr(new, name)

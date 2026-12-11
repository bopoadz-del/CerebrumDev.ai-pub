"""Whether the flow's chat has a provider (locked flow, step 1).

The chat is on exactly when a chat provider is configured: the chat provider
config (``app.core.llm_config.get_llm_config``) resolved a provider without an
error, is not the offline mock, and carries a key. There is no other switch.
The provider call itself is passed in by the caller (``runner.chat_turn``
takes it as an argument), so the flow never owns a network client.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping

from app.core.llm_config import get_llm_config

ConfigReader = Callable[[], Mapping[str, Any]]


def chat_provider_configured(read_config: ConfigReader = get_llm_config) -> bool:
    """True when the chat provider config names a usable provider."""
    cfg: Dict[str, Any] = dict(read_config())
    if cfg.get("error") or cfg.get("mock"):
        return False
    return bool(str(cfg.get("api_key") or "").strip())

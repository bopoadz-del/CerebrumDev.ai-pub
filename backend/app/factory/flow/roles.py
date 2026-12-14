"""The flow's model roles: each role's provider, base URL, model and key are
deploy settings, read from that role's own keys only.

A role is named, never a model. The keys follow the ``<PREFIX>_LLM_*`` pattern
with the prefix ``FLOW_<ROLE>`` (``FLOW_WRITER_LLM_MODEL`` and so on). There is
no default and no fall-through to a shared slot: a role with a setting missing
is refused by name. A role's call has exactly one rung, built from its own
settings, so a provider refusal fails the call plainly as ``ModelUnavailable``
naming the role (the type the steps already handle). The transport
is the one ``JsonCall`` already holds; this module writes none.

The roles are the Writer and its coder sub-agents. The Tester is code and has
no model. The Architect (and its plan review) is the chat's own LLM, on
``CEREBRUM_FACTORY_LLM_*`` through ``llm.architect_llm``. The Grader is the
independent grader setting, ``CEREBRUM_GRADER_LLM_*``, through
``grader.grader_call``. None of those three is a role here.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Mapping, Optional

from app.core.llm_config import HTTP_CALL_PROVIDERS
from app.core.model_ladder import ModelUnavailable, Rung

from .llm import JsonCall, Messages, Post

ROLES = ("writer", "coder_subagent")
REQUIRED = ("PROVIDER", "BASE_URL", "MODEL", "API_KEY")


class RoleNotConfigured(RuntimeError):
    """A role's settings are missing or invalid; ``str(err)`` names the role
    and the setting keys, never a value."""


class UnknownRole(ValueError):
    pass


def setting_key(role: str, name: str) -> str:
    return f"FLOW_{role.upper()}_LLM_{name}"


def role_config(role: str, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """The role's settings from its own keys; refused by name when incomplete."""
    if role not in ROLES:
        raise UnknownRole(f"{role!r} is not a flow role ({' / '.join(ROLES)})")
    source = os.environ if env is None else env
    values = {name: str(source.get(setting_key(role, name), "")).strip() for name in REQUIRED}
    missing = [setting_key(role, name) for name in REQUIRED if not values[name]]
    if missing:
        raise RoleNotConfigured(
            f"no model configured for role {role}: {', '.join(missing)} not set"
        )
    provider = values["PROVIDER"].lower()
    if provider not in HTTP_CALL_PROVIDERS:
        raise RoleNotConfigured(
            f"role {role}: {setting_key(role, 'PROVIDER')}={provider} is not a provider "
            f"the call accepts ({' / '.join(HTTP_CALL_PROVIDERS)})"
        )
    return {
        "role": role,
        "provider": provider,
        "base_url": values["BASE_URL"],
        "model": values["MODEL"],
        "api_key": values["API_KEY"],
    }


class RoleCall(JsonCall):
    """``JsonCall`` with one rung, the role's own: no shared fallback leg."""

    def __init__(self, role: str, config: Mapping[str, Any], **kwargs: Any) -> None:
        super().__init__(config=config, **kwargs)
        self.role = role

    def _rungs(self) -> List[Rung]:
        cfg = self.config
        return [
            Rung(
                provider=str(cfg["provider"]),
                base_url=str(cfg["base_url"]),
                api_key=str(cfg["api_key"]),
                model=str(cfg["model"]),
            )
        ]

    def __call__(self, messages: Messages) -> Dict[str, Any]:
        try:
            return super().__call__(messages)
        except ModelUnavailable as exc:
            raise ModelUnavailable(exc.kind, f"role {self.role}: {exc}", exc.attempts) from exc


def role_call(
    role: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    post: Optional[Post] = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> RoleCall:
    """The role's model call, built from its own settings only."""
    return RoleCall(role, role_config(role, env), post=post, should_stop=should_stop)

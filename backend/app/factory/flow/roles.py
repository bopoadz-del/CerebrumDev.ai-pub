"""The flow's model roles: each role's provider, base URL, model and key are
deploy settings, read from that role's own keys only.

A role is named, never a model. The keys follow the ``<PREFIX>_LLM_*`` pattern
with the prefix ``FLOW_<ROLE>`` (``FLOW_WRITER_LLM_MODEL`` and so on). There is
no default and no fall-through to a shared slot: a role with a setting missing
is refused by name. A role's call has exactly one rung, built from its own
settings, so a provider refusal fails the call plainly as ``ModelUnavailable``
naming the role (the type the steps already handle). The transport
is the one ``JsonCall`` already holds; this module writes none.

The Tester is code and has no model, so it is not a role here.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable, Dict, Mapping, Optional

from app.core.llm_config import HTTP_CALL_PROVIDERS
from app.core.model_ladder import ModelUnavailable

from .llm import JsonCall, Messages, Post, retry_allowance

log = logging.getLogger("cerebrumdev.factory.flow")

ROLES = ("architect", "writer", "grader")
#: Inspects a product that passed, not having seen the first inspection. The owner names
#: its model; until he does, the seat is empty and the product is inspected once.
SECOND_INSPECTOR = "second_inspector"
#: The roles whose answer is a whole plan. It was cut at the shared allowance, thrown away
#: and written again from the start (7 of the 14 minutes of step 4, 25 December), so
#: their first answer has the room that the second one had.
LONG_ANSWERS = frozenset({"writer"})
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
    if role not in (*ROLES, SECOND_INSPECTOR):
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


def models(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The name of the model in each seat, and nothing else of its settings."""
    source = os.environ if env is None else env
    named = {role: str(source.get(setting_key(role, "MODEL"), "")).strip() for role in (*ROLES, SECOND_INSPECTOR)}
    return {role: name for role, name in named.items() if name}


class RoleCall(JsonCall):
    """``JsonCall`` on the role's own settings (one rung, no shared fallback
    leg: that is ``JsonCall`` itself); a refusal names the role."""

    def __init__(self, role: str, config: Mapping[str, Any], **kwargs: Any) -> None:
        super().__init__(config=config, **kwargs)
        self.role = role

    def first_allowance(self) -> int:
        shared = super().first_allowance()
        return retry_allowance(shared) if self.role in LONG_ANSWERS else shared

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


def second_inspector_call(
    *,
    env: Optional[Mapping[str, str]] = None,
    post: Optional[Post] = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> Optional[RoleCall]:
    """The second inspector's model call, or None while nobody sits there. It has a model
    of its own: the Writer's would look at its own work, and the Grader's has looked."""
    try:
        config = role_config(SECOND_INSPECTOR, env)
    except RoleNotConfigured as exc:
        log.info("no second inspector: %s", exc)
        return None
    if config["model"] in {role_config(role, env)["model"] for role in ("writer", "grader")}:
        log.warning("no second inspector: %s is the Writer's or the Grader's model", config["model"])
        return None
    return RoleCall(SECOND_INSPECTOR, config, post=post, should_stop=should_stop)

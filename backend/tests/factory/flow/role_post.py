"""A fake transport for the flow's role calls. Tests choose no model: they
pass ``role_env`` (only ``FLOW_<ROLE>_LLM_*`` keys) and a ``RolePost`` that
answers each request with the scripted fake of the role whose model sent it."""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Iterable, List

from app.factory.flow import roles


def role_env(tag: str = "t", drop: Iterable[str] = ()) -> Dict[str, str]:
    env: Dict[str, str] = {}
    for role in roles.ROLES:
        if role in drop:
            continue
        env[roles.setting_key(role, "PROVIDER")] = "deepseek"
        env[roles.setting_key(role, "BASE_URL")] = f"https://{tag}.{role}.example/v1"
        env[roles.setting_key(role, "MODEL")] = f"model-{tag}-{role}"
        env[roles.setting_key(role, "API_KEY")] = f"key-{tag}"
    return env


class _Reply:
    status_code = 200

    def __init__(self, data: Dict[str, Any]) -> None:
        self._data = data

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Dict[str, Any]:
        return self._data


class RolePost:
    """``post(url, json=..., headers=..., timeout=...)``: the request's model
    names its role; that role's fake turns the messages into the reply object."""

    def __init__(self, **fakes: Callable[[List[Dict[str, str]]], Any]) -> None:
        self.fakes = fakes
        self.sent: List[Dict[str, Any]] = []

    def __call__(self, url: str, *, json: Dict[str, Any], headers: Any = None, timeout: Any = None) -> _Reply:
        role = str(json["model"]).split("-", 2)[2]
        self.sent.append({"role": role, "messages": json["messages"]})
        reply = self.fakes[role](json["messages"])
        content = reply if isinstance(reply, str) else _dumps(reply)
        return _Reply({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def _dumps(obj: Any) -> str:
    return json.dumps(obj)

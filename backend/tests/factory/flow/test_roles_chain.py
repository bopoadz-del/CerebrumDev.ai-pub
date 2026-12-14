"""Chain: the flow's model roles, from deploy settings to the transport.

Each role reads only its own ``FLOW_<ROLE>_LLM_*`` keys, is refused by name
when a key is missing, never falls through to the shared slots, and calls its
own one rung only. Ids, hosts and keys are fakes.
"""

from __future__ import annotations

from typing import Any, Dict, List

import httpx
import pytest

from app.core.model_ladder import ModelUnavailable
import app.factory.flow.roles as roles

SHARED_SLOTS = {
    "CEREBRUM_LLM_MODEL": "shared-model",
    "FACTORY_LLM_MODEL": "shared-model",
    "LLM_PROVIDER": "deepseek",
    "OPENROUTER_API_KEY": "shared-fallback-key",
    "FACTORY_LLM_FALLBACK_MODEL": "shared-fallback-model",
    "FACTORY_LLM_FALLBACK_ALLOW_PAID": "1",
    "OPENROUTER_BASE_URL": "https://shared-fallback.invalid/v1",
}


@pytest.fixture(autouse=True)
def _shared_slots_live(monkeypatch):
    """The shared slots and the shared fallback leg are set in the process
    environment, so any fall-through to them would be seen."""
    for name, value in SHARED_SLOTS.items():
        monkeypatch.setenv(name, value)


def _settings(role: str, provider: str, host: str, model: str, key: str) -> Dict[str, str]:
    return {
        roles.setting_key(role, "PROVIDER"): provider,
        roles.setting_key(role, "BASE_URL"): f"https://{host}/v1",
        roles.setting_key(role, "MODEL"): model,
        roles.setting_key(role, "API_KEY"): key,
    }


class _Transport:
    """Records every request; answers with *status* and a JSON body."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self, url: str, *, json: Dict[str, Any], headers: Dict[str, str], timeout: float
    ) -> Any:
        self.calls.append({"url": url, "model": json["model"], "headers": dict(headers)})
        status = self.status

        class _Resp:
            def raise_for_status(self) -> None:
                if status >= 400:
                    request = httpx.Request("POST", url)
                    raise httpx.HTTPStatusError(
                        "refused", request=request, response=httpx.Response(status, request=request)
                    )

            def json(self) -> Dict[str, Any]:
                if "/v1/messages" in url:
                    return {"content": [{"type": "text", "text": '{"ok": true}'}]}
                return {
                    "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}]
                }

        return _Resp()


PAIRS = [
    (
        ("writer", "deepseek", "host-a.invalid", "model-a", "key-a"),
        ("coder_subagent", "deepseek", "host-b.invalid", "model-b", "key-b"),
    ),
    (
        ("writer", "claude", "host-c.invalid", "model-c", "key-c"),
        ("coder_subagent", "cursor", "host-d.invalid", "model-d", "key-d"),
    ),
]


@pytest.mark.parametrize("first, second", PAIRS)
def test_two_roles_reach_the_transport_with_their_own_settings(first, second):
    env = {**SHARED_SLOTS, **_settings(*first), **_settings(*second)}
    for role, _provider, host, model, key in (first, second):
        post = _Transport()
        assert roles.role_call(role, env=env, post=post)([{"role": "user", "content": "x"}]) == {
            "ok": True
        }
        assert len(post.calls) == 1
        call = post.calls[0]
        assert call["url"].startswith(f"https://{host}/v1/")
        assert call["model"] == model
        assert key in " ".join(call["headers"].values())


@pytest.mark.parametrize(
    "role, name",
    [
        ("writer", "MODEL"),
        ("coder_subagent", "BASE_URL"),
        ("coder_subagent", "PROVIDER"),
        ("writer", "API_KEY"),
    ],
)
def test_a_missing_setting_is_refused_by_name_with_shared_slots_set(role, name):
    env = {
        **SHARED_SLOTS,
        **_settings(role, "deepseek", "host-a.invalid", "model-a", "secret-value"),
    }
    del env[roles.setting_key(role, name)]
    with pytest.raises(roles.RoleNotConfigured) as err:
        roles.role_call(role, env=env)
    text = str(err.value)
    assert f"no model configured for role {role}" in text
    assert roles.setting_key(role, name) in text
    assert "secret-value" not in text
    assert "shared-model" not in text


@pytest.mark.parametrize("role", ["writer", "coder_subagent"])
def test_an_unset_role_never_falls_through_to_the_shared_slots(role):
    with pytest.raises(roles.RoleNotConfigured) as err:
        roles.role_config(role, env=dict(SHARED_SLOTS))
    for name in roles.REQUIRED:
        assert roles.setting_key(role, name) in str(err.value)


@pytest.mark.parametrize("role, status", [("writer", 503), ("coder_subagent", 429)])
def test_a_refused_rung_fails_naming_the_role_and_tries_no_shared_fallback(role, status):
    env = {**SHARED_SLOTS, **_settings(role, "deepseek", "host-a.invalid", "model-a", "key-a")}
    post = _Transport(status=status)
    with pytest.raises(ModelUnavailable) as err:
        roles.role_call(role, env=env, post=post)([{"role": "user", "content": "x"}])
    assert f"role {role}:" in str(err.value)
    assert {c["url"].split("/")[2] for c in post.calls} == {"host-a.invalid"}
    assert {c["model"] for c in post.calls} == {"model-a"}


@pytest.mark.parametrize("provider", ["mock", "openrouter-free"])
def test_a_provider_outside_the_call_table_is_refused_by_name(provider):
    env = _settings("writer", provider, "host-a.invalid", "model-a", "key-a")
    with pytest.raises(roles.RoleNotConfigured) as err:
        roles.role_config("writer", env=env)
    assert f"FLOW_WRITER_LLM_PROVIDER={provider}" in str(err.value)


@pytest.mark.parametrize("role", ["tester", "Writer", "architect", "grader"])
def test_a_name_that_is_not_a_role_is_refused(role):
    """The Architect is the chat's LLM and the Grader is the independent grader
    setting: neither is a flow role, even with ``FLOW_<ROLE>_LLM_*`` keys set."""
    env = {
        **_settings("writer", "deepseek", "host-a.invalid", "model-a", "key-a"),
        **{f"FLOW_{role.upper()}_LLM_{name}": "set" for name in roles.REQUIRED},
    }
    with pytest.raises(roles.UnknownRole):
        roles.role_config(role, env=env)

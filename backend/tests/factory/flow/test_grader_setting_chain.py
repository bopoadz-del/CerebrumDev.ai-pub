"""Chain: step 8's Grader gets its model from the independent grader setting.

``grader.grader_call`` (``app.factory.flow.grader``) reads ``CEREBRUM_GRADER_LLM_*``
through the one reader, ``grader_llm_config`` in ``app.core.grader_independence``,
the same reader ``app.factory.build.grader`` imports. An unset setting and a
setting that is the Writer's model are each refused by name, before any call.
Hosts, models and keys are fakes; the transport is recorded, never sent.
"""

from __future__ import annotations

from typing import Any, Dict, List

import httpx
import pytest

import app.core.grader_independence as independent
import app.factory.build.grader as build_grader
import app.factory.flow.grader as grader
import app.factory.flow.roles as roles
from app.core.model_ladder import ModelUnavailable

MESSAGES = [{"role": "user", "content": "x"}]


def _writer(host: str, model: str) -> Dict[str, str]:
    return {
        roles.setting_key("writer", "PROVIDER"): "deepseek",
        roles.setting_key("writer", "BASE_URL"): f"https://{host}/v1",
        roles.setting_key("writer", "MODEL"): model,
        roles.setting_key("writer", "API_KEY"): "writer-secret",
    }


def _grader(host: str, model: str, key: str = "grader-secret") -> Dict[str, str]:
    return {
        independent.GRADER_LLM_KEY_ENV: key,
        independent.GRADER_LLM_BASE_URL_ENV: f"https://{host}/v1",
        independent.GRADER_LLM_MODEL_ENV: model,
    }


class _Transport:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, url: str, *, json: Dict[str, Any], headers: Dict[str, str], timeout: float) -> Any:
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
                return {"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}]}

        return _Resp()


@pytest.fixture(autouse=True)
def _no_grader_in_the_process(monkeypatch):
    for key in grader.GRADER_SETTINGS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(
    "grader_host, grader_model, writer_host, writer_model",
    [
        ("router-a.invalid", "vendor-x/model-g", "host-w.invalid", "othervendor-w1"),
        ("grader-b.invalid", "gmodel-2", "router-a.invalid", "wmodel-9"),
    ],
)
def test_the_grader_calls_its_own_setting_and_never_the_writers(grader_host, grader_model, writer_host, writer_model):
    env = {**_writer(writer_host, writer_model), **_grader(grader_host, grader_model)}
    post = _Transport()
    assert grader.grader_call(env=env, post=post)(MESSAGES) == {"ok": True}
    [call] = post.calls
    assert call["url"] == f"https://{grader_host}/v1/chat/completions"
    assert call["model"] == grader_model
    assert "grader-secret" in " ".join(call["headers"].values())
    assert "writer-secret" not in " ".join(call["headers"].values())


@pytest.mark.parametrize(
    "unset",
    [
        (independent.GRADER_LLM_KEY_ENV,),
        (independent.GRADER_LLM_BASE_URL_ENV, independent.GRADER_LLM_MODEL_ENV),
        tuple(grader.GRADER_SETTINGS),
    ],
)
def test_an_unset_grader_setting_is_refused_by_name_before_any_call(unset):
    env = {
        **_writer("host-w.invalid", "wmodel-1"),
        **_grader("grader-b.invalid", "gmodel-2"),
        # the old flow role keys are not the grader setting
        **{f"FLOW_GRADER_LLM_{name}": "set" for name in ("PROVIDER", "BASE_URL", "MODEL", "API_KEY")},
    }
    for key in unset:
        env[key] = "  " if key == independent.GRADER_LLM_MODEL_ENV else ""
    post = _Transport()
    with pytest.raises(grader.GraderNotConfigured) as err:
        grader.grader_call(env=env, post=post)
    text = str(err.value)
    for key in unset:
        assert key in text
    for key in set(grader.GRADER_SETTINGS) - set(unset):
        assert key not in text
    assert "secret" not in text
    assert post.calls == []


@pytest.mark.parametrize(
    "grader_host, grader_model, writer_host, writer_model",
    [
        ("host-w.invalid", "wmodel-1", "host-w.invalid", "wmodel-1"),
        ("router-a.invalid", "wvendor/wvendor-2", "host-w.invalid", "WVendor-2 "),
        ("router-a.invalid", "wvendor-3", "host-w.invalid", "wvendor-2"),
    ],
)
def test_a_grader_on_the_writers_model_is_refused_by_name_before_any_call(
    grader_host, grader_model, writer_host, writer_model
):
    env = {**_writer(writer_host, writer_model), **_grader(grader_host, grader_model)}
    post = _Transport()
    with pytest.raises(grader.GraderNotIndependent) as err:
        grader.grader_call(env=env, post=post)
    text = str(err.value)
    assert independent.GRADER_LLM_MODEL_ENV in text
    assert roles.setting_key("writer", "MODEL") in text
    assert "secret" not in text
    assert post.calls == []


@pytest.mark.parametrize("writer_key", ["MODEL", "BASE_URL"])
def test_a_grader_with_no_writer_setting_is_refused_naming_the_writer(writer_key):
    env = {**_writer("host-w.invalid", "wmodel-1"), **_grader("grader-b.invalid", "gmodel-2")}
    del env[roles.setting_key("writer", writer_key)]
    with pytest.raises(roles.RoleNotConfigured) as err:
        grader.grader_call(env=env, post=_Transport())
    assert roles.setting_key("writer", writer_key) in str(err.value)


@pytest.mark.parametrize("status", [503, 429])
def test_a_refused_grader_call_names_the_grader_setting(status):
    env = {**_writer("host-w.invalid", "wmodel-1"), **_grader("grader-b.invalid", "gmodel-2")}
    post = _Transport(status=status)
    with pytest.raises(ModelUnavailable) as err:
        grader.grader_call(env=env, post=post)(MESSAGES)
    assert f"grader ({independent.GRADER_LLM_MODEL_ENV})" in str(err.value)
    assert {c["url"].split("/")[2] for c in post.calls} == {"grader-b.invalid"}


@pytest.mark.parametrize(
    "env, expected_model",
    [
        (_grader("grader-b.invalid", "gmodel-2"), "gmodel-2"),
        ({**_grader("grader-c.invalid", " gmodel-3 "), independent.GRADER_LLM_VERSION_ENV: "v7"}, "gmodel-3"),
    ],
)
def test_the_old_build_and_the_new_flow_read_one_setting_with_one_reader(env, expected_model):
    """``grader_llm_config`` lives once, in ``app.core.grader_independence``."""
    assert build_grader.grader_llm_config is independent.grader_llm_config
    assert build_grader.independence_refusal is independent.independence_refusal
    assert independent.grader_llm_config(env)["model"] == expected_model
    assert independent.grader_llm_config({**env, independent.GRADER_LLM_KEY_ENV: ""}) is None

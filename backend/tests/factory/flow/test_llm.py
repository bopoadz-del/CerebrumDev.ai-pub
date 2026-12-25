"""The flow's provider call: a scripted transport stands in for the network."""

from __future__ import annotations

import json

import httpx
import pytest

import app.core.llm_config as llm_config
import app.factory.flow.llm as llm
from app.core.model_ladder import ModelUnavailable, Rung

GOOD = {"capabilities": [{"id": "c1"}]}
CONFIGS = [
    {"provider": "deepseek", "base_url": "https://one.test/v1", "api_key": "k1", "model": "m1", "fallback_model": "m2"},
    {"provider": "deepseek", "base_url": "https://two.test/v1", "api_key": "k2", "model": "n1", "fallback_model": "n2"},
]
CLAUDE = {"provider": "claude", "base_url": "https://claude.test", "api_key": "ck", "model": "c-model"}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (llm.MAX_TOKENS_ENV, llm.MAX_TOKENS_CEILING_ENV, llm.CALL_TIMEOUT_ENV, "LLM_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm_config, "get_factory_fallback_leg", lambda: None)


class Reply:
    def __init__(self, status: int, data):
        self.status_code = status
        self.data = data

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://x.test")
            raise httpx.HTTPStatusError("refused", request=request, response=httpx.Response(self.status_code, request=request))


class Transport:
    """Returns the scripted replies in order and records every request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, url, *, json, headers, timeout):
        self.calls.append({"url": url, "body": json, "headers": headers, "timeout": timeout})
        return self.replies.pop(0)


def chat(content, finish="stop"):
    return Reply(200, {"choices": [{"finish_reason": finish, "message": {"content": content}}]})


MESSAGES = [{"role": "system", "content": "teach"}, {"role": "user", "content": "lines"}]


# -- extract_json ----------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('Here it is: {"b": "}{", "c": [1]} done', {"b": "}{", "c": [1]}),
        ('{"d": "say \\"hi\\""}', {"d": 'say "hi"'}),
    ],
)
def test_extract_json_finds_the_first_object(text, expected):
    assert llm.extract_json(text) == expected


@pytest.mark.parametrize("text", [None, 123, "", "```\n```", "no object here", '{"a": 1', '{"a": nope}', "{}"])
def test_extract_json_refuses_a_reply_without_a_usable_object(text):
    with pytest.raises(llm.NoJsonObject):
        llm.extract_json(text)


# -- settings ----------------------------------------------------------------


@pytest.mark.parametrize("raw, expected", [(None, 8192), ("100", 100), ("-5", 8192), ("abc", 8192)])
def test_max_tokens_reads_a_positive_whole_number(monkeypatch, raw, expected):
    if raw is not None:
        monkeypatch.setenv(llm.MAX_TOKENS_ENV, raw)
    assert llm.max_tokens() == expected


@pytest.mark.parametrize("ceiling, allowance, expected", [(None, 8192, 16384), ("10000", 8192, 10000), (None, 50, 100)])
def test_retry_allowance_doubles_up_to_the_ceiling(monkeypatch, ceiling, allowance, expected):
    if ceiling is not None:
        monkeypatch.setenv(llm.MAX_TOKENS_CEILING_ENV, ceiling)
    assert llm.retry_allowance(allowance) == expected


@pytest.mark.parametrize("raw, expected", [(None, 300.0), ("12.5", 12.5), ("0", 300.0), ("x", 300.0)])
def test_call_timeout_reads_a_positive_number(monkeypatch, raw, expected):
    if raw is not None:
        monkeypatch.setenv(llm.CALL_TIMEOUT_ENV, raw)
    assert llm.call_timeout_s() == expected


@pytest.mark.parametrize("config", [None, "deepseek-v4-pro"])
def test_a_json_call_with_no_settings_mapping_is_refused(config):
    """No shared slot behind the call: without a role's settings there is no call."""
    with pytest.raises(TypeError, match=f"got a {type(config).__name__}"):
        llm.JsonCall(config=config, post=Transport(chat(json.dumps(GOOD))))


def test_the_flow_call_reads_no_old_engine_setting():
    """The module names no old-engine reader and no Architect fallback."""
    for name in ("get_factory_llm_config", "get_llm_config", "architect_llm", "drafting_enabled",
                 "rungs_from_config", "get_factory_fallback_leg"):
        assert not hasattr(llm, name), name


# -- requests ----------------------------------------------------------------


@pytest.mark.parametrize("key, temperature", [("ck", 0.2), ("", None)])
def test_anthropic_request_puts_the_system_prompt_on_top(key, temperature):
    rung = Rung(provider="claude", base_url="", api_key=key, model="c", temperature=temperature)
    url, body, headers = llm.anthropic_request(rung, MESSAGES, "c", 77)
    assert url == "https://api.anthropic.com/v1/messages"
    assert body["system"] == "teach"
    assert body["messages"] == [MESSAGES[1]]
    assert body["max_tokens"] == 77
    assert ("x-api-key" in headers) == bool(key)
    assert ("temperature" in body) == (temperature is not None)


@pytest.mark.parametrize("base", [
    "https://api.anthropic.com",
    "https://api.anthropic.com/",
    "https://api.anthropic.com/v1",
    "https://api.anthropic.com/v1/",
])
def test_anthropic_request_normalises_a_base_that_already_ends_v1(base):
    """The deployed grader slot may carry a trailing /v1: the URL must still be .../v1/messages."""
    rung = Rung(provider="claude", base_url=base, api_key="ck", model="c")
    url, _body, _headers = llm.anthropic_request(rung, MESSAGES, "c", 77)
    assert url == "https://api.anthropic.com/v1/messages"


@pytest.mark.parametrize(
    "base, key, json_mode",
    [("https://one.test/v1", "k", True), ("https://openrouter.ai/api/v1", "", False)],
)
def test_chat_request_uses_json_mode_where_accepted(base, key, json_mode):
    rung = Rung(provider="deepseek", base_url=base, api_key=key, model="m")
    url, body, headers = llm.chat_request(rung, MESSAGES, "m", 10)
    assert url == base + "/chat/completions"
    assert ("response_format" in body) == json_mode
    assert ("Authorization" in headers) == bool(key)


@pytest.mark.parametrize("data", [{"content": "text"}, {}])
def test_anthropic_text_refuses_a_reply_without_content_blocks(data):
    with pytest.raises(llm.NoJsonObject):
        llm.anthropic_text(data)


@pytest.mark.parametrize(
    "choice, expected",
    [
        ({"finish_reason": "length", "message": {"content": ""}}, True),
        ({"finish_reason": "length", "message": {"content": "{}"}}, True),
        ({"finish_reason": "length", "message": {"content": '{"a": 1'}}, True),
        ({"finish_reason": "stop", "message": {"content": ""}}, False),
        ("not a choice", False),
    ],
)
def test_allowance_exhausted_is_decided_by_the_provider_report(choice, expected):
    assert llm.allowance_exhausted(choice) == expected


# -- the call ------------------------------------------------------------------


@pytest.mark.parametrize("config", CONFIGS)
def test_call_returns_the_reply_object(config):
    transport = Transport(chat("```json\n" + json.dumps(GOOD) + "\n```"))
    assert llm.JsonCall(config=config, post=transport)(MESSAGES) == GOOD
    assert transport.calls[0]["url"] == config["base_url"] + "/chat/completions"


@pytest.mark.parametrize("text", [json.dumps(GOOD), "Draft: " + json.dumps(GOOD)])
def test_call_reads_a_messages_reply(text):
    transport = Transport(Reply(200, {"content": [{"type": "text", "text": text}]}))
    assert llm.JsonCall(config=CLAUDE, post=transport)(MESSAGES) == GOOD
    assert transport.calls[0]["url"] == "https://claude.test/v1/messages"


@pytest.mark.parametrize("data", [{"choices": []}, {"error": "x"}])
def test_call_refuses_a_chat_reply_without_choices(data):
    with pytest.raises(llm.NoJsonObject):
        llm.JsonCall(config={**CONFIGS[0], "fallback_model": ""}, post=Transport(Reply(200, data)))(MESSAGES)


@pytest.mark.parametrize(
    "config, reason",
    [
        ({**CONFIGS[0], "mock": True}, "mock mode"),
        ({**CONFIGS[1], "provider": "cursor", "base_url": "https://api.cursor.com/v1"}, "api.cursor.com"),
        ({}, "no LLM provider configured"),
        ({"error": "key missing"}, "key missing"),
        ({**CONFIGS[0], "provider": "not-an-http-provider"}, "no LLM provider configured"),
        ({**CONFIGS[0], "api_key": ""}, "no LLM provider configured"),
        ({**CONFIGS[1], "base_url": ""}, "no LLM provider configured"),
    ],
)
def test_call_refuses_when_no_provider_can_be_called(config, reason):
    transport = Transport()
    with pytest.raises(ModelUnavailable, match=reason):
        llm.JsonCall(config=config, post=transport)(MESSAGES)
    assert transport.calls == []


@pytest.mark.parametrize("provider", ["deepseek", "claude"])
def test_a_config_with_an_error_does_not_fall_to_the_fallback_leg(monkeypatch, provider):
    monkeypatch.setattr(llm_config, "get_factory_fallback_leg", lambda: dict(CONFIGS[1]))
    transport = Transport(chat(json.dumps(GOOD)))
    with pytest.raises(ModelUnavailable, match="bad base url"):
        llm.JsonCall(config={**CONFIGS[0], "provider": provider, "error": "bad base url"}, post=transport)(MESSAGES)
    assert transport.calls == []


@pytest.mark.parametrize("config, leg", [(CONFIGS[0], CONFIGS[1]), (CONFIGS[1], CONFIGS[0])])
def test_a_failing_call_never_reaches_the_shared_fallback_leg(monkeypatch, config, leg):
    """One rung, the call's own: an armed fallback leg and a named old-engine
    provider change nothing, and every request goes to the call's own endpoint."""
    monkeypatch.setenv("LLM_PROVIDER", str(leg["provider"]))
    monkeypatch.setattr(llm_config, "get_factory_fallback_leg", lambda: dict(leg))
    transport = Transport(Reply(402, {}), chat(json.dumps(GOOD)))
    with pytest.raises(ModelUnavailable):
        llm.JsonCall(config=config, post=transport)(MESSAGES)
    assert [c["url"] for c in transport.calls] == [f"{config['base_url']}/chat/completions"]
    assert [rung.base_url for rung in llm.JsonCall(config=config, post=transport)._rungs()] == [config["base_url"]]


@pytest.mark.parametrize("config", CONFIGS)
def test_owner_stop_starts_no_call(config):
    transport = Transport(chat(json.dumps(GOOD)))
    with pytest.raises(llm.CallStopped):
        llm.JsonCall(config=config, post=transport, should_stop=lambda: True)(MESSAGES)
    assert transport.calls == []


class Clock:
    def __init__(self, *times):
        self.times = list(times)

    def __call__(self):
        return self.times.pop(0) if len(self.times) > 1 else self.times[0]


@pytest.mark.parametrize("config", CONFIGS)
def test_a_passed_deadline_starts_no_request(monkeypatch, config):
    monkeypatch.setenv(llm.CALL_TIMEOUT_ENV, "10")
    transport = Transport(chat(json.dumps(GOOD)))
    with pytest.raises(llm.CallTimedOut, match="before the request"):
        llm.JsonCall(config=config, post=transport, clock=Clock(0.0, 11.0))(MESSAGES)
    assert transport.calls == []


@pytest.mark.parametrize("late", [10.5, 99.0])
def test_a_whole_reply_after_the_deadline_is_kept(monkeypatch, late):
    """A build stopped on 24 Dec because the finished plan came a minute past the limit."""
    monkeypatch.setenv(llm.CALL_TIMEOUT_ENV, "10")
    transport = Transport(chat(json.dumps(GOOD)))
    call = llm.JsonCall(config={**CONFIGS[0], "fallback_model": ""}, post=transport, clock=Clock(0.0, 1.0, late))
    assert call(MESSAGES) == GOOD
    assert transport.calls[0]["timeout"] == 9.0


@pytest.mark.parametrize("first, larger", [("100", 200), ("300", 600)])
def test_an_exhausted_allowance_is_retried_once_larger_and_the_log_says_so(monkeypatch, caplog, first, larger):
    monkeypatch.setenv(llm.MAX_TOKENS_ENV, first)
    transport = Transport(chat("", finish="length"), chat(json.dumps(GOOD)))
    with caplog.at_level("WARNING", logger="cerebrumdev.factory.flow"):
        assert llm.JsonCall(config=CONFIGS[0], post=transport)(MESSAGES) == GOOD
    assert [c["body"]["max_tokens"] for c in transport.calls] == [int(first), larger]
    assert f"max_tokens={first}: the reply is cut; asked again whole, with max_tokens={larger}" in caplog.text


@pytest.mark.parametrize("allowance", ["100", "250"])
def test_no_retry_when_the_ceiling_allows_no_larger_allowance(monkeypatch, allowance):
    monkeypatch.setenv(llm.MAX_TOKENS_ENV, allowance)
    monkeypatch.setenv(llm.MAX_TOKENS_CEILING_ENV, allowance)
    transport = Transport(chat("", finish="length"), chat(json.dumps(GOOD)))
    with pytest.raises(llm.AllowanceExhausted):
        llm.JsonCall(config={**CONFIGS[0], "fallback_model": ""}, post=transport)(MESSAGES)
    assert len(transport.calls) == 1


@pytest.mark.parametrize("status", [400, 422])
def test_a_refused_larger_retry_is_an_exhausted_allowance(status):
    transport = Transport(chat("", finish="length"), Reply(status, {}))
    with pytest.raises(llm.AllowanceExhausted, match="larger retry was refused"):
        llm.JsonCall(config={**CONFIGS[0], "fallback_model": ""}, post=transport)(MESSAGES)
    assert len(transport.calls) == 2


@pytest.mark.parametrize("status", [500, 503])
def test_a_larger_retry_the_provider_cannot_serve_stays_a_refusal(status):
    transport = Transport(chat("", finish="length"), Reply(status, {}))
    with pytest.raises(ModelUnavailable):
        llm.JsonCall(config={**CONFIGS[0], "fallback_model": ""}, post=transport)(MESSAGES)
    assert len(transport.calls) == 2


@pytest.mark.parametrize("config", CONFIGS)
def test_a_refused_model_falls_back_to_the_rung_fallback(config):
    transport = Transport(Reply(400, {}), chat(json.dumps(GOOD)))
    assert llm.JsonCall(config=config, post=transport)(MESSAGES) == GOOD
    assert [c["body"]["model"] for c in transport.calls] == [config["model"], config["fallback_model"]]


@pytest.mark.parametrize("config", CONFIGS)
def test_a_payment_refusal_does_not_try_the_fallback_model(config):
    transport = Transport(Reply(402, {}), chat(json.dumps(GOOD)))
    with pytest.raises(ModelUnavailable):
        llm.JsonCall(config=config, post=transport)(MESSAGES)
    assert len(transport.calls) == 1


@pytest.mark.parametrize("partial", [json.dumps(GOOD), '{"a": 1'])
def test_a_cut_reply_with_partial_content_is_asked_again_larger(monkeypatch, partial):
    monkeypatch.setenv(llm.MAX_TOKENS_ENV, "100")
    transport = Transport(chat(partial, finish="length"), chat(json.dumps(GOOD)))
    assert llm.JsonCall(config=CONFIGS[0], post=transport)(MESSAGES) == GOOD
    assert [c["body"]["max_tokens"] for c in transport.calls] == [100, 200]


@pytest.mark.parametrize("partial", [json.dumps(GOOD), "half a reply"])
def test_a_cut_messages_reply_is_asked_again_larger(monkeypatch, partial):
    monkeypatch.setenv(llm.MAX_TOKENS_ENV, "100")
    cut = Reply(200, {"content": [{"type": "text", "text": partial}], "stop_reason": "max_tokens"})
    whole = Reply(200, {"content": [{"type": "text", "text": json.dumps(GOOD)}], "stop_reason": "end_turn"})
    transport = Transport(cut, whole)
    assert llm.JsonCall(config=CLAUDE, post=transport)(MESSAGES) == GOOD
    assert [c["body"]["max_tokens"] for c in transport.calls] == [100, 200]

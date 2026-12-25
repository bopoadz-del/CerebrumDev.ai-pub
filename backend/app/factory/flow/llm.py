"""The flow's one provider call: a chat-completions or Messages request down
the model ladder, a JSON object out of the reply, every failure typed.

Copied from the old Architect call (``product_architect._llm_json_call``,
``_extract_json``, the coder's Messages request) and stripped: no watchdog of
the old runner, no owner control of the old build, no brief truncation, no
fallback draft. The caller passes ``should_stop`` (the owner's stop) and the
call refuses to start once it says stop.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

from app.core.llm_config import (
    HTTP_CALL_PROVIDERS,
    _is_cursor_chat_host,
    _is_openrouter_base,
)
from app.core.model_ladder import (
    BAD_REQUEST,
    NOT_CONFIGURED,
    PAYMENT_REFUSED,
    ModelUnavailable,
    Rung,
    classify,
    run_ladder,
)

log = logging.getLogger("cerebrumdev.factory.flow")

Messages = List[Dict[str, Any]]
Post = Callable[..., Any]

ANTHROPIC_VERSION = "2023-06-01"
MAX_TOKENS_ENV = "ARCHITECT_LLM_MAX_TOKENS"
MAX_TOKENS_DEFAULT = 8192
MAX_TOKENS_CEILING_ENV = "ARCHITECT_LLM_MAX_TOKENS_CEILING"
RETRY_ALLOWANCE_FACTOR = 2
CALL_TIMEOUT_ENV = "ARCHITECT_CALL_TIMEOUT_S"
CALL_TIMEOUT_DEFAULT_S = 300.0


class NoJsonObject(ValueError):
    """The reply holds no usable JSON object (empty, prose, unbalanced, ``{}``)."""


class AllowanceExhausted(NoJsonObject):
    """The provider stopped at the completion allowance: the reply is cut."""


class CallTimedOut(RuntimeError):
    """The call's wall-clock deadline had passed before its request was sent."""


class CallStopped(RuntimeError):
    """The owner's stop was set; no call was started."""


def _positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def max_tokens() -> int:
    return _positive_int_env(MAX_TOKENS_ENV, MAX_TOKENS_DEFAULT)


def retry_allowance(allowance: int) -> int:
    """The retry's allowance: the first one times the factor, never above the
    provider's configured ceiling."""
    larger = allowance * RETRY_ALLOWANCE_FACTOR
    return min(larger, _positive_int_env(MAX_TOKENS_CEILING_ENV, larger))


def call_timeout_s() -> float:
    raw = os.getenv(CALL_TIMEOUT_ENV, "").strip()
    try:
        value = float(raw) if raw else CALL_TIMEOUT_DEFAULT_S
    except ValueError:
        return CALL_TIMEOUT_DEFAULT_S
    return value if value > 0 else CALL_TIMEOUT_DEFAULT_S


def extract_json(text: Any) -> Dict[str, Any]:
    """The first JSON object in *text*, Markdown fences stripped."""
    if not isinstance(text, str):
        raise NoJsonObject(f"the reply is {type(text).__name__}, not text")
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    if body.endswith("```"):
        body = body.rsplit("\n", 1)[0] if "\n" in body else ""
    body = body.strip()
    if not body:
        raise NoJsonObject("the reply is empty")
    start = body.find("{")
    if start == -1:
        raise NoJsonObject("the reply holds no JSON object")
    depth, end, in_string, escape = 0, -1, False, False
    for i, ch in enumerate(body[start:], start):
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end == -1:
        raise NoJsonObject("the JSON object in the reply is unbalanced")
    try:
        parsed = json.loads(body[start:end])
    except ValueError as exc:
        raise NoJsonObject(f"the JSON object in the reply does not decode: {exc}") from exc
    if not parsed:
        raise NoJsonObject("the reply's JSON object is empty")
    return parsed


def allowance_exhausted(choice: Any) -> bool:
    """True when a chat-completions choice stopped at the length limit, with
    or without partial content. Decided only by what the provider reports."""
    return isinstance(choice, dict) and choice.get("finish_reason") == "length"


def anthropic_request(rung: Rung, messages: Messages, model: str, allowance: int) -> tuple[str, Dict[str, Any], Dict[str, str]]:
    """The Messages API call: system prompt top-level, ``x-api-key`` auth."""
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system").strip()
    headers = {"content-type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
    if rung.api_key:
        headers["x-api-key"] = rung.api_key
    body: Dict[str, Any] = {
        "model": model,
        "max_tokens": allowance,
        "messages": [m for m in messages if m.get("role") != "system"],
    }
    if rung.temperature is not None:
        body["temperature"] = rung.temperature
    if system:
        body["system"] = system
    base = (rung.base_url or "https://api.anthropic.com").rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return f"{base}/v1/messages", body, headers


def anthropic_text(data: Mapping[str, Any]) -> str:
    blocks = data.get("content")
    if not isinstance(blocks, list):
        raise NoJsonObject("the Messages reply's content is not a list")
    return "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")


def _plain(message: Mapping[str, Any]) -> Dict[str, Any]:
    """A message whose content is a list of parts, as the one text a chat endpoint takes.
    A picture is said to be left out: not every model behind it can see one."""
    content = message.get("content")
    if not isinstance(content, list):
        return dict(message)
    parts = [part.get("text", "") if part.get("type") == "text" else "(a picture that cannot be shown here)" for part in content]
    return {**message, "content": "\n".join(parts)}


def chat_request(rung: Rung, messages: Messages, model: str, allowance: int) -> tuple[str, Dict[str, Any], Dict[str, str]]:
    """The chat-completions call, JSON mode where the endpoint accepts it."""
    headers = {"Content-Type": "application/json"}
    if rung.api_key:
        headers["Authorization"] = f"Bearer {rung.api_key}"
    body: Dict[str, Any] = {"model": model, "messages": [_plain(m) for m in messages], "max_tokens": allowance}
    if not _is_openrouter_base(rung.base_url):
        body["response_format"] = {"type": "json_object"}
    if rung.temperature is not None:
        body["temperature"] = rung.temperature
    return f"{rung.base_url.rstrip('/')}/chat/completions", body, headers


def _reply_json(rung: Rung, data: Mapping[str, Any], model: str, allowance: int) -> Dict[str, Any]:
    if rung.provider == "claude":
        if data.get("stop_reason") == "max_tokens":
            raise AllowanceExhausted(f"{model} stopped at max_tokens={allowance}: the reply is cut")
        return extract_json(anthropic_text(data))
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise NoJsonObject("the chat reply carries no choices")
    choice = choices[0]
    if allowance_exhausted(choice):
        raise AllowanceExhausted(f"{model} stopped at max_tokens={allowance}: the reply is cut")
    return extract_json(((choice or {}).get("message") or {}).get("content"))


class JsonCall:
    """One JSON call on the one rung of its own settings. *post* is the transport (``httpx.post``
    by default); *should_stop* is the owner's stop; *clock* is monotonic time."""

    #: Set for a call that is one long conversation, sent whole at each turn: what was sent
    #: before is then read from the provider's own copy and not paid for again in full.
    conversation = False

    def __init__(
        self,
        *,
        config: Mapping[str, Any],
        post: Optional[Post] = None,
        should_stop: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(config, Mapping):
            raise TypeError(f"config must be a role's settings mapping, got a {type(config).__name__}")
        self.config = dict(config)
        self.post = post or httpx.post
        self.should_stop = should_stop
        self.clock = clock
        #: What the calls used so far, by the provider's own names, and how many there were.
        self.used: Dict[str, int] = {}

    def _count(self, data: Any) -> None:
        usage = data.get("usage") if isinstance(data, Mapping) else None
        self.used["calls"] = self.used.get("calls", 0) + 1
        for name, count in usage.items() if isinstance(usage, Mapping) else ():
            if isinstance(count, int) and not isinstance(count, bool):
                self.used[name] = self.used.get(name, 0) + count

    def _rungs(self) -> List[Rung]:
        """The one rung of this call's own settings: no shared fallback leg
        and no setting of the old engine."""
        cfg = self.config
        if cfg.get("mock"):
            raise ModelUnavailable(NOT_CONFIGURED, "the provider is in mock mode")
        if _is_cursor_chat_host(str(cfg.get("base_url", ""))):
            raise ModelUnavailable(NOT_CONFIGURED, "api.cursor.com has no chat-completions API")
        if cfg.get("error"):
            raise ModelUnavailable(NOT_CONFIGURED, str(cfg["error"]))
        if cfg.get("provider") not in HTTP_CALL_PROVIDERS or not cfg.get("base_url") or not cfg.get("api_key"):
            raise ModelUnavailable(NOT_CONFIGURED, "no LLM provider configured")
        return [
            Rung(
                provider=str(cfg["provider"]),
                base_url=str(cfg["base_url"]),
                api_key=str(cfg["api_key"]),
                model=str(cfg.get("model") or ""),
                fallback_model=str(cfg.get("fallback_model") or ""),
                temperature=cfg.get("temperature"),
            )
        ]

    def _post(self, rung: Rung, messages: Messages, model: str, allowance: int, deadline: float) -> Dict[str, Any]:
        if self.should_stop():
            raise CallStopped("the owner pressed stop; no call was started")
        left = deadline - self.clock()
        if left <= 0:
            raise CallTimedOut("the call's deadline passed before the request")
        build = anthropic_request if rung.provider == "claude" else chat_request
        url, body, headers = build(rung, messages, model, allowance)
        if self.conversation and rung.provider == "claude":
            body["cache_control"] = {"type": "ephemeral"}
        resp = self.post(url, json=body, headers=headers, timeout=left)
        resp.raise_for_status()
        # A whole answer that took longer than the limit is still the answer: the
        # limit bounds the wait for a silent provider and starts no new request.
        data = resp.json()
        self._count(data)
        return _reply_json(rung, data, model, allowance)

    def first_allowance(self) -> int:
        """How long the first answer may be."""
        return max_tokens()

    def _attempt(self, rung: Rung, messages: Messages, model: str, deadline: float) -> Dict[str, Any]:
        allowance = self.first_allowance()
        try:
            return self._post(rung, messages, model, allowance, deadline)
        except AllowanceExhausted as exhausted:
            retry = retry_allowance(allowance)
            if retry <= allowance:
                raise
            log.warning("flow call answered in vain: %s; asked again whole, with max_tokens=%s", exhausted, retry)
            try:
                return self._post(rung, messages, model, retry, deadline)
            except httpx.HTTPStatusError as refused:
                if classify(refused)[0] != BAD_REQUEST:
                    raise
                raise AllowanceExhausted(f"{exhausted}; the larger retry was refused") from refused

    def __call__(self, messages: Messages) -> Dict[str, Any]:
        rungs = self._rungs()
        deadline = self.clock() + call_timeout_s()

        def _rung(rung: Rung) -> Dict[str, Any]:
            try:
                return self._attempt(rung, messages, rung.model, deadline)
            except Exception as exc:
                fallback = rung.fallback_model
                if classify(exc)[0] == PAYMENT_REFUSED or not fallback or fallback == rung.model:
                    raise
                log.warning("flow call failed on %s (%s); asked again whole on %s", rung.model, type(exc).__name__, fallback)
                return self._attempt(rung, messages, fallback, deadline)

        return run_ladder(rungs, _rung)

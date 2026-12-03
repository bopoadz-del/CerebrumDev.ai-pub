"""Floor chat LLM: free text in, a TYPED decision out -- never a build.

The coding agent starts only from the Floor's typed Approve / Continue
action. A model that answers start_coder gets the user pointed at the
control; a model miss gets an honest pointer too -- no prose fallback.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

import pytest

from app.factory import platform_chat_flow, platform_chat_llm
from app.factory.product_architect import LlmSoftMiss
from app.models.session import ProductDesignState, SessionState


def _state_with_pending_blueprint() -> SessionState:
    from app.factory.product_architect import draft_blueprint_from_brief

    s = SessionState(session_id="sess-chat-llm", user_id="user-1", account_id="acct-1")
    s.product_design = ProductDesignState()
    bp = draft_blueprint_from_brief("build a platform for retail")
    s.product_design.blueprint = bp.model_dump(mode="json")
    return s


async def _collect_events(session_id: str, message: str, action=None, value=None):
    from app.factory.floor_actions import parse_action
    from app.routers import chat as chat_router

    events = []
    async for raw in chat_router._stream_response(
        session_id, message, parse_action(action), value
    ):
        lines = [line for line in raw.strip().splitlines() if line]
        ev = {"event": "", "data": ""}
        for line in lines:
            if line.startswith("event:"):
                ev["event"] = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                ev["data"] = json.loads(line.split(":", 1)[1].strip())
        events.append(ev)
    return events


@pytest.fixture
def session(monkeypatch):
    from app.core import session_store

    state = _state_with_pending_blueprint()
    session_store._session_store[state.session_id] = state
    yield state
    session_store._session_store.pop(state.session_id, None)


def test_chat_llm_off_without_key(monkeypatch):
    monkeypatch.delenv(platform_chat_llm.CHAT_LLM_ENV, raising=False)
    for var in (
        "CEREBRUM_LLM_API_KEY",
        "CEREBRUM_FACTORY_LLM_API_KEY",
        "CEREBRUM_CHAT_LLM_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    assert platform_chat_llm.chat_llm_enabled() is False


def test_chat_llm_on_when_key_present(monkeypatch):
    monkeypatch.delenv(platform_chat_llm.CHAT_LLM_ENV, raising=False)
    monkeypatch.setenv("CEREBRUM_LLM_API_KEY", "sk-test-not-used")
    assert platform_chat_llm.chat_llm_enabled() is True


def test_chat_llm_uses_cerebrum_chat_when_provider_is_cursor(monkeypatch):
    """Live shape: LLM_PROVIDER=cursor + CURSOR_API_KEY + CEREBRUM_CHAT_*."""
    monkeypatch.delenv(platform_chat_llm.CHAT_LLM_ENV, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "cursor")
    monkeypatch.setenv("CURSOR_API_KEY", "crsr-ba-only")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_API_KEY", "chat-key-live")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_BASE_URL", "https://chat.example.test/v1")
    monkeypatch.setenv("CEREBRUM_CHAT_LLM_MODEL", "chat-model-live")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert platform_chat_llm.chat_llm_enabled() is True
    from app.core.llm_config import get_llm_config

    cfg = get_llm_config()
    assert cfg["api_key"] == "chat-key-live"
    assert "api.cursor.com" not in cfg["base_url"]


def test_looks_good_still_orchestrates(monkeypatch, session):
    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    assert platform_chat_llm.should_orchestrate(session, "looks good") is True


def test_business_brief_orchestrates_without_saying_platform(monkeypatch):
    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    state = SessionState(session_id="sess-brief", user_id="user-1", account_id="acct-1")
    state.product_design = ProductDesignState()
    assert (
        platform_chat_llm.should_orchestrate(
            state, "build me a tasting room for a family winery"
        )
        is True
    )


def test_model_start_coder_points_at_approve_and_never_builds(session, monkeypatch):
    started = []
    monkeypatch.setattr(
        platform_chat_flow, "approve_and_generate", lambda *a, **k: started.append(1) or {}
    )
    monkeypatch.setattr(
        platform_chat_flow, "start_or_resume_coder", lambda *a, **k: started.append(1) or {}
    )
    result = platform_chat_llm.apply_decision(session, "approve", {"action": "start_coder"})
    assert started == []
    assert result["sse"] == "info"
    assert result["awaiting_action"] == "approve"


def test_any_free_text_is_the_models_to_decide(monkeypatch, session):
    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    for text in ("approve", "add block vector_search to the chain", "looks good"):
        assert platform_chat_llm.should_orchestrate(session, text) is True


@pytest.mark.parametrize(
    "chunk, filename",
    [
        ("Time for Completion is 730 days.", "contract.pdf"),
        ("Accepted Contract Amount is SAR 39,098,392.98.", "boq.xlsx"),
    ],
)
def test_decide_folds_uploaded_docs_into_the_model_context(session, monkeypatch, chunk, filename):
    """Task 3: the assistant must SEE the session's uploads, so a question
    about an attachment is answered from it, not with 'no attachment'."""
    session.chunks = [chunk]
    session.source_files = [filename]
    captured = {}

    def _fake_llm(messages):
        captured["messages"] = messages
        return {"action": "reply", "message": f"see {filename}"}

    monkeypatch.setattr(platform_chat_llm, "_llm_json_call", _fake_llm)
    decision = platform_chat_llm.decide(session, "what does my attachment say")
    user_content = captured["messages"][1]["content"]
    assert f"document:{filename}" in user_content
    assert chunk in user_content
    assert decision["action"] == "reply"


def test_decide_without_uploads_keeps_the_prompt_byte_identical(session, monkeypatch):
    """No upload -> no digest section, so the prompt is unchanged (parallel to
    the draft path's byte-identical guarantee)."""
    session.chunks = []
    session.source_files = []
    captured = {}

    def _fake_llm(messages):
        captured["messages"] = messages
        return {"action": "reply", "message": "ok"}

    monkeypatch.setattr(platform_chat_llm, "_llm_json_call", _fake_llm)
    platform_chat_llm.decide(session, "hello")
    user_content = captured["messages"][1]["content"]
    assert "Uploaded project documents" not in user_content


def test_decide_non_object_is_valueerror(session, monkeypatch):
    """A non-object LLM payload must raise ValueError, not crash on .get().
    Kills the CI-M ``drop_rule`` (removing the isinstance guard) and
    ``swallow_exception`` (raise->pass) mutants on ``decide``."""
    monkeypatch.setattr(
        platform_chat_llm, "_llm_json_call", lambda messages: ["not", "a", "dict"]
    )
    with pytest.raises(ValueError, match="non-object"):
        platform_chat_llm.decide(session, "hi")


def test_decide_empty_object_is_soft_miss(session, monkeypatch):
    monkeypatch.setattr(platform_chat_llm, "_llm_json_call", lambda messages: {})
    with pytest.raises(LlmSoftMiss, match="empty action"):
        platform_chat_llm.decide(session, "looks good")


def test_decide_empty_action_is_soft_miss(session, monkeypatch):
    monkeypatch.setattr(platform_chat_llm, "_llm_json_call", lambda messages: {"action": ""})
    with pytest.raises(LlmSoftMiss, match="empty action"):
        platform_chat_llm.decide(session, "looks good")


def test_decide_unknown_nonempty_action_is_valueerror(session, monkeypatch):
    monkeypatch.setattr(
        platform_chat_llm, "_llm_json_call", lambda messages: {"action": "explode"}
    )
    with pytest.raises(ValueError, match="unknown action 'explode'") as excinfo:
        platform_chat_llm.decide(session, "hi")
    assert not isinstance(excinfo.value, LlmSoftMiss)


def test_try_decide_soft_miss_logs_warning_not_error(session, monkeypatch, caplog):
    monkeypatch.setattr(platform_chat_llm, "_llm_json_call", lambda messages: {})
    with caplog.at_level(logging.WARNING, logger="app.factory.platform_chat_llm"):
        assert platform_chat_llm.try_decide(session, "looks good") is None
    assert "Floor chat LLM miss" in caplog.text
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_try_decide_hard_failure_still_logs_exception(session, monkeypatch, caplog):
    def boom(messages):
        raise ValueError("Floor chat LLM returned unknown action 'explode'")

    monkeypatch.setattr(platform_chat_llm, "_llm_json_call", boom)
    with caplog.at_level(logging.ERROR, logger="app.factory.platform_chat_llm"):
        assert platform_chat_llm.try_decide(session, "hi") is None
    assert "Floor chat LLM failed" in caplog.text


@pytest.mark.asyncio
async def test_typed_approve_skips_llm_and_starts_coder(session, monkeypatch):
    called = {"decide": 0}

    def boom(state, message):
        called["decide"] += 1
        raise AssertionError("a typed approve must not call the chat LLM")

    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    monkeypatch.setattr(platform_chat_llm, "decide", boom)

    def fake_approve(state, output_root=None, triggered_by="regex_approve"):
        return {
            "ok": True,
            "summary": "coding agent has taken over",
            "generation": {"engine": "runner", "product_id": "retail", "triggered_by": triggered_by},
            "triggered_by": triggered_by,
        }

    monkeypatch.setattr(platform_chat_flow, "approve_and_generate", fake_approve)
    session.product_design.build_level = "pilot"  # the user's typed choice
    events = await _collect_events(session.session_id, "", action="approve")
    assert called["decide"] == 0
    kinds = [e["event"] for e in events]
    assert kinds.count("generation") == 1
    assert "chain" not in kinds
    payload = json.loads(next(e["data"] for e in events if e["event"] == "generation"))
    assert payload["generation"]["engine"] == "runner"


@pytest.mark.asyncio
async def test_chat_llm_looks_good_does_not_build(session, monkeypatch):
    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    monkeypatch.setattr(
        platform_chat_llm,
        "decide",
        lambda state, message: {
            "action": "start_coder",
            "brief": "",
            "refine": {"op": "", "value": ""},
            "message": "",
        },
    )
    started = []
    monkeypatch.setattr(
        platform_chat_flow, "approve_and_generate", lambda *a, **k: started.append(1) or {}
    )
    events = await _collect_events(session.session_id, "looks good")
    kinds = [e["event"] for e in events]
    assert started == []
    assert "generation" not in kinds


@pytest.mark.asyncio
async def test_model_miss_never_falls_back_to_a_prose_approve(session, monkeypatch, caplog):
    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    monkeypatch.setattr(
        platform_chat_llm,
        "decide",
        lambda state, message: (_ for _ in ()).throw(LlmSoftMiss("empty action")),
    )
    started = []
    monkeypatch.setattr(
        platform_chat_flow, "approve_and_generate", lambda *a, **k: started.append(1) or {}
    )
    with caplog.at_level(logging.WARNING, logger="app.factory.platform_chat_llm"):
        events = await _collect_events(session.session_id, "approve")
    assert started == []
    assert "generation" not in [e["event"] for e in events]
    assert "Floor chat LLM miss" in caplog.text


@pytest.mark.asyncio
async def test_running_build_coder_owns_the_floor(session, monkeypatch):
    monkeypatch.setattr(platform_chat_flow, "has_running_build", lambda state: True)
    monkeypatch.setattr(
        platform_chat_flow,
        "running_build_reply",
        lambda state: {
            "ok": True,
            "sse": "info",
            "summary": "The coding agent has taken over. It is writing retail.",
            "stream_delta": True,
        },
    )
    events = await _collect_events(session.session_id, "how is the build going")
    kinds = [e["event"] for e in events]
    assert "chain" not in kinds
    assert "status" not in kinds
    text = " ".join(e["data"] for e in events if e["event"] == "delta")
    assert "coding agent has taken over" in " ".join(text.split()).lower()


@pytest.mark.asyncio
async def test_feature_list_exclusion_still_refines_before_llm(session, monkeypatch):
    """Approve & build unticks send a typed remove_capability -- that must
    not wait on the chat LLM, or the coder would start with the wrong list."""
    called = {"decide": 0}

    def boom(state, message):
        called["decide"] += 1
        raise AssertionError("LLM must not see refinement commands")

    monkeypatch.setattr(platform_chat_llm, "chat_llm_enabled", lambda: True)
    monkeypatch.setattr(platform_chat_llm, "decide", boom)
    events = await _collect_events(session.session_id, "", action="remove_capability", value="audit")
    assert called["decide"] == 0
    kinds = [e["event"] for e in events]
    assert "blueprint" in kinds
    assert "generation" not in kinds



# --- PR 4: kit notice must state the Store's actual holdings -----------------


def _notice_state(vertical: Optional[str] = None, pending_blueprint: bool = False) -> SessionState:
    state = SessionState(
        session_id=f"sess-kit-notice-{vertical or 'none'}",
        user_id="user-kit",
        account_id="acct-kit",
    )
    state.product_design = ProductDesignState()
    if vertical:
        state.product_design.vertical = vertical
    if pending_blueprint:
        state.product_design.blueprint = {"product_name": "kit-test"}
    return state


@pytest.mark.parametrize("build_ready", [True, False])
def test_local_kit_served_for_vertical_is_checked_before_store(monkeypatch, build_ready):
    """A local kit manifest still drives the notice when the Store container
    endpoint is not needed; a ready kit suppresses, an uncertified kit names it."""
    from app.factory import store_kits

    state = _notice_state("industry_alpha", pending_blueprint=True)
    monkeypatch.setattr(
        store_kits,
        "domain_kits",
        lambda *a, **k: {
            "alpha_kit": {"serves_verticals": ["industry_alpha"], "build_ready": build_ready}
        },
    )
    notice = platform_chat_llm._kit_notice(state)
    if build_ready:
        assert notice == ""
        assert state.product_design.kit_notice_given is False
    else:
        assert "alpha_kit" in notice
        assert "uncertified" in notice
        assert state.product_design.kit_notice_given is True


@pytest.mark.parametrize("status", ["available", "coming_soon"])
def test_container_held_without_ready_kit_gets_held_notice(monkeypatch, status):
    """The bug: a domain the Store visibly held was told 'we don't have a kit'.
    Now a container held for the vertical names the item and its real state."""
    from app.factory import store_kits

    state = _notice_state("industry_beta", pending_blueprint=True)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    monkeypatch.setattr(
        platform_chat_llm,
        "_store_containers",
        lambda: [{"id": "industry_beta", "name": "Beta Container", "status": status}],
    )
    notice = platform_chat_llm._kit_notice(state)
    assert "Beta Container" in notice
    assert status in notice
    assert "not certified ready" in notice
    assert "build on Beta Container" in notice
    assert state.product_design.kit_notice_given is True


@pytest.mark.parametrize("field", ["id", "name"])
def test_container_match_uses_id_or_name(monkeypatch, field):
    """A vertical can match either the container id or its display name."""
    from app.factory import store_kits

    state = _notice_state("industry_delta", pending_blueprint=True)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    if field == "id":
        container = {"id": "industry_delta", "name": "", "status": "available"}
        expected = "industry_delta"
    else:
        container = {"id": "other_delta", "name": "Industry Delta", "status": "available"}
        expected = "Industry Delta"
    monkeypatch.setattr(platform_chat_llm, "_store_containers", lambda: [container])
    notice = platform_chat_llm._kit_notice(state)
    assert expected in notice
    assert "not certified ready" in notice


@pytest.mark.parametrize("vertical", ["industry_alpha", "industry_beta"])
def test_ready_kit_overrides_held_container(monkeypatch, vertical):
    """A certified-ready local kit wins even when the Store also lists a
    container for the same vertical."""
    from app.factory import store_kits

    state = _notice_state(vertical, pending_blueprint=True)
    monkeypatch.setattr(
        store_kits,
        "domain_kits",
        lambda *a, **k: {vertical: {"serves_verticals": [vertical], "build_ready": True}},
    )
    monkeypatch.setattr(
        platform_chat_llm,
        "_store_containers",
        lambda v=vertical: [{"id": v, "name": v.replace("_", " ").title(), "status": "available"}],
    )
    assert platform_chat_llm._kit_notice(state) == ""
    assert state.product_design.kit_notice_given is False


@pytest.mark.parametrize("vertical", ["industry_gamma", "industry_delta"])
def test_nothing_held_gets_no_kit_notice(monkeypatch, vertical):
    """When neither kits nor containers hold the vertical, the honest no-kit
    notice is shown -- and only then."""
    from app.factory import store_kits

    state = _notice_state(vertical, pending_blueprint=True)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    monkeypatch.setattr(platform_chat_llm, "_store_containers", lambda: [])
    notice = platform_chat_llm._kit_notice(state)
    assert notice == platform_chat_llm.KIT_NOTICE
    assert state.product_design.kit_notice_given is True


@pytest.mark.parametrize("pending", [False, True])
def test_held_notice_waits_for_pending_blueprint(monkeypatch, pending):
    """The held-but-not-ready notice, like the uncertified-kit notice, names
    the Approve & build control and waits for that turn."""
    from app.factory import store_kits

    state = _notice_state("industry_beta", pending_blueprint=pending)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    monkeypatch.setattr(
        platform_chat_llm,
        "_store_containers",
        lambda: [{"id": "industry_beta", "name": "Beta Container", "status": "available"}],
    )
    notice = platform_chat_llm._kit_notice(state)
    if pending:
        assert "Beta Container" in notice
        assert state.product_design.kit_notice_given is True
    else:
        assert notice == ""
        assert state.product_design.kit_notice_given is False


@pytest.mark.parametrize("pending", [False, True])
def test_store_unreadable_says_nothing_and_does_not_latch(monkeypatch, pending):
    """When the Store cannot be read, its holdings are unknown: the chat says
    nothing and leaves the once-per-session flag unset, so the notice is
    deferred to a turn where the Store actually answers. The no-kit notice may
    only fire after a successful read that lists nothing."""
    from app.factory import store_kits

    state = _notice_state("industry_gamma", pending_blueprint=pending)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    monkeypatch.setattr(platform_chat_llm, "_store_containers", lambda: None)
    assert platform_chat_llm._kit_notice(state) == ""
    assert state.product_design.kit_notice_given is False
    # A later turn where the Store answers with nothing held still gets the
    # honest no-kit notice.
    monkeypatch.setattr(platform_chat_llm, "_store_containers", lambda: [])
    assert platform_chat_llm._kit_notice(state) == platform_chat_llm.KIT_NOTICE
    assert state.product_design.kit_notice_given is True


@pytest.mark.parametrize("vertical", ["industry_gamma", "industry_delta"])
def test_kit_notice_given_once(monkeypatch, vertical):
    """The once-per-session flag suppresses the notice on later turns."""
    from app.factory import store_kits

    state = _notice_state(vertical, pending_blueprint=True)
    state.product_design.kit_notice_given = True
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    monkeypatch.setattr(platform_chat_llm, "_store_containers", lambda: [])
    assert platform_chat_llm._kit_notice(state) == ""


# --- the Store read itself: real _store_containers / _match_container bodies --


def _fake_store_http(monkeypatch, payload=None, exc=None):
    """Fake only the HTTP layer, so the real _store_containers body runs."""
    import httpx

    seen = {}

    class _Resp:
        def raise_for_status(self):
            if isinstance(payload, Exception):
                raise payload

        def json(self):
            return payload

    def _get(url, timeout=None):
        seen["url"] = url
        seen["timeout"] = timeout
        if exc is not None:
            raise exc
        return _Resp()

    monkeypatch.setattr(httpx, "get", _get)
    return seen


@pytest.mark.parametrize(
    "containers",
    [
        [{"id": "industry_epsilon", "name": "Epsilon", "status": "held"}],
        [
            {"id": "industry_zeta", "name": "Zeta", "status": "available"},
            {"id": "industry_eta", "name": "Eta", "status": "coming_soon"},
        ],
    ],
)
def test_store_containers_returns_what_the_store_listed(monkeypatch, containers):
    """The real read returns the Store's own list, verbatim."""
    seen = _fake_store_http(monkeypatch, payload={"containers": containers})
    assert platform_chat_llm._store_containers() == containers
    assert seen["url"].endswith("/store/containers")


@pytest.mark.parametrize(
    "exc",
    [ConnectionError("store down"), TimeoutError("store slow")],
)
def test_store_containers_unreadable_returns_none(monkeypatch, exc):
    """A failed read is None (unknown), never an empty inventory."""
    _fake_store_http(monkeypatch, exc=exc)
    assert platform_chat_llm._store_containers() is None


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "a", "dict"],
        {"containers": "not-a-list"},
    ],
)
def test_store_containers_malformed_payload_is_empty_not_none(monkeypatch, payload):
    """A successful read whose payload carries no container list is an empty
    inventory (nothing held), distinct from an unreadable Store (None)."""
    _fake_store_http(monkeypatch, payload=payload)
    assert platform_chat_llm._store_containers() == []


@pytest.mark.parametrize("vertical", ["industry_theta", "industry_iota"])
def test_match_container_skips_junk_and_defaults_missing_state(monkeypatch, vertical):
    """Non-dict entries are skipped; a container with no name shows its id and
    a missing status is honestly reported as held."""
    from app.factory import store_kits

    state = _notice_state(vertical, pending_blueprint=True)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    containers = [
        "junk-entry",
        {"id": vertical, "name": "", "status": None},
    ]
    monkeypatch.setattr(platform_chat_llm, "_store_containers", lambda: containers)
    notice = platform_chat_llm._kit_notice(state)
    assert vertical in notice
    assert "held" in notice
    assert state.product_design.kit_notice_given is True


@pytest.mark.parametrize("vertical", ["industry_kappa", "industry_lambda"])
def test_kit_notice_end_to_end_through_the_real_store_read(monkeypatch, vertical):
    """Public path: only the HTTP layer is faked; _store_containers and
    _match_container run for real. A held container yields the held notice;
    a successful empty read yields the no-kit notice."""
    from app.factory import store_kits

    state = _notice_state(vertical, pending_blueprint=True)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    _fake_store_http(
        monkeypatch,
        payload={"containers": [{"id": vertical, "name": "", "status": "held"}]},
    )
    notice = platform_chat_llm._kit_notice(state)
    assert vertical in notice
    assert "not certified ready" in notice
    assert "top-notch kit" not in notice

    state2 = _notice_state(vertical, pending_blueprint=True)
    _fake_store_http(monkeypatch, payload={"containers": []})
    assert platform_chat_llm._kit_notice(state2) == platform_chat_llm.KIT_NOTICE
    assert state2.product_design.kit_notice_given is True


@pytest.mark.parametrize("vertical", ["industry_mu", "industry_nu"])
def test_apply_decision_carries_the_store_truth_in_its_summary(monkeypatch, vertical):
    """Through apply_decision (the chat path's entry point), an ask_user turn
    with a held container says what is held -- from a real store read."""
    from app.factory import store_kits

    state = _notice_state(vertical, pending_blueprint=True)
    monkeypatch.setattr(store_kits, "domain_kits", lambda *a, **k: {})
    _fake_store_http(
        monkeypatch,
        payload={"containers": [{"id": vertical, "name": "", "status": "held"}]},
    )
    result = platform_chat_llm.apply_decision(
        state, "tell me more", {"action": "ask_user", "message": "Which regions?"}
    )
    assert vertical in result["summary"]
    assert "not certified ready" in result["summary"]

"""The Floor chat is the flow's step 1, live: free text goes to ``runner.chat_turn``.

The chat provider is a recorded callable (``chat_router._chat_call``); the
Architect behind the door is the real ``draft_architect_order`` with a
scripted Architect LLM, so a draft is parked as the pending blueprint exactly
as the live path parks it.
"""

from __future__ import annotations

import json

import pytest

import app.routers.chat as chat_router
from app.core.model_ladder import NOT_CONFIGURED, PAYMENT_REFUSED, RATE_LIMITED, ModelUnavailable
from app.factory import platform_chat_flow, product_architect
from app.factory.build.customer_brief import emit_brief
from app.factory.floor_actions import FloorAction, parse_action
from app.factory.flow import chat as flow_chat
from app.factory.flow import levels
from app.factory.flow import runner as flow_runner
from app.models.session import ProductDesignState, SessionState

LEVELS = levels.level_ids()


@pytest.fixture
def session(tmp_path, monkeypatch):
    from app.core import session_store

    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    state = SessionState(session_id="sess-flow-chat", user_id="user-1", account_id="acct-1")
    state.product_design = ProductDesignState()
    session_store._session_store[state.session_id] = state
    yield state
    session_store._session_store.pop(state.session_id, None)


def chat_model(monkeypatch, *replies) -> list:
    """The chat provider answers each call with the next reply; returns what it was sent."""
    queue, sent = list(replies), []

    def call(messages):
        sent.append(messages)
        reply = queue.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(chat_router, "chat_provider_configured", lambda: True)
    monkeypatch.setattr(chat_router, "_chat_call", call)
    return sent


def real_architect(monkeypatch, name="Room desk") -> list:
    """The real Architect door behind a scripted Architect LLM; returns its requests."""
    seen: list = []

    def architect_llm(messages):
        seen.append(messages)
        return {
            "product_name": name,
            "summary": "Books rooms.",
            "capabilities": [
                {"id": "room_bookings", "description": "Book a room.", "origin": "user",
                 "requirement_refs": [1], "blocks": []},
                {"id": "audit_log", "description": "Who did what.", "origin": "architect",
                 "requirement_refs": [], "blocks": []},
            ],
        }

    monkeypatch.setattr(product_architect, "llm_drafting_enabled", lambda: True)
    monkeypatch.setattr(product_architect, "store_block_lines", lambda: [])
    monkeypatch.setattr(product_architect, "_architect_json_call", architect_llm)
    return seen


async def _events(session_id, message="", action=None, value=None):
    out = []
    async for raw in chat_router._stream_response(session_id, message, parse_action(action), value):
        ev = {"event": "", "data": ""}
        for line in [x for x in raw.strip().splitlines() if x]:
            if line.startswith("event:"):
                ev["event"] = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                ev["data"] = json.loads(line.split(":", 1)[1].strip())
        out.append(ev)
    return out


def _payload(events, kind):
    return [json.loads(e["data"]) for e in events if e["event"] == kind]


# -- free text is step 1 --------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["I need a room booking desk", "a tool library for my shed"])
async def test_free_text_reaches_the_flows_chat_and_its_answer_streams(session, monkeypatch, message):
    sent = chat_model(monkeypatch, {"action": "ask_level", "message": "Which build level do you want?"})
    events = await _events(session.session_id, message)
    [info] = _payload(events, "info")
    assert (info["ok"], info["summary"]) == (True, "Which build level do you want?")
    assert levels.level_question() in sent[0][0]["content"]
    assert session.product_design.user_turns == [message]
    assert _payload(events, "intake")[0]["declared"] == {"build_level": None}
    assert session.chat_history[-1] == {"role": "assistant", "content": "Which build level do you want?"}
    assert [e["event"] for e in events][-1] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("level_id", LEVELS[:2])
async def test_a_level_the_model_names_shows_on_the_intake_line_as_a_proposal(session, monkeypatch, level_id):
    chat_model(monkeypatch, {"action": "ask_level", "message": "Press Save.", "proposed_level": level_id})
    events = await _events(session.session_id, f"{level_id} please")
    intake = _payload(events, "intake")[0]
    assert intake == {"declared": {"build_level": None}, "proposal": {"build_level": level_id}, "reopened": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["build me a desk", "approve and build it"])
async def test_with_no_chat_provider_the_turn_is_stored_and_the_controls_named(session, monkeypatch, message):
    monkeypatch.setattr(chat_router, "chat_provider_configured", lambda: False)
    events = await _events(session.session_id, message)
    [info] = _payload(events, "info")
    assert "Use the Floor controls" in info["summary"]
    assert "not configured" in info["summary"]
    assert "industry" not in info["summary"] and "currency" not in info["summary"]
    assert session.product_design.user_turns == [message]
    assert "generation" not in [e["event"] for e in events]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, phrase", [(PAYMENT_REFUSED, "refused payment"), (RATE_LIMITED, "rate-limiting")])
async def test_a_provider_refusal_says_why(session, monkeypatch, kind, phrase):
    chat_model(monkeypatch, ModelUnavailable(kind, "x"))
    events = await _events(session.session_id, "hi")
    assert phrase in _payload(events, "info")[0]["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"action": "reply", "message": ""}, "{not json"])
async def test_a_model_that_never_complies_is_a_typed_refusal(session, monkeypatch, bad):
    chat_model(monkeypatch, bad, bad)
    events = await _events(session.session_id, "hi")
    [info] = _payload(events, "info")
    assert (info["ok"], info["refused"]) == (False, flow_runner.DECISION_REFUSED)


@pytest.mark.asyncio
@pytest.mark.parametrize("message, action", [("hello", None), ("", "approve")])
async def test_a_missing_session_is_an_error_before_anything_else(monkeypatch, message, action):
    monkeypatch.setattr(chat_router, "get_session", lambda session_id: None)
    events = await _events("sess-that-does-not-exist", message, action=action)
    assert events == [{"event": "error", "data": "Session not found"}]


# -- a draft goes through the Architect door and is parked -------------------------------


def _saved(session, level_id, turns=()):
    pd = session.product_design
    pd.build_level = level_id
    pd.user_turns = list(turns)
    pd.level_turn_mark = 0


@pytest.mark.asyncio
@pytest.mark.parametrize("level_id", LEVELS[:2])
async def test_the_models_draft_is_drafted_by_the_architect_and_parked(session, monkeypatch, level_id):
    _saved(session, level_id)
    qid = levels.questions_for(level_id)[0]["id"]
    chat_model(monkeypatch, {
        "action": "draft", "message": "Drafting.", "answered": [{"question_id": qid, "turn_index": 0}],
        "features": ["room bookings"], "brief": "A room desk.",
    })
    asked = real_architect(monkeypatch)
    events = await _events(session.session_id, "a room booking desk for two rooms")
    [card] = _payload(events, "blueprint")
    assert card["chat_brief"]["level"] == level_id
    assert card["chat_brief"]["answers"][0]["text"] == "a room booking desk for two rooms"
    assert card["architect_order"]["level"] == level_id
    assert card["summary"].startswith("Drafting. Feature list drafted by the Architect: Room desk, 2 capabilities")
    pd = session.product_design
    assert [c["id"] for c in pd.blueprint["capabilities"]] == ["room_bookings", "audit_log"]
    assert (pd.blueprint_approved, pd.generation, pd.mode) == (False, None, "product")
    assert pd.brief == emit_brief("a room booking desk for two rooms", [])
    assert "1. a room booking desk for two rooms" in asked[0][1]["content"]
    assert platform_chat_flow.has_pending_blueprint(session) is True


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_parked_brief_names_uploads_only_at_a_level_that_allows_them(session, monkeypatch, level_id):
    from app.factory.flow.architect_order import ArchitectOrder

    session.source_files = ["contract.pdf"]
    order = ArchitectOrder.model_validate({
        "level": level_id, "product_name": "Desk",
        "capabilities": [{"id": "desk", "description": "A desk.", "origin": "architect"}],
    })
    brief = {"user_turns": [{"turn_index": 0, "text": "a desk"}, {"turn_index": 1, "text": "two rooms"}]}
    result = chat_router._park_order(session, brief, order)
    files = ["contract.pdf"] if levels.allows_uploads(level_id) else []
    assert session.product_design.brief == emit_brief("a desk\ntwo rooms", files)
    assert (result["sse"], result["chat_brief"]) == ("blueprint", brief)


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["build it now", "go ahead"])
async def test_the_typed_draft_drafts_every_turn_at_the_level(session, monkeypatch, message):
    _saved(session, LEVELS[1], ["a room booking desk"])
    real_architect(monkeypatch)
    events = await _events(session.session_id, message, action="draft")
    [card] = _payload(events, "blueprint")
    assert [t["text"] for t in card["chat_brief"]["user_turns"]] == ["a room booking desk", message]
    assert card["chat_brief"]["answers"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["", "build it"])
async def test_the_typed_draft_with_no_saved_level_drafts_nothing(session, monkeypatch, message):
    asked = real_architect(monkeypatch)
    events = await _events(session.session_id, message, action="draft")
    [info] = _payload(events, "info")
    assert (info["ok"], info["refused"]) == (False, flow_runner.NO_SAVED_LEVEL)
    assert asked == [] and session.product_design.blueprint is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["unavailable", "malformed"])
async def test_an_architect_that_does_not_draft_is_reported_and_parks_nothing(session, monkeypatch, error):
    from app.factory.flow.architect_draft import ArchitectProviderFailure

    _saved(session, LEVELS[0], ["a desk"])
    if error == "unavailable":
        monkeypatch.setattr(product_architect, "llm_drafting_enabled", lambda: False)
    else:
        def broken(_messages):
            raise ArchitectProviderFailure("no JSON object")

        monkeypatch.setattr(product_architect, "llm_drafting_enabled", lambda: True)
        monkeypatch.setattr(product_architect, "_architect_json_call", broken)
    monkeypatch.setattr(product_architect, "store_block_lines", lambda: [])
    events = await _events(session.session_id, "", action="draft")
    [info] = _payload(events, "info")
    assert (info["ok"], info["refused"]) == (False, chat_router.ARCHITECT_DID_NOT_DRAFT)
    assert info["summary"].startswith("The Architect did not draft a feature list: ")
    assert session.product_design.blueprint is None


def test_the_architects_refusals_are_its_typed_errors():
    from app.factory.flow.architect_draft import ArchitectUnavailable, ChatBriefMalformed
    from app.factory.flow.architect_order import DraftOverLimit

    refusals = chat_router._architect_refusals()
    for error in (ArchitectUnavailable("x"), ChatBriefMalformed("x"), ModelUnavailable(RATE_LIMITED, "x")):
        assert isinstance(error, refusals)
    assert issubclass(DraftOverLimit, refusals)
    assert not isinstance(RuntimeError("x"), refusals)


# -- the outcome as the Floor's result -------------------------------------------------------


@pytest.mark.parametrize(
    "kind, said",
    [(flow_chat.NO_USABLE_ANSWER, "did not return a usable answer"), (NOT_CONFIGURED, "not configured")],
)
def test_no_model_says_why(kind, said):
    assert said in chat_router._no_model_reason(kind)


@pytest.mark.parametrize("op, value", [("rename", "Kiln desk"), ("rename", "Room desk")])
def test_a_refine_outcome_changes_the_pending_blueprint(session, op, value):
    from tests.factory.test_platform_chat_refinement import _draft_retail

    _draft_retail(session)
    outcome = flow_runner.TurnOutcome(flow_runner.OutcomeKind.REFINE, "Renamed.", refine={"op": op, "value": value})
    result = chat_router._outcome_result(session, outcome)
    assert (result["sse"], result["stream_delta"]) == ("blueprint", False)
    assert session.product_design.blueprint["product_name"] == value


@pytest.mark.parametrize("op", ["rename", "list_capabilities"])
def test_a_refine_outcome_with_no_pending_blueprint_changes_nothing(session, op):
    outcome = flow_runner.TurnOutcome(flow_runner.OutcomeKind.REFINE, "", refine={"op": op, "value": "X"})
    result = chat_router._outcome_result(session, outcome)
    assert (result["ok"], result["summary"]) == (False, "There is no pending blueprint to change.")


@pytest.mark.parametrize(
    "kind", [flow_runner.OutcomeKind.ASKED, flow_runner.OutcomeKind.REPLIED, flow_runner.OutcomeKind.ASKED_LEVEL]
)
def test_a_question_or_reply_streams_as_an_info_message(session, kind):
    result = chat_router._outcome_result(session, flow_runner.TurnOutcome(kind, "Which rooms?"))
    assert result == {"sse": "info", "ok": True, "summary": "Which rooms?", "stream_delta": True}


@pytest.mark.parametrize("message", ["", "Drafting."])
def test_a_brief_outcome_is_the_architects_result_after_the_models_words(session, message):
    draft = {"sse": "blueprint", "summary": "Feature list drafted."}
    outcome = flow_runner.TurnOutcome(flow_runner.OutcomeKind.BRIEF, message, draft=draft)
    result = chat_router._outcome_result(session, outcome)
    assert result["summary"] == (f"{message} Feature list drafted." if message else "Feature list drafted.")
    assert draft["summary"] == "Feature list drafted."


# -- the level picked in the edit sheet --------------------------------------------------------


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_picked_level_goes_on_the_proposal(session, level_id):
    result = chat_router._picked_level(session, level_id)
    assert (result["ok"], session.product_design.intake_proposal) == (True, {"build_level": level_id})


@pytest.mark.parametrize("picked", [None, ""])
def test_no_picked_level_is_nothing_to_do(session, picked):
    assert chat_router._picked_level(session, picked) is None
    assert session.product_design.intake_proposal is None


@pytest.mark.parametrize(
    "frozen_level, picked, refused",
    [(LEVELS[2], LEVELS[2], None), (LEVELS[2], LEVELS[0], flow_runner.LEVEL_FROZEN)],
)
def test_a_picked_level_on_a_frozen_level_is_refused_unless_it_is_the_held_one(
    session, monkeypatch, frozen_level, picked, refused
):
    session.product_design.build_level = frozen_level
    monkeypatch.setattr(platform_chat_flow, "intake_frozen", lambda _s: True)
    result = chat_router._picked_level(session, picked)
    if refused:
        assert (result["ok"], result["refused"]) == (False, refused)
    else:
        assert result is None
    assert session.product_design.intake_proposal is None


@pytest.mark.parametrize("action, value", [(FloorAction.SET_BUILD_LEVEL, LEVELS[0]), (FloorAction.CONFIRM_INTAKE, None)])
def test_the_level_controls_answer_with_the_level_line(session, action, value):
    session.product_design.intake_proposal = {"build_level": LEVELS[1]}
    result = chat_router._level_action(session, action, value)
    assert result["intake"] == flow_runner.level_view(session.product_design, reopened=False)
    assert result["ok"] is True


# -- the old chat is gone ------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["chain/preview", "chain/approve"])
def test_the_configurator_routes_are_gone(path):
    assert not any(getattr(r, "path", "").endswith(path) for r in chat_router.router.routes)


@pytest.mark.parametrize("field", ["vertical", "country", "currency"])
def test_the_chat_request_carries_no_industry_or_locale(field):
    assert field not in chat_router.ChatMessage.model_fields

"""A chain the old chat proposes: the event it streams, and its preview."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.chain_generator import validate_chain
from app.core.session_store import create_session, get_session
from app.routers.chat import _stream_response

CHAIN = {"blocks": [{"id": "pdf"}, {"id": "chat"}], "connections": [{"from": 0, "to": 1}]}


def _events(text: str) -> list:
    lines = [line.split(":", 1) for line in text.splitlines() if ":" in line]
    names = [value.strip() for key, value in lines if key == "event"]
    data = [value.strip() for key, value in lines if key == "data"]
    return list(zip(names, data))


@pytest.mark.parametrize("held, kept", [(["pdf", "chat"], CHAIN), (["pdf"], None)])
def test_a_chain_is_streamed_only_when_the_store_has_its_blocks(client: TestClient, held, kept):
    session = create_session(session_id=f"sess_chain_{len(held)}", user_id="anonymous")
    suggestion = {"message": "Here is a chain.", "chain": CHAIN, "rules": []}
    with patch("app.routers.chat.generate_chain_suggestion", return_value=suggestion), patch(
        "app.routers.chat.fetch_block_registry", return_value={name: {"name": name} for name in held}
    ):
        response = client.post(f"/v1/sessions/{session.session_id}/chat", json={"message": "Read my papers.", "action": "chain"})
    chains = [json.loads(json.loads(data)) for name, data in _events(response.text) if name == "chain"]
    assert chains == ([{"chain": kept}] if kept else [])
    assert get_session(session.session_id).proposed_chain == kept


@pytest.mark.parametrize("chain", [None, {}, {"connections": []}, {"blocks": []}])
def test_a_reply_without_blocks_is_no_chain(chain):
    assert validate_chain(chain, ["pdf"]) is False


@pytest.mark.parametrize("rules", [[], ["always flag late papers"]])
def test_the_preview_shows_the_chain_and_its_rules(client: TestClient, rules):
    session = create_session(session_id=f"sess_preview_{len(rules)}", user_id="anonymous")
    path = f"/v1/sessions/{session.session_id}/chain/preview"
    assert client.get(path).status_code == 404
    session.proposed_chain, session.extracted_rules = CHAIN, rules
    response = client.get(path)
    assert response.status_code == 200
    assert response.json() == {"chain": CHAIN, "rules": rules}


@pytest.mark.parametrize("session_id", ["sess_gone", "sess_never_was"])
def test_a_session_that_is_gone_is_said_in_the_stream(session_id):
    async def read() -> list:
        return [event async for event in _stream_response(session_id, "hello")]

    assert _events("".join(asyncio.run(read()))) == [("error", json.dumps("Session not found"))]

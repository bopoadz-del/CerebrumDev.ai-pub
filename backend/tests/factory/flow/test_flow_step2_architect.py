"""Proof of step 2 in the new flow: a chat brief made by step 1's own code,
a real Store folder with two neutral blocks, a scripted LLM, the runner.

The order on disk carries the user's turns byte for byte; the messages carry
the level's specs, its not-at-this-level lines, its limit and the Store lines;
a draft over the limit goes back to the LLM and, if it stays over, nothing is
written and the ledger records the refusal.
"""

from __future__ import annotations

import json

import pytest

from app.factory.flow.roles import RoleNotConfigured
from tests.factory.flow.role_post import RolePost, role_env

import app.factory.flow.levels as levels
from app.factory.flow.architect_draft import MAX_RETRIES, ChatBriefMalformed, DraftRefused
from app.factory.flow.architect_order import ORDER_RELPATH, DraftOverLimit, load_order
from app.factory.flow.chat_brief import Citation, build_chat_brief
from app.factory.flow.ledger import Ledger
from app.factory.flow.runner import ARCHITECT_STEP, run
from app.factory.flow.store import MANIFEST, REGISTRY, block_lines

BLOCKS = {
    "neutral_alpha": {"id": "neutral_alpha", "description": "Keeps records", "when_to_use": "records are kept",
                      "inputs": [{"name": "record"}], "outputs": [{"name": "saved"}]},
    "neutral_beta": {"id": "neutral_beta", "description": "Sends a summary", "when_not": "nothing to send",
                     "inputs": {"items": {}}, "outputs": {"summary": {}}},
}

# Turns said after the level was saved; the odd spacing and the accent must
# reach the order unchanged.
TURNS = ["level please", "  A tool to log site visits — called Visita ", "Only me tests it", "CSV in, PDF out\twith totals"]
LEVELS = levels.level_ids()[:2]


@pytest.fixture
def store_root(tmp_path):
    root = tmp_path / "store"
    for folder, manifest in BLOCKS.items():
        (root / REGISTRY / folder).mkdir(parents=True)
        (root / REGISTRY / folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _chat_brief(level_id):
    questions = [q["id"] for q in levels.questions_for(level_id)]
    answered = [Citation(qid, i) for qid, i in zip(questions, range(1, len(TURNS)))]
    return build_chat_brief(level_id, TURNS, 1, answered, [1], [])


def _draft(level_id, count, blocks=()):
    return {
        "level": level_id,
        "product_name": "Visita",
        "summary": "logs site visits",
        "capabilities": [
            {"id": f"c{i}", "description": f"capability {i}", "origin": "user",
             "requirement_refs": [1 + i % 3], "blocks": list(blocks)}
            for i in range(count)
        ],
    }


class ScriptedLlm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def _events(workspace, step=ARCHITECT_STEP):
    return [(r["step"], r["event"]) for r in Ledger(workspace).read() if r["step"] == step]


@pytest.mark.parametrize("level_id", LEVELS)
def test_step2_writes_the_order_with_the_users_words(tmp_path, store_root, level_id):
    workspace = tmp_path / "ws"
    llm = ScriptedLlm(_draft(level_id, 3, [{"block_id": "neutral_alpha", "usage": "whole"}]))
    result = run(_chat_brief(level_id), workspace=workspace, store_root=store_root, env=role_env(), post=RolePost(architect=llm), through=ARCHITECT_STEP)

    assert result.order_path == workspace / ORDER_RELPATH
    order = load_order(workspace)
    assert order.level == level_id
    assert [c.requirements for c in order.capabilities] == [[TURNS[1]], [TURNS[2]], [TURNS[3]]]
    assert order.capabilities[0].blocks[0].block_id == "neutral_alpha"
    assert _events(workspace) == [(ARCHITECT_STEP, "STEP_STARTED"), (ARCHITECT_STEP, "STEP_DONE")]
    assert [r["detail"] for r in result.ledger if r["event"] == "STEP_DONE"][0] == str(ORDER_RELPATH)


@pytest.mark.parametrize("level_id", LEVELS)
def test_step2_messages_carry_the_level_and_the_store(tmp_path, store_root, level_id):
    llm = ScriptedLlm(_draft(level_id, 1))
    run(_chat_brief(level_id), workspace=tmp_path / "ws", store_root=store_root, env=role_env(), post=RolePost(architect=llm), through=ARCHITECT_STEP)
    system, user = llm.seen[0][0]["content"], llm.seen[0][1]["content"]

    assert levels.specs_text(level_id) in system
    for item in levels.not_at_this_level(level_id):
        assert f"- {item}" in system
    assert f"At most {levels.max_capabilities(level_id)} capabilities" in system
    for line in block_lines(store_root):
        assert line in system
    for n, turn in enumerate(TURNS[1:], 1):
        assert f"{n}. {turn}" in user


@pytest.mark.parametrize("level_id", LEVELS)
def test_an_over_limit_draft_goes_back_to_the_llm(tmp_path, store_root, level_id):
    over = levels.max_capabilities(level_id) + 1
    llm = ScriptedLlm(_draft(level_id, over), _draft(level_id, 2))
    result = run(_chat_brief(level_id), workspace=tmp_path / "ws", store_root=store_root, env=role_env(), post=RolePost(architect=llm), through=ARCHITECT_STEP)

    assert len(result.order.capabilities) == 2
    assert len(llm.seen) == 2
    assert "returned" in llm.seen[1][-1]["content"]


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_draft_that_stays_over_the_limit_writes_nothing(tmp_path, store_root, level_id):
    over = levels.max_capabilities(level_id) + 1
    llm = ScriptedLlm(*[_draft(level_id, over)] * (MAX_RETRIES + 1))
    workspace = tmp_path / "ws"
    with pytest.raises(DraftRefused) as refused:
        run(_chat_brief(level_id), workspace=workspace, store_root=store_root, env=role_env(), post=RolePost(architect=llm), through=ARCHITECT_STEP)

    assert isinstance(refused.value.__cause__, DraftOverLimit)
    assert len(llm.seen) == MAX_RETRIES + 1 == 3
    assert not (workspace / ORDER_RELPATH).exists()
    assert _events(workspace) == [(ARCHITECT_STEP, "STEP_STARTED"), (ARCHITECT_STEP, "STEP_REFUSED")]


@pytest.mark.parametrize("level_id", LEVELS)
def test_an_unset_architect_role_is_refused_by_name_and_no_file(tmp_path, store_root, level_id):
    workspace = tmp_path / "ws"
    with pytest.raises(RoleNotConfigured, match="for role architect: FLOW_ARCHITECT_LLM_PROVIDER"):
        run(_chat_brief(level_id), workspace=workspace, store_root=store_root, env=role_env(drop=("architect",)), post=RolePost(), through=ARCHITECT_STEP)
    assert not (workspace / ORDER_RELPATH).exists()
    assert Ledger(workspace).read() == []


@pytest.mark.parametrize("level_id", LEVELS)
def test_an_unknown_block_id_stays_in_the_order(tmp_path, store_root, level_id):
    blocks = [{"block_id": "not_in_store", "usage": "none", "suggestion": "build it"}]
    result = run(_chat_brief(level_id), workspace=tmp_path / "ws", store_root=store_root,
                 env=role_env(), post=RolePost(architect=ScriptedLlm(_draft(level_id, 1, blocks))), through=ARCHITECT_STEP)
    assert [b.block_id for b in result.order.capabilities[0].blocks] == ["not_in_store"]


@pytest.mark.parametrize("brief", [{"user_turns": []}, {"level": "", "user_turns": []}, "not a brief"])
def test_a_brief_without_a_saved_level_is_refused(tmp_path, store_root, brief):
    workspace = tmp_path / "ws"
    with pytest.raises(ChatBriefMalformed):
        run(brief, workspace=workspace, store_root=store_root, env=role_env(), post=RolePost(architect=ScriptedLlm()), through=ARCHITECT_STEP)
    assert _events(workspace) == [(ARCHITECT_STEP, "STEP_STARTED"), (ARCHITECT_STEP, "STEP_REFUSED")]


class RaisingLlm:
    def __init__(self, error):
        self.error = error

    def __call__(self, messages):
        raise self.error


@pytest.mark.parametrize("reason", ["the reply is empty", "the reply holds no JSON object"])
def test_a_reply_without_json_is_a_typed_provider_failure(tmp_path, store_root, reason):
    from app.factory.flow.architect_draft import ArchitectProviderFailure
    from app.factory.flow.llm import NoJsonObject

    workspace = tmp_path / "ws"
    with pytest.raises(ArchitectProviderFailure, match=reason):
        run(_chat_brief(LEVELS[0]), workspace=workspace, store_root=store_root, env=role_env(), post=RolePost(architect=RaisingLlm(NoJsonObject(reason))), through=ARCHITECT_STEP)
    assert not (workspace / ORDER_RELPATH).exists()
    assert Ledger(workspace).read()[-1]["detail"].startswith("ArchitectProviderFailure")


@pytest.mark.parametrize("kind", ["payment_refused", "rate_limited"])
def test_a_provider_refusal_stays_the_ladders_own_type_and_is_recorded(tmp_path, store_root, kind):
    from app.core.model_ladder import ModelUnavailable

    workspace = tmp_path / "ws"
    with pytest.raises(ModelUnavailable):
        run(_chat_brief(LEVELS[1]), workspace=workspace, store_root=store_root,
            env=role_env(), post=RolePost(architect=RaisingLlm(ModelUnavailable(kind, "refused"))), through=ARCHITECT_STEP)
    assert Ledger(workspace).read()[-1]["detail"].startswith("ModelUnavailable")

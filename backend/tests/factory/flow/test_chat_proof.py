"""PROOF: one scripted conversation through step 1's public entry.

A fake chat provider answers each turn; the Architect is the real level-aware
draft (``architect_draft.draft_order``) behind a scripted Architect LLM. The
chain: the level is asked first, the model's level is only a proposal, the
user's typed Save saves it, the level's questions are asked up to its count
(one more is refused by code), a draft citing a turn that does not exist is
refused once with the reason, and chat_brief.v1 comes out with the user's
turns verbatim and reaches the Architect, whose order carries the same words.
The chain runs at two levels.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.chat as chat
import app.factory.flow.levels as levels
import app.factory.flow.runner as runner
from app.models.session import ProductDesignState


class _ChatModel:
    """Answers each call with the next scripted reply; records the requests."""

    def __init__(self):
        self.replies = []
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def _facts():
    return chat.SessionFacts(
        blueprint_pending=False, build=chat.BuildState.NONE, draft_refused=False, level_frozen=False
    )


def _say(state, model, message, *replies):
    model.replies = list(replies)
    state.chat_history.append({"role": "user", "content": message})
    orders = []

    def architect(brief, level_id):
        def architect_llm(messages):
            orders.append(messages)
            return {
                "level": level_id,
                "product_name": "Room desk",
                "summary": "Books rooms.",
                "capabilities": [
                    {"id": "bookings", "description": "Book a room.", "origin": "user",
                     "requirement_refs": [1], "blocks": []},
                ],
            }

        return architect_draft.draft_order(brief, level_id, [], architect_llm)

    outcome = runner.chat_turn(state, message, call=model, facts=_facts(), architect=architect)
    assert model.replies == [], "every scripted reply was used"
    if outcome.message:
        state.chat_history.append({"role": "assistant", "content": outcome.message})
    return outcome, orders


@pytest.mark.parametrize("level_id", levels.level_ids()[:2])
def test_the_chat_is_the_flows_step_one(level_id):
    state = SimpleNamespace(
        product_design=ProductDesignState(), chat_history=[], chunks=[], source_files=[]
    )
    pd = state.product_design
    model = _ChatModel()
    questions = levels.questions_for(level_id)

    # 1. The level is asked first, and nothing else.
    outcome, _ = _say(state, model, "I need a room booking desk", {"action": "ask_level", "message": "Which level?"})
    assert outcome.kind is runner.OutcomeKind.ASKED_LEVEL
    kernel = model.seen[-1][0]["content"]
    assert f'"{levels.level_question()}"' in kernel
    assert all(q["text"] not in kernel for q in questions)

    # 2. The model names the level: a proposal only.
    outcome, _ = _say(
        state, model, f"the {level_id} level",
        {"action": "ask_level", "message": "Press Save.", "proposed_level": level_id},
    )
    assert (pd.build_level, pd.intake_proposal) == (None, {"build_level": level_id})

    # 3. Only the user's typed Save saves it.
    assert runner.save_level(pd, frozen=False).ok is True
    assert (pd.build_level, pd.level_turn_mark) == (level_id, 2)

    # 4. The level's questions, up to its count.
    answers = []
    for n, q in enumerate(questions):
        said = "ok, ask me" if n == 0 else f"answer {n}: about {questions[n - 1]['id']}"
        if n:
            answers.append((questions[n - 1]["id"], len(pd.user_turns)))
        outcome, _ = _say(state, model, said, {"action": "ask", "message": q["text"], "question_ids": [q["id"]]})
        assert outcome.asked == [q["id"]]
        assert q["text"] in model.seen[-1][0]["content"]
    assert pd.level_questions_asked == [q["id"] for q in questions]

    # 5. One question past the count is refused by code; the model, told why, drafts.
    last = f"answer {len(questions)}: about {questions[-1]['id']}"
    answers.append((questions[-1]["id"], len(pd.user_turns)))
    cited = [{"question_id": qid, "turn_index": t} for qid, t in answers]
    draft = {"action": "draft", "message": "Drafting.", "answered": cited,
             "features": ["room bookings"], "out_of_scope": ["payroll"], "brief": "A room booking desk."}
    outcome, _ = _say(
        state, model, last,
        {"action": "ask", "message": "One more?", "question_ids": [questions[0]["id"]]},
        draft,
    )
    refused = model.seen[-1][-1]["content"]
    assert refused.startswith("REFUSED: ") and f"All {len(questions)} questions" in refused
    assert outcome.kind is runner.OutcomeKind.BRIEF

    # 6. chat_brief.v1: the saved level, the answers and every turn since Save, verbatim.
    brief = outcome.chat_brief
    turns = pd.user_turns
    assert brief["schema"] == "chat_brief.v1" and brief["level"] == level_id
    assert brief["answers"] == [{"question_id": q, "turn_index": t, "text": turns[t]} for q, t in answers]
    assert brief["user_turns"] == [{"turn_index": i, "text": turns[i]} for i in range(2, len(turns))]
    assert (brief["features"], brief["out_of_scope"]) == (["room bookings"], ["payroll"])

    # 7. The Architect's order is at the saved level and carries the user's words.
    order = outcome.draft
    assert order.level == level_id
    assert order.capabilities[0].requirements == [turns[2]]


@pytest.mark.parametrize("level_id", levels.level_ids()[:2])
def test_a_draft_citing_a_turn_that_does_not_exist_is_refused_once_with_the_reason(level_id):
    state = SimpleNamespace(
        product_design=ProductDesignState(build_level=level_id, level_turn_mark=0),
        chat_history=[], chunks=[], source_files=[],
    )
    model = _ChatModel()
    qid = levels.questions_for(level_id)[0]["id"]
    bad = {"action": "draft", "answered": [{"question_id": qid, "turn_index": 9}], "brief": "x"}
    good = {"action": "draft", "answered": [{"question_id": qid, "turn_index": 0}], "brief": "x"}
    outcome, orders = _say(state, model, "a room booking desk, build it", bad, good)
    assert "turn 9 is not a user turn said at this level" in model.seen[1][-1]["content"]
    assert outcome.chat_brief["answers"] == [
        {"question_id": qid, "turn_index": 0, "text": "a room booking desk, build it"}
    ]
    assert len(orders) == 1

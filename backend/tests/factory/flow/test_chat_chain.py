"""Step 1 proven as a chain: a fresh session, the level question, the level the
model names in chat (stored directly — no separate Save), the level's own
questions answered, the chat brief, and step 2's Architect accepting that brief.

The chat model is a test double that reads ONLY what the chat sends it: the
level list and the questions come from the kernel it is given, the turn
numbers from the numbered USER TURNS. The Architect is the recorded callable
of tests/factory/flow/test_architect_draft.py's kind. No model is called.
"""

from __future__ import annotations

import re

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.chat as chat
import app.factory.flow.chat_session as cs
import app.factory.flow.levels as levels
from app.core import llm_config
from app.factory.flow.architect_order import ArchitectOrder

LEVELS = levels.level_ids()


class _Interviewer:
    """Reads the kernel and the numbered turns; asks, proposes and drafts."""

    def __init__(self):
        self.asked = []  # question ids, in the order asked
        self.cited = []  # (question id, turn index) of each answer

    def __call__(self, messages):
        system, user = messages[0]["content"], messages[1]["content"]
        said = user.rsplit("USER MESSAGE:\n", 1)[1]
        if "No build level is saved" in system:
            ids = re.findall(r"^- ([a-z_]+): ", system, flags=re.M)
            named = [lid for lid in ids if lid in said.split()]
            question = re.search(r'ask this and nothing else: "([^"]+)"', system).group(1)
            return {"action": "reply" if named else "ask_user", "message": question, "level": named[0] if named else ""}
        questions = re.findall(r"^- \[([a-z_]+)\] (.+)$", system, flags=re.M)
        turns = [int(n) for n in re.findall(r"^\[(\d+)\] ", user, flags=re.M)]
        if self.asked:
            self.cited.append((self.asked[-1], turns[-1]))
        if len(self.asked) < len(questions):
            qid, text = questions[len(self.asked)]
            self.asked.append(qid)
            return {"action": "ask_user", "message": text}
        return {
            "action": "draft_platform",
            "message": "Drafting your brief.",
            "answered": [{"question_id": q, "turn_index": i} for q, i in self.cited],
            "features": [self.cited[0][1]],
            "out_of_scope": [],
        }


class _Architect:
    def __init__(self, reply):
        self.reply = reply
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.reply


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(
        llm_config, "get_llm_config", lambda: {"provider": "deepseek", "api_key": "k", "base_url": "https://x"}
    )


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_fresh_session_runs_to_a_brief_the_architect_accepts(configured, level_id):
    session = cs.ChatSession()
    model = _Interviewer()

    first = chat.chat_turn(session, "I run a yard and need software for it", model)
    assert (first.kind, first.message) == (chat.ReplyKind.ask, levels.level_question())
    assert session.level is None and session.questions_asked == 0

    questions = levels.questions_for(level_id)
    named = chat.chat_turn(session, f"the {level_id} level please", model)
    # the level named in chat is stored directly (owner ruling): no Save control,
    # and the same turn is decided at that level, so its first question comes back
    assert (named.kind, session.level, session.proposed_level) == (chat.ReplyKind.ask, level_id, None)
    assert chat.Control.confirm_level not in named.controls
    assert (session.level, session.level_start) == (level_id, 2)

    answers = [f"answer {n} for {q['id']}, in my own words" for n, q in enumerate(questions)]
    reply = named
    for n, answer in enumerate(answers):
        assert (reply.kind, reply.message) == (chat.ReplyKind.ask, questions[n]["text"])
        reply = chat.chat_turn(session, answer, model)
    assert session.questions_asked == len(questions)

    assert reply.kind is chat.ReplyKind.brief
    brief = reply.chat_brief
    assert brief is session.chat_brief and brief["schema"] == "chat_brief.v1"
    assert brief["level"] == level_id
    assert [(a["question_id"], a["text"]) for a in brief["answers"]] == [
        (q["id"], a) for q, a in zip(questions, answers)
    ]
    assert brief["features"] == [{"turn_index": 2, "text": answers[0]}]
    lines = architect_draft.user_lines(brief)
    assert lines == answers

    draft = {
        "level": level_id,
        "product_name": "Yard",
        "summary": "s",
        "capabilities": [
            {"id": f"cap_{q['id']}", "description": "d", "origin": "user", "requirement_refs": [n + 1], "blocks": []}
            for n, q in enumerate(questions[: levels.max_capabilities(level_id)])
        ],
    }
    architect = _Architect(draft)
    order = architect_draft.draft_order(brief, level_id, [], architect)
    assert isinstance(order, ArchitectOrder) and order.level == level_id
    assert [c.requirements for c in order.capabilities] == [[a] for a in answers]
    assert order.unassigned_requirements == []
    assert f"1. {answers[0]}" in architect.seen[0][1]["content"]
    assert "I run a yard" not in architect.seen[0][1]["content"]

"""The chat counts its level's questions, not how often it asked.

In a real talk a question was asked twice, because its first answer was not whole. That used
up the last one: the model's next right question was refused, and nobody was told that it
stayed open. Two unlike talks, at the two levels that have a number of questions: a caterer
and a tool library.
"""

from __future__ import annotations

import pytest

from app.core import llm_config
from app.factory.flow import architect_draft, chat, chat_session as cs, levels

TALKS = [("pilot", "We cater weddings in Dublin; call it Tablework"), ("prototype", "A tool library for our street, Borrowbox")]


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: {"provider": "deepseek", "api_key": "k", "base_url": "https://x"})


def _ids(level_id):
    return [q["id"] for q in levels.questions_for(level_id)]


def _talk(level_id, first):
    session = cs.ChatSession()
    cs.set_level(session, level_id)
    session.first = first
    return session


def _ask(session, question_id, user="and so on"):
    text = next((q["text"] for q in levels.questions_for(session.level) if q["id"] == question_id), "And then?")
    asked = {"action": "ask_user", "message": text, **({} if question_id is None else {"question_id": question_id})}
    return chat.chat_turn(session, user, lambda messages: asked)


@pytest.mark.parametrize("level_id, first", TALKS)
def test_a_question_asked_twice_is_one_and_the_last_one_is_still_asked(level_id, first):
    session, ids = _talk(level_id, first), _ids(level_id)
    for question_id in [ids[0], ids[0], *ids[1:-1], ids[0]]:
        assert _ask(session, question_id, first).kind is chat.ReplyKind.ask
    assert session.questions_asked == len(ids) - 1 and session.asked_ids == ids[:-1]
    assert f"Questions asked at this level: {len(ids) - 1} of {len(ids)}." in cs.session_facts(session)
    assert f"Questions of this level you have asked: {', '.join(ids[:-1])}." in cs.session_facts(session)
    last = _ask(session, ids[-1])
    assert last.kind is chat.ReplyKind.ask and last.message == levels.questions_for(level_id)[-1]["text"]
    assert f"all {len(ids)} questions" in chat.decision_refusal(session, chat.Decision(chat.Action.ask_user, message="?", question_id=ids[0]))


@pytest.mark.parametrize("level_id, first", TALKS)
@pytest.mark.parametrize("named", [None, "", "a_question_of_no_level"])
def test_a_question_nobody_can_name_is_counted_and_never_shuts_out_one_that_is_still_to_ask(level_id, first, named):
    session, ids = _talk(level_id, first), _ids(level_id)
    for _ in ids:
        assert _ask(session, named, first).kind is chat.ReplyKind.ask
    assert session.questions_asked == len(ids) and session.asked_ids == []
    assert "Questions of this level you have asked: none." in cs.session_facts(session)
    refused = lambda q: chat.decision_refusal(session, chat.Decision(chat.Action.ask_user, message="?", question_id=q or ""))
    assert f"all {len(ids)} questions" in refused(named) and refused(ids[-1]) is None


@pytest.mark.parametrize("level_id, other", [("pilot", "prototype"), ("prototype", "pilot")])
def test_another_level_begins_again_and_no_level_counts_nothing(level_id, other):
    session, ids = _talk(level_id, "x"), _ids(level_id)
    _ask(session, ids[0])
    cs.set_level(session, other)
    assert (session.questions_asked, session.asked_ids) == (0, [])
    bare = cs.ChatSession()
    cs.count_question(bare, ids[0])
    assert (bare.questions_asked, bare.asked_ids) == (0, []) and not cs.is_a_new_question(bare, ids[0])


def _draft(session, answered, message):
    said = {"action": "draft_platform", "message": message, "answered": [{"question_id": q, "turn_index": 0} for q in answered], "features": [0]}
    return chat.chat_turn(session, session.first, lambda messages: said)


@pytest.mark.parametrize("level_id, first", TALKS)
def test_what_is_still_open_is_said_to_the_user_and_stands_in_the_brief(level_id, first):
    session, questions = _talk(level_id, first), levels.questions_for(level_id)
    reply = _draft(session, [questions[0]["id"]], f"Here is your brief. {questions[1]['text']}")
    assert reply.kind is chat.ReplyKind.brief
    brief = reply.chat_brief
    assert brief["open"] == questions[1:]
    # What the model said itself is not said again.
    assert reply.message == f"Here is your brief. {questions[1]['text']}" + f"\n\n{chat.STILL_OPEN} " + " ".join(q["text"] for q in questions[2:])
    sent = architect_draft.draft_messages(brief, level_id, [])[1]["content"]
    users, rest = sent.split("BRIEF (the whole chat, both sides):")
    assert chat.OPEN_HEADER in rest and all(f"- {q['text']}" in rest.split(chat.OPEN_HEADER)[1] for q in questions[1:])
    assert questions[0]["text"] not in rest.split(chat.OPEN_HEADER)[1] and chat.OPEN_HEADER not in users  # no line of it is the user's


@pytest.mark.parametrize("level_id, first", TALKS)
def test_with_every_answer_there_nothing_is_added(level_id, first):
    session = _talk(level_id, first)
    reply = _draft(session, _ids(level_id), "Here is your brief.")
    assert reply.message == "Here is your brief." and reply.chat_brief["open"] == [] and chat.OPEN_HEADER not in reply.chat_brief["text"]


@pytest.mark.parametrize("first", ["We run forty hotels", "We press olives"])
def test_a_level_taught_how_to_ask_says_it_in_the_models_words_and_keeps_it_in_the_brief(first):
    session = _talk("production", first)
    reply = _draft(session, _ids("production")[:3], "Here is your brief; the uptime is still open.")
    assert reply.message == "Here is your brief; the uptime is still open."
    assert [q["id"] for q in reply.chat_brief["open"]] == _ids("production")[3:] and chat.OPEN_HEADER in reply.chat_brief["text"]
    assert "Questions of this level you have asked" not in cs.session_facts(session)


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_the_model_is_told_to_name_the_question(level_id):
    assert '"question_id": "<with ask_user: the id of the level\'s question you ask, the same id when you ask it again' in chat.render_kernel(level_id)

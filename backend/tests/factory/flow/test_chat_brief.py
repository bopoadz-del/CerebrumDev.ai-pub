"""app.factory.flow.chat_brief: the model cites, code attaches the user's own
words, and everything the user said rides along."""

from __future__ import annotations

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.chat_brief as cb
import app.factory.flow.levels as levels

LEVELS = levels.level_ids()


def _turns(level_id: str, before: int):
    """``before`` turns said before the level, then one answer per question."""
    early = [f"said before the level {i}" for i in range(before)]
    answers = [f"my answer to {q['id']}" for q in levels.questions_for(level_id)]
    return early + answers


@pytest.mark.parametrize("level_id,before", [(LEVELS[0], 0), (LEVELS[1], 2), (LEVELS[2], 1)])
def test_the_brief_attaches_the_users_words_to_each_cited_question(level_id, before):
    turns = _turns(level_id, before)
    questions = levels.questions_for(level_id)
    cites = [cb.Citation(q["id"], before + n) for n, q in enumerate(questions)]
    brief = cb.build_chat_brief(level_id, turns, cites, [before], [len(turns) - 1], "User: the whole chat")
    assert brief["schema"] == "chat_brief.v1" and brief["level"] == level_id
    assert [a["text"] for a in brief["answers"]] == turns[before:]
    assert [a["question_id"] for a in brief["answers"]] == [q["id"] for q in questions]
    assert brief["user_turns"] == [{"turn_index": i, "text": turns[i]} for i in range(len(turns))]
    assert brief["features"] == [{"turn_index": before, "text": turns[before]}]
    assert brief["out_of_scope"] == [{"turn_index": len(turns) - 1, "text": turns[-1]}]
    assert brief["text"] == "User: the whole chat"
    assert architect_draft.user_lines(brief) == turns


@pytest.mark.parametrize("level_id,index", [(LEVELS[0], -1), (LEVELS[1], 99), (LEVELS[0], 9)])
def test_a_turn_the_user_did_not_say_is_refused(level_id, index):
    turns = _turns(level_id, 2)
    qid = levels.questions_for(level_id)[0]["id"]
    with pytest.raises(cb.ChatBriefError, match=f"user turn {index}"):
        cb.build_chat_brief(level_id, turns, [cb.Citation(qid, index)], [], [])


@pytest.mark.parametrize("field", ["features", "out_of_scope"])
def test_what_was_said_before_or_with_the_level_can_be_cited(field):
    turns = _turns(LEVELS[1], 1)
    cited = {"features": [], "out_of_scope": [], field: [0]}
    brief = cb.build_chat_brief(LEVELS[1], turns, [], cited["features"], cited["out_of_scope"])
    assert brief[field] == [{"turn_index": 0, "text": turns[0]}]


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_question_of_a_higher_level_is_refused(level_id):
    higher = LEVELS[LEVELS.index(level_id) + 1]
    own = {q["id"] for q in levels.questions_for(level_id)}
    foreign = next(q["id"] for q in levels.questions_for(higher) if q["id"] not in own)
    turns = _turns(level_id, 0)
    with pytest.raises(cb.ChatBriefError, match=foreign):
        cb.build_chat_brief(level_id, turns, [cb.Citation(foreign, 0)], [], [])


@pytest.mark.parametrize("level_id", LEVELS[1:])
def test_a_question_cited_twice_is_refused(level_id):
    qid = levels.questions_for(level_id)[0]["id"]
    turns = _turns(level_id, 0)
    with pytest.raises(cb.ChatBriefError, match="cited twice"):
        cb.build_chat_brief(level_id, turns, [cb.Citation(qid, 0), cb.Citation(qid, 1)], [], [])


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_brief_with_nothing_cited_still_carries_every_turn(level_id):
    turns = ["before", "after one", "after two"]
    brief = cb.build_chat_brief(level_id, turns, [], [], [])
    assert (brief["answers"], brief["features"], brief["text"]) == ([], [], "")
    assert architect_draft.user_lines(brief) == turns

"""app.factory.flow.chat_brief: the model cites, code attaches the user's own
words, and only the turns said at the saved level count."""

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
    brief = cb.build_chat_brief(level_id, turns, before, cites, [before], [len(turns) - 1])
    assert brief["schema"] == "chat_brief.v1" and brief["level"] == level_id
    assert [a["text"] for a in brief["answers"]] == turns[before:]
    assert [a["question_id"] for a in brief["answers"]] == [q["id"] for q in questions]
    assert brief["user_turns"] == [{"turn_index": i, "text": turns[i]} for i in range(before, len(turns))]
    assert brief["features"] == [{"turn_index": before, "text": turns[before]}]
    assert brief["out_of_scope"] == [{"turn_index": len(turns) - 1, "text": turns[-1]}]
    assert brief["text"].splitlines() == [line for q, a in zip(questions, turns[before:]) for line in (q["text"], a)]
    assert architect_draft.user_lines(brief) == turns[before:]


@pytest.mark.parametrize("level_id,index", [(LEVELS[0], 0), (LEVELS[1], 1), (LEVELS[0], 9)])
def test_a_turn_outside_the_levels_turns_is_refused(level_id, index):
    turns = _turns(level_id, 2)
    qid = levels.questions_for(level_id)[0]["id"]
    with pytest.raises(cb.ChatBriefError, match=f"user turn {index}"):
        cb.build_chat_brief(level_id, turns, 2, [cb.Citation(qid, index)], [], [])


@pytest.mark.parametrize("field", ["features", "out_of_scope"])
def test_a_feature_or_out_of_scope_turn_said_before_the_level_is_refused(field):
    turns = _turns(LEVELS[1], 1)
    cited = {"features": [], "out_of_scope": [], field: [0]}
    with pytest.raises(cb.ChatBriefError, match="user turn 0"):
        cb.build_chat_brief(LEVELS[1], turns, 1, [], cited["features"], cited["out_of_scope"])


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_question_of_a_higher_level_is_refused(level_id):
    higher = LEVELS[LEVELS.index(level_id) + 1]
    own = {q["id"] for q in levels.questions_for(level_id)}
    foreign = next(q["id"] for q in levels.questions_for(higher) if q["id"] not in own)
    turns = _turns(level_id, 0)
    with pytest.raises(cb.ChatBriefError, match=foreign):
        cb.build_chat_brief(level_id, turns, 0, [cb.Citation(foreign, 0)], [], [])


@pytest.mark.parametrize("level_id", LEVELS[1:])
def test_a_question_cited_twice_is_refused(level_id):
    qid = levels.questions_for(level_id)[0]["id"]
    turns = _turns(level_id, 0)
    with pytest.raises(cb.ChatBriefError, match="cited twice"):
        cb.build_chat_brief(level_id, turns, 0, [cb.Citation(qid, 0), cb.Citation(qid, 1)], [], [])


@pytest.mark.parametrize("start", [-1, 99])
def test_a_level_start_outside_the_turns_is_refused(start):
    with pytest.raises(cb.ChatBriefError, match="level start"):
        cb.build_chat_brief(LEVELS[0], ["a", "b"], start, [], [], [])


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_brief_with_nothing_cited_still_carries_every_turn_at_the_level(level_id):
    turns = ["before", "after one", "after two"]
    brief = cb.build_chat_brief(level_id, turns, 1, [], [], [])
    assert (brief["answers"], brief["features"], brief["text"]) == ([], [], "")
    assert architect_draft.user_lines(brief) == ["after one", "after two"]

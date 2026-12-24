"""app.factory.flow.chat_session: the level is stored only by the user's typed
actions, the facts are typed, and the conversation is kept inside its budget
newest-first. No level name is written here: levels come from the data."""

from __future__ import annotations

import pytest

import app.factory.flow.chat_session as cs
import app.factory.flow.levels as levels
from app.factory.flow.architect_order import ArchitectOrder

LEVELS = levels.level_ids()
UPLOADS = [lid for lid in LEVELS if levels.chat_uploads(lid)]
NO_UPLOADS = [lid for lid in LEVELS if not levels.chat_uploads(lid)]


def _session(*user_lines: str) -> cs.ChatSession:
    session = cs.ChatSession()
    for line in user_lines:
        cs.record_turn(session, cs.Role.user, line)
        cs.record_turn(session, cs.Role.floor, f"heard: {line}")
    return session


def _order(level_id: str) -> ArchitectOrder:
    return ArchitectOrder(level=level_id, product_name="P", capabilities=[])


@pytest.mark.parametrize("lines", [("one", "two"), ("only",), ()])
def test_user_texts_are_the_users_turns_in_order(lines):
    session = _session(*lines)
    assert cs.user_texts(session) == list(lines)
    assert len(session.conversation) == 2 * len(lines)


@pytest.mark.parametrize("text,stored", [("  ", False), ("", False), ("a line", True), (" kept as said ", True)])
def test_a_blank_turn_is_not_stored(text, stored):
    session = cs.ChatSession()
    assert cs.record_turn(session, cs.Role.user, text) is stored
    assert cs.user_texts(session) == ([text] if stored else [])


@pytest.mark.parametrize("level_id", LEVELS)
def test_saving_a_level_starts_its_questions_afresh_and_keeps_what_was_said(level_id):
    session = _session("before one", "before two")
    session.proposed_level = level_id
    session.questions_asked = 2
    session.chat_brief = {"stale": True}
    assert cs.set_level(session, level_id) is session
    assert (session.level, session.proposed_level) == (level_id, None)
    assert (cs.user_texts(session), session.questions_asked, session.chat_brief) == (["before one", "before two"], 0, None)


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_saving_the_saved_level_again_keeps_its_progress(level_id):
    session = _session("x")
    cs.set_level(session, level_id)
    cs.record_turn(session, cs.Role.user, "an answer")
    session.questions_asked = 1
    session.proposed_level = level_id
    assert cs.set_level(session, level_id) is session
    assert (session.questions_asked, session.proposed_level) == (1, None)


@pytest.mark.parametrize("first,second", [(LEVELS[0], LEVELS[1]), (LEVELS[2], LEVELS[0])])
def test_the_level_is_frozen_once_the_blueprint_is_approved(first, second):
    session = _session("x")
    cs.set_level(session, first)
    session.blueprint = _order(first)
    session.blueprint_approved = True
    with pytest.raises(cs.LevelActionRefused) as err:
        cs.set_level(session, second)
    assert err.value.kind == cs.LEVEL_FROZEN
    assert session.level == first


@pytest.mark.parametrize("bad", ["light", "", "PILOT-ish"])
def test_a_level_outside_the_data_is_refused(bad):
    session = _session()
    with pytest.raises(cs.LevelActionRefused) as err:
        cs.set_level(session, bad)
    assert err.value.kind == cs.UNKNOWN_LEVEL
    assert session.level is None


@pytest.mark.parametrize("level_id", LEVELS[1:])
def test_confirm_stores_the_proposed_level(level_id):
    session = _session("x")
    session.proposed_level = level_id
    assert cs.confirm_level(session) is session
    assert (session.level, session.proposed_level) == (level_id, None)


@pytest.mark.parametrize("saved", [None, LEVELS[0]])
def test_confirm_with_nothing_proposed_is_refused(saved):
    session = _session()
    session.level = saved
    with pytest.raises(cs.LevelActionRefused) as err:
        cs.confirm_level(session)
    assert err.value.kind == cs.NO_PROPOSED_LEVEL
    assert session.level == saved


@pytest.mark.parametrize("level_id", [None, *LEVELS])
def test_the_question_limit_is_the_levels_own_list_length(level_id):
    session = cs.ChatSession(level=level_id)
    expected = 0 if level_id is None else None if levels.asking_for(level_id) else len(levels.questions_for(level_id))
    assert cs.question_limit(session) == expected


@pytest.mark.parametrize(
    "level_id,digest",
    [(None, "manual says X"), *[(lid, "price list Y") for lid in NO_UPLOADS], *[(lid, "procedure Z") for lid in UPLOADS]],
)
def test_the_uploads_digest_reaches_the_chat_only_when_the_level_allows_uploads(level_id, digest):
    session = cs.ChatSession(level=level_id, uploaded_digest=digest)
    allowed = level_id is not None and levels.chat_uploads(level_id)
    assert cs.uploads_digest(session) == (digest if allowed else "")


@pytest.mark.parametrize(
    "level_id,approved,build",
    [(None, False, cs.BuildState.none), (LEVELS[1], False, cs.BuildState.running), (LEVELS[2], True, cs.BuildState.failed)],
)
def test_session_facts_are_short_and_typed(level_id, approved, build):
    session = cs.ChatSession(level=level_id, build=build, questions_asked=1)
    session.blueprint = _order(level_id or LEVELS[0]) if level_id else None
    session.blueprint_approved = approved
    facts = cs.session_facts(session).splitlines()
    assert facts[0] == f"Build level saved: {level_id or 'none'}."
    limit = cs.question_limit(session)
    assert facts[2] == ("Questions asked at this level: 1." if limit is None else f"Questions asked at this level: 1 of {limit}.")
    assert facts[3] == f"Blueprint pending: {'yes' if level_id and not approved else 'no'}."
    assert facts[4] == f"Blueprint approved (level and brief frozen): {'yes' if approved else 'no'}."
    assert facts[5] == f"Build: {build.value}."
    assert cs.blueprint_pending(session) is bool(level_id and not approved)
    assert cs.frozen(session) is approved


@pytest.mark.parametrize("count,budget,kept", [(5, 10_000, 5), (6, 30, 2), (4, 15, 1)])
def test_the_conversation_is_kept_newest_first_inside_its_budget(count, budget, kept):
    turns = [cs.Turn(cs.Role.user if i % 2 == 0 else cs.Role.floor, f"turn{i}") for i in range(count)]
    text = cs.render_conversation(turns, budget=budget, tail=4)
    lines = text.splitlines()
    shown = lines[1:] if count > kept else lines
    assert [line.split(": ")[1] for line in shown] == [f"turn{i}" for i in range(count - kept, count)]
    assert shown[-1].startswith("User: " if (count - 1) % 2 == 0 else "Floor: ")
    notice = f"[{count - kept} earlier turns dropped — ask rather than assume]"
    assert (lines[0] == notice) == (count > kept)


@pytest.mark.parametrize("size,budget,tail", [(500, 100, 20), (1_000, 300, 500)])
def test_one_turn_over_the_budget_keeps_its_start_and_end(size, budget, tail):
    text = "S" * 10 + "m" * (size - 20) + "E" * 10
    turns = [cs.Turn(cs.Role.user, "older"), cs.Turn(cs.Role.user, text)]
    rendered = cs.render_conversation(turns, budget=budget, tail=tail)
    lines = rendered.splitlines()
    assert lines[0] == "[1 earlier turns dropped — ask rather than assume]"
    assert lines[1].startswith("User: SSSSSSSSSS")
    assert lines[-1].endswith("EEEEEEEEEE")
    keep_tail = min(tail, budget // 2)
    cut = len("User: " + text) - (budget - keep_tail) - keep_tail
    assert f"[... {cut} characters cut from the middle of this turn" in rendered
    assert cs.head_and_tail("User: " + text, budget, tail).endswith("E" * 10)


@pytest.mark.parametrize("said,before", [
    ([("user", "a"), ("floor", "q1"), ("user", "b")], ["", "q1"]),
    ([("floor", "hello"), ("user", "a"), ("user", "b"), ("floor", "q1"), ("floor", "q2"), ("user", "c")], ["hello", "", "q2"]),
    ([], []),
])
def test_what_the_chat_said_before_each_turn_of_the_user(said, before):
    assert cs.asked_before(cs.ChatSession(conversation=[cs.Turn(cs.Role.floor, "a\r\nb"), cs.Turn(cs.Role.user, "c")])) == ["a\nb"]
    session = cs.ChatSession()
    for who, text in said:
        cs.record_turn(session, cs.Role.user if who == "user" else next(r for r in cs.Role if r is not cs.Role.user), text)
    assert cs.asked_before(session) == before

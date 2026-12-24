"""app.factory.flow.chat: the kernel is rendered from the level data, the
model's answer is a typed decision that code only checks, a refused decision
goes back to the model once, and the model never stores a level or starts a
build. No model is called: the chat model is a scripted callable."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.chat as chat
import app.factory.flow.chat_session as cs
import app.factory.flow.levels as levels
from app.core import llm_config
from app.core.model_ladder import (
    PAYMENT_REFUSED,
    RATE_LIMITED,
    ModelUnavailable,
    floor_unavailable_reason,
)
from app.factory.flow.architect_order import ArchitectOrder, OrderCapability, Origin

LEVELS = levels.level_ids()
CONFIGURED = {"provider": "deepseek", "api_key": "k", "base_url": "https://x", "model": "m"}


class _Model:
    """A scripted chat model: returns its replies in order, records what it saw."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: dict(CONFIGURED))


def _said(action, **fields):
    return {"action": action, **fields}


def _session(level_id=None, *lines):
    session = cs.ChatSession()
    if level_id:
        cs.set_level(session, level_id)
    for line in lines:
        cs.record_turn(session, cs.Role.user, line)
    return session


def _order(level_id, count):
    caps = [OrderCapability(id=f"c{i}", description="d", origin=Origin.user) for i in range(count)]
    return ArchitectOrder(level=level_id, product_name="Old name", capabilities=caps)


def _with_blueprint(level_id, count=2, *lines):
    session = _session(level_id, *lines)
    session.blueprint = _order(level_id, count)
    return session


def _with_brief(level_id, *lines):
    session = _session(level_id, *lines)
    session.chat_brief = {"schema": "chat_brief.v1", "level": level_id}
    return session


# ---- the kernel ------------------------------------------------------------


@pytest.mark.parametrize("proposed", [None, LEVELS[1], LEVELS[2]])
def test_with_no_level_the_kernel_asks_the_level_question_only(proposed):
    kernel = chat.render_kernel(None, proposed)
    assert kernel.startswith("GOLDEN RULES")
    for n, rule in enumerate(levels.golden_rules(), 1):
        assert f"{n}. {rule}" in kernel
    assert f'"{levels.level_question()}"' in kernel
    for item in levels.load_levels():
        assert f"- {item['id']}: {item['goal']}" in kernel
        assert not any(q["text"] in kernel for q in item["questions"])
    assert "the Factory stores it for the session directly" in kernel
    assert "waits for the user's Save" not in kernel


@pytest.mark.parametrize("level_id", LEVELS)
def test_with_a_level_the_kernel_carries_its_specs_outside_list_and_own_questions(level_id):
    kernel = chat.render_kernel(level_id)
    assert kernel.startswith("GOLDEN RULES")
    assert levels.specs_text(level_id) in kernel
    for item in levels.not_at_this_level(level_id):
        assert f"- {item}\n" in kernel
    own = levels.questions_for(level_id)
    assert (f"Ask ONLY these {len(own)} questions" in kernel) is (levels.asking_for(level_id) is None)
    for q in own:
        assert f"- [{q['id']}] {q['text']}" in kernel
    own_texts = {q["text"] for q in own}
    higher = [lid for lid in LEVELS[LEVELS.index(level_id) + 1 :]]
    for lid in higher:
        for q in levels.questions_for(lid):
            assert (q["text"] in kernel) == (q["text"] in own_texts)
    assert levels.level_question() not in kernel


@pytest.mark.parametrize("level_id,before", [(LEVELS[0], 1), (LEVELS[1], 2)])
def test_messages_number_every_turn_from_the_first(level_id, before):
    session = _session(None, *[f"early {i}" for i in range(before)])
    cs.set_level(session, level_id)
    cs.record_turn(session, cs.Role.user, "first answer")
    system, user = (m["content"] for m in chat.chat_messages(session, "first answer"))
    assert system == chat.render_kernel(level_id)
    assert f"[{before}] first answer" in user
    assert all(f"[{i}] early {i}" in user for i in range(before))
    assert user.endswith("USER MESSAGE:\nfirst answer")
    assert "CONVERSATION SO FAR:\nUser: early 0" in user


@pytest.mark.parametrize("lines", [("hello",), ("hello", "a pilot please")])
def test_with_no_level_no_turn_is_numbered_for_citation(lines):
    session = _session(None, *lines)
    user = chat.chat_messages(session, lines[-1])[1]["content"]
    assert "USER TURNS" not in user
    assert ("(this is the first message)" in user) == (len(lines) == 1)


@pytest.mark.parametrize("level_id", [None, *LEVELS])
def test_the_chat_is_not_offered_a_change_it_cannot_make(level_id):
    """The kernel offered refine_blueprint and nothing ever sets the blueprint it
    needs, so every such answer was refused. A change is another draft."""
    kernel = chat.render_kernel(level_id)
    assert "refine" not in kernel and "add_capability" not in kernel
    assert "answer with draft_platform again" in kernel


@pytest.mark.parametrize("first,second", [([1], [1, 2]), ([1, 2], [2])])
def test_a_change_after_the_draft_is_a_new_draft(first, second):
    session = _session(LEVELS[1], "keep a list", "and print it")
    for cited in (first, second):
        decision = chat.Decision(chat.Action.draft_platform, message="ok", features=[n - 1 for n in cited])
        assert chat.decision_refusals(session, decision) == []
        chat.apply_decision(session, "x", decision)
    said = ["keep a list", "and print it"]
    assert [f["text"] for f in session.chat_brief["features"]] == [said[n - 1] for n in second]


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_uploads_digest_is_shown_only_at_a_level_that_allows_uploads(level_id):
    session = _session(level_id, "what does my manual say?")
    session.uploaded_digest = "DIGEST: torque 40Nm"
    user = chat.chat_messages(session, "what does my manual say?")[1]["content"]
    assert ("DIGEST: torque 40Nm" in user) == levels.chat_uploads(level_id)


# ---- the decision ------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,action",
    [
        (json.dumps(_said("reply", message="hi")), chat.Action.reply),
        (_said("ask_user", message="q?", level=LEVELS[1]), chat.Action.ask_user),
        (_said("start_coder"), chat.Action.start_coder),
    ],
)
def test_an_answer_becomes_a_typed_decision(raw, action):
    decision = chat.decision_of(raw)
    assert decision.action is action
    assert (decision.answered, decision.features, decision.refine) == ([], [], chat.Refine())


@pytest.mark.parametrize("raw", [[1, 2], "not json", 7, "[1]"])
def test_an_answer_that_is_not_an_object_is_a_model_error(raw):
    with pytest.raises(chat.ChatModelError):
        chat.decision_of(raw)


@pytest.mark.parametrize("raw", [{}, {"action": ""}, {"action": "  ", "message": "x"}])
def test_an_answer_with_no_action_is_a_soft_miss(raw):
    with pytest.raises(chat.ChatSoftMiss):
        chat.decision_of(raw)


@pytest.mark.parametrize(
    "raw,reason",
    [
        ({"action": "build_it_now"}, "not an action"),
        ({"action": "reply", "message": 3}, '"message" must be a string'),
        ({"action": "reply", "level": "light"}, "not a build level"),
        ({"action": "draft_platform", "answered": {"q": 1}}, '"answered" must be a list'),
        ({"action": "draft_platform", "answered": [{"question_id": "q", "turn_index": "1"}]}, "each \"answered\" row"),
        ({"action": "draft_platform", "answered": ["q"]}, "each \"answered\" row"),
        ({"action": "draft_platform", "features": [True]}, '"features" must be a list'),
        ({"action": "draft_platform", "out_of_scope": "2"}, '"out_of_scope" must be a list'),
        ({"action": "refine_blueprint", "refine": "add x"}, '"refine" must be an object'),
    ],
)
def test_an_object_of_the_wrong_shape_is_invalid_with_the_reason(raw, reason):
    with pytest.raises(chat.DecisionInvalid, match=reason):
        chat.decision_of(raw)


@pytest.mark.parametrize(
    "raw",
    [
        {"action": "draft_platform", "answered": [{"question_id": "q", "turn_index": 2}], "features": [2], "out_of_scope": [3]},
        {"action": "refine_blueprint", "refine": {"op": "rename", "value": " New "}},
    ],
)
def test_cited_fields_are_read_as_typed_values(raw):
    decision = chat.decision_of(raw)
    assert decision.answered == [chat.Citation(r["question_id"], r["turn_index"]) for r in raw.get("answered", [])]
    assert decision.features == raw.get("features", [])
    assert decision.out_of_scope == raw.get("out_of_scope", [])
    assert decision.refine.value == raw.get("refine", {}).get("value", "").strip()


# ---- the checks --------------------------------------------------------------


@pytest.mark.parametrize("action", [chat.Action.reply, chat.Action.ask_user])
def test_a_reply_or_question_with_nothing_to_say_is_refused(action):
    reason = chat.decision_refusal(_session(LEVELS[0], "x"), chat.Decision(action))
    assert reason == f"{action.value} carries nothing in \"message\"."


SCRIPTED = [level_id for level_id in LEVELS if levels.asking_for(level_id) is None]
TAUGHT = [level_id for level_id in LEVELS if level_id not in SCRIPTED]


@pytest.mark.parametrize("level_id,taught", [("prototype", False), ("pilot", False), ("production", True)])
def test_only_production_is_taught_how_to_ask(level_id, taught):
    """The owner, 24 December: the teaching goes to production only, the script stays on prototype and pilot."""
    assert (level_id in TAUGHT) is taught and (level_id in SCRIPTED) is not taught


@pytest.mark.parametrize("level_id", SCRIPTED)
def test_a_scripted_level_asks_its_own_questions_word_for_word(level_id):
    said = chat.render_kernel(level_id)
    assert "word for word, one at a time" in said and "HOW TO ASK" not in said
    assert all(q["text"] in said for q in levels.questions_for(level_id))


@pytest.mark.parametrize("level_id", TAUGHT)
def test_a_taught_level_has_the_method_and_no_script_no_order_and_no_number(level_id):
    said, asking = chat.render_kernel(level_id), levels.asking_for(level_id)
    assert "word for word" not in said and "Ask ONLY" not in said
    assert asking["idea"] in said and all(step in said for step in asking["steps"])
    assert all(line in said for example in asking["examples"] for _, line in example["talk"])
    assert "carry nothing over from them" in said
    # what the build must know stays there as a guide, with the ids an answer is cited by
    assert all(f"[{q['id']}] {q['text']}" in said for q in levels.questions_for(level_id))
    session, most = _session(level_id, "x"), levels.max_capabilities(level_id)
    ask = lambda n: chat.decision_refusal(session, chat.Decision(chat.Action.ask_user, message="next?", features_so_far=n))
    for asked in (0, 15, 90):
        session.questions_asked = asked
        assert ask(3) is None
    # and it does not go on for ever: the user's word ends it, and so does a full level
    assert "when they say build, start, enough" in said and f"it holds {most} features" in said
    assert ask(most - 1) is None and f"reached the {most} features" in ask(most) and "draft" in ask(most + 3)
    # what was refused at the number stays refused, without a count and with a lower one
    assert "draft" in ask(None) and "draft" in ask(12)
    assert f"Features the talk has reached: {most} of {most}." in cs.session_facts(session)


@pytest.mark.parametrize("level_id", TAUGHT)
def test_a_model_that_never_counts_is_stopped_too(level_id):
    session, most = _session(level_id, "x"), levels.max_capabilities(level_id)
    ask = chat.Decision(chat.Action.ask_user, message="next?")
    assert [chat.decision_refusal(session, ask) is None for _ in range(most + 2)] == [True] * (most - 1) + [False] * 3


@pytest.mark.parametrize("level_id", TAUGHT)
def test_at_a_full_level_the_user_is_told_so_when_the_model_will_not_stop(configured, level_id):
    session = _session(level_id, "x")
    most = levels.max_capabilities(level_id)
    session.features_so_far = most
    reply = chat.chat_turn(session, "and another thing", lambda messages: {"action": "ask_user", "message": "what else?", "features_so_far": 3})
    assert reply.kind is chat.ReplyKind.refused and str(most) in reply.message and "build now" in reply.message


def test_another_level_begins_the_count_again():
    session = _session("production", "x")
    session.features_so_far = 40
    cs.set_level(session, "pilot")
    assert session.features_so_far is None


@pytest.mark.parametrize("level_id,most", [("prototype", 10), ("pilot", 20), ("production", 40)])
def test_how_many_features_a_level_holds(level_id, most):
    assert levels.max_capabilities(level_id) == most


@pytest.mark.parametrize("count,right", [(0, True), (40, True), (None, True), (-1, False), ("4", False), (True, False), (2.5, False)])
def test_the_count_of_features_is_a_whole_number(count, right):
    decision, faults = chat.read_decision({"action": "ask_user", "message": "m", "features_so_far": count})
    assert (faults == []) is right and decision.features_so_far == (count if right else None)


@pytest.mark.parametrize("level_id", TAUGHT)
def test_the_worked_talks_are_of_different_businesses_and_ask_from_the_last_answer(level_id):
    examples = levels.asking_for(level_id)["examples"]
    assert len({example["business"] for example in examples}) == len(examples) == 2
    for example in examples:
        assert [who for who, _ in example["talk"]] == ["User", "You"] * (len(example["talk"]) // 2)


@pytest.mark.parametrize("level_id", SCRIPTED)
def test_no_question_beyond_the_levels_own_count(level_id):
    session = _session(level_id, "x")
    ask = chat.Decision(chat.Action.ask_user, message="next?")
    limit = len(levels.questions_for(level_id))
    session.questions_asked = limit - 1
    assert chat.decision_refusal(session, ask) is None
    session.questions_asked = limit
    assert f"all {limit} questions" in chat.decision_refusal(session, ask)


@pytest.mark.parametrize(
    "build,pending", [(cs.BuildState.running, False), (cs.BuildState.finished, False), (cs.BuildState.none, True)]
)
def test_no_intake_question_once_a_blueprint_or_a_build_exists(build, pending):
    session = _with_blueprint(LEVELS[1]) if pending else _session(LEVELS[1], "x")
    session.build = build
    reason = chat.decision_refusal(session, chat.Decision(chat.Action.ask_user, message="q?"))
    assert reason == "a blueprint exists or a build exists: the intake questions are over."


@pytest.mark.parametrize("lines", [("make me an app",), ("a", "b")])
def test_no_draft_before_a_level_is_saved(lines):
    session = _session(None, *lines)
    reason = chat.decision_refusal(session, chat.Decision(chat.Action.draft_platform))
    assert f'"{levels.level_question()}"' in reason
    with pytest.raises(chat.ChatBriefError):
        chat.brief_of(session, chat.Decision(chat.Action.draft_platform))


@pytest.mark.parametrize(
    "approved,build,reason",
    [
        (True, cs.BuildState.none, "the blueprint is approved: the brief is frozen and nothing is drafted."),
        (False, cs.BuildState.running, "a build is running: nothing is drafted until it ends."),
    ],
)
def test_no_draft_on_a_frozen_intake_or_a_running_build(approved, build, reason):
    session = _with_blueprint(LEVELS[0], 1, "x")
    session.blueprint_approved = approved
    session.build = build
    assert chat.decision_refusal(session, chat.Decision(chat.Action.draft_platform)) == reason


@pytest.mark.parametrize("level_id,cite", [(LEVELS[0], 5), (LEVELS[1], -1)])
def test_a_draft_citing_a_turn_that_does_not_exist_is_refused(level_id, cite):
    session = _session(level_id, "answer")
    qid = levels.questions_for(level_id)[0]["id"]
    decision = chat.Decision(chat.Action.draft_platform, answered=[chat.Citation(qid, cite)])
    assert f"user turn {cite}" in chat.decision_refusal(session, decision)


@pytest.mark.parametrize("first,second", [(LEVELS[0], LEVELS[2]), (LEVELS[1], LEVELS[0])])
def test_a_level_proposal_on_a_frozen_session_is_refused(first, second):
    session = _with_blueprint(first, 1, "x")
    session.blueprint_approved = True
    decision = chat.Decision(chat.Action.reply, message="ok", level=second)
    assert "the build level is frozen" in chat.decision_refusal(session, decision)
    same = chat.Decision(chat.Action.reply, message="ok", level=first)
    assert chat.decision_refusal(session, same) is None


@pytest.mark.parametrize(
    "op,value,description,reason",
    [
        ("set_vertical", "retail", "", "is not one of"),
        ("add_capability", "", "d", "add_capability needs a value."),
        ("add_capability", "c0", "d", "already in the blueprint"),
        ("add_capability", "c9", "", "needs a description"),
        ("remove_capability", "c7", "", "is not in the blueprint (c0, c1)"),
        ("rename", "", "", "rename needs a value."),
    ],
)
def test_a_refine_the_blueprint_cannot_take_is_refused(op, value, description, reason):
    session = _with_blueprint(LEVELS[1], 2, "x")
    decision = chat.Decision(chat.Action.refine_blueprint, refine=chat.Refine(op, value, description))
    assert reason in chat.decision_refusal(session, decision)


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_no_capability_is_added_past_the_levels_limit(level_id):
    limit = levels.max_capabilities(level_id)
    session = _with_blueprint(level_id, limit, "x")
    decision = chat.Decision(chat.Action.refine_blueprint, refine=chat.Refine("add_capability", "extra", "d"))
    assert f"limit is {limit}" in chat.decision_refusal(session, decision)


@pytest.mark.parametrize(
    "approved,build", [(True, cs.BuildState.none), (False, cs.BuildState.running), (None, cs.BuildState.none)]
)
def test_no_refine_without_a_pending_blueprint(approved, build):
    session = _session(LEVELS[1], "x") if approved is None else _with_blueprint(LEVELS[1], 1, "x")
    session.blueprint_approved = bool(approved)
    session.build = build
    decision = chat.Decision(chat.Action.refine_blueprint, refine=chat.Refine("list_capabilities"))
    assert chat.decision_refusal(session, decision).startswith("there is no pending blueprint")


@pytest.mark.parametrize("op,value", [("list_capabilities", ""), ("rename", "Yard Book"), ("remove_capability", "c1")])
def test_a_refine_the_blueprint_can_take_passes(op, value):
    session = _with_blueprint(LEVELS[0], 2, "x")
    decision = chat.Decision(chat.Action.refine_blueprint, refine=chat.Refine(op, value))
    assert chat.decision_refusal(session, decision) is None


# ---- decide: one return to the model with the reason ------------------------


@pytest.mark.parametrize(
    "first,reason",
    [
        ({"action": "draft_platform"}, '"Which build level'),
        ({"action": "build_now"}, "'build_now' is not an action"),
    ],
)
def test_a_refused_decision_goes_back_once_with_the_reason(first, reason):
    session = _session(None, "build it")
    model = _Model(first, _said("ask_user", message=levels.level_question()))
    decision = chat.decide(session, "build it", model)
    assert decision.action is chat.Action.ask_user
    assert len(model.seen) == 2
    returned = model.seen[1]
    assert returned[:2] == model.seen[0]
    assert returned[2]["role"] == "assistant" and returned[3]["content"].startswith("REFUSED: ")
    assert reason in returned[3]["content"]


@pytest.mark.parametrize("second", [{"action": "draft_platform"}, {"action": "nope"}])
def test_a_model_that_still_does_not_comply_ends_as_a_refusal(second):
    session = _session(None, "build it")
    model = _Model({"action": "draft_platform"}, second)
    with pytest.raises(chat.DecisionRefused):
        chat.decide(session, "build it", model)
    assert len(model.seen) == 2


@pytest.mark.parametrize("reply", [_said("reply", message="hi"), json.dumps(_said("ask_user", message="q?"))])
def test_an_accepted_decision_is_not_sent_back(reply):
    model = _Model(reply)
    decision = chat.decide(_session(None, "hi"), "hi", model)
    assert decision.message in {"hi", "q?"}
    assert len(model.seen) == 1


@pytest.mark.parametrize(
    "level_id,first_action",
    [(LEVELS[1], "draft_platform"), (LEVELS[2], "draft_platform"), (LEVELS[0], "ask_user"), (LEVELS[1], "reply")],
)
def test_a_level_the_user_names_is_stored_before_the_checks_and_the_turn_is_decided_at_that_level(
    configured, level_id, first_action
):
    """The real chat model names the level and, in the same answer, drafts.
    The draft check used to run with no level saved and refuse it as "no
    build level is saved": the level was lost and the user was asked again."""
    session = _session()
    first_question = levels.questions_for(level_id)[0]["text"]
    model = _Model(
        _said(first_action, message="Saved.", level=level_id, features=[0]),
        _said("ask_user", message=first_question),
    )
    reply = chat.chat_turn(session, f"The level is {level_id}.", model)
    assert session.level == level_id
    assert (reply.kind, reply.ok, reply.message) == (chat.ReplyKind.ask, True, first_question)
    assert len(model.seen) == 2
    before, after = model.seen[0][0]["content"], model.seen[1][0]["content"]
    assert first_question not in before and first_question in after
    assert len(model.seen[1]) == 2 and "REFUSED" not in model.seen[1][1]["content"]
    assert session.chat_brief is None


@pytest.mark.parametrize(
    "saved,answer_level,calls",
    [(None, "", 1), (LEVELS[1], LEVELS[1], 1), (LEVELS[0], "", 1), (None, LEVELS[2], 2)],
)
def test_the_turn_is_asked_again_only_when_the_answer_first_saves_a_level(saved, answer_level, calls):
    session = _session(saved, "hello")
    model = _Model(_said("reply", message="one", level=answer_level), _said("reply", message="two"))
    decision = chat.decide(session, "hello", model)
    assert len(model.seen) == calls
    assert decision.message == ("two" if calls == 2 else "one")
    assert session.level == (answer_level or saved)


@pytest.mark.parametrize("bad", ["platinum", "PILOT "])
def test_a_level_the_data_does_not_hold_is_not_stored(bad):
    session = _session(None, "hello")
    model = _Model(_said("reply", message="ok", level=bad), _said("ask_user", message=levels.level_question()))
    decision = chat.decide(session, "hello", model)
    assert session.level is None
    assert decision.action is chat.Action.ask_user
    assert "is not a build level" in model.seen[1][3]["content"]


# ---- applying the decision ------------------------------------------------------


@pytest.mark.parametrize("saved,proposed", [(None, LEVELS[1]), (LEVELS[0], LEVELS[2])])
def test_the_model_sets_the_named_level_directly(saved, proposed):
    session = _session(saved, "I want the other level")
    reply = chat.apply_decision(session, "x", chat.Decision(chat.Action.reply, message="ok", level=proposed))
    assert (session.level, session.proposed_level) == (proposed, None)
    assert chat.Control.confirm_level not in reply.controls


@pytest.mark.parametrize("saved", [LEVELS[0], LEVELS[2]])
def test_proposing_the_saved_level_proposes_nothing(saved):
    session = _session(saved, "x")
    chat.apply_decision(session, "x", chat.Decision(chat.Action.reply, message="ok", level=saved))
    assert session.proposed_level is None


@pytest.mark.parametrize("pending", [True, False])
def test_start_coder_only_points_at_the_approve_control(pending):
    session = _with_brief(LEVELS[1], "go") if pending else _session(LEVELS[1], "go")
    reply = chat.apply_decision(session, "go", chat.Decision(chat.Action.start_coder, message="Press Approve."))
    assert (reply.kind, reply.control, reply.ok) == (chat.ReplyKind.pointer, chat.Control.approve, True)
    assert session.build is cs.BuildState.none
    assert (chat.Control.approve in reply.controls) == pending


@pytest.mark.parametrize("level_id", [None, LEVELS[1]])
def test_an_intake_question_is_counted_only_at_a_saved_level(level_id):
    session = _session(level_id, "x")
    reply = chat.apply_decision(session, "x", chat.Decision(chat.Action.ask_user, message="q?"))
    assert (reply.kind, reply.message) == (chat.ReplyKind.ask, "q?")
    assert session.questions_asked == (0 if level_id is None else 1)


@pytest.mark.parametrize(
    "op,value,description,ids,name",
    [
        ("add_capability", "photo_log", "keeps a photo per job", ["c0", "c1", "photo_log"], "Old name"),
        ("remove_capability", "c0", "", ["c1"], "Old name"),
        ("rename", "Yard Book", "", ["c0", "c1"], "Yard Book"),
        ("list_capabilities", "", "", ["c0", "c1"], "Old name"),
    ],
)
def test_refine_ops_change_the_pending_blueprint(op, value, description, ids, name):
    session = _with_blueprint(LEVELS[1], 2, "please add a photo log")
    decision = chat.Decision(chat.Action.refine_blueprint, refine=chat.Refine(op, value, description))
    reply = chat.apply_decision(session, "please add a photo log", decision)
    assert (reply.kind, reply.capabilities) == (chat.ReplyKind.refined, ids)
    assert [c.id for c in session.blueprint.capabilities] == ids
    assert session.blueprint.product_name == name
    added = [c for c in session.blueprint.capabilities if c.id == value and op == "add_capability"]
    assert all(c.origin is Origin.user and c.requirements == ["please add a photo log"] for c in added)


# ---- the turn ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "cfg,enabled",
    [
        (CONFIGURED, True),
        ({**CONFIGURED, "api_key": ""}, False),
        ({**CONFIGURED, "error": "two vendors"}, False),
        ({**CONFIGURED, "mock": True}, False),
        ({"provider": "", "api_key": "k"}, False),
    ],
)
def test_the_chat_is_enabled_only_when_a_chat_provider_is_configured(monkeypatch, cfg, enabled):
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: dict(cfg))
    assert chat.chat_enabled() is enabled


@pytest.mark.parametrize(
    "has_brief,approved,expected",
    [
        (False, False, []),
        (True, False, [chat.Control.approve]),
        (True, True, []),
    ],
)
def test_the_controls_follow_the_session(has_brief, approved, expected):
    session = _with_brief(LEVELS[1], "x") if has_brief else _session(LEVELS[1], "x")
    session.blueprint_approved = bool(approved)
    assert chat.controls(session) == expected


@pytest.mark.parametrize("enabled", [True, False])
def test_with_no_chat_model_the_turn_ends_typed_with_the_controls(monkeypatch, enabled):
    cfg = CONFIGURED if enabled else {**CONFIGURED, "api_key": ""}
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: dict(cfg))
    session = _session()
    model = _Model(_said("reply", message="never seen"))
    reply = chat.chat_turn(session, "hello", None if enabled else model)
    assert (reply.kind, reply.ok, reply.message) == (chat.ReplyKind.no_chat_model, False, "")
    assert reply.reason == floor_unavailable_reason(None)
    assert reply.controls == []
    assert cs.user_texts(session) == ["hello"] and model.seen == []


@pytest.mark.parametrize("text", ["", "   "])
def test_a_blank_turn_asks_no_model(configured, text):
    model = _Model(_said("reply", message="x"))
    reply = chat.chat_turn(_session(), text, model)
    assert (reply.kind, reply.ok) == (chat.ReplyKind.empty, False)
    assert model.seen == []


@pytest.mark.parametrize("kind", [PAYMENT_REFUSED, RATE_LIMITED])
def test_a_provider_refusal_is_kept_as_its_typed_kind(configured, kind):
    reply = chat.chat_turn(_session(), "hello", _Model(ModelUnavailable(kind, "refused")))
    assert (reply.kind, reply.provider_refusal) == (chat.ReplyKind.provider_refused, kind)
    assert reply.reason == floor_unavailable_reason(kind)


@pytest.mark.parametrize(
    "replies,kind",
    [
        (({},), chat.ReplyKind.soft_miss),
        (("[]",), chat.ReplyKind.model_error),
        (({"action": "nope"}, {"action": "nope"}), chat.ReplyKind.refused),
    ],
)
def test_a_model_with_no_usable_decision_ends_the_turn_typed(configured, replies, kind):
    session = _session()
    reply = chat.chat_turn(session, "hello", _Model(*replies))
    assert (reply.kind, reply.ok, reply.message) == (kind, False, "")
    assert reply.reason
    assert [t.role for t in session.conversation] == [cs.Role.user]


@pytest.mark.parametrize("message", ["Which build level do you want?", "Pick a level, please."])
def test_an_answered_turn_stores_both_sides(configured, message):
    session = _session()
    reply = chat.chat_turn(session, "hello", _Model(_said("ask_user", message=message)))
    assert (reply.kind, reply.message) == (chat.ReplyKind.ask, message)
    assert [(t.role, t.text) for t in session.conversation] == [(cs.Role.user, "hello"), (cs.Role.floor, message)]

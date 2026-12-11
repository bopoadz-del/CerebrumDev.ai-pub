"""Step 1 as the runner calls it: one chat turn, and the user's typed level controls.

The provider and the Architect are recorded callables; the session is the
real session model. Levels and questions are read from the level data.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.factory.flow.chat as chat
import app.factory.flow.levels as levels
import app.factory.flow.runner as runner
from app.core.model_ladder import PAYMENT_REFUSED, RATE_LIMITED, ModelUnavailable
from app.models.session import ProductDesignState

LEVELS = levels.level_ids()
TWO = LEVELS[:2]


def _state(**design):
    return SimpleNamespace(
        product_design=ProductDesignState(**design), chat_history=[], chunks=[], source_files=[]
    )


def _facts(**kw):
    base = {"blueprint_pending": False, "build": chat.BuildState.NONE, "draft_refused": False, "level_frozen": False}
    return chat.SessionFacts(**{**base, **kw})


class _Model:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class _Architect:
    def __init__(self):
        self.calls = []

    def __call__(self, brief, level_id):
        self.calls.append((brief, level_id))
        return {"drafted": level_id}


def _turn(state, message, *replies, facts=None):
    model, architect = _Model(*replies), _Architect()
    outcome = runner.chat_turn(state, message, call=model, facts=facts or _facts(), architect=architect)
    return outcome, model, architect


# -- reading the session --------------------------------------------------------


@pytest.mark.parametrize(
    "stored, saved",
    [(LEVELS[0], LEVELS[0]), (f" {LEVELS[1]} ", LEVELS[1]), ("light-ish", None), (None, None)],
)
def test_the_saved_level_is_a_level_of_the_data_or_none(stored, saved):
    assert runner.saved_level(_state(build_level=stored).product_design) == saved


@pytest.mark.parametrize(
    "proposal, proposed",
    [({"build_level": LEVELS[1]}, LEVELS[1]), ({"build_level": "gold"}, None), ({"country": "ZQ"}, None), (None, None)],
)
def test_the_proposed_level_is_a_level_of_the_data_or_none(proposal, proposed):
    assert runner.proposed_level(_state(intake_proposal=proposal).product_design) == proposed


def test_a_proposal_that_is_not_a_mapping_is_no_proposal():
    assert runner.proposed_level(SimpleNamespace(intake_proposal=[LEVELS[0]])) is None


@pytest.mark.parametrize(
    "mark, turns, start",
    [(1, ["a", "b"], 1), (2, ["a", "b"], 2), (None, ["a", "b"], 0), (3, ["a", "b"], 0), (True, ["a", "b"], 0)],
)
def test_the_level_start_is_the_mark_or_every_stored_turn(mark, turns, start):
    pd = SimpleNamespace(level_turn_mark=mark, user_turns=turns)
    assert runner.level_start(pd) == start


@pytest.mark.parametrize("message, stored", [("  a booking desk ", "a booking desk"), ("two testers", "two testers")])
def test_a_users_line_is_stored_once_verbatim(message, stored):
    pd = _state(user_turns=["earlier"]).product_design
    assert runner.receive_user_turn(pd, message) == 1
    assert pd.user_turns == ["earlier", stored]


@pytest.mark.parametrize("message", ["", "   "])
def test_a_blank_line_is_not_a_turn(message):
    pd = _state(user_turns=["earlier"]).product_design
    assert runner.receive_user_turn(pd, message) is None
    assert pd.user_turns == ["earlier"]


@pytest.mark.parametrize(
    "history, message, kept",
    [
        ([{"role": "user", "content": "a"}, {"role": "user", "content": "b "}], "b", 1),
        ([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}], "b", 2),
        ([{"role": "user", "content": "a"}], "b", 1),
    ],
)
def test_the_history_shown_leaves_out_the_message_being_decided(history, message, kept):
    state = SimpleNamespace(chat_history=history)
    assert runner._history_before(state, message) == history[:kept]


@pytest.mark.parametrize("reopened", [True, False])
def test_the_level_line_shows_the_saved_and_the_proposed_level(reopened):
    pd = _state(build_level=LEVELS[0], intake_proposal={"build_level": LEVELS[1]}).product_design
    assert runner.level_view(pd, reopened=reopened) == {
        "declared": {"build_level": LEVELS[0]},
        "proposal": {"build_level": LEVELS[1]},
        "reopened": reopened,
    }


@pytest.mark.parametrize("level_id", TWO)
def test_the_context_reads_the_session(level_id):
    state = _state(
        build_level=level_id, user_turns=["a", "b"], level_turn_mark=1, level_questions_asked=["q"],
        intake_proposal={"build_level": LEVELS[2]},
    )
    facts = _facts(blueprint_pending=True)
    assert runner.context(state, facts) == chat.ChatContext(level_id, LEVELS[2], ("q",), ("a", "b"), 1, facts)


# -- the user's typed level controls ------------------------------------------------


@pytest.mark.parametrize("level_id", TWO)
def test_change_puts_the_level_on_the_proposal_and_keeps_the_rest(level_id):
    pd = _state(intake_proposal={"country": "ZQ"}).product_design
    done = runner.propose_level(pd, level_id, frozen=False)
    assert (done.ok, done.level, done.refused) == (True, level_id, "")
    assert pd.intake_proposal == {"country": "ZQ", "build_level": level_id}
    assert pd.build_level is None


@pytest.mark.parametrize("level_id", ["gold", None])
def test_change_to_a_level_not_in_the_data_is_refused_and_lists_the_levels(level_id):
    pd = _state().product_design
    done = runner.propose_level(pd, level_id, frozen=False)
    assert (done.ok, done.refused) == (False, runner.UNKNOWN_LEVEL)
    for lid in LEVELS:
        assert f"{lid} ({levels.specs_head(lid)})" in done.summary
    assert pd.intake_proposal is None


@pytest.mark.parametrize("control", ["propose", "save"])
def test_a_frozen_level_refuses_both_controls_and_writes_nothing(control):
    pd = _state(build_level=LEVELS[0], intake_proposal={"build_level": LEVELS[1]}).product_design
    if control == "propose":
        done = runner.propose_level(pd, LEVELS[2], frozen=True)
    else:
        done = runner.save_level(pd, frozen=True)
    assert (done.ok, done.refused) == (False, runner.LEVEL_FROZEN)
    assert (pd.build_level, pd.intake_proposal) == (LEVELS[0], {"build_level": LEVELS[1]})


@pytest.mark.parametrize("rest, left", [({}, None), ({"country": "ZQ"}, {"country": "ZQ"})])
def test_save_stores_the_proposed_level_and_starts_its_turns_and_questions(rest, left):
    level_id = LEVELS[1]
    pd = _state(
        intake_proposal={**rest, "build_level": level_id}, user_turns=["a", "b"], level_questions_asked=["q"]
    ).product_design
    done = runner.save_level(pd, frozen=False)
    assert (done.ok, done.level) == (True, level_id)
    assert done.summary == f"Build level saved: {level_id}. {levels.specs_head(level_id)}"
    assert (pd.build_level, pd.intake_proposal) == (level_id, left)
    assert (pd.level_turn_mark, pd.level_questions_asked) == (2, [])


@pytest.mark.parametrize("proposal", [None, {"build_level": "gold"}])
def test_save_with_no_proposed_level_is_refused(proposal):
    pd = _state(intake_proposal=proposal).product_design
    done = runner.save_level(pd, frozen=False)
    assert (done.ok, done.refused) == (False, runner.NO_PROPOSED_LEVEL)
    assert pd.build_level is None


# -- one chat turn ---------------------------------------------------------------------


@pytest.mark.parametrize("message", ["build me a booking desk", "a tool library"])
def test_with_no_level_the_turn_asks_the_level_question(message):
    state = _state()
    outcome, model, architect = _turn(state, message, {"action": "ask_level", "message": "Which build level?"})
    assert (outcome.kind, outcome.message) == (runner.OutcomeKind.ASKED_LEVEL, "Which build level?")
    assert state.product_design.user_turns == [message]
    assert levels.level_question() in model.seen[0][0]["content"]
    assert model.seen[0][1]["content"].endswith(f"USER MESSAGE:\n{message}")
    assert architect.calls == []


@pytest.mark.parametrize("level_id", TWO)
def test_a_level_the_model_names_is_only_a_proposal(level_id):
    state = _state()
    reply = {"action": "ask_level", "message": "Press Save.", "proposed_level": level_id}
    outcome, _m, _a = _turn(state, f"the {level_id} one", reply)
    assert outcome.proposed_level == level_id
    pd = state.product_design
    assert (pd.build_level, pd.intake_proposal) == (None, {"build_level": level_id})


@pytest.mark.parametrize("level_id", TWO)
def test_the_saved_level_named_again_is_not_proposed(level_id):
    state = _state(build_level=level_id)
    outcome, _m, _a = _turn(state, "hi", {"action": "reply", "message": "Hello.", "proposed_level": level_id})
    assert (outcome.kind, outcome.proposed_level) == (runner.OutcomeKind.REPLIED, None)
    assert state.product_design.intake_proposal is None


@pytest.mark.parametrize("level_id", TWO)
def test_a_level_named_on_a_frozen_level_is_not_proposed(level_id):
    state = _state(build_level=LEVELS[2])
    reply = {"action": "reply", "message": "It is frozen.", "proposed_level": level_id}
    outcome, _m, _a = _turn(state, "switch", reply, facts=_facts(level_frozen=True))
    assert outcome.proposed_level is None
    assert state.product_design.intake_proposal is None


@pytest.mark.parametrize("level_id", TWO)
def test_asked_questions_are_counted_on_the_session(level_id):
    first, second, third = [q["id"] for q in levels.questions_for(level_id)][:3]
    state = _state(build_level=level_id, level_questions_asked=[first], level_turn_mark=0)
    reply = {"action": "ask", "message": "Two questions.", "question_ids": [second, third]}
    outcome, _m, _a = _turn(state, "go on", reply)
    assert (outcome.kind, outcome.asked) == (runner.OutcomeKind.ASKED, [second, third])
    assert state.product_design.level_questions_asked == [first, second, third]


@pytest.mark.parametrize("op, value", [("rename", "Desk"), ("list_capabilities", "")])
def test_a_refine_decision_is_handed_back_for_the_caller_to_apply(op, value):
    state = _state(build_level=LEVELS[0])
    reply = {"action": "refine", "message": "Done.", "refine": {"op": op, "value": value}}
    outcome, _m, _a = _turn(state, "change it", reply, facts=_facts(blueprint_pending=True))
    assert (outcome.kind, outcome.refine) == (runner.OutcomeKind.REFINE, {"op": op, "value": value})


@pytest.mark.parametrize("kind", [PAYMENT_REFUSED, RATE_LIMITED])
def test_a_provider_refusal_is_no_model_with_its_kind(kind):
    state = _state()
    outcome, _m, _a = _turn(state, "hi", ModelUnavailable(kind, "x"))
    assert (outcome.kind, outcome.provider_kind) == (runner.OutcomeKind.NO_MODEL, kind)
    assert state.product_design.user_turns == ["hi"]


@pytest.mark.parametrize("bad", [{"action": "reply", "message": ""}, "{not json"])
def test_a_model_that_never_complies_ends_the_turn_refused(bad):
    outcome, model, architect = _turn(_state(), "hi", bad, bad)
    assert (outcome.kind, outcome.refused) == (runner.OutcomeKind.REFUSED, runner.DECISION_REFUSED)
    assert outcome.message and len(model.seen) == 2 and architect.calls == []


@pytest.mark.parametrize("level_id", TWO)
def test_a_draft_hands_chat_brief_v1_to_the_architect_at_the_saved_level(level_id):
    qid = levels.questions_for(level_id)[0]["id"]
    state = _state(build_level=level_id, user_turns=["before"], level_turn_mark=1)
    state.chat_history = [{"role": "user", "content": "before"}]
    reply = {
        "action": "draft", "message": "Drafting.", "answered": [{"question_id": qid, "turn_index": 1}],
        "features": ["bookings"], "out_of_scope": ["payroll"], "brief": "A booking desk.",
    }
    outcome, _m, architect = _turn(state, "a booking desk for two rooms", reply)
    brief = chat.build_chat_brief(
        level_id, ("before", "a booking desk for two rooms"), 1,
        [chat.Citation(question_id=qid, turn_index=1)], ["bookings"], ["payroll"], "A booking desk.",
    )
    assert architect.calls == [(brief, level_id)]
    assert (outcome.kind, outcome.chat_brief, outcome.draft) == (runner.OutcomeKind.BRIEF, brief, {"drafted": level_id})


@pytest.mark.parametrize("level_id", TWO)
def test_uploaded_documents_reach_the_model_only_when_the_level_allows(level_id):
    state = _state(build_level=level_id)
    state.chunks, state.source_files = ["the contract says net 30"], ["contract.pdf"]
    _o, model, _a = _turn(state, "hi", {"action": "reply", "message": "Hello."})
    shown = "[document:contract.pdf] the contract says net 30" in model.seen[0][1]["content"]
    assert shown is levels.allows_uploads(level_id)


# -- the typed Draft ------------------------------------------------------------------------


@pytest.mark.parametrize("message", ["", "build it now"])
def test_draft_now_with_no_saved_level_is_refused_with_the_level_question(message):
    architect = _Architect()
    outcome = runner.draft_now(_state(), message, facts=_facts(), architect=architect)
    assert (outcome.kind, outcome.refused) == (runner.OutcomeKind.REFUSED, runner.NO_SAVED_LEVEL)
    assert levels.level_question() in outcome.message
    assert architect.calls == []


@pytest.mark.parametrize("level_id", TWO)
def test_draft_now_on_a_frozen_blueprint_is_refused(level_id):
    architect = _Architect()
    state = _state(build_level=level_id, user_turns=["a"], level_turn_mark=0)
    outcome = runner.draft_now(state, "", facts=_facts(draft_refused=True), architect=architect)
    assert (outcome.kind, outcome.refused) == (runner.OutcomeKind.REFUSED, runner.DRAFT_REFUSED)
    assert architect.calls == []


@pytest.mark.parametrize("level_id", TWO)
def test_draft_now_with_nothing_said_at_the_level_is_refused(level_id):
    architect = _Architect()
    state = _state(build_level=level_id, user_turns=["before"], level_turn_mark=1)
    outcome = runner.draft_now(state, "  ", facts=_facts(), architect=architect)
    assert (outcome.kind, outcome.refused) == (runner.OutcomeKind.REFUSED, runner.NOTHING_SAID)
    assert architect.calls == []


@pytest.mark.parametrize("level_id", TWO)
def test_draft_now_hands_every_turn_at_the_level_with_no_answers_cited(level_id):
    architect = _Architect()
    state = _state(build_level=level_id, user_turns=["before", "a desk"], level_turn_mark=1)
    outcome = runner.draft_now(state, "build it now", facts=_facts(), architect=architect)
    brief = chat.build_chat_brief(level_id, ("before", "a desk", "build it now"), 1, (), (), (), "")
    assert architect.calls == [(brief, level_id)]
    assert (outcome.kind, outcome.draft) == (runner.OutcomeKind.BRIEF, {"drafted": level_id})

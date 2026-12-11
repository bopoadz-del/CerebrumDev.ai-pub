"""The flow's chat (step 1): the kernel, the decision checks and chat_brief.v1.

No model is called: the provider is a recorded callable. Levels, questions
and figures are read from the level data through ``levels``.
"""

from __future__ import annotations

import json

import pytest

import app.factory.flow.chat as chat
import app.factory.flow.levels as levels
from app.core.model_ladder import PAYMENT_REFUSED, RATE_LIMITED, ModelUnavailable
from app.factory.flow.llm import chat_provider_configured

LEVELS = levels.level_ids()
TWO = LEVELS[:2]


def _facts(pending=False, build=chat.BuildState.NONE, draft_refused=False, frozen=False, caps=()):
    return chat.SessionFacts(pending, build, draft_refused, frozen, tuple(caps))


def _ctx(saved=None, proposed=None, asked=(), turns=(), start=0, facts=None):
    return chat.ChatContext(saved, proposed, tuple(asked), tuple(turns), start, facts or _facts())


class _Model:
    """A scripted provider: each call answers with the next reply (or raises it)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _qids(level_id):
    return [q["id"] for q in levels.questions_for(level_id)]


# -- the level data ------------------------------------------------------------


@pytest.mark.parametrize("level_id", LEVELS)
def test_specs_head_is_the_first_line_of_the_levels_specs(level_id):
    assert levels.specs_head(level_id) == levels.specs_text(level_id).splitlines()[0]
    others = [levels.specs_head(lid) for lid in LEVELS if lid != level_id]
    assert levels.specs_head(level_id) not in others


@pytest.mark.parametrize("level_id", LEVELS)
def test_allows_uploads_reads_the_levels_own_field(level_id):
    raw = json.loads(levels.LEVELS_PATH.read_text(encoding="utf-8"))
    want = next(lv["uploads"] for lv in raw["levels"] if lv["id"] == level_id)
    assert levels.allows_uploads(level_id) is want


@pytest.mark.parametrize("value", [None, "yes"])
def test_a_level_without_a_true_false_uploads_field_is_refused(monkeypatch, value):
    monkeypatch.setattr(levels, "level", lambda _lid: {"id": "x", "uploads": value})
    with pytest.raises(levels.LevelDataError, match="uploads"):
        levels.allows_uploads("x")


@pytest.mark.parametrize("allowed", [True, False])
def test_the_data_has_a_level_for_each_uploads_value(allowed):
    assert any(levels.allows_uploads(lid) is allowed for lid in LEVELS)


# -- the chat is on iff a chat provider is configured --------------------------


@pytest.mark.parametrize(
    "cfg, on",
    [
        ({"api_key": "k"}, True),
        ({"api_key": "k", "error": "unknown provider"}, False),
        ({"api_key": "k", "mock": True}, False),
        ({"api_key": "  "}, False),
        ({}, False),
    ],
)
def test_the_chat_is_on_exactly_when_a_provider_is_configured(cfg, on):
    assert chat_provider_configured(lambda: cfg) is on


# -- the facts ----------------------------------------------------------------


@pytest.mark.parametrize("build", list(chat.BuildState))
def test_every_build_state_has_its_own_fact(build):
    text = chat.render_facts(_facts(build=build))
    assert text.startswith("SESSION FACTS: No blueprint waits for approval.")
    others = [chat.render_facts(_facts(build=b)) for b in chat.BuildState if b is not build]
    assert text not in others


@pytest.mark.parametrize(
    "pending, caps, said",
    [
        (True, ("bookings", "invoices"), "capabilities: bookings, invoices"),
        (True, (), "capabilities: none"),
        (False, ("bookings",), "No blueprint waits for approval."),
    ],
)
def test_the_facts_say_whether_a_blueprint_waits(pending, caps, said):
    text = chat.render_facts(_facts(pending=pending, caps=caps))
    assert said in text
    assert ("Approve & build" in text) is pending


@pytest.mark.parametrize("refused", [True, False])
def test_the_facts_say_whether_a_draft_is_allowed(refused):
    text = chat.render_facts(_facts(draft_refused=refused))
    assert ("A new draft is refused now" in text) is refused
    assert ("A new draft is allowed." in text) is not refused


# -- the decision ---------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, action",
    [
        ('{"action": "reply", "message": "hi"}', chat.Action.REPLY),
        ({"action": "ask_level", "message": "which?", "unknown_key": 1}, chat.Action.ASK_LEVEL),
    ],
)
def test_a_reply_of_the_documented_shape_is_a_decision(raw, action):
    assert chat.decision_of(raw).action is action


@pytest.mark.parametrize(
    "raw, said",
    [
        ("{not json", "not valid JSON"),
        ('["reply"]', "one JSON object, not list"),
        (7, "one JSON object, not int"),
        ({"action": "start_coder"}, "action"),
        ({"action": "reply", "question_ids": "q1"}, "question_ids"),
        ({"action": "draft", "answered": [{"question_id": "q", "turn_index": "1"}]}, "turn_index"),
    ],
)
def test_any_other_reply_is_malformed_with_the_reason(raw, said):
    with pytest.raises(chat.DecisionMalformed, match=said):
        chat.decision_of(raw)


# -- chat_brief.v1 ----------------------------------------------------------------


@pytest.mark.parametrize("level_id", TWO)
def test_the_brief_attaches_the_cited_turns_verbatim(level_id):
    q1, q2 = _qids(level_id)[:2]
    turns = ("before the level", "  a booking desk  ", "two testers", "build it")
    cites = [chat.Citation(question_id=q1, turn_index=1), chat.Citation(question_id=q2, turn_index=2)]
    brief = chat.build_chat_brief(level_id, turns, 1, cites, ["bookings"], ["payroll"], "A desk.")
    assert brief == {
        "schema": "chat_brief.v1",
        "level": level_id,
        "answers": [
            {"question_id": q1, "turn_index": 1, "text": "  a booking desk  "},
            {"question_id": q2, "turn_index": 2, "text": "two testers"},
        ],
        "features": ["bookings"],
        "out_of_scope": ["payroll"],
        "text": "A desk.",
        "user_turns": [
            {"turn_index": 1, "text": "  a booking desk  "},
            {"turn_index": 2, "text": "two testers"},
            {"turn_index": 3, "text": "build it"},
        ],
    }


@pytest.mark.parametrize(
    "level_id, start, cite, said",
    [
        ("zorblat", 0, None, "not in the build level data"),
        (LEVELS[0], 3, None, "outside the 2 user turns"),
        (LEVELS[0], -1, None, "outside the 2 user turns"),
        (LEVELS[0], 0, ("not_a_question", 0), "is not one of the"),
        (LEVELS[0], 1, ("first", 0), "turn 0 is not a user turn said at this level"),
        (LEVELS[0], 0, ("first", 2), "turn 2 is not a user turn said at this level"),
    ],
)
def test_the_brief_refuses_what_does_not_exist(level_id, start, cite, said):
    answered = []
    if cite:
        qid = _qids(LEVELS[0])[0] if cite[0] == "first" else cite[0]
        answered = [chat.Citation(question_id=qid, turn_index=cite[1])]
    with pytest.raises(chat.ChatBriefError, match=said):
        chat.build_chat_brief(level_id, ("a", "b"), start, answered, [], [], "")


@pytest.mark.parametrize("level_id", TWO)
def test_a_question_of_another_level_is_refused(level_id):
    other = next(q for lid in LEVELS for q in _qids(lid) if q not in _qids(level_id))
    with pytest.raises(chat.ChatBriefError, match=other):
        chat.build_chat_brief(
            level_id, ("a",), 0, [chat.Citation(question_id=other, turn_index=0)], [], [], ""
        )


# -- the checks -------------------------------------------------------------------


def _d(**fields):
    return chat.Decision.model_validate(fields)


@pytest.mark.parametrize(
    "decision, ctx, said",
    [
        (_d(action="ask_level", message="Which?"), _ctx(saved=LEVELS[0]), "already saved"),
        (_d(action="ask_level", message="  "), _ctx(), "no question"),
        (_d(action="reply", message=""), _ctx(), "reply carries no message"),
        (_d(action="reply", message="hi", proposed_level="gold"), _ctx(), "'gold' is not a build level"),
        (_d(action="refine", refine={"op": "rename", "value": "X"}), _ctx(), "nothing to refine"),
        (
            _d(action="refine", refine={"op": "approve", "value": "X"}),
            _ctx(facts=_facts(pending=True)),
            "refine.op must be one of",
        ),
        (
            _d(action="refine", refine={"op": "rename", "value": " "}),
            _ctx(facts=_facts(pending=True)),
            "needs a value",
        ),
    ],
)
def test_the_checks_refuse_with_the_reason(decision, ctx, said):
    assert said in chat.decision_refusal(decision, ctx)


@pytest.mark.parametrize(
    "decision, ctx",
    [
        (_d(action="ask_level", message="Which level?"), _ctx()),
        (_d(action="ask_level", message="Which level?", proposed_level=LEVELS[1]), _ctx()),
        (_d(action="reply", message="hello"), _ctx(saved=LEVELS[0])),
        (_d(action="refine", refine={"op": "list_capabilities"}), _ctx(facts=_facts(pending=True))),
        (_d(action="refine", refine={"op": "rename", "value": "Desk"}), _ctx(facts=_facts(pending=True))),
    ],
)
def test_the_checks_let_a_valid_decision_through(decision, ctx):
    assert chat.decision_refusal(decision, ctx) is None


def _ask(level_id, *qids, message="question?"):
    return _d(action="ask", message=message, question_ids=list(qids))


@pytest.mark.parametrize("level_id", TWO)
def test_ask_is_refused_without_a_saved_level_with_the_level_question(level_id):
    reason = chat.decision_refusal(_ask(level_id, _qids(level_id)[0]), _ctx())
    assert levels.level_question() in reason


@pytest.mark.parametrize(
    "facts",
    [_facts(pending=True), _facts(build=chat.BuildState.RUNNING), _facts(build=chat.BuildState.FINISHED)],
)
def test_ask_is_refused_once_a_blueprint_or_a_build_exists(facts):
    level_id = LEVELS[0]
    reason = chat.decision_refusal(_ask(level_id, _qids(level_id)[0]), _ctx(saved=level_id, facts=facts))
    assert "questions are over" in reason


@pytest.mark.parametrize("level_id", TWO)
def test_ask_past_the_levels_count_is_refused(level_id):
    asked = _qids(level_id)
    reason = chat.decision_refusal(_ask(level_id, asked[0]), _ctx(saved=level_id, asked=asked))
    assert f"All {len(asked)} questions of the {level_id} level have been asked" in reason


@pytest.mark.parametrize(
    "qids, message, asked, said",
    [
        ([], "question?", (), "no question id"),
        (["first"], " ", (), "no question in message"),
        (["not_a_question"], "question?", (), "not_a_question is not a"),
        (["first"], "question?", ("first",), "first_id was already asked"),
        (["second", "second"], "question?", (), "second_id was already asked"),
    ],
)
def test_ask_is_refused_for_a_question_not_of_the_level_or_asked_before(qids, message, asked, said):
    level_id = LEVELS[0]
    names = {"first": _qids(level_id)[0], "second": _qids(level_id)[1]}
    ids = [names.get(q, q) for q in qids]
    done = tuple(names[q] for q in asked)
    said = said.replace("first_id", names["first"]).replace("second_id", names["second"])
    reason = chat.decision_refusal(_ask(level_id, *ids, message=message), _ctx(saved=level_id, asked=done))
    assert said in reason


@pytest.mark.parametrize("level_id", TWO)
def test_ask_of_questions_not_asked_yet_is_valid(level_id):
    first, second, third = _qids(level_id)[:3]
    ctx = _ctx(saved=level_id, asked=(first,))
    assert chat.decision_refusal(_ask(level_id, second, third), ctx) is None


def _draft(*cites, brief="A desk."):
    answered = [{"question_id": q, "turn_index": t} for q, t in cites]
    return _d(action="draft", answered=answered, features=["bookings"], brief=brief)


@pytest.mark.parametrize(
    "ctx, said",
    [
        (_ctx(turns=("a",)), levels.level_question()),
        (_ctx(saved=LEVELS[0], turns=("a",), facts=_facts(draft_refused=True)), "A draft is refused now"),
        (_ctx(saved=LEVELS[0], turns=("a",), start=1), "said nothing since the level was saved"),
    ],
)
def test_draft_is_refused_without_a_level_on_a_frozen_blueprint_or_with_nothing_said(ctx, said):
    assert said in chat.decision_refusal(_draft(), ctx)


@pytest.mark.parametrize("turn", [0, 5])
def test_draft_citing_a_turn_that_was_not_said_at_the_level_is_refused(turn):
    level_id = LEVELS[0]
    ctx = _ctx(saved=level_id, turns=("before", "after"), start=1)
    reason = chat.decision_refusal(_draft((_qids(level_id)[0], turn)), ctx)
    assert f"turn {turn} is not a user turn said at this level" in reason


@pytest.mark.parametrize("level_id", TWO)
def test_draft_citing_turns_said_at_the_level_is_valid(level_id):
    ctx = _ctx(saved=level_id, turns=("before", "after"), start=1)
    assert chat.decision_refusal(_draft((_qids(level_id)[0], 1)), ctx) is None


# -- asking the model -----------------------------------------------------------------


@pytest.mark.parametrize(
    "error, kind",
    [
        (ModelUnavailable(PAYMENT_REFUSED, "402"), PAYMENT_REFUSED),
        (ModelUnavailable(RATE_LIMITED, "429"), RATE_LIMITED),
        (RuntimeError("socket closed"), chat.NO_USABLE_ANSWER),
    ],
)
def test_a_provider_that_raises_is_a_typed_provider_refusal(error, kind):
    outcome = chat.decide(_Model(error), [], _ctx())
    assert outcome == chat.ProviderRefused(kind)


@pytest.mark.parametrize("message", ["Which build level?", "Which level do you want?"])
def test_a_valid_first_answer_is_the_decision_with_one_call(message):
    model = _Model({"action": "ask_level", "message": message})
    outcome = chat.decide(model, [{"role": "user", "content": "hi"}], _ctx())
    assert (outcome.action, outcome.message, len(model.seen)) == (chat.Action.ASK_LEVEL, message, 1)


@pytest.mark.parametrize(
    "first, reason",
    [
        ({"action": "ask", "message": "q?", "question_ids": ["x"]}, levels.level_question()),
        ("{broken", "not valid JSON"),
    ],
)
def test_a_refused_answer_goes_back_once_with_the_reason(first, reason):
    model = _Model(first, {"action": "ask_level", "message": "Which level?"})
    outcome = chat.decide(model, [{"role": "user", "content": "hi"}], _ctx())
    assert outcome.action is chat.Action.ASK_LEVEL
    retry = model.seen[1]
    assert retry[:1] == [{"role": "user", "content": "hi"}]
    assert retry[1]["role"] == "assistant"
    assert retry[-1]["content"].startswith("REFUSED: ") and reason in retry[-1]["content"]


@pytest.mark.parametrize(
    "second",
    [{"action": "reply", "message": ""}, {"action": "ask", "message": "q?", "question_ids": ["x"]}],
)
def test_a_model_that_still_does_not_comply_ends_as_a_refusal(second):
    model = _Model({"action": "reply", "message": ""}, second)
    outcome = chat.decide(model, [], _ctx())
    assert isinstance(outcome, chat.Refused) and outcome.reason
    assert len(model.seen) == 2


@pytest.mark.parametrize("kind", [PAYMENT_REFUSED, RATE_LIMITED])
def test_a_provider_refusal_on_the_retry_is_the_typed_refusal(kind):
    model = _Model({"action": "reply", "message": ""}, ModelUnavailable(kind, "x"))
    assert chat.decide(model, [], _ctx()) == chat.ProviderRefused(kind)


# -- the kernel ---------------------------------------------------------------------------


@pytest.mark.parametrize("proposed", [None, LEVELS[1]])
def test_without_a_saved_level_the_kernel_asks_the_level_question_only(proposed):
    kernel = chat.render_kernel(_ctx(proposed=proposed))
    rules = chat._golden_rules()
    assert kernel.startswith(rules)
    for rule in levels.golden_rules():
        assert rule in rules
    assert f'"{levels.level_question()}"' in kernel
    for lid in LEVELS:
        assert f"- {lid}: {levels.specs_head(lid)}" in kernel
        for q in levels.questions_for(lid):
            assert q["text"] not in kernel
    assert (f"The user named {proposed}" in kernel) is bool(proposed)


@pytest.mark.parametrize("level_id", LEVELS)
def test_with_a_saved_level_the_kernel_carries_its_specs_and_its_questions(level_id):
    qids = _qids(level_id)
    kernel = chat.render_kernel(_ctx(saved=level_id, asked=qids[:1]))
    assert levels.specs_text(level_id) in kernel
    assert levels.level_question() not in kernel
    for q in levels.questions_for(level_id):
        mark = " (asked)" if q["id"] == qids[0] else ""
        assert f"- [{q['id']}] {q['text']}{mark}\n" in kernel + "\n"
    assert f"{len(qids) - 1} of them not asked yet" in kernel
    excluded = levels.not_at_this_level(level_id)
    if excluded:
        assert "; ".join(excluded) in kernel
    else:
        assert "nothing is excluded at this level" in kernel


# -- what the model is shown ------------------------------------------------------------------


@pytest.mark.parametrize(
    "history, shown",
    [
        ([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}], "User: a\nFloor: b"),
        ([{"role": "user", "content": " "}, "junk", {"role": "user", "content": "c"}], "User: c"),
        ([], ""),
    ],
)
def test_the_conversation_inside_its_budget_is_every_turn(history, shown):
    assert chat.conversation(history) == shown


@pytest.mark.parametrize("old", [1, 3])
def test_older_turns_over_the_budget_are_dropped_and_counted(old):
    history = [{"role": "user", "content": "x" * 40} for _ in range(old)]
    history.append({"role": "user", "content": "newest"})
    text = chat.conversation(history, budget=45, tail=10)
    assert text == f"[{old} earlier turns dropped — ask rather than assume]\nUser: newest"


@pytest.mark.parametrize("size", [300, 500])
def test_a_newest_turn_over_the_budget_keeps_its_head_and_tail(size):
    body = "H" * 60 + "m" * (size - 120) + "T" * 60
    text = chat.conversation([{"role": "user", "content": body}], budget=200, tail=60)
    assert text.startswith("User: " + "H" * 60)
    assert text.endswith("T" * 60)
    assert f"[... {size - 200} characters cut from the middle" in text


def _uploads_level(allowed):
    return next(lid for lid in LEVELS if levels.allows_uploads(lid) is allowed)


@pytest.mark.parametrize("level_id", [None, "no-uploads"])
def test_documents_reach_the_chat_only_at_a_level_that_allows_uploads(level_id):
    level_id = _uploads_level(False) if level_id else None
    assert chat.document_digest(level_id, ["a contract"], ["c.pdf"]) == ""


@pytest.mark.parametrize(
    "chunks, files, shown",
    [
        (["one", "two", "three"], ["a.pdf", "a.pdf", "b.pdf"], ["[document:a.pdf] one two", "[document:b.pdf] three"]),
        (["lone", " "], [], ["[document:untitled upload] lone"]),
    ],
)
def test_documents_are_grouped_by_file_at_a_level_that_allows_uploads(chunks, files, shown):
    text = chat.document_digest(_uploads_level(True), chunks, files)
    assert text.splitlines() == [text.splitlines()[0], *shown]


@pytest.mark.parametrize("budget", [5, 9])
def test_documents_stay_inside_their_budget(budget):
    text = chat.document_digest(_uploads_level(True), ["0123456789", "abc"], ["a", "b"], budget=budget)
    assert text.splitlines()[1:] == ["[document:a] " + "0123456789"[:budget]]


@pytest.mark.parametrize("chunks", [[], ["", "  "]])
def test_no_document_text_is_no_digest(chunks):
    assert chat.document_digest(_uploads_level(True), chunks, ["a", "b"]) == ""


@pytest.mark.parametrize(
    "ctx, shown",
    [
        (_ctx(turns=("a",)), ""),
        (_ctx(saved=LEVELS[0], turns=("a",), start=1), ""),
        (
            _ctx(saved=LEVELS[0], turns=("a", "b", "c"), start=1),
            "USER TURNS AT THIS LEVEL (cite these numbers in answered):\n[1] b\n[2] c",
        ),
    ],
)
def test_the_turns_said_at_the_level_are_numbered_for_citation(ctx, shown):
    assert chat.numbered_level_turns(ctx) == shown


@pytest.mark.parametrize("digest", ["", "UPLOADED DOCUMENTS: x"])
def test_the_request_is_the_kernel_then_the_turns_parts(digest):
    ctx = _ctx(saved=LEVELS[0], turns=("a", "b"), start=1)
    messages = chat.chat_messages(ctx, "User: a", digest, "b")
    assert messages[0] == {"role": "system", "content": chat.render_kernel(ctx)}
    parts = [chat.render_facts(ctx.facts), digest, "CONVERSATION SO FAR:\nUser: a"]
    parts += [chat.numbered_level_turns(ctx), "USER MESSAGE:\nb"]
    assert messages[1] == {"role": "user", "content": "\n\n".join(p for p in parts if p)}
    assert ("\n\n\n\n" in messages[1]["content"]) is False

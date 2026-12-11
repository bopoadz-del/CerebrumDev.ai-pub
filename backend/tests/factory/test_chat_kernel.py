"""The chat kernel's intake text is rendered from the level data, level first."""

from __future__ import annotations

import pytest

import app.factory.build.level_specs as ls
import app.factory.platform_chat_llm as chat

LEVELS = ls.level_ids()


def _all_question_texts() -> set[str]:
    return {q["text"] for lid in LEVELS for q in ls.questions_for(lid)}


@pytest.mark.parametrize("level_id", [None, "", *LEVELS])
def test_golden_rules_come_first(level_id):
    text = chat.render_intake_kernel(level_id)
    rules = ls.golden_rules()
    positions = [text.index(rule) for rule in rules]
    assert positions == sorted(positions)
    assert positions[0] < text.index("INTAKE")


@pytest.mark.parametrize("level_id", [None, ""])
def test_no_level_asks_only_the_level_question(level_id):
    text = chat.render_intake_kernel(level_id)
    assert ls.level_question() in text
    for question in _all_question_texts():
        assert question not in text
    for item in ls.load_levels():
        assert item["id"] in text and item["goal"] in text


@pytest.mark.parametrize("level_id", LEVELS)
def test_level_asks_its_own_questions_and_no_higher_one(level_id):
    text = chat.render_intake_kernel(level_id)
    own = ls.questions_for(level_id)
    for q in own:
        assert f"[{q['id']}] {q['text']}" in text
    own_texts = {q["text"] for q in own}
    for question in _all_question_texts() - own_texts:
        assert question not in text
    assert f"Ask ONLY these {len(own)} questions" in text
    assert ls.level_question() not in text


@pytest.mark.parametrize("level_id", LEVELS)
def test_level_carries_its_specs_and_exclusions(level_id):
    text = chat.render_intake_kernel(level_id)
    assert ls.specs_text(level_id) in text
    for item in ls.not_at_this_level(level_id):
        assert item in text


@pytest.mark.parametrize("level_id", ["no-such-level", LEVELS[0].upper()])
def test_unknown_level_is_refused(level_id):
    with pytest.raises(KeyError):
        chat.render_intake_kernel(level_id)


# --- chat_brief.v1: the model cites, code attaches the user's words ---------

TURNS_A = ["A tool to book rooms, call it Roomer.", "Dana, front desk lead.", "Guests in, invoices out."]
TURNS_B = ["Track repairs.", "Sam the technician."]


@pytest.mark.parametrize("level_id", LEVELS)
@pytest.mark.parametrize("turns", [TURNS_A, TURNS_B])
def test_answers_are_the_cited_turns_word_for_word(level_id, turns):
    qids = [q["id"] for q in ls.questions_for(level_id)]
    answered = [{"question_id": qids[i], "turn_index": i} for i in range(len(turns))]
    brief = chat.build_chat_brief(level_id, turns, answered, ["booking"], ["payments"], "restated", 0)
    assert brief["schema"] == "chat_brief.v1"
    assert brief["level"] == level_id
    assert [a["text"] for a in brief["answers"]] == turns
    assert [a["question_id"] for a in brief["answers"]] == qids[: len(turns)]
    assert brief["features"] == ["booking"] and brief["out_of_scope"] == ["payments"]
    assert brief["text"] == "restated"


def _higher_only_question_ids(level_id):
    own = {q["id"] for q in ls.questions_for(level_id)}
    return sorted({q["id"] for lid in LEVELS for q in ls.questions_for(lid)} - own)


@pytest.mark.parametrize("level_id", [lid for lid in LEVELS if _higher_only_question_ids(lid)])
def test_a_question_of_another_level_is_refused(level_id):
    for qid in _higher_only_question_ids(level_id):
        with pytest.raises(chat.ChatBriefError):
            chat.build_chat_brief(
                level_id, TURNS_A, [{"question_id": qid, "turn_index": 0}], [], [], "", 0
            )


@pytest.mark.parametrize("bad_index", [-1, len(TURNS_A), 99])
@pytest.mark.parametrize("level_id", LEVELS)
def test_a_turn_that_does_not_exist_is_refused(level_id, bad_index):
    qid = ls.questions_for(level_id)[0]["id"]
    with pytest.raises(chat.ChatBriefError):
        chat.build_chat_brief(
            level_id, TURNS_A, [{"question_id": qid, "turn_index": bad_index}], [], [], "", 0
        )


@pytest.mark.parametrize(
    "raw",
    [
        "not a list",
        [["q", 0]],
        [{"question_id": "x"}],
        [{"question_id": "x", "turn_index": "0"}],
        [{"question_id": "x", "turn_index": True}],
        [{"question_id": 3, "turn_index": 0}],
    ],
)
def test_a_citation_of_the_wrong_shape_is_refused(raw):
    with pytest.raises(chat.ChatBriefError):
        chat._answered_of(raw)


@pytest.mark.parametrize(
    "raw,rows",
    [
        (None, []),
        ([], []),
        ([{"question_id": "a", "turn_index": 2}], [{"question_id": "a", "turn_index": 2}]),
    ],
)
def test_a_well_formed_citation_is_kept(raw, rows):
    assert chat._answered_of(raw) == rows


class _PD:
    def __init__(self, turns, level):
        self.elicitation_turns = list(turns)
        self.build_level = level


class _State:
    def __init__(self, turns, level=None):
        self.product_design = _PD(turns, level)


@pytest.mark.parametrize(
    "stored,message,expected",
    [
        (TURNS_A, "build now", [*TURNS_A, "build now"]),
        (TURNS_A, TURNS_A[-1], TURNS_A),
        ([], "first words", ["first words"]),
        (["  ", *TURNS_B], "", TURNS_B),
    ],
)
def test_user_turns_are_the_stored_lines_plus_the_current_one(stored, message, expected):
    assert chat.user_turns(_State(stored), message) == expected


@pytest.mark.parametrize("turns", [TURNS_A, TURNS_B])
def test_the_model_is_shown_the_turns_numbered(turns):
    text = chat._numbered_user_turns(turns, turns[-1])
    for n, t in enumerate(turns[:-1]):
        assert f"[{n}] {t}" in text
    assert turns[-1] not in text
    assert f"[{len(turns) - 1}] (the User message below)" in text
    assert chat._numbered_user_turns([], "x") == ""


@pytest.mark.parametrize("level_id", LEVELS)
@pytest.mark.parametrize("turn_index,ok", [(0, True), (2, True), (7, False)])
def test_decide_attaches_or_refuses_the_brief(monkeypatch, level_id, turn_index, ok):
    qid = ls.questions_for(level_id)[0]["id"]
    reply = {
        "action": "draft_platform",
        "brief": "restated",
        "answered": [{"question_id": qid, "turn_index": turn_index}],
        "features": ["f1"],
        "out_of_scope": ["o1"],
    }
    monkeypatch.setattr(chat, "_llm_json_call", lambda messages: reply)
    monkeypatch.setattr(chat, "_session_facts", lambda state: "")
    monkeypatch.setattr(chat, "_elicitation_facts", lambda state: "")
    monkeypatch.setattr(chat, "_store_inventory", lambda: "")
    monkeypatch.setattr(chat.platform_chat_flow, "uploaded_docs_digest", lambda state: "")
    monkeypatch.setattr(chat, "_conversation", lambda state, message: "")
    state = _State(TURNS_A[:2], level_id)
    if not ok:
        with pytest.raises(chat.ChatBriefError):
            chat.decide(state, TURNS_A[2])
        return
    decision = chat.decide(state, TURNS_A[2])
    assert decision["chat_brief"]["answers"] == [
        {"question_id": qid, "turn_index": turn_index, "text": TURNS_A[turn_index]}
    ]
    assert decision["chat_brief"]["level"] == level_id
    # No mark stored: only the message being decided is said after the level.
    assert decision["chat_brief"]["user_turns"] == [{"turn_index": 2, "text": TURNS_A[2]}]


# --- chat_brief.v1 user_turns: every user turn after the level was saved ----


@pytest.mark.parametrize("level_id", LEVELS)
@pytest.mark.parametrize("turns,start", [(TURNS_A, 0), (TURNS_A, 1), (TURNS_B, 1), (TURNS_B, 2)])
def test_user_turns_are_every_turn_from_the_level_start_verbatim(level_id, turns, start):
    brief = chat.build_chat_brief(level_id, turns, [], [], [], "", start)
    assert brief["user_turns"] == [
        {"turn_index": i, "text": turns[i]} for i in range(start, len(turns))
    ]


@pytest.mark.parametrize("bad_start", [-1, len(TURNS_A) + 1, True])
@pytest.mark.parametrize("level_id", LEVELS)
def test_a_level_start_outside_the_turns_is_refused(level_id, bad_start):
    with pytest.raises(chat.ChatBriefError):
        chat.build_chat_brief(level_id, TURNS_A, [], [], [], "", bad_start)


class _MarkPD:
    def __init__(self, level):
        self.elicitation_turns = []
        self.build_level = level
        self.level_turn_mark = None


class _MarkState:
    def __init__(self, level=None):
        self.product_design = _MarkPD(level)


@pytest.mark.parametrize("level_id", LEVELS)
@pytest.mark.parametrize("before", [TURNS_B[:1], TURNS_A])
def test_the_mark_is_the_first_turn_stored_while_a_level_is_saved(level_id, before):
    state = _MarkState()
    for line in before:
        chat.record_user_turn(state, line)
    assert state.product_design.level_turn_mark is None
    assert chat.level_turn_start(state) == len(before)
    state.product_design.build_level = level_id
    chat.record_user_turn(state, "after one")
    chat.record_user_turn(state, "after two")
    assert chat.level_turn_start(state) == len(before)
    assert state.product_design.elicitation_turns == [*before, "after one", "after two"]


@pytest.mark.parametrize("level_id", LEVELS)
@pytest.mark.parametrize("first", ["one", "a first line"])
def test_a_turn_stored_with_no_level_clears_the_mark(level_id, first):
    state = _MarkState(level_id)
    chat.record_user_turn(state, first)
    assert chat.level_turn_start(state) == 0
    state.product_design.build_level = None
    chat.record_user_turn(state, "level cleared")
    state.product_design.build_level = level_id
    assert chat.level_turn_start(state) == 2
    chat.record_user_turn(state, "level saved again")
    assert chat.level_turn_start(state) == 2


# --- the kernel's shape: golden rules first, questions word for word ---------


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_level_questions_are_asked_word_for_word(level_id):
    text = chat.render_intake_kernel(level_id)
    assert "word for word as written" in text
    assert "in their own words" not in text


@pytest.mark.parametrize("level_id", [None, *LEVELS])
def test_the_chat_kernel_opens_with_the_golden_rules(level_id):
    text = chat.render_chat_kernel(level_id)
    assert text.startswith("GOLDEN RULES")
    assert text.index(ls.golden_rules()[-1]) < text.index("Actions:") < text.index("INTAKE.")


@pytest.mark.parametrize("level_id", [None, ""])
def test_each_level_choice_carries_its_goal_cap_and_tier(level_id):
    text = chat.render_intake_kernel(level_id)
    for lid in LEVELS:
        assert f"- {lid}: {ls.specs_head(lid)}" in text
        assert ls.specs_head(lid) == ls.specs_text(lid).split("\n")[0]


class _ProposalPD:
    def __init__(self, proposal):
        self.intake_proposal = proposal
        self.build_level = None


class _ProposalState:
    def __init__(self, proposal):
        self.product_design = _ProposalPD(proposal)


@pytest.mark.parametrize("proposed", LEVELS)
def test_a_level_awaiting_save_is_said_by_its_id_not_asked_again(proposed):
    state = _ProposalState({"build_level": proposed})
    assert chat.proposed_level(state) == proposed
    text = chat.render_intake_kernel(chat.saved_level(state), chat.proposed_level(state))
    assert f"The user chose {proposed}; it waits for the user to press Save." in text
    assert f"The user chose {proposed}" not in chat.render_intake_kernel(None)


@pytest.mark.parametrize("proposal", [None, {}, {"build_level": "light"}, {"country": "ZQ"}])
def test_no_proposed_level_without_one_from_the_data(proposal):
    assert chat.proposed_level(_ProposalState(proposal)) is None


@pytest.mark.parametrize("value", [*LEVELS, "light", "", None, " pilot", "PILOT"])
def test_one_rule_decides_whether_a_level_is_chosen(value):
    """The chat and the run actions read the same rule: an id from the data."""
    from app.factory.floor_actions import require_build_level

    chosen = value in LEVELS
    state = _State([], value)
    assert chat.saved_level(state) == (value if chosen else None)
    assert (ls.chosen_level(value) is None) is not chosen
    refused = require_build_level(state.product_design)
    assert (refused is None) is chosen
    if refused is not None:
        assert refused["summary"].endswith(ls.level_question())
        for lid in LEVELS:
            assert lid in refused["summary"]


# --- guards the mutation gate found untested ---------------------------------

from types import SimpleNamespace  # noqa: E402


@pytest.mark.parametrize(
    "state",
    [SimpleNamespace(product_design=None), SimpleNamespace(product_design=SimpleNamespace(blueprint=None))],
)
def test_no_blueprint_reads_no_store_for_kit_facts(monkeypatch, state):
    """With no blueprint there is no vertical to match, so the Store is not read."""
    import app.factory.blocks_source as blocks_source

    calls = []
    monkeypatch.setattr(blocks_source, "resolve_blocks_root", lambda *a, **k: calls.append(1))
    text = chat._reasoning_kit_facts(state)
    assert calls == []
    assert text


@pytest.mark.parametrize("raw", [5, "q1", {"question_id": "q1", "turn_index": 0}])
def test_answered_that_is_not_a_list_is_refused_as_such(raw):
    with pytest.raises(chat.ChatBriefError, match="answered must be a list"):
        chat._answered_of(raw)


@pytest.mark.parametrize("message", ["", "   ", None])
def test_a_blank_line_is_not_stored(message):
    pd = SimpleNamespace(elicitation_turns=[], level_turn_mark=None, build_level=None)
    chat.receive_user_turn(SimpleNamespace(product_design=pd), message)
    assert pd.elicitation_turns == []


@pytest.mark.parametrize("message", ["hello there", "build me a clinic tool"])
def test_a_line_with_no_session_design_is_dropped_without_error(message):
    assert chat.receive_user_turn(SimpleNamespace(product_design=None), message) is None


@pytest.mark.parametrize("message", ["hello", "what is the status?"])
def test_a_turn_the_chat_does_not_orchestrate_asks_no_model(monkeypatch, message):
    asked = []
    monkeypatch.setattr(chat, "should_orchestrate", lambda state, msg: False)
    monkeypatch.setattr(chat, "try_decide", lambda state, msg: asked.append(msg) or {"action": "reply"})
    monkeypatch.setattr(chat, "apply_decision", lambda state, msg, decision: {"applied": True})
    assert chat.try_handle(SimpleNamespace(product_design=None), message) is None
    assert asked == []

"""The Architect's level-aware draft: no model is called; the LLM is a recorded callable."""

from __future__ import annotations

import pytest

import app.factory.architect_draft as architect_draft
import app.factory.build.level_specs as level_specs
from app.factory.architect_order import DraftOverLimit, InvalidRequirementRef
from app.factory.requirement_provenance import MAX_RETRIES


def _brief(lines):
    return {
        "level": "x",
        "answers": [{"question_id": f"q{i}", "turn_index": 2 * i + 1, "text": t} for i, t in enumerate(lines)],
        "user_turns": [{"turn_index": 2 * i + 1, "text": t} for i, t in enumerate(lines)],
        "features": [],
        "out_of_scope": [],
        "text": " / ".join(lines),
    }


BRIEFS = [
    ["first ask: record each job", "second ask: one tester", "third ask: data in, report out"],
    ["only ask A", "only ask B"],
]


def _draft(level_id, count, refs=(1,)):
    return {
        "level": level_id,
        "product_name": "P",
        "summary": "s",
        "capabilities": [
            {"id": f"c{i}", "description": "d", "origin": "user", "requirement_refs": list(refs), "blocks": []}
            for i in range(count)
        ],
    }


class _Llm:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


@pytest.mark.parametrize("level_id", ["prototype", "production"])
def test_prompt_carries_the_levels_specs_limit_and_outside_list(level_id):
    system = architect_draft.draft_messages(_brief(BRIEFS[0]), level_id, ["- blk_a: for: x"])[0]["content"]
    assert level_specs.specs_text(level_id) in system
    for item in level_specs.not_at_this_level(level_id):
        assert f"- {item}" in system
    assert f"At most {level_specs.max_capabilities(level_id)} capabilities" in system
    for rule in level_specs.golden_rules():
        assert rule in system
    assert "- blk_a: for: x" in system


@pytest.mark.parametrize("lines", BRIEFS)
def test_user_lines_are_numbered_in_turn_order(lines):
    brief = _brief(lines)
    brief["user_turns"].reverse()
    user = architect_draft.draft_messages(brief, "pilot", [])[1]["content"]
    for n, line in enumerate(lines, 1):
        assert f"{n}. {line}" in user
    assert architect_draft.user_lines(brief) == lines


@pytest.mark.parametrize(
    "follow_up, at",
    [("and every job needs a photo", 4), ("call it Yard Book", 100)],
)
def test_a_user_turn_that_answers_no_question_is_numbered(follow_up, at):
    # Ruling 6.9 Q1: every user turn after the level counts, not the answers alone.
    brief = _brief(BRIEFS[1])  # turns 1 and 3 answer questions
    brief["user_turns"].append({"turn_index": at, "text": follow_up})
    brief["user_turns"].append({"turn_index": at + 1, "text": "   "})
    assert architect_draft.user_lines(brief) == BRIEFS[1] + [follow_up]
    user = architect_draft.draft_messages(brief, "pilot", [])[1]["content"]
    assert f"3. {follow_up}" in user


@pytest.mark.parametrize("turns", [None, "not a list"])
def test_a_brief_without_user_turns_is_refused_and_nothing_is_asked(turns):
    brief = _brief(BRIEFS[0])
    if turns is None:
        del brief["user_turns"]
    else:
        brief["user_turns"] = turns
    llm = _Llm([_draft("pilot", 1)])
    with pytest.raises(architect_draft.ChatBriefMalformed):
        architect_draft.draft_order(brief, "pilot", [], llm)
    assert llm.seen == []


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_over_limit_goes_back_to_the_llm_and_is_never_cut(level_id):
    limit = level_specs.max_capabilities(level_id)
    llm = _Llm([_draft(level_id, limit + 1), _draft(level_id, limit)])
    order = architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert len(order.capabilities) == limit
    assert len(llm.seen) == 2
    assert f"the limit is {limit}" in llm.seen[1][-1]["content"]


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_still_over_after_the_allowance_is_refused_typed(level_id):
    limit = level_specs.max_capabilities(level_id)
    llm = _Llm([_draft(level_id, limit + 3)] * (MAX_RETRIES + 1))
    with pytest.raises(architect_draft.DraftRefused) as info:
        architect_draft.draft_order(_brief(BRIEFS[1]), level_id, [], llm)
    assert isinstance(info.value.reason, DraftOverLimit)
    assert info.value.reason.count == limit + 3
    assert len(llm.seen) == MAX_RETRIES + 1


@pytest.mark.parametrize("lines", BRIEFS)
def test_requirements_are_the_users_words_by_reference(lines):
    reply = _draft("pilot", 1, refs=(len(lines),))
    reply["capabilities"][0]["requirements"] = ["typed by the model"]
    order = architect_draft.draft_order(_brief(lines), "pilot", [], _Llm([reply]))
    assert order.capabilities[0].requirements == [lines[-1]]
    assert order.unassigned_requirements == lines[:-1]


@pytest.mark.parametrize("bad_ref", [0, 9])
def test_a_cited_line_that_does_not_exist_is_returned(bad_ref):
    llm = _Llm([_draft("pilot", 1, refs=(bad_ref,)), _draft("pilot", 1, refs=(1,))])
    order = architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    assert order.capabilities[0].requirements == [BRIEFS[1][0]]
    assert f"cites user line {bad_ref}" in llm.seen[1][-1]["content"]
    with pytest.raises(architect_draft.DraftRefused) as info:
        architect_draft.draft_order(
            _brief(BRIEFS[1]), "pilot", [], _Llm([_draft("pilot", 1, refs=(bad_ref,))] * (MAX_RETRIES + 1))
        )
    assert isinstance(info.value.reason, InvalidRequirementRef)


@pytest.mark.parametrize("level_id, other", [("prototype", "production"), ("pilot", "prototype")])
def test_a_draft_for_another_level_is_returned(level_id, other):
    llm = _Llm([_draft(other, 1), _draft(level_id, 1)])
    order = architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert order.level == level_id
    assert f"the chosen level is {level_id!r}" in llm.seen[1][-1]["content"]


@pytest.mark.parametrize("level_id", ["prototype", "production"])
def test_no_llm_drafts_nothing(level_id):
    with pytest.raises(architect_draft.ArchitectUnavailable):
        architect_draft.draft_order(_brief(BRIEFS[0]), level_id, ["- blk_a: for: x"], None)


@pytest.mark.parametrize("blocks", [["- blk_a: for: x"], ["- blk_a: for: x", "- blk_b: for: y"]])
def test_an_unknown_block_pick_stays_in_the_order(blocks):
    reply = _draft("pilot", 1)
    reply["capabilities"][0]["blocks"] = [{"block_id": "not_in_store", "usage": "partial", "suggestion": "wrap"}]
    order = architect_draft.draft_order(_brief(BRIEFS[0]), "pilot", blocks, _Llm([reply]))
    assert [b.block_id for b in order.capabilities[0].blocks] == ["not_in_store"]


@pytest.mark.parametrize("lines", BRIEFS)
def test_a_user_capability_citing_no_line_goes_back_once(lines):
    unbacked = _draft("pilot", 2, refs=())
    backed = _draft("pilot", 2, refs=(len(lines),))
    llm = _Llm([unbacked, backed])
    order = architect_draft.draft_order(_brief(lines), "pilot", [], llm)
    assert len(llm.seen) == 2
    assert "cite no USER LINE: c0, c1" in llm.seen[1][-1]["content"]
    assert [c.requirements for c in order.capabilities] == [[lines[-1]], [lines[-1]]]


@pytest.mark.parametrize("count", [1, 3])
def test_a_second_unbacked_reply_is_recorded_as_it_stands(count):
    reply = _draft("prototype", count, refs=())
    llm = _Llm([reply, reply, reply])
    order = architect_draft.draft_order(_brief(BRIEFS[0]), "prototype", [], llm)
    assert len(llm.seen) == 2
    assert architect_draft.unbacked_user_capabilities(order) == [f"c{i}" for i in range(count)]


@pytest.mark.parametrize("origin, expected_calls", [("architect", 1), ("user", 2)])
def test_only_user_origin_is_returned_for_citing_no_line(origin, expected_calls):
    reply = _draft("pilot", 1, refs=())
    reply["capabilities"][0]["origin"] = origin
    llm = _Llm([reply, reply])
    architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    assert len(llm.seen) == expected_calls


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_the_one_return_does_not_spend_the_retry_allowance(level_id):
    limit = level_specs.max_capabilities(level_id)
    over = _draft(level_id, limit + 1)
    replies = [_draft(level_id, 1, refs=())] + [over] * MAX_RETRIES + [_draft(level_id, 1)]
    llm = _Llm(replies)
    order = architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert len(llm.seen) == MAX_RETRIES + 2
    assert order.capabilities[0].requirements == [BRIEFS[0][0]]

"""The Architect's level-aware draft: no model is called; the LLM is a recorded callable."""

from __future__ import annotations

import importlib.util
import json

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.level_checks as level_checks
import app.factory.flow.levels as levels
from app.factory.flow import brief_compiler, collector, factory_stamp
from app.factory.flow.architect_order import DraftOverLimit, InvalidRequirementRef, load_order, write_order
from app.factory.flow.architect_draft import MAX_RETRIES
from app.factory.flow.store import REGISTRY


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


LOCALES = [{"country": "AE", "currency": "AED"}, {"country": "KE", "currency": "KES"}, None]


@pytest.mark.parametrize("locale", LOCALES)
def test_the_country_and_currency_the_user_stated_reach_the_product(tmp_path, monkeypatch, locale):
    """The stamp was ready and nothing gave it the pair, so a delivered product
    answered an error on money until an operator set two settings. The
    Architect's reply, through the order on disk and the Collector, to the
    settings the product itself reads; with none stated, it still refuses."""
    for name in ("PLATFORM_COUNTRY", "PLATFORM_CURRENCY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "store" / REGISTRY).mkdir(parents=True)
    llm = _Llm([{**_draft("pilot", 1), "locale": locale}])
    order = architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    write_order(tmp_path, order)
    collector.collect(load_order(tmp_path), tmp_path / "store", tmp_path)
    stamped = tmp_path / factory_stamp.STAMPED_RELPATH
    assert (stamped / factory_stamp.LOCALE_NAME).is_file() is (locale is not None)
    spec = importlib.util.spec_from_file_location("stamped_money", stamped / factory_stamp.MONEY_NAME)
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    if locale is None:
        with pytest.raises(settings.MoneySettingMissing, match="PLATFORM_COUNTRY"):
            settings.country()
    else:
        assert {"country": settings.country(), "currency": settings.currency()} == locale
    assert '"locale": {"country"' in llm.seen[0][0]["content"]


@pytest.mark.parametrize("bad", [{"country": "Kenya", "currency": "KES"}, {"country": "KE", "currency": "kes"}, {"country": "KE"}])
def test_a_pair_that_is_not_the_two_codes_goes_back_to_the_architect(bad):
    llm = _Llm([{**_draft("pilot", 1), "locale": bad}, {**_draft("pilot", 1), "locale": LOCALES[1]}])
    order = architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    assert order.locale.model_dump() == LOCALES[1] and len(llm.seen) == 2
    assert "locale" in llm.seen[1][-1]["content"]


@pytest.mark.parametrize("level_id", ["prototype", "production"])
def test_prompt_carries_the_levels_specs_limit_and_outside_list(level_id):
    system = architect_draft.draft_messages(_brief(BRIEFS[0]), level_id, ["- blk_a: for: x"])[0]["content"]
    assert levels.specs_text(level_id) in system
    for item in levels.not_at_this_level(level_id):
        assert f"- {item}" in system
    assert f"At most {levels.max_capabilities(level_id)} capabilities" in system
    for rule in levels.golden_rules():
        assert rule in system
    assert "- blk_a: for: x" in system
    held = [check.requirement for check in level_checks.checks_for(level_id, frozenset(level_checks.Fact))]
    assert held and all(f"- {line}" in system for line in held)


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
    limit = levels.max_capabilities(level_id)
    llm = _Llm([_draft(level_id, limit + 1), _draft(level_id, limit)])
    order = architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert len(order.capabilities) == limit
    assert len(llm.seen) == 2
    assert f"the limit is {limit}" in llm.seen[1][-1]["content"]


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_still_over_after_the_allowance_is_refused_typed(level_id):
    limit = levels.max_capabilities(level_id)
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
def test_an_unbacked_user_capability_on_every_reply_is_refused_never_recorded(count):
    # Golden rule 3: a capability marked as the user's is never recorded without the user's line.
    reply = _draft("prototype", count, refs=())
    llm = _Llm([reply] * (MAX_RETRIES + 1))
    with pytest.raises(architect_draft.DraftRefused) as info:
        architect_draft.draft_order(_brief(BRIEFS[0]), "prototype", [], llm)
    assert info.value.attempts == MAX_RETRIES + 1
    assert len(llm.seen) == MAX_RETRIES + 1
    unbacked = ", ".join(f"c{i}" for i in range(count))
    assert f"cite no USER LINE: {unbacked}" in str(info.value.reason)
    for returned in llm.seen[1:]:
        assert f"cite no USER LINE: {unbacked}" in returned[-1]["content"]


@pytest.mark.parametrize("origin, expected_calls", [("architect", 1), ("user", MAX_RETRIES + 1)])
def test_only_user_origin_is_returned_for_citing_no_line(origin, expected_calls):
    reply = _draft("pilot", 1, refs=())
    reply["capabilities"][0]["origin"] = origin
    llm = _Llm([reply] * (MAX_RETRIES + 1))
    if origin == "architect":
        order = architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
        assert order.capabilities[0].requirements == []
    else:
        with pytest.raises(architect_draft.DraftRefused):
            architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    assert len(llm.seen) == expected_calls


@pytest.mark.parametrize("level_id", ["prototype", "pilot"])
def test_the_unbacked_return_spends_the_retry_allowance(level_id):
    limit = levels.max_capabilities(level_id)
    over = _draft(level_id, limit + 1)
    replies = [_draft(level_id, 1, refs=())] + [over] * MAX_RETRIES + [_draft(level_id, 1)]
    llm = _Llm(replies)
    with pytest.raises(architect_draft.DraftRefused) as info:
        architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert isinstance(info.value.reason, DraftOverLimit)
    assert len(llm.seen) == MAX_RETRIES + 1


@pytest.mark.parametrize("as_text", [False, True])
@pytest.mark.parametrize("level_id, other", [("prototype", "production"), ("pilot", "prototype")])
def test_the_orders_level_is_the_chosen_level_written_by_code(level_id, other, as_text):
    # The typed level is compared when present; the recorded level is always the caller's.
    typed_other = _draft(other, 1)
    omitted = _draft(level_id, 1)
    del omitted["level"]
    replies = [typed_other, omitted]
    if as_text:
        replies = [json.dumps(r) for r in replies]
    llm = _Llm(replies)
    order = architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert order.level == level_id
    assert len(llm.seen) == 2
    assert f"the draft says level {other!r}, but the chosen level is {level_id!r}" in llm.seen[1][-1]["content"]


@pytest.mark.parametrize(
    "bad, reason",
    [("not json at all", "the draft is not valid JSON"), ("[1, 2]", "the draft must be a JSON object, not list")],
)
def test_a_reply_that_is_not_an_object_is_returned_with_the_reason(bad, reason):
    llm = _Llm([bad, _draft("pilot", 1)])
    order = architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    assert order.level == "pilot"
    assert reason in llm.seen[1][-1]["content"]


@pytest.mark.parametrize("level_id", ["no_such_level", "level_x9"])
def test_an_unknown_level_is_refused_typed_before_any_call(level_id):
    llm = _Llm([_draft(level_id, 1)])
    with pytest.raises(architect_draft.UnknownBuildLevel) as info:
        architect_draft.draft_order(_brief(BRIEFS[0]), level_id, [], llm)
    assert repr(level_id) in str(info.value)
    assert llm.seen == []


@pytest.mark.parametrize("index", ["missing", None, "not a number"])
def test_a_turn_without_turn_index_is_refused_typed_before_any_call(index):
    brief = _brief(BRIEFS[0])
    if index == "missing":
        del brief["user_turns"][1]["turn_index"]
    else:
        brief["user_turns"][1]["turn_index"] = index
    llm = _Llm([_draft("pilot", 1)])
    with pytest.raises(architect_draft.ChatBriefMalformed) as info:
        architect_draft.draft_order(brief, "pilot", [], llm)
    assert "turn_index" in str(info.value)
    assert llm.seen == []


RECORDS = [
    [{"record": "loaf order", "once_only": ["an order is paid once"], "only_forward": [], "needs_first": ["a customer"], "ends": ["collected", "cancelled, and the deposit is given back"]}],
    [{"record": "library card", "once_only": [], "only_forward": ["its number of loans"], "needs_first": [], "ends": ["handed in"]},
     {"record": "loan", "once_only": ["a book is lent to one reader at a time"], "only_forward": [], "needs_first": ["a card"], "ends": ["returned"]}],
]


@pytest.mark.parametrize("records", RECORDS)
def test_the_rules_of_each_record_go_from_the_reply_to_the_writers_brief(tmp_path, records):
    """The Architect says what must stay true of this user's records; the order keeps
    it on disk and the Writer is told every line of it."""
    llm = _Llm([{**_draft("pilot", 1), "records": records}])
    write_order(tmp_path, architect_draft.draft_order(_brief(BRIEFS[0]), "pilot", [], llm))
    order = load_order(tmp_path)
    assert [r.model_dump() for r in order.records] == records
    assert '"once_only"' in llm.seen[0][0]["content"] and "- records are the rules of this user's business" in llm.seen[0][0]["content"]
    told = brief_compiler.compile_brief(order, collector.Collection(uses=[])).split("## The rules of each record")[1].split("\n\n")[0]
    lines = [(r["record"], line) for r in records for kind in ("once_only", "only_forward", "needs_first", "ends") for line in r[kind]]
    assert len(told.splitlines()) == 1 + len(lines)
    assert all(any(t.startswith(f"- {name}, ") and t.endswith(f": {line}") for t in told.splitlines()) for name, line in lines)


@pytest.mark.parametrize("bad, why", [
    ([{"record": ""}], "records.0.record"),
    ([{"record": "loan", "ends": [""]}], "records.0.ends.0"),
    ([{"record": "loan"}, {"record": "loan"}], "more than once"),
])
def test_records_that_cannot_be_read_go_back_to_the_architect(bad, why):
    llm = _Llm([{**_draft("pilot", 1), "records": bad}, _draft("pilot", 1)])
    order = architect_draft.draft_order(_brief(BRIEFS[1]), "pilot", [], llm)
    assert order.records == [] and len(llm.seen) == 2 and why in llm.seen[1][-1]["content"]
    assert "rules of each record" not in brief_compiler.compile_brief(order, collector.Collection(uses=[]))

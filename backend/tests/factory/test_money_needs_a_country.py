"""A platform that handles money is built for the user's country and currency.

FinOps (sess_065fc3eac75c4f62) was a finance platform for a Dubai business.
The brief never named a country, the Floor chat never asked, and the coding
agent hardcoded UK VAT (``STANDARD_VAT_RATE = 0.2``) and GBP -- so every
net/VAT split was wrong for the UAE (5%, AED). Two layers now: the chat asks
where they operate and in what currency, and the writer never guesses when
the brief still does not say.

The chat's questions come from the level data (``standards/build_levels.json``):
a level whose questions carry the country-and-currency question has it asked
in its rendered intake kernel, and the user's answer reaches the Architect
word for word in ``chat_brief.v1``; a level whose data leaves money out never
asks it and says so in its not-at-this-level line.
"""

from __future__ import annotations

import pytest

from app.factory.build import level_specs
from app.factory.build.writer_prompt import PROMPT_VERSION, render_writer_prompt
from app.factory.platform_chat_llm import _SYSTEM, build_chat_brief, render_intake_kernel

#: The stable id of the country-and-currency question in the level data.
MONEY_QUESTION_ID = "country_currency"


def _money_question(level_id: str):
    return next(
        (q for q in level_specs.questions_for(level_id) if q["id"] == MONEY_QUESTION_ID), None
    )


#: Levels whose data asks country and currency, and levels whose data does not.
MONEY_LEVELS = [lv for lv in level_specs.level_ids() if _money_question(lv)]
OTHER_LEVELS = [lv for lv in level_specs.level_ids() if not _money_question(lv)]
#: The question's own text, as the level data words it.
MONEY_TEXTS = {_money_question(lv)["text"] for lv in MONEY_LEVELS}


class _Blueprint:
    product_id = "finops"
    product_name = "FinOps Central"
    vertical = "finops"
    summary = "finance operations"


def _writer() -> str:
    return render_writer_prompt(_Blueprint(), brief="a finance platform")


def test_the_level_data_carries_the_money_question():
    assert MONEY_LEVELS, "no level asks country and currency"


@pytest.mark.parametrize("level_id", MONEY_LEVELS)
def test_the_chat_asks_where_they_operate_and_in_what_currency(level_id):
    question = _money_question(level_id)
    kernel = render_intake_kernel(level_id)
    assert f"[{question['id']}] {question['text']}" in kernel


@pytest.mark.parametrize("level_id", [*OTHER_LEVELS, None])
def test_a_level_without_the_money_question_never_asks_it(level_id):
    kernel = render_intake_kernel(level_id)
    for text in MONEY_TEXTS:
        assert text not in kernel
    if level_id is None:
        # No level saved: only the level question is asked.
        assert level_specs.level_question() in kernel
        return
    excluded = level_specs.not_at_this_level(level_id)
    assert excluded, f"{level_id} neither asks nor excludes money"
    assert "Not at this level (never ask about these, never draft them): " + "; ".join(
        excluded
    ) in kernel


def test_the_drafted_brief_never_guesses_what_was_not_said():
    draft = _SYSTEM[_SYSTEM.index("- draft_platform:"): _SYSTEM.index("- start_coder:")]
    assert "never a guess" in draft


@pytest.mark.parametrize("level_id", MONEY_LEVELS)
@pytest.mark.parametrize(
    "answer",
    ["We operate in the UAE and invoice in AED.", "Kenya, and we bill in KES."],
)
def test_the_country_answer_reaches_the_architect_word_for_word(level_id, answer):
    turns = ["A finance platform for our accounts team.", answer]
    cited = build_chat_brief(
        level_id,
        turns,
        [{"question_id": MONEY_QUESTION_ID, "turn_index": 1}],
        [],
        [],
        "a finance platform",
        0,
    )
    assert cited["level"] == level_id
    assert cited["answers"] == [
        {"question_id": MONEY_QUESTION_ID, "turn_index": 1, "text": answer}
    ]
    # Not answered: nothing is filled in on the user's behalf.
    unanswered = build_chat_brief(level_id, turns[:1], [], [], [], "a finance platform", 0)
    assert unanswered["answers"] == []


def test_the_writer_takes_money_rules_from_the_brief():
    text = _writer()
    assert "MONEY (country, currency, tax):" in text
    assert "come\n  from the BRIEF" in text or "from the BRIEF" in text


def test_the_writer_never_invents_a_country_the_brief_did_not_give():
    text = _writer()
    assert "Never hardcode a country's tax" in text
    assert "no default value" in text
    assert "README.md" in text


def test_the_prompt_version_records_the_money_change():
    # MONEY arrived in v6; later versions must keep it.
    assert int(PROMPT_VERSION.rsplit(".v", 1)[1]) >= 6
    assert _writer().startswith(f"<!-- {PROMPT_VERSION} -->")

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

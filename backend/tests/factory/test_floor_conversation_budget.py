"""What of the conversation the Floor model is shown."""
from __future__ import annotations

import types

from app.factory import platform_chat_llm


def _history(*turns):
    return types.SimpleNamespace(chat_history=[
        {"role": role, "content": content} for role, content in turns])


def test_a_long_pasted_brief_survives_the_next_turn_verbatim():
    """The current message goes in full, so a long brief was understood ONCE and
    then shredded to its first 600 characters on every turn after. The model asked
    again for what it had been told, or drafted on assumptions."""
    brief = ("Our fit-out business: we price per package, our market is Dubai, and "
             "the quality bands are basic, standard, premium, super-prime. " * 120).strip()
    assert len(brief) > 10_000

    shown = platform_chat_llm._conversation(
        _history(("user", brief), ("assistant", "Noted.")), "and the rates?")

    assert brief in shown, "the brief was truncated in the history the model sees"
    assert "elided" not in shown and "dropped" not in shown


def test_the_conversation_stays_inside_its_budget_and_says_what_it_dropped():
    turns = [("user", "x" * 30_000) for _ in range(10)]
    shown = platform_chat_llm._conversation(_history(*turns), "next")

    assert len(shown) <= platform_chat_llm._CONVERSATION_BUDGET_CHARS + 500
    assert "dropped to fit the context budget" in shown
    assert "ask rather than assume" in shown, (
        "a trimmed conversation must not read as the whole of what it was told"
    )


def test_one_turn_bigger_than_the_budget_keeps_its_start_and_its_end():
    """The end of a long brief is where the asks are. Keeping only the head loses
    the part that was the point of sending it."""
    huge = "START-OF-BRIEF" + ("y" * 200_000) + "AND-IT-MUST-HANDLE-VAT"
    shown = platform_chat_llm._conversation(_history(("user", huge)), "next")

    assert "START-OF-BRIEF" in shown
    assert shown.rstrip().endswith("AND-IT-MUST-HANDLE-VAT")
    assert "elided from the middle" in shown
    assert len(shown) <= platform_chat_llm._CONVERSATION_BUDGET_CHARS + 500


def test_the_budget_is_big_enough_to_be_worth_calling_a_budget():
    """A regression guard on the numbers themselves: 600 characters per turn was the
    defect, and a future 'tidy-up' that restores a small per-turn cap would bring it
    back silently."""
    assert platform_chat_llm._CONVERSATION_BUDGET_CHARS >= 100_000
    assert platform_chat_llm._HISTORY_TURNS >= 40
    assert not hasattr(platform_chat_llm, "_HISTORY_TURN_CHARS"), (
        "the per-turn cap is the wrong shape: it mutilates the longest turn, which "
        "is the one most worth keeping"
    )

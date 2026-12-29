"""The Architect is taught to take the user's rules on one record together.

In a real run "no invoice before delivery" and "half is charged on a late cancel" were both
kept, and the half could never be billed. This is teaching alone: no check judges a rule. The
two talks here are of unlike products, and the teaching's example is of a third kind.
"""

from __future__ import annotations

import pytest

from app.factory.flow import architect_draft, levels

TALKS = [
    ("We hire out boats. The deposit goes back when the boat is back.", "A boat that sinks is written off the same day."),
    ("A choir's ticket shop. A ticket is sent when the concert is confirmed.", "Whoever cancels before that pays a fee with the ticket."),
]


def _asked(level_id, turns):
    brief = {"level": level_id, "user_turns": [{"turn_index": n, "text": said} for n, said in enumerate(turns)], "text": "\n".join(turns)}
    return architect_draft.draft_messages(brief, level_id, [])


@pytest.mark.parametrize("turns", TALKS)
@pytest.mark.parametrize("level_id", levels.level_ids())
def test_the_architect_is_asked_whether_each_rule_can_still_be_done_when_the_other_has_happened(level_id, turns):
    system, user = (message["content"] for message in _asked(level_id, turns))
    told = " ".join(system.split())
    assert "Two rules can each be right and still shut each other out." in told
    assert "when this has happened, can what the other lines promise still be done, and by which step?" in told
    assert "as a question to the user" in told and "Keep both rules" in told
    assert all(line in user for line in turns)


@pytest.mark.parametrize("turns", TALKS)
def test_the_example_is_of_a_business_of_its_own(turns):
    system = _asked("pilot", turns)[0]["content"]
    example = system[system.index("An example, a kennel."):system.index("- Documents the user uploaded")].lower()
    assert not any(word in example for word in ("invoice", "delivery", "cancel", "boat", "ticket", "quote", "dish"))

"""Prompt v21: every line v19/v20 added to the writer's prompt is still there,
and each is said ONCE (owner, 1 Dec: re-arrange the lines, do not remove them).

One anchor per row of the re-arrangement table (rows 1-16); a row that was a
duplicate of another shares its anchor. Text is compared with its whitespace
collapsed, so a re-wrapped line is the same sentence. Every product name and
id below is invented.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.factory.build import money_contract
from app.factory.build.writer_prompt import SPECIALISTS_HEAD, render_writer_prompt

BPS = [
    SimpleNamespace(product_id="quillon-desk", product_name="Quillon Desk", vertical="logistics",
                    summary="parcel files", capabilities=[], ui_modules=["dock_board"]),
    SimpleNamespace(product_id="verrin_ops", product_name="Verrin Ops", vertical="ceramics",
                    summary="kiln logs", capabilities=[], ui_modules=["kiln_wall", "map"]),
]

#: row -> the sentences that carry it (each must appear exactly once).
ROWS = {
    1: ("every control you ship in frontend/ (a form that submits, a button that acts, a table or panel "
        "that loads) calls a real capability route of this product",
        "Never emit a placeholder or example route"),
    2: ("the routes come from the BRIEF's capability ids, so they are known before the handlers are written",),
    3: ("every route the UI calls must answer -- the gate boots the product and calls them",),
    4: ("list every route your UI's code calls and call each one IN PROCESS, through the app's test client",),
    5: ("NEVER START THE PRODUCT AS A SERVER", "give any command that could wait a time limit"),
    6: ("When ``tests/test_ui_operator_flow.py`` is in your checkout, run it as well",),
    7: ("alone, after the self-check, every time you change the UI or a route it calls",
        "run it as that section says"),
    8: ("SHARE THE CAPABILITIES OUT", "``STEP n [BACKEND 2 of 4: <capability ids>]: ...``"),
    9: ("with N slots, INFRA takes one and the BACKEND sets take the rest",),
    10: ("Start every agent of a round in the same step and in the background",),
    11: ("DO NOT WAIT AND DO NOT SIT IDLE", "the UI wiring and the integration between capabilities"),
    12: ("You do not poll and you do not loop", "finish its set yourself"),
    13: ("copied into its brief, not referred to",),
    14: ('an agent\'s "done" is a claim, not a result',),
    16: ("never assumed, typed in or defaulted",),
}

#: the second copy of each merged duplicate, and the count the gate dropped (#343)
GONE = (
    "at least two capabilities",
    "The UI wiring and the integration are yours",
    "The routes are fixed by the BRIEF's capability ids",
    "a screen left pointing at a route this product does not ship",
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _plan(bp) -> str:
    return f"UI CHECKS for {bp.product_name}:\n- open the {bp.ui_modules[0]} page: it loads\n\n"


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("workers", [1, 6])
def test_every_row_is_said_exactly_once(bp, workers):
    text = _flat(render_writer_prompt(bp, specialist_workers=workers, ui_checks=_plan(bp)))
    for row, sentences in ROWS.items():
        for sentence in sentences:
            assert text.count(_flat(sentence)) == 1, (row, sentence, text.count(_flat(sentence)))
    for sentence in GONE:
        assert sentence not in text, sentence


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("workers", [1, 6])
def test_the_ui_plan_sits_with_what_the_blueprint_decides_and_is_said_once(bp, workers):
    """Row 15: the grader's plan for THIS blueprint follows the BRIEF, before
    the fixed contracts; it is rendered once and nowhere else."""
    plan = _plan(bp)
    text = render_writer_prompt(bp, brief=f"capabilities of {bp.product_id}", specialist_workers=workers,
                                ui_checks=plan)
    assert text.count(plan) == 1
    assert text.index("BRIEF\n") < text.index(plan) < text.index("TENANCY\n") < text.index("UI (a pilot")


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("findings", [(), ("ui_not_wired_end_to_end: a dead route",)])
def test_with_no_plan_the_brief_section_is_spaced_as_before(bp, findings):
    """No plan, no lines: the BRIEF is followed by the next section, nothing
    else (the negative of the test above)."""
    text = render_writer_prompt(bp, brief=f"capabilities of {bp.product_id}", findings=findings)
    after = text[text.index(f"capabilities of {bp.product_id}"):text.index("TENANCY\n")]
    assert "UI CHECKS" not in after
    assert after.endswith("\n\n") and not after.endswith("\n\n\n")


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("dispatched", [("INFRA", "FRONTEND", "DEVOPS", "SECURITY"), ("INFRA", "FRONTEND")])
def test_the_pass_wide_rules_survive_the_factorys_own_fan_out(bp, dispatched):
    """When the Factory runs the other hats, the SPECIALISTS block is cut;
    the rules that govern the whole pass head the prompt, so they stay."""
    text = _flat(render_writer_prompt(bp, specialist_workers=6, dispatched_specialists=dispatched))
    assert SPECIALISTS_HEAD not in text and "BRIEFING AN AGENT" not in text
    for row in (5, 12):
        for sentence in ROWS[row]:
            assert text.count(_flat(sentence)) == 1, (row, sentence)


def test_the_money_row_is_the_money_contracts_own_text():
    """Row 16 lives in money_contract, not in the template: one source."""
    assert ROWS[16][0] in _flat(money_contract.money_prompt_section())

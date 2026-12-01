"""What the writer is told about the UI check, its agents and money (prompt v20).

Build 1 of 29 Nov lost one round to ``ui_not_wired_end_to_end`` and the next
to ``money_assumed_without_a_brief``. The prompt let it: TESTER stamps a UI
test on the assumption that the prompt tells the writer to run the code-phase
suite, and a later version told it NOT to run that suite; the fan-out was one
agent per hat, so one agent wrote every capability; and the MONEY section
did not say what to do when the brief gives no value. These tests pin the
wording, so a later edit cannot drop it silently the way the UI test was
dropped. Every product name and id below is invented.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.factory.build import money_contract
from app.factory.build.ui_e2e import render_ui_tests
from app.factory.build.writer_prompt import (
    PROMPT_VERSION,
    SPECIALISTS_HEAD,
    WRITER_SPECIALIST,
    render_writer_prompt,
    specialist_scopes,
)

UI_TEST = "tests/test_ui_operator_flow.py"

BPS = [
    SimpleNamespace(product_id="quillon-desk", product_name="Quillon Desk", vertical="logistics",
                    summary="parcel files", capabilities=[], ui_modules=["dock_board"]),
    SimpleNamespace(product_id="verrin_ops", product_name="Verrin Ops", vertical="ceramics",
                    summary="kiln logs", capabilities=[], ui_modules=["kiln_wall", "map"]),
]


def _section(text: str, head: str, next_head: str) -> str:
    start = text.index(head)
    return text[start:text.index(next_head, start)]


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("workers", [1, 7])
def test_the_prompt_tells_the_writer_to_check_the_ui_every_pass_and_names_the_stamped_test(bp, workers):
    text = render_writer_prompt(bp, specialist_workers=workers)
    ui = " ".join(_section(text, "UI (a pilot is deployed and tested", "DEPTH (the gates are the bar").split())
    # every control wired to a real route of this product
    assert "WIRING: every control you ship in frontend/" in ui
    assert "calls a real capability route of" in ui
    # the gate's own check, made by hand every pass
    assert "RUN THE UI CHECK BEFORE YOU YIELD" in ui
    assert "list every route your UI's code calls and call each one IN PROCESS" in ui
    assert "the app's test client" in ui and "that ends by itself" in ui
    # v20: the check is never a server the writer starts (the 30 Nov stall);
    # v21: that rule governs the whole pass, so it heads the prompt, once
    assert "boot the app" not in ui
    assert "NEVER START THE PRODUCT AS A SERVER" not in ui
    head = _section(text, "HOW A PASS RUNS:", "PRODUCT\n")
    assert "NEVER START THE PRODUCT AS A SERVER" in head
    assert "Every command you run" in head and "``timeout 300 <command>``" in head
    assert text.index("HOW A PASS RUNS:") < text.index("BRIEF\n") < text.index("UI (a pilot is deployed")
    # the stamped test, named, and said to be there only once TESTER has run
    assert f"``{UI_TEST}`` is in your checkout" in ui and f"python -m pytest {UI_TEST} -q" in ui
    assert "stamps it once TESTER has run" in ui and "not on" in ui and "a first pass" in ui
    assert "Do not" in ui and "yield while either is red" in ui
    # v21: when to run it is said here, once; DEPTH only points here
    assert "alone, after the self-check, every time you change the UI" in ui


@pytest.mark.parametrize("bp", BPS)
def test_the_one_suite_the_writer_may_run_is_the_ui_test_it_is_told_about(bp):
    """DEPTH forbids the code-phase suite (it times the writer out). The UI
    test is the stated exception, in the same paragraph, or nothing tells the
    writer to run it."""
    depth = _section(render_writer_prompt(bp), "DEPTH (the gates are the bar", "REQUIREMENTS COVERAGE")
    assert 'Do NOT run' in depth and 'python -m pytest -m "not pilot" -q' in depth
    assert "The one exception is" in depth and UI_TEST in depth
    assert depth.index("Do NOT run") < depth.index("The one exception is")
    assert "run it as that section says" in depth and "every time you change the UI" not in depth


def test_the_named_test_is_the_file_tester_stamps_and_says_it_holds_the_gates_bar():
    """One file, named the same in the prompt and where TESTER writes it."""
    import inspect

    from app.factory.build import roles_handlers

    assert '"test_ui_operator_flow.py"' in inspect.getsource(roles_handlers.run_tester)
    assert "the same bar ui_end_to_end holds" in render_ui_tests({})


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("workers", [3, 7])
def test_with_a_budget_the_capabilities_are_shared_out_and_the_writer_does_not_wait(bp, workers):
    text = render_writer_prompt(bp, specialist_workers=workers)
    block = _section(text, SPECIALISTS_HEAD, "PROGRESS LOG (the operator watches")
    assert "SHARE THE CAPABILITIES OUT" in block
    assert "belong to exactly one agent" in block and "two" in block and "agents never write the same file" in block
    assert f"run at most {workers} specialist agents at once" in block
    assert "INFRA takes one and the BACKEND sets take the rest" in block
    # one slot is not shared between INFRA and nothing: the prompt says who gets it
    assert "with one slot only, it" in block and "goes to a BACKEND set and INFRA is yours" in block
    # started together, in the background; the writer works meanwhile
    assert "BRIEFING AN AGENT" in block
    assert "Start every agent of a round in the same step and in the background" in block
    assert "DO NOT WAIT AND DO NOT SIT IDLE" in block
    assert "the UI wiring and the" in block and "integration between capabilities" in block
    # v21: the no-wait rule governs the whole pass, so it heads the prompt
    head = _section(text, "HOW A PASS RUNS:", "PRODUCT\n")
    # no polling, and no yielding before every agent has reported
    assert "You do not poll and" in head and "you do not loop" in head
    # v20: an agent that has not reported is finished by the writer, never waited on
    assert "You do not yield until every agent you started" not in text
    assert "you never" in head and "wait on it" in head
    assert "finish its set yourself" in head and "and yield." in head
    assert "docs/writer_progress.log" in head
    # the one line each agent writes when it is done, in the form the writer reads
    assert "``STEP n [<its name>] DONE: <files written>``" in head
    assert "``STEP n [<its name>] DONE: <files written>``" not in block
    # what a child's brief must carry
    for part in ("the files it owns and the files it must not touch", "copied into its brief, not referred to",
                 "python scripts/factory_checks.py", "what", "it reports back"):
        assert part in block, part


@pytest.mark.parametrize("bp", BPS)
@pytest.mark.parametrize("dispatched", [("INFRA", "FRONTEND", "DEVOPS", "SECURITY"), ("INFRA", "FRONTEND")])
def test_when_the_factory_runs_the_other_hats_the_backend_session_starts_no_agents(bp, dispatched):
    """The other side: with the Factory's own fan-out the SPECIALISTS block
    (and its CONCURRENCY limit) is cut, so the BACKEND scope must not send
    the session off to start agents against a budget it was never given."""
    text = render_writer_prompt(bp, specialist_workers=7, dispatched_specialists=dispatched)
    assert SPECIALISTS_HEAD not in text and "BRIEFING AN AGENT" not in text and "CONCURRENCY:" not in text
    scope = _section(text, f"YOUR SCOPE: {WRITER_SPECIALIST}", "PROGRESS LOG (the operator watches")
    assert "Where a CONCURRENCY limit is stated for you below" in scope
    assert "Where no limit is" in scope and "start no agents: write the capabilities yourself" in scope
    assert "{" not in scope and "}" not in scope          # the scope is read from the raw template


def test_the_backend_scope_is_one_text_for_both_ways_of_running():
    scope = specialist_scopes()[WRITER_SPECIALIST]
    assert "SHARE THE CAPABILITIES OUT" in scope and "start no agents" in scope
    assert "{" not in scope


@pytest.mark.parametrize("bp", BPS)
def test_a_money_value_the_brief_does_not_give_fails_closed_and_the_rule_has_one_source(bp):
    section = money_contract.money_prompt_section()
    line = next(ln for ln in section.splitlines() if "never assumed" in ln)
    for part in ("a tax, a fee, a commission", "default price", "never assumed, typed in or defaulted",
                 money_contract.MONEY_SETTINGS_MODULE, "MoneySettingMissing",
                 "answer HTTP 503 naming the missing setting", "where your handler calls the accessor",
                 "never answer with a figure", "Do not catch it to substitute a value"):
        assert part in line, part
    # the prompt carries the section whole, from that one function
    assert section.strip() in render_writer_prompt(bp)


def test_the_prompt_version_moved_with_the_wording():
    assert int(PROMPT_VERSION.rsplit(".v", 1)[1]) >= 19
    assert render_writer_prompt(BPS[0]).startswith(f"<!-- {PROMPT_VERSION} -->")

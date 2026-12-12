"""The brief compiler formats BUILD_BRIEF.md from the order and the collection."""

from __future__ import annotations

from pathlib import Path

import pytest

import app.factory.flow.levels as levels
from app.factory.flow.architect_order import validate_order
from app.factory.flow.brief_compiler import (
    BLIND_SENTENCE,
    WRITER_TEACHING,
    NONE_LINE,
    WriterPromptError,
    compile_brief,
    compile_writer_prompt,
    quoted,
    scratch_lines,
    two_fails_alert,
)
from app.factory.flow.collector import NOT_IN_STORE, Collection, block_uses


def _order(level_id, caps, unassigned=()):
    return validate_order({
        "level": level_id,
        "product_name": "Visita",
        "summary": "logs visits",
        "capabilities": caps,
        "unassigned_requirements": list(unassigned),
    })


CAP_USER = {"id": "c1", "description": "log a visit", "origin": "user",
            "requirements": ["  log each visit\n— with the time "],
            "blocks": [{"block_id": "alpha", "usage": "partial", "suggestion": "use the form"}]}
CAP_MINE = {"id": "c2", "description": "health page", "origin": "architect", "requirements": [], "blocks": []}


@pytest.mark.parametrize("text, expected", [("one", "> one"), ("a\n b\n", "> a\n>  b\n> ")])
def test_quoted_keeps_every_line(text, expected):
    assert quoted(text) == expected


@pytest.mark.parametrize("level_id", levels.level_ids())
def test_the_level_reaches_the_target_and_the_build_sections(level_id):
    brief = compile_brief(_order(level_id, [CAP_MINE]), Collection(uses=[]))
    target, build = brief.split("## Target")[1].split("## Capabilities")[0], brief.split("## Build\n")[1]
    for section in (target, build):
        assert levels.specs_text(level_id) in section
        for item in levels.not_at_this_level(level_id):
            assert f"- {item}" in section
        ready = section.split("Environment readiness (the product ships with all of it):\n")[1].split("\n\n")[0]
        assert ready.split("\n") == [f"- {text}" for text in levels.environment_for(level_id)]


@pytest.mark.parametrize("empty", ["environment_for", "not_at_this_level"])
def test_an_empty_level_list_reads_none_in_both_sections(monkeypatch, empty):
    """A level whose data gives no items for a list still shows that list, as "- (none)"."""
    monkeypatch.setattr(levels, empty, lambda level_id: [])
    brief = compile_brief(_order("pilot", [CAP_MINE]), Collection(uses=[]))
    heading = {"environment_for": "Environment readiness (the product ships with all of it):",
               "not_at_this_level": "Not at this level (do not build any of it):"}[empty]
    target, build = brief.split("## Target")[1].split("## Capabilities")[0], brief.split("## Build\n")[1]
    for section in (target, build):
        assert section.split(heading + "\n")[1].split("\n")[0] == NONE_LINE


@pytest.mark.parametrize("cap, words", [(CAP_USER, True), (CAP_MINE, False)])
def test_a_capability_carries_the_users_words_only_when_it_has_them(cap, words):
    brief = compile_brief(_order("prototype", [cap]), Collection(uses=[]))
    assert ("The user's words:" in brief) == words
    for req in cap["requirements"]:
        assert quoted(req) in brief


@pytest.mark.parametrize(
    "pulled, scratch, expected",
    [
        ({"alpha": {"path": "vendor/blocks/alpha", "block": {"description": "forms"}}}, [],
         ["- alpha: for: forms", "files: vendor/blocks/alpha", "## Build from Scratch\n- (none)"]),
        ({}, ["alpha"], ["Store blocks pulled (suggestions only; use them where they truly do the job)\n- (none)",
                         "## Build from Scratch\nScratch: alpha. Capability: c1. "
                         "Reason: the Store holds no block alpha.\n\n"]),
    ],
)
def test_the_two_lists(pulled, scratch, expected):
    order = _order("prototype", [CAP_USER])
    brief = compile_brief(order, Collection(uses=block_uses(order), pulled=pulled, from_scratch=scratch))
    for text in expected:
        assert text in brief
    held = f" {NOT_IN_STORE}" if scratch else ""
    assert brief.rstrip().endswith("Block: alpha. Usage: partial. Suggestion: use the form" + held)


@pytest.mark.parametrize("unassigned", [["left over"], []])
def test_unassigned_user_lines_are_listed(unassigned):
    brief = compile_brief(_order("pilot", [CAP_MINE], unassigned), Collection(uses=[]))
    section = brief.split("## The user's lines no capability carries\n")[1].split("\n\n")[0]
    assert section == ("\n".join(quoted(u) for u in unassigned) or "- (none)")


CAP_NONE = {"id": "c3", "description": "summary", "origin": "architect", "requirements": [],
            "blocks": [{"block_id": "beta", "usage": "none", "suggestion": "not needed"}]}


@pytest.mark.parametrize(
    "caps, missing, expected",
    [
        ([CAP_USER], [], []),
        ([CAP_USER], ["alpha"], ["Scratch: alpha. Capability: c1. Reason: the Store holds no block alpha."]),
        ([CAP_MINE], [], ["Scratch: c2. Capability: c2. Reason: no Store block was suggested for it."]),
        ([CAP_NONE], [], ["Scratch: c3. Capability: c3. Reason: every Store block suggested for it is marked none."]),
    ],
)
def test_scratch_lines_name_the_piece_the_capability_and_the_reason(caps, missing, expected):
    order = _order("pilot", caps)
    assert scratch_lines(order, Collection(uses=block_uses(order), from_scratch=missing)) == expected


BRIEF = "# BUILD BRIEF: Visita\nlogs visits\n"


@pytest.mark.parametrize(
    "alerts, facts",
    [([], []), ([two_fails_alert("coder-2")], ["The visit list shows no time."])],
)
def test_the_writer_prompt_always_has_the_blind_sentence_and_the_brief(alerts, facts):
    prompt = compile_writer_prompt(BRIEF, system_alerts=alerts, facts=facts)
    assert prompt.startswith(WRITER_TEACHING)
    assert prompt.count(BLIND_SENTENCE) == 1
    assert prompt.rstrip("\n").endswith(BRIEF.rstrip("\n"))
    for alert in alerts:
        assert f"\n{alert}\n" in prompt
    for fact in facts:
        assert f"- {fact}" in prompt
    assert ("## Facts" in prompt) == bool(facts)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("coder-2", "[SYSTEM ALERT: Sub-agent coder-2 has failed twice. "
                    "Take over and write this code yourself. Do not delegate again.]"),
        (" ui ", "[SYSTEM ALERT: Sub-agent ui has failed twice. "
                 "Take over and write this code yourself. Do not delegate again.]"),
    ],
)
def test_the_two_fails_alert_keeps_its_words(name, expected):
    assert two_fails_alert(name) == expected


@pytest.mark.parametrize(
    "brief, alerts, facts, message",
    [
        (Path("qa/tests.py"), [], [], "never as a path"),
        ("   ", [], [], "empty"),
        (BRIEF, "one alert", [], "system_alerts must be a list"),
        (BRIEF, [], [Path("qa")], "every item of facts"),
    ],
)
def test_the_writer_prompt_refuses_anything_but_text(brief, alerts, facts, message):
    with pytest.raises(WriterPromptError, match=message):
        compile_writer_prompt(brief, system_alerts=alerts, facts=facts)


@pytest.mark.parametrize("name", ["", "  "])
def test_the_two_fails_alert_needs_a_name(name):
    with pytest.raises(WriterPromptError):
        two_fails_alert(name)



@pytest.mark.parametrize(
    "words",
    [
        "named by a block id (the Store holds no such block) is a block: when you build it new, it ships",
        "scratch_blocks/<name>/block.json",
        "(inputs, outputs, reads, writes, never, acceptance)",
        "An item named by a capability",
        "is ordinary product code, not a Store block",
        "ship no block.json for it.",
    ],
)
def test_the_teaching_asks_for_a_block_json_only_for_a_block_built_new(words):
    assert words in compile_writer_prompt(BRIEF, system_alerts=[], facts=[])

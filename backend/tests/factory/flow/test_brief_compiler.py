"""The brief compiler formats BUILD_BRIEF.md from the order and the collection."""

from __future__ import annotations

import pytest

import app.factory.flow.levels as levels
from app.factory.flow.architect_order import validate_order
from app.factory.flow.brief_compiler import (
    WRITER_TEACHING,
    NONE_LINE,
    WriterPromptError,
    compile_brief,
    level_kernel_lines,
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
        ({}, ["alpha"], ["Store blocks pulled (finished, tested code to build from: take and change what this product needs, call what serves as it stands)\n- (none)",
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
    "name, item, expected",
    [
        ("coder-2", "app/list.py", "[SYSTEM ALERT: Sub-agent coder-2 has failed twice on work item app/list.py. "
                                    "Take over and write this code yourself. Do not delegate again.]"),
        (" ui ", "app/a.py|app/b.py", "[SYSTEM ALERT: Sub-agent ui has failed twice on work item app/a.py|app/b.py. "
                                       "Take over and write this code yourself. Do not delegate again.]"),
    ],
)
def test_the_two_fails_alert_keeps_its_words_and_names_the_work_item(name, item, expected):
    assert two_fails_alert(name, item) == expected


@pytest.mark.parametrize("name, item", [("", "a.py"), ("  ", "a.py"), ("ui", ""), ("ui", "  ")])
def test_the_two_fails_alert_needs_a_name_and_a_work_item(name, item):
    with pytest.raises(WriterPromptError):
        two_fails_alert(name, item)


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
    assert words in WRITER_TEACHING


@pytest.mark.parametrize("words", [
    "The assistant is the Store's conversation block: the product calls it and writes no model loop of its own.",
    "a figure the model worked out itself or assumed is kept and shown as such.",
    "never asked for while it is built, never shown, stored or logged.",
])
def test_what_an_assistant_is_reaches_the_writer_before_the_plan_at_production_only(words):
    lines = level_kernel_lines("production")
    assert sum(words in line for line in lines) == 1
    assert any("says that no AI model is connected. (only if the product has: assistant)" in line for line in lines)
    assert not any(words in line for level_id in ("prototype", "pilot") for line in level_kernel_lines(level_id))

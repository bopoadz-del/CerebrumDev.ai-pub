"""The brief compiler formats BUILD_BRIEF.md from the order and the collection."""

from __future__ import annotations

import pytest

import app.factory.flow.levels as levels
from app.factory.flow.architect_order import validate_order
from app.factory.flow.brief_compiler import compile_brief, quoted
from app.factory.flow.collector import Collection, block_uses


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


@pytest.mark.parametrize("level_id", levels.level_ids()[:2])
def test_the_level_reaches_the_target_and_the_build_sections(level_id):
    brief = compile_brief(_order(level_id, [CAP_MINE]), Collection(uses=[]))
    target, build = brief.split("## Target")[1].split("## Capabilities")[0], brief.split("## Build\n")[1]
    for section in (target, build):
        assert levels.specs_text(level_id) in section
        for item in levels.not_at_this_level(level_id):
            assert f"- {item}" in section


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
        ({}, ["ghost"], ["Store blocks pulled (suggestions only; use them where they truly do the job)\n- (none)",
                         "## Build from Scratch\n- ghost"]),
    ],
)
def test_the_two_lists(pulled, scratch, expected):
    order = _order("prototype", [CAP_USER])
    brief = compile_brief(order, Collection(uses=block_uses(order), pulled=pulled, from_scratch=scratch))
    for text in expected:
        assert text in brief
    assert brief.rstrip().endswith("Block: alpha. Usage: partial. Suggestion: use the form")


@pytest.mark.parametrize("unassigned", [["left over"], []])
def test_unassigned_user_lines_are_listed(unassigned):
    brief = compile_brief(_order("pilot", [CAP_MINE], unassigned), Collection(uses=[]))
    section = brief.split("## The user's lines no capability carries\n")[1].split("\n\n")[0]
    assert section == ("\n".join(quoted(u) for u in unassigned) or "- (none)")

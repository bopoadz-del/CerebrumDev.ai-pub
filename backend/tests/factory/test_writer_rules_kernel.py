"""The Writer's own two rules are taught whole in its kernel (locked spec,
'The Writer's own rules').

Rule 1 (real code, nothing less accepted from an agent) and rule 2 (one
piece of feedback after a first fail, take over after a second) must reach
every rendered Writer prompt, whatever the product. The old opening banned
stubs on six named paths only, which read as permission everywhere else;
it must be gone. The count itself is ``app.factory.build.task_fails``; this
file pins the teaching only.
"""

from __future__ import annotations

import re

import pytest

from app.factory.blueprint import CapabilitySpec, ProductBlueprint
import app.factory.build.writer_prompt as writer_prompt

#: The owner's alert line (locked spec), with the agent's name as <name>.
OWNER_ALERT = (
    "[SYSTEM ALERT: Sub-agent <name> has failed twice. Take over and write"
    " this code yourself. Do not delegate again.]"
)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _blueprint(product_id: str, capability_ids: list[str]) -> ProductBlueprint:
    return ProductBlueprint(
        schema_version="product_blueprint.v1",
        product_id=product_id,
        product_name=product_id.replace("-", " ").title(),
        vertical="general",
        summary="a product for the rules test",
        capabilities=[
            CapabilitySpec(
                id=cid,
                description=f"capability {cid}",
                block_ids=[],
                strategy_hint="GENERATE",
                requirements=[],
            )
            for cid in capability_ids
        ],
    )


# Two different products, a first pass and a rework pass with findings.
_CASES = [
    (_blueprint("alpha-product", ["record_intake"]), {}),
    (
        _blueprint("beta-product", ["item_review", "item_export"]),
        {"findings": ["item_review: GET after POST returned 404"]},
    ),
]


@pytest.mark.parametrize("blueprint,extra", _CASES)
def test_render_writer_prompt_teaches_rule_1_real_code(blueprint, extra):
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert "RULE 1 -- YOU WRITE REAL CODE." in text
    assert "If the brief names a feature, it works." in text
    assert (
        "you do not accept a stub, a placeholder or a shell from an agent."
        in text
    )
    assert "A piece that is only a shell has failed." in text


@pytest.mark.parametrize("blueprint,extra", _CASES)
def test_render_writer_prompt_teaches_rule_2_take_over_after_two_fails(
    blueprint, extra
):
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert "RULE 2 -- TWO FAILS AND YOU STEP IN." in text
    assert "you may give that agent ONE piece of feedback." in text
    assert (
        "If the same task fails a second time, you stop delegating it and"
        " write the code yourself." in text
    )
    assert "There is no third round and no looping." in text
    # The kernel quotes the owner's alert word for word, so the Writer
    # recognises the line the brief compiler puts in front of it.
    assert OWNER_ALERT in text


@pytest.mark.parametrize("blueprint,extra", _CASES)
def test_render_writer_prompt_drops_the_six_path_stub_ban(blueprint, extra):
    """Negative: the narrowed ban ('no stubs on <six paths>') is gone."""
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert "no stubs on auth" not in text
    assert "never a stub that passes" not in text


@pytest.mark.parametrize("blueprint,extra", _CASES)
def test_render_writer_prompt_states_the_blind_rule(blueprint, extra):
    """Locked spec step 6: the Writer's prompt says it, word for word."""
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert (
        "You do not have access to the test cases. Build the feature as"
        " described." in text
    )


@pytest.mark.parametrize("blueprint,extra", _CASES)
def test_render_writer_prompt_teaches_the_block_folder_form(blueprint, extra):
    """A build-from-scratch capability ships as blocks/<capability_id>/ with
    block.json, block.py with run(), and a Dockerfile (the dock reads it)."""
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert (
        "ships as its own block folder blocks/<capability_id>/ in the"
        " Store's form: a block.json, a block.py with run(), and a"
        " Dockerfile." in text
    )


@pytest.mark.parametrize("blueprint,extra", _CASES)
def test_the_kernels_alert_line_is_the_brief_compilers_line(blueprint, extra):
    """The kernel quotes the very line the brief compiler renders (one
    source, ``brief_compiler.TAKE_OVER_ALERT``), never a retyped copy."""
    import app.factory.build.brief_compiler as brief_compiler

    assert writer_prompt.TAKE_OVER_ALERT is brief_compiler.TAKE_OVER_ALERT
    line = brief_compiler.TAKE_OVER_ALERT.format(agent_name="<name>")
    assert line == OWNER_ALERT
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert line in text


@pytest.mark.parametrize(
    "alert", ["[ZORBLAT ALERT: {agent_name} twice.]", "[QUUX: agent {agent_name} out.]"]
)
def test_the_kernel_renders_the_alert_from_the_compilers_constant(monkeypatch, alert):
    monkeypatch.setattr(writer_prompt, "TAKE_OVER_ALERT", alert)
    blueprint, extra = _CASES[0]
    text = _flat(writer_prompt.render_writer_prompt(blueprint, brief="b", **extra))
    assert alert.format(agent_name="<name>") in text
    assert OWNER_ALERT not in text

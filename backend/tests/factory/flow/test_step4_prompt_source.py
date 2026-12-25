"""Stage 4-5: the step-4 Writer prompt is built from the one source.

The prompt carries ``BUILD_BRIEF.md`` and ``BLOCKS_COLLECTED.json`` verbatim, the
shared rules block, the blind sentence, the level kernel, the readiness items and
the Factory's stamped files; a source without the user's words or a block list is
refused; and the plan check refuses a path inside a pulled block's folder.
"""

from __future__ import annotations

import json

import pytest

import app.factory.flow.prompt as prompt
import app.factory.flow.rules as rules
import app.factory.flow.work_plan as wp
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, Usage
from app.factory.flow.brief_compiler import compile_brief, pulled_line, quoted, scratch_lines
from app.factory.flow.collector import Collection
from app.factory.flow.work_plan import _source_faults


def _order(requirements=("read a file",), **change):
    cap = OrderCapability(
        id="c1",
        description="reads a file",
        origin="user",
        requirements=list(requirements),
        blocks=[OrderBlock(block_id="alpha", usage=Usage.partial)],
    )
    base = {"level": "prototype", "product_name": "P", "capabilities": [cap]}
    base.update(change)
    return ArchitectOrder(**base)


COLLECTION = Collection(
    uses=[],
    pulled={"alpha": {"block": {"id": "alpha", "description": "d", "inputs": ["x"]},
                      "path": "vendor/blocks/alpha"}},
    from_scratch=[],
)
ORDER = _order()


def _brief(order=ORDER, collection=COLLECTION):
    return compile_brief(order, collection)


def _blocks(collection=COLLECTION):
    return json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n"


def _messages(order=ORDER, collection=COLLECTION, level="prototype", **kwargs):
    return wp.plan_messages(_brief(order, collection), _blocks(collection), order, collection, level, **kwargs)


def test_the_step_four_prompt_carries_both_source_files_verbatim_and_the_user_words():
    brief, blocks = _brief(), _blocks()
    system, user = wp.plan_messages(brief, blocks, ORDER, COLLECTION, "prototype")
    assert brief.rstrip("\n") in user["content"]
    assert blocks.rstrip("\n") in user["content"]
    assert "> read a file" in user["content"]
    assert "## Store blocks pulled" in user["content"] and "## Build from Scratch" in user["content"]
    assert "BLOCKS_COLLECTED.json" in user["content"]


def test_the_step_four_prompt_carries_the_shared_rules_block_and_the_blind_sentence():
    system = _messages()[0]["content"]
    assert system.startswith(rules.RULES_BLOCK)
    assert rules.BLIND_SENTENCE in system
    for expected in (
        "Return ONLY a JSON object with this shape",
        "1. No hardwiring, no stubs, no placeholders.",
        "2. Two fails, then take over.",
        "HOW A PASS RUNS",
        "PROCESSES (you share this machine",
    ):
        assert expected in system
    # the rules live in one place: prompt re-exports the same constants
    assert prompt.WRITER_TEACHING is rules.WRITER_TEACHING
    assert prompt.PASS_RULES is rules.PASS_RULES
    assert not hasattr(wp, "_TEACHING")


def test_the_step_four_prompt_tells_the_writer_never_to_list_a_pulled_blocks_files():
    system = _messages()[0]["content"]
    assert "vendor/blocks/<block>/" in system
    assert 'in "files"' in system
    assert "its source is never edited there" in system
    assert "take from it what this product needs and change that to suit" in " ".join(system.split())


@pytest.mark.parametrize("factory_files, marker", [
    ((), None),
    (("Install with `pip install -c factory_stamped/constraints.txt -r requirements.txt`",),
     "## Factory files (use them; never create, edit or delete them)"),
])
def test_the_step_four_prompt_carries_the_factory_files_when_stamped(factory_files, marker):
    system = _messages(factory_files=factory_files)[0]["content"]
    if marker is None:
        assert "## Factory files (use them; never create, edit or delete them)" not in system
    else:
        assert marker in system
        assert "Install with `pip install -c factory_stamped/constraints.txt -r requirements.txt`" in system


@pytest.mark.parametrize("mutate, says", [
    (lambda brief: brief.replace("> read a file", ""), "lacks the user's words"),
])
def test_a_brief_without_the_user_words_is_refused(mutate, says):
    with pytest.raises(wp.PromptSourceError, match=says):
        wp.plan_messages(mutate(_brief()), _blocks(), ORDER, COLLECTION, "prototype")


def test_a_brief_without_the_store_blocks_list_is_refused():
    brief = _brief()
    line = pulled_line("alpha", COLLECTION.pulled["alpha"])
    assert line in brief
    with pytest.raises(wp.PromptSourceError, match="Store blocks pulled line for the block alpha"):
        wp.plan_messages(brief.replace(line, ""), _blocks(), ORDER, COLLECTION, "prototype")


def test_a_brief_without_the_build_from_scratch_list_is_refused():
    order = ArchitectOrder(level="prototype", product_name="P", capabilities=[
        OrderCapability(id="c1", description="d", origin="architect", requirements=["read a file"]),
    ])
    collection = Collection(uses=[])
    brief = _brief(order, collection)
    line = scratch_lines(order, collection)[0]
    assert line in brief
    with pytest.raises(wp.PromptSourceError, match="Build from Scratch list lacks"):
        wp.plan_messages(brief.replace(line, ""), _blocks(collection), order, collection, "prototype")


@pytest.mark.parametrize("change, says", [
    (lambda text: "{not json", "not JSON"),
    (lambda text: json.dumps({**COLLECTION.as_json(), "pulled": {}}), "pulled blocks do not match"),
    (lambda text: json.dumps({**COLLECTION.as_json(), "from_scratch": ["ghost"]}), "from_scratch list does not match"),
])
def test_a_collection_that_does_not_carry_the_blocks_is_refused(change, says):
    with pytest.raises(wp.PromptSourceError, match=says):
        wp.plan_messages(_brief(), change(_blocks()), ORDER, COLLECTION, "prototype")


def test_an_empty_brief_or_collection_is_refused():
    with pytest.raises(wp.PromptSourceError, match="build brief is empty"):
        wp.plan_messages("  ", _blocks(), ORDER, COLLECTION, "prototype")
    with pytest.raises(wp.PromptSourceError, match="BLOCKS_COLLECTED.json is empty"):
        wp.plan_messages(_brief(), " ", ORDER, COLLECTION, "prototype")


def _plan(**change):
    base = {
        "files": [{"path": "app/main.py", "purpose": "m"}],
        "routes": [],
        "capabilities": [{"capability_id": "c1", "files": ["app/main.py"], "routes": [], "approach": "a"}],
        "blocks": [{"block_id": "alpha", "decision": "use_part", "how": "h", "adapter": "app/main.py"}],
    }
    base.update(change)
    return wp.parse_plan(base)


@pytest.mark.parametrize("path", ["vendor/blocks/alpha/glue.py", "vendor/blocks/other/glue.py"])
def test_a_manifest_file_inside_a_pulled_blocks_folder_is_refused(path):
    plan = _plan(files=[{"path": "app/main.py", "purpose": "m"}, {"path": path, "purpose": "g"}])
    with pytest.raises(wp.PlanError, match="inside a pulled block's folder"):
        wp.check_plan(plan, ORDER, COLLECTION)


def test_an_adapter_inside_another_blocks_folder_is_refused():
    plan = _plan(
        files=[{"path": "app/main.py", "purpose": "m"}, {"path": "vendor/blocks/other/glue.py", "purpose": "g"}],
        blocks=[{"block_id": "alpha", "decision": "use_part", "how": "h",
                 "adapter": "vendor/blocks/other/glue.py"}],
    )
    with pytest.raises(wp.PlanError, match="adapter sits inside a pulled block's folder"):
        wp.check_plan(plan, ORDER, COLLECTION)


def test_an_adapter_outside_the_block_folder_passes():
    wp.check_plan(_plan(), ORDER, COLLECTION)


# --- the three single-source word guards each fire when the brief drops its line.
# CI-M: _source_faults' unassigned_requirements and out_of_scope guards had no test
# (survivor on drop_rule); the capability guard keeps its own coverage here too. ---
@pytest.mark.parametrize(
    "order_kwargs, line, says",
    [
        ({"requirements": ["read a file"]}, "read a file",
         "lacks the user's words for capability c1"),
        ({"unassigned_requirements": ["a line no capability carries"]},
         "a line no capability carries", "lacks the user's line no capability carries"),
        ({"out_of_scope": ["never send email to anyone"]},
         "never send email to anyone", "lacks the user's out-of-scope line"),
    ],
)
def test_each_single_source_word_guard_fires_when_the_brief_drops_its_line(order_kwargs, line, says):
    order = _order(**order_kwargs)
    brief = compile_brief(order, COLLECTION)
    blocks = _blocks(COLLECTION)
    # The line is in the brief, so this guard does not fire (the passing case).
    assert quoted(line) in brief
    assert not [f for f in _source_faults(brief, blocks, order, COLLECTION) if says in f]
    # Drop the line, and the guard names the exact fault.
    dropped = brief.replace(quoted(line), "", 1)
    assert [f for f in _source_faults(dropped, blocks, order, COLLECTION) if says in f]


@pytest.mark.parametrize("capability,block", [("reads a file", "alpha"), ("answers the crew", "beta")])
def test_the_step_four_prompt_says_at_production_what_an_assistant_is(capability, block):
    cap = OrderCapability(id="c1", description=capability, origin="user", requirements=[capability],
                          blocks=[OrderBlock(block_id=block, usage=Usage.whole)])
    collection = Collection(uses=[], pulled={block: {"block": {"id": block}, "path": f"vendor/blocks/{block}"}})
    says = "Code reaches the files and records, runs the checked formulas"
    told = {level: "\n".join(m["content"] for m in _messages(_order(level=level, capabilities=[cap]), collection, level))
            for level in ("pilot", "production")}
    assert says in told["production"] and says not in told["pilot"]
    assert "- question_route (route): the route that takes a question for the assistant" in told["production"]
    assert "question_route" not in told["pilot"]

"""The Writer's work plan: shape, checks against the order and collection, retries."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.work_plan as wp
from app.factory.flow.architect_draft import MAX_RETRIES
from app.factory.flow.architect_order import validate_order
from app.factory.flow.collector import Collection

ORDER = validate_order({
    "level": "prototype", "product_name": "P",
    "capabilities": [
        {"id": "c1", "description": "d", "origin": "architect"},
        {"id": "c2", "description": "d", "origin": "architect"},
    ],
})
COLLECTION = Collection(uses=[], pulled={"alpha": {"block": {"id": "alpha", "inputs": ["x"]}, "path": "vendor/blocks/alpha"}},
                        from_scratch=["ghost"])


RENDER_ORDER = validate_order({
    "level": "prototype", "product_name": "P",
    "capabilities": [
        {"id": "c1", "description": "d", "origin": "architect",
         "blocks": [{"block_id": "ghost", "usage": "partial"}, {"block_id": "alpha", "usage": "partial"}]},
        {"id": "c2", "description": "d", "origin": "architect"},
    ],
})


def plan(**change):
    base = {
        "files": [{"path": "app/main.py", "purpose": "the app"}, {"path": "app/visits.py", "purpose": "visits"},
                  {"path": "scratch_blocks/ghost/block.json", "purpose": "ghost spec"}],
        "routes": [{"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "list"}],
        "capabilities": [
            {"capability_id": "c1", "files": ["app/visits.py"], "routes": ["GET /visits"], "approach": "a"},
            {"capability_id": "c2", "files": ["app/main.py"], "routes": [], "approach": "b"},
        ],
        "blocks": [
            {"block_id": "alpha", "decision": "use_part", "how": "wrap it"},
            {"block_id": "ghost", "decision": "build_new", "how": "write it"},
        ],
    }
    base.update(change)
    return base


class Llm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


@pytest.mark.parametrize("raw", [plan(), json.dumps(plan(routes=[], capabilities=[
    {"capability_id": "c1", "files": ["app/visits.py"], "approach": "a"},
    {"capability_id": "c2", "approach": "b"}]))])
def test_a_good_plan_passes(raw):
    got = wp.draft_plan("brief", ORDER, COLLECTION, Llm(raw))
    assert [c.capability_id for c in got.capabilities] == ["c1", "c2"]


@pytest.mark.parametrize(
    "raw, reason",
    [
        ("{not json", "not valid JSON"),
        (plan(files="x"), "does not match the plan shape"),
        (plan(routes=[{"method": "FETCH", "path": "/v", "file": "app/main.py", "purpose": "p"}]), "does not match the plan shape"),
        (plan(routes=[{"method": "GET", "path": "/visits", "purpose": "list"}]), "does not match the plan shape"),
        (plan(routes=[{"method": "GET", "path": "/visits", "file": "app/other.py", "purpose": "list"}]),
         "served by a file the manifest does not hold: GET /visits -> app/other.py"),
        (plan(routes=[{"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "a"},
                      {"method": "GET", "path": "/visits", "file": "app/main.py", "purpose": "b"}]),
         "routes are planned more than once: GET /visits"),
        (plan(files=[{"path": "app/main.py", "purpose": "m"}, {"path": "app/visits.py", "purpose": "v"}]),
         "built new but the file manifest does not list scratch_blocks/ghost/block.json"),
        (plan(blocks=[{"block_id": "alpha", "decision": "not_used", "how": "h", "adapter": "app/main.py"},
                      {"block_id": "ghost", "decision": "build_new", "how": "h"}]), "names an adapter but is not used"),
        (plan(blocks=[{"block_id": "alpha", "decision": "use_part", "how": "h", "adapter": "app/none.py"},
                      {"block_id": "ghost", "decision": "build_new", "how": "h"}]), "the file manifest does not hold"),
        (plan(files=[{"path": "vendor/blocks/alpha/glue.py", "purpose": "g"}, {"path": "app/main.py", "purpose": "m"},
                     {"path": "app/visits.py", "purpose": "v"}, {"path": "scratch_blocks/ghost/block.json", "purpose": "s"}],
              blocks=[{"block_id": "alpha", "decision": "use_part", "how": "h", "adapter": "vendor/blocks/alpha/glue.py"},
                      {"block_id": "ghost", "decision": "build_new", "how": "h"}]), "sits inside its block folder"),
        (plan(files=[{"path": "a.py", "purpose": "p"}, {"path": "a.py", "purpose": "q"}]), "planned more than once"),
        (plan(files=plan()["files"] + [{"path": "scratch_blocks/c2/block.json", "purpose": "s"}]),
         "no block is built new there: scratch_blocks/c2/block.json"),
        (plan(files=plan()["files"] + [{"path": "scratch_blocks/notes.md", "purpose": "s"}]),
         "no block is built new there: scratch_blocks/notes.md"),
        (plan(files=[{"path": "app/main.py", "purpose": "m"}, {"path": "app/visits.py", "purpose": "v"},
                     {"path": "scratch_blocks/ghost/block.json", "purpose": "s"},
                     {"path": "scratch_blocks/alpha/block.json", "purpose": "s"}]),
         "no block is built new there: scratch_blocks/alpha/block.json"),
        (plan(files=[{"path": "../a.py", "purpose": "p"}]), "leave the product folder"),
        (plan(files=[{"path": "/etc/a.py", "purpose": "p"}]), "leave the product folder"),
        (plan(files=[{"path": "C:/a.py", "purpose": "p"}]), "leave the product folder: C:/a.py"),
        (plan(files=[{"path": "app\\..\\..\\a.py", "purpose": "p"}]), "leave the product folder"),
        (plan(files=[{"path": "\\\\host\\share\\a.py", "purpose": "p"}]), "leave the product folder"),
        (plan(capabilities=[{"capability_id": "c9", "approach": "x"}]), "not in the brief: c9"),
        (plan(capabilities=[{"capability_id": "c1", "approach": "x"}]), "not mapped: c2"),
        (plan(capabilities=[{"capability_id": "c1", "approach": "x"}, {"capability_id": "c2", "approach": "y"},
                            {"capability_id": "c2", "approach": "z"}]), "mapped more than once: c2"),
        (plan(capabilities=[{"capability_id": "c1", "files": ["nope.py"], "approach": "x"},
                            {"capability_id": "c2", "approach": "y"}]), "do not hold: nope.py"),
        (plan(capabilities=[{"capability_id": "c1", "routes": ["POST /visits"], "approach": "x"},
                            {"capability_id": "c2", "approach": "y"}]), "do not hold: POST /visits"),
        (plan(blocks=[{"block_id": "alpha", "decision": "use_whole", "how": "h"},
                      {"block_id": "ghost", "decision": "build_new", "how": "h"},
                      {"block_id": "other", "decision": "not_used", "how": "h"}]), "neither pulled nor listed to build: other"),
        (plan(blocks=[{"block_id": "alpha", "decision": "use_whole", "how": "h"}]), "no decision: ghost"),
        (plan(blocks=[{"block_id": "alpha", "decision": "use_whole", "how": "h"},
                      {"block_id": "alpha", "decision": "not_used", "how": "h"},
                      {"block_id": "ghost", "decision": "build_new", "how": "h"}]), "more than one decision: alpha"),
        (plan(blocks=[{"block_id": "alpha", "decision": "use_whole", "how": "h"},
                      {"block_id": "ghost", "decision": "use_part", "how": "h"}]), "Build from Scratch list"),
        (plan(blocks=[{"block_id": "alpha", "decision": "build_new", "how": "h"},
                      {"block_id": "ghost", "decision": "not_used", "how": "h"}]), "was pulled from the Store"),
    ],
)
def test_a_plan_that_fails_a_check_goes_back_then_is_refused(raw, reason):
    llm = Llm(*[raw] * (MAX_RETRIES + 1))
    with pytest.raises(wp.PlanRefused, match=reason):
        wp.draft_plan("brief", ORDER, COLLECTION, llm)
    assert len(llm.seen) == MAX_RETRIES + 1
    assert reason.split(":")[0] in llm.seen[1][-1]["content"]


@pytest.mark.parametrize(
    "extra", ["scratch_blocks/ghost/impl.py", "scratch_blocks\\ghost\\README.md"]
)
def test_a_block_built_new_may_hold_more_files_in_its_own_scratch_folder(extra):
    raw = plan(files=plan()["files"] + [{"path": extra, "purpose": "part of ghost"}])
    got = wp.draft_plan("brief", ORDER, COLLECTION, Llm(raw))
    assert extra in [f.path for f in got.files]


@pytest.mark.parametrize("bad", ["{not json", plan(capabilities=[])])
def test_a_returned_plan_can_be_corrected(bad):
    llm = Llm(bad, plan())
    assert len(wp.draft_plan("brief", ORDER, COLLECTION, llm).files) == len(plan()["files"])
    assert llm.seen[1][-2]["role"] == "assistant"


@pytest.mark.parametrize("brief", ["b1", "b2"])
def test_no_writer_llm_plans_nothing(brief):
    with pytest.raises(wp.WriterUnavailable):
        wp.draft_plan(brief, ORDER, COLLECTION, None)


@pytest.mark.parametrize(
    "collection, specs",
    [(COLLECTION, '"inputs": [\n    "x"\n  ]'), (Collection(uses=[]), "(no block was pulled from the Store)")],
)
def test_the_writer_kernel_carries_the_block_specs_and_the_brief(collection, specs):
    system, user = wp.plan_messages("THE BRIEF", collection)
    assert specs in system["content"]
    assert user["content"] == "THE BRIEF"


@pytest.mark.parametrize(
    "raw, expected",
    [
        (plan(), ["## File manifest\n- `app/main.py`: the app. Capability: c2",
                  "- `GET /visits` -> `app/visits.py`: list. Capability: c1",
                  "## Capability mapping\n- c1: a. Files: `app/visits.py`. Routes: `GET /visits`",
                  "- c2: b. Files: `app/main.py`. Routes: none",
                  "## Block execution\n- Block: alpha. Usage: partial. Plan: wrap it. Adapter: none",
                  "- Scratch: ghost. Capability: c1. Plan: write it"]),
        (plan(routes=[], blocks=[{"block_id": "alpha", "decision": "use_whole", "how": "call\nit",
                                  "adapter": "app/main.py"}],
              capabilities=[{"capability_id": "c1", "approach": "a"}]),
         ["## Route map\n- (none)", "- c1: a. Files: none. Routes: none", "- `app/visits.py`: visits. Capability: none",
          "## Block execution\n- Block: alpha. Usage: whole. Plan: call it. Adapter: `app/main.py`"]),
    ],
)
def test_render_has_the_four_sections(raw, expected):
    text = wp.render_plan(wp.parse_plan(raw), RENDER_ORDER)
    for part in expected:
        assert part in text


@pytest.mark.parametrize(
    "raw, reason",
    [(plan(capabilities=[]), "not mapped: c1, c2"), ("{not json", "not valid JSON")],
)
def test_a_refusal_carries_the_attempts_and_the_last_reason(raw, reason):
    with pytest.raises(wp.PlanRefused) as caught:
        wp.draft_plan("brief", ORDER, COLLECTION, Llm(*[raw] * (MAX_RETRIES + 1)))
    assert caught.value.attempts == MAX_RETRIES + 1
    assert isinstance(caught.value.last, wp.PlanError) and reason in str(caught.value.last)
    assert str(caught.value).startswith(f"the Writer's plan failed its checks {MAX_RETRIES + 1} times; last reason:")


@pytest.mark.parametrize(
    "words",
    [
        "A Build from Scratch line named by a capability is not a block",
        "with no block decision and no block.json.",
        "Plan no other file under scratch_blocks/.",
    ],
)
def test_the_writers_teaching_keeps_block_json_to_blocks_built_new(words):
    system = wp.plan_messages("brief", COLLECTION)[0]["content"]
    assert words in " ".join(system.split())

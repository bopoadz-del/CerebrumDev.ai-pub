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


def plan(**change):
    base = {
        "files": [{"path": "app/main.py", "purpose": "the app"}, {"path": "app/visits.py", "purpose": "visits"}],
        "routes": [{"method": "GET", "path": "/visits", "purpose": "list"}],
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
        (plan(routes=[{"method": "FETCH", "path": "/v", "purpose": "p"}]), "does not match the plan shape"),
        (plan(files=[{"path": "a.py", "purpose": "p"}, {"path": "a.py", "purpose": "q"}]), "planned more than once"),
        (plan(files=[{"path": "../a.py", "purpose": "p"}]), "leave the product folder"),
        (plan(files=[{"path": "/etc/a.py", "purpose": "p"}]), "leave the product folder"),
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


@pytest.mark.parametrize("bad", ["{not json", plan(capabilities=[])])
def test_a_returned_plan_can_be_corrected(bad):
    llm = Llm(bad, plan())
    assert len(wp.draft_plan("brief", ORDER, COLLECTION, llm).files) == 2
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
        (plan(), ["## File manifest\n- `app/main.py`: the app", "- `GET /visits`: list",
                  "### c1\nFiles: app/visits.py\nRoutes: GET /visits\na", "- ghost: build_new. write it"]),
        (plan(routes=[], blocks=[], capabilities=[{"capability_id": "c1", "approach": "a"}]),
         ["## Route map\n- (none)", "Files: (none)\nRoutes: (none)", "## Block execution\n- (none)"]),
    ],
)
def test_render_has_the_four_sections(raw, expected):
    text = wp.render_plan(wp.parse_plan(raw))
    for part in expected:
        assert part in text

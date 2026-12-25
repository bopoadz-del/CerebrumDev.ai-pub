"""The Writer's work plan: shape, checks against the order and collection, retries."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.work_plan as wp
from app.factory.flow.architect_draft import MAX_RETRIES
from app.factory.flow.llm import NoJsonObject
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


def brief_for(order=ORDER, collection=COLLECTION):
    """The BUILD_BRIEF.md step 3 writes for *order* and *collection*."""
    from app.factory.flow.brief_compiler import compile_brief
    return compile_brief(order, collection)


def blocks_for(collection=COLLECTION):
    """The BLOCKS_COLLECTED.json step 3 writes."""
    return json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n"


def messages(level="prototype", order=ORDER, collection=COLLECTION):
    return wp.plan_messages(brief_for(order, collection), blocks_for(collection), order, collection, level)


def draft(order, collection, llm, on_reask=None):
    return wp.draft_plan(brief_for(order, collection), blocks_for(collection), order, collection, llm, on_reask)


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
        # The QA generator's facts, required for a route-ful plan (owner's 6:43 PM
        # ruling). The base route takes no request/reply fields, so only these two.
        "data_dir_setting": "DATA_DIR",
        "app_entry": "app.main:app",
    }
    base.update(change)
    return base


class Llm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.mark.parametrize("raw", [plan(), json.dumps(plan(routes=[], capabilities=[
    {"capability_id": "c1", "files": ["app/visits.py"], "approach": "a"},
    {"capability_id": "c2", "approach": "b"}]))])
def test_a_good_plan_passes(raw):
    got = draft(ORDER, COLLECTION, Llm(raw))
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
        draft(ORDER, COLLECTION, llm)
    assert len(llm.seen) == MAX_RETRIES + 1
    assert reason.split(":")[0] in llm.seen[1][-1]["content"]


@pytest.mark.parametrize(
    "extra", ["scratch_blocks/ghost/impl.py", "scratch_blocks\\ghost\\README.md"]
)
def test_a_block_built_new_may_hold_more_files_in_its_own_scratch_folder(extra):
    raw = plan(files=plan()["files"] + [{"path": extra, "purpose": "part of ghost"}])
    got = draft(ORDER, COLLECTION, Llm(raw))
    assert extra in [f.path for f in got.files]


@pytest.mark.parametrize("bad", ["{not json", plan(capabilities=[])])
def test_a_returned_plan_can_be_corrected(bad):
    llm = Llm(bad, plan())
    assert len(draft(ORDER, COLLECTION, llm).files) == len(plan()["files"])
    assert llm.seen[1][-2]["role"] == "assistant"


@pytest.mark.parametrize("brief", ["b1", "b2"])
def test_no_writer_llm_plans_nothing(brief):
    with pytest.raises(wp.WriterUnavailable):
        draft(ORDER, COLLECTION, None)


@pytest.mark.parametrize(
    "collection, fragment",
    [(COLLECTION, '"inputs"'), (Collection(uses=[]), '"pulled": {}')],
)
def test_the_writer_kernel_carries_the_block_specs_and_the_brief(collection, fragment):
    brief = brief_for(ORDER, collection)
    blocks = blocks_for(collection)
    system, user = wp.plan_messages(brief, blocks, ORDER, collection, "prototype")
    assert brief.rstrip("\n") in user["content"]
    assert blocks.rstrip("\n") in user["content"]
    assert fragment in user["content"]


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
        draft(ORDER, COLLECTION, Llm(*[raw] * (MAX_RETRIES + 1)))
    assert caught.value.attempts == MAX_RETRIES + 1
    assert isinstance(caught.value.last, wp.PlanError) and reason in str(caught.value.last)
    assert str(caught.value).startswith(f"the Writer's plan failed its checks {MAX_RETRIES + 1} times; last reason:")


def _kernel_lines(system):
    block = system.split("WHAT THE PRODUCT MUST MEET", 1)[1].split("READINESS ITEMS (", 1)[0]
    return [line[2:] for line in block.splitlines() if line.startswith("- ")]


@pytest.mark.parametrize("level, groups, count, carried, absent", [
    ("prototype", ["prototype:"], 7, "is served by the running product with HTTP 200", "One outbound notification is really delivered"),
    ("pilot", ["prototype:", "pilot:"], 29, "One outbound notification is really delivered", "found again by what it says"),
    ("production", ["prototype:", "pilot:", "production:"], 35, "found again by what it says", None),
])
def test_the_plan_pass_carries_the_level_kernel_of_its_level_and_every_level_below(level, groups, count, carried, absent):
    """The Writer draws the plan knowing what the level demands: one kernel
    (``standards/level_checks.json``), every level together, none above."""
    system = messages(level)[0]["content"]
    lines = _kernel_lines(system)
    named = [line for line in system.splitlines() if line in ("prototype:", "pilot:", "production:")]
    assert (named, len(lines), any(carried in line for line in lines)) == (groups, count, True)
    assert absent is None or absent not in system


@pytest.mark.parametrize("level", ["prototype", "pilot", "production"])
def test_the_plan_kernel_is_the_same_text_the_build_step_reads(level):
    """No second list: every requirement the build step can send is in the plan pass word for word."""
    from app.factory.flow import level_checks

    system = messages(level)[0]["content"]
    wanted = [check.requirement for check in level_checks.checks_for(level, frozenset(level_checks.Fact))]
    lines = _kernel_lines(system)
    assert len(wanted) == len(lines) and all(line.startswith(text) for line, text in zip(lines, wanted))


@pytest.mark.parametrize("fragment, condition", [
    ("found again by what it says", "(only if the product has: documents)"),
    ("A field with a fixed set of values", "(only if the product has: request fields, fixed set fields)"),
])
def test_a_kernel_line_names_the_condition_it_turns_on_and_decides_nothing(fragment, condition):
    lines = _kernel_lines(messages("production")[0]["content"])
    assert [line.endswith(condition) for line in lines if fragment in line] == [True]


@pytest.mark.parametrize(
    "words",
    [
        "A Build from Scratch line named by a capability is not a block",
        "with no block decision and no block.json.",
        "Plan no other file under scratch_blocks/.",
    ],
)
def test_the_writers_teaching_keeps_block_json_to_blocks_built_new(words):
    system = messages("prototype")[0]["content"]
    assert words in " ".join(system.split())


# ---- real-model run of 12 Dec, R1 and R2: the return says what each refused block line is ----

REAL_ORDER = validate_order({
    "level": "prototype", "product_name": "P",
    "capabilities": [
        {"id": "tool_catalog", "description": "d", "origin": "architect"},
        {"id": "return_tool", "description": "d", "origin": "architect"},
        {"id": "accounts", "description": "d", "origin": "architect",
         "blocks": [{"block_id": "user_auth", "usage": "partial"}, {"block_id": "database", "usage": "none"}]},
    ],
})
REAL_COLLECTION = Collection(uses=[], pulled={"user_auth": {"block": {"id": "user_auth"}, "path": "vendor/blocks/user_auth"}},
                             from_scratch=[])
SCRATCH_ORDER = validate_order({
    "level": "prototype", "product_name": "P",
    "capabilities": [
        {"id": "visits", "description": "d", "origin": "architect"},
        {"id": "notes", "description": "d", "origin": "architect", "blocks": [{"block_id": "ghost", "usage": "whole"}]},
    ],
})
SCRATCH_COLLECTION = Collection(uses=[], pulled={}, from_scratch=["ghost"])


def _real_plan(caps, blocks, extra_files=()):
    files = [{"path": f"app/{c}.py", "purpose": c} for c in caps] + list(extra_files)
    return {
        "files": files,
        "routes": [],
        "capabilities": [{"capability_id": c, "files": [f"app/{c}.py"], "approach": "a"} for c in caps],
        "blocks": blocks,
    }


@pytest.mark.parametrize(
    "order, collection, bad_blocks, good_blocks, extra, says, not_says",
    [
        # R1 + R2 as the real Writer sent them: build_new on each capability's own Scratch line,
        # not_used on the block the brief marks none.
        (REAL_ORDER, REAL_COLLECTION,
         [{"block_id": "user_auth", "decision": "use_part", "how": "h"},
          {"block_id": "tool_catalog", "decision": "build_new", "how": "h"},
          {"block_id": "return_tool", "decision": "build_new", "how": "h"},
          {"block_id": "database", "decision": "not_used", "how": "h"}],
         [{"block_id": "user_auth", "decision": "use_part", "how": "h"}],
         [],
         ["neither pulled nor listed to build: database, return_tool, tool_catalog",
          'return_tool, tool_catalog: a Build from Scratch line named by a capability is product code under that '
          'capability, not a block; plan its files and routes there and give it no line in "blocks"',
          'database: the brief marks it "Usage: none", so it was not pulled; give it no line in "blocks"',
          '"blocks" takes a line only for a pulled block (user_auth) or a Build from Scratch line named by a block id (none)'],
         []),
        # R1 alone, beside a real Scratch block: no none sentence, and the listed-to-build block is named.
        (SCRATCH_ORDER, SCRATCH_COLLECTION,
         [{"block_id": "ghost", "decision": "build_new", "how": "h"},
          {"block_id": "visits", "decision": "build_new", "how": "h"}],
         [{"block_id": "ghost", "decision": "build_new", "how": "h"}],
         [{"path": "scratch_blocks/ghost/block.json", "purpose": "spec"}],
         ["neither pulled nor listed to build: visits",
          "visits: a Build from Scratch line named by a capability is product code",
          '"blocks" takes a line only for a pulled block (none) or a Build from Scratch line named by a block id (ghost)'],
         ["Usage: none"]),
    ],
)
def test_a_block_line_on_a_capability_or_a_none_block_comes_back_saying_what_it_is(
        order, collection, bad_blocks, good_blocks, extra, says, not_says):
    caps = [c.id for c in order.capabilities]
    llm = Llm(_real_plan(caps, bad_blocks, extra), _real_plan(caps, good_blocks, extra))
    got = draft(order, collection, llm)
    assert [b.block_id for b in got.blocks] == [b["block_id"] for b in good_blocks]
    returned = llm.seen[1][-1]["content"]
    assert all(s in returned for s in says) and not any(s in returned for s in not_says)


@pytest.mark.parametrize("pulled", [{}, {"alpha": {"block": {"id": "alpha"}, "path": "vendor/blocks/alpha"}}])
def test_the_writer_is_taught_a_none_block_gets_no_line(pulled):
    system = messages("prototype", ORDER, Collection(uses=[], pulled=pulled, from_scratch=[]))[0]["content"]
    assert 'A block the brief marks "Usage: none" was not pulled: give it no line in "blocks".' in system


@pytest.mark.parametrize("reason", ["the reply is empty", "the reply is cut"])
def test_an_unreadable_reply_is_asked_again_and_reported(reason):
    llm, asks = Llm(NoJsonObject(reason), plan()), []
    got = draft(ORDER, COLLECTION, llm, lambda n, why: asks.append((n, why)))
    assert len(got.files) == len(plan()["files"])
    assert asks == [(1, reason)]
    assert llm.seen[1][-1]["content"].startswith(f"Your reply could not be read: {reason}.")


@pytest.mark.parametrize("bad", ["{not json", plan(capabilities=[])])
def test_unreadable_and_failed_plans_share_one_limit(bad):
    llm, asks = Llm(bad, NoJsonObject("first"), NoJsonObject("second")), []
    assert MAX_RETRIES == 2
    with pytest.raises(NoJsonObject, match="second"):
        draft(ORDER, COLLECTION, llm, lambda n, why: asks.append(n))
    assert asks == [1, 2] and len(llm.seen) == 3


@pytest.mark.parametrize("bad, reason", [
    (NoJsonObject("the reply is cut"), "the reply is cut"),
    ("{not json", "the plan is not valid JSON"),
])
def test_a_caller_with_no_recorder_still_gets_each_reask_on_the_plan(bad, reason):
    got = draft(ORDER, COLLECTION, Llm(bad, plan()))
    assert [n for n, _ in got.reasks] == [1]
    assert got.reasks[0][1].startswith(reason)
    assert draft(ORDER, COLLECTION, Llm(plan())).reasks == ()


@pytest.mark.parametrize("last, error", [
    (NoJsonObject("third"), NoJsonObject),
    ("{not json", wp.PlanRefused),
    (TimeoutError("the provider went away"), TimeoutError),
])
def test_an_error_after_reasks_carries_each_of_them(last, error):
    llm = Llm(NoJsonObject("first"), NoJsonObject("second"), last)
    with pytest.raises(error) as raised:
        draft(ORDER, COLLECTION, llm)
    assert raised.value.reasks == ((1, "first"), (2, "second"))


# ---- PR 9: the two PlannedRoute marks and the plan's readiness list ----------


def _route(**over):
    base = {"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "list"}
    base.update(over)
    # Every request and reply field needs a declared type (owner's 6:43 PM ruling);
    # default each to "text" unless the case gives its own types.
    base.setdefault("request_types", {f: "text" for f in base.get("request", [])})
    base.setdefault("reply_types", {f: "text" for f in base.get("reply", [])})
    # A route that takes request fields gives one sample request it accepts.
    fixed = base.get("fixed_set", {})
    base.setdefault("sample", {f: (fixed[f][0] if fixed.get(f) else "v") for f in base.get("request", [])})
    return base


@pytest.mark.parametrize(
    "raw, reason",
    [
        (plan(routes=[_route(request=["a"], required=["z"])]),
         "does not take: z"),
        (plan(routes=[_route(request=["a"], fixed_set={"z": ["x"]})]),
         "gives a fixed set for 'z', which the route does not take"),
        (plan(routes=[_route(request=["a"], fixed_set={"a": []})]),
         "empty fixed set for 'a'"),
        (plan(routes=[_route(request=["a"], required=["a", "a"])]),
         "marks a required field more than once: a"),
        (plan(routes=[_route(request=["a"], fixed_set={"a": ["x", "x"]})]),
         "repeats a value in the fixed set for 'a': x"),
        (plan(readiness={"ci_file": ".github/workflows/ci.yml"}), "'ci_file' the file '.github/workflows/ci.yml', which is not in files"),
        (plan(readiness={"dockerfile": "GET /visits"}), "'dockerfile' the file 'GET /visits', which is not in files"),
        (plan(readiness={"health_route": "GET /health"}), "'health_route' the route 'GET /health', which is not in routes"),
        (plan(readiness={"health_route": "app/main.py"}), "'health_route' the route 'app/main.py', which is not in routes"),
        (plan(readiness={"open_routes": ["GET /visits", "GET /gone"]}), "not in routes: GET /gone"),
        (plan(readiness={"open_routes": "GET /visits"}), "'open_routes' one route"),
        (plan(readiness={"ci_file": ["app/main.py"]}), "'ci_file' a list"),
        (plan(readiness={"bogus_item": "app/main.py"}), "'bogus_item', which is not an item of the close declaration"),
        (plan(readiness={"test_command": "app/main.py"}), "'test_command', which is a value given when the product is closed"),
        (plan(readiness=["ci_file"]), "readiness: Input should be a valid dictionary"),
    ],
)
def test_route_marks_and_readiness_are_checked(raw, reason):
    with pytest.raises(wp.PlanError, match=reason):
        wp.check_plan(wp.parse_plan(raw), ORDER, COLLECTION)


@pytest.mark.parametrize(
    "routes, readiness, shown",
    [
        ([_route(request=["sku", "note", "status"], required=["sku"],
                 fixed_set={"status": ["new", "paid"]})],
         {"ci_file": "app/main.py", "health_route": "GET /visits"},
         ["Required: sku", "Fixed set status: new, paid", "## Readiness", "- `ci_file`: `app/main.py`",
          "- `health_route`: `GET /visits`"]),
        ([_route(request=["a"])], {"dockerfile": "app/main.py", "open_routes": ["GET /visits"]},
         ["## Readiness", "- `dockerfile`: `app/main.py`", "- `open_routes`: `GET /visits`"]),
    ],
)
def test_marks_and_readiness_pass_and_round_trip(routes, readiness, shown):
    raw = plan(routes=routes, readiness=readiness)
    parsed = wp.parse_plan(raw)
    wp.check_plan(parsed, ORDER, COLLECTION)  # no raise
    reparsed = wp.parse_plan(parsed.model_dump_json())
    assert reparsed.routes[0].required == parsed.routes[0].required
    assert reparsed.routes[0].fixed_set == parsed.routes[0].fixed_set
    assert reparsed.readiness == parsed.readiness == readiness
    text = wp.render_plan(parsed, RENDER_ORDER)
    for part in shown:
        assert part in text


@pytest.mark.parametrize("change, reason", [
    ({"data_dir_setting": None}, "names no data-folder setting"),
    ({"app_entry": None}, "names no app entry"),
    ({"app_entry": "notcolon"}, "is not of the form 'module:attr'"),
    ({"routes": [_route(request=["a"], request_types={})]}, "declares no type for request field.s.: a"),
    ({"routes": [_route(request=["a"], request_types={"a": "weird"})]}, "not one of"),
    ({"routes": [_route(path="/visits/{vid}")]}, "has path parameter 'vid' but names no id source"),
])
def test_a_route_ful_plan_without_the_qa_facts_is_refused(change, reason):
    """The QA generator's facts are required for any route-ful plan (owner's
    6:43 PM ruling): the data-folder setting, the app entry, a type per field,
    and an id source per path parameter."""
    with pytest.raises(wp.PlanError, match=reason):
        wp.check_plan(wp.parse_plan(plan(**change)), ORDER, COLLECTION)


def test_an_id_source_must_name_a_real_id_ref_reply_of_a_real_route():
    maker = _route(method="POST", path="/visits", file="app/visits.py", reply=["visit_id"],
                   reply_types={"visit_id": "id_ref"})
    caps = [{"capability_id": "c1", "files": ["app/visits.py"],
             "routes": ["POST /visits", "GET /visits/{vid}"], "approach": "a"},
            {"capability_id": "c2", "files": ["app/main.py"], "routes": [], "approach": "b"}]
    good = _route(method="GET", path="/visits/{vid}", file="app/visits.py",
                  id_sources={"vid": {"from_route": "POST /visits", "field": "visit_id"}})
    wp.check_plan(wp.parse_plan(plan(routes=[maker, good], capabilities=caps)), ORDER, COLLECTION)  # no raise
    bad = _route(method="GET", path="/visits/{vid}", file="app/visits.py",
                 id_sources={"vid": {"from_route": "POST /visits", "field": "nope"}})
    with pytest.raises(wp.PlanError, match="which that route does not return as an id"):
        wp.check_plan(wp.parse_plan(plan(routes=[maker, bad], capabilities=caps)), ORDER, COLLECTION)


@pytest.mark.parametrize(
    "words",
    [
        'In "required" name the request fields the route refuses the call without',
        'in "fixed_set" give, for each request field that takes a closed set',
        'In "readiness" give, for each item under READINESS ITEMS that your product has',
        "points at a file or route your plan does not have, blocks the plan at review",
        "HOW THIS PLAN PASS RUNS.",
        "Round 1 of the review always returns feedback",
    ],
)
def test_the_plan_teaching_carries_the_marks_and_the_process_rules(words):
    system = messages("prototype")[0]["content"]
    assert words in system


@pytest.mark.parametrize(
    "level, told, not_told",
    [
        ("prototype",
         ["- ci_file (file): ", "- dockerfile (file): ", "- health_route (route): ", "- page_route (route): ",
          "- sign_in_route (route): ", "- open_routes (routes): "],
         ["- create_route", "- notify_route", "- test_command", "- store_setting"]),
        ("pilot",
         ["- ci_file (file): ", "- create_route (route): ", "- read_route (route): ", "- notify_route (route): "],
         ["- request_samples", "- enum_values", "- credential_header", "- id_field"]),
    ],
)
def test_the_writer_is_told_each_item_its_plan_must_provide_from_the_kernel(level, told, not_told):
    from app.factory.flow import level_checks

    system = messages(level)[0]["content"]
    items = system[system.index("READINESS ITEMS ("):]
    for line in told:
        assert line in items
    for line in not_told:
        assert line not in items
    # the list is the kernel's own: every file or route item a check of this level needs, and no other
    needed = {name for name, _ in level_checks.plan_items(level, frozenset(level_checks.Fact))}
    assert {line.split(" ")[1] for line in items.splitlines() if line.startswith("- ")} == needed
    declares = level_checks.load_declares()
    assert all(declares[name].kind != "value" for name in needed)


# PR 9 follow-up: the two input checks now read the plan marks (missing_field_422
# reads ``required``; enum_422 reads ``fixed_set``), so the Writer's teaching says
# so. #430 removed the sentence because it was then false and this test held that;
# the sentence is true now, so the test now holds that it is present and that the
# runners really read the marks.
@pytest.mark.parametrize(
    "runner_name, mark_source",
    [("run_missing_field_422", "route.required"), ("run_enum_422", "route.fixed_set")],
)
def test_the_plan_teaching_and_the_runners_say_the_input_checks_read_the_marks(runner_name, mark_source):
    import inspect
    from app.factory.flow import level_checks

    assert "The input checks read these marks" in messages("pilot")[0]["content"]
    assert mark_source in inspect.getsource(getattr(level_checks, runner_name))


# ---- the facts the tests are generated from: taught to the Writer, held by the plan check


_TOLD_PEOPLE = {
    "routes": [
        {"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "list",
         "needs_first": ["POST /visits"]},
        {"method": "POST", "path": "/people", "file": "app/visits.py", "purpose": "add a person",
         "request": ["name", "pin"], "required": ["name", "pin"],
         "request_types": {"name": "text", "pin": "text"}, "sample": {"name": "Sana", "pin": "4-digits-or-more"},
         "reply": ["person_id"], "reply_types": {"person_id": "id_ref"}},
        {"method": "POST", "path": "/login", "file": "app/visits.py", "purpose": "sign in",
         "request": ["name", "pin"], "request_types": {"name": "text", "pin": "text"},
         "sample": {"name": "Sana", "pin": "4-digits-or-more"}, "needs_first": ["POST /people"],
         "reply": ["token"], "reply_types": {"token": "text"}},
        {"method": "POST", "path": "/visits", "file": "app/visits.py", "purpose": "book a visit",
         "request": ["person_id", "day"], "required": ["day"],
         "request_types": {"person_id": "id_ref", "day": "date"}, "sample": {"day": "2025-02-03"},
         "id_sources": {"person_id": {"from_route": "POST /people", "field": "person_id"}},
         "reply": ["visit_id", "day"], "reply_types": {"visit_id": "id_ref", "day": "date"}},
        {"method": "GET", "path": "/visits/{visit_id}", "file": "app/visits.py", "purpose": "read a visit",
         "id_sources": {"visit_id": {"from_route": "POST /visits", "field": "visit_id"}},
         "reply": ["visit_id", "day"], "reply_types": {"visit_id": "id_ref", "day": "date"}},
        {"method": "POST", "path": "/visits/{visit_id}/void", "file": "app/visits.py", "purpose": "void; the desk only",
         "id_sources": {"visit_id": {"from_route": "POST /visits", "field": "visit_id"}},
         "reply": ["voided"], "reply_types": {"voided": "boolean"}, "refuses_sample_person": True},
        {"method": "POST", "path": "/back/{link}", "file": "app/visits.py", "purpose": "a new pin, from the mailed link",
         "request": ["pin"], "request_types": {"pin": "text"}, "sample": {"pin": "4-digits-or-more"},
         "sent_to_person": ["link"], "reply": ["done"], "reply_types": {"done": "boolean"}},
    ],
    "readiness": {"sign_in_route": "POST /login", "open_routes": ["POST /people", "POST /login"]},
    "credential": {"reply_field": "token", "header": "Authorization", "scheme": "Bearer"},
}
_TOLD_UPLOADS = {
    "routes": [
        {"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "search",
         "request": ["day"], "request_types": {"day": "date"}, "sample": {"day": "2025-02-03"},
         "reply": ["found"], "reply_types": {"found": "list"}},
        {"method": "POST", "path": "/sheets", "file": "app/visits.py", "purpose": "take a sheet",
         "request": ["sheet", "kind"], "required": ["sheet"], "fixed_set": {"kind": ["plan", "photo"]},
         "request_types": {"sheet": "file", "kind": "text"}, "sent_as": "multipart",
         "sample": {"sheet": {"filename": "a.csv", "content": "x,y"}, "kind": "plan"},
         "reply": ["sheet_id", "rows"], "reply_types": {"sheet_id": "id_ref", "rows": "whole_number"}},
    ],
    "readiness": {"open_routes": ["GET /visits", "POST /sheets"]},
}


def _drop(key, field):
    def change(raw):
        next(r for r in raw["routes"] if f"{r['method']} {r['path']}" == key).pop(field)
    return change


@pytest.mark.parametrize(
    "told, shown, left_out, reason",
    [
        (_TOLD_PEOPLE,
         ['Sample request: {"day": "2025-02-03"}', "Id person_id: from POST /people, field person_id",
          "Needs first: POST /people", "## Test facts", "- Data folder setting: `DATA_DIR`", "- App entry: `app.main:app`",
          "Refuses the sample person: the test checks the refusal only.",
          "Sent to the person in a message, in no reply: link; the test checks that a made-up one is refused.",
          "header `Authorization` as `Bearer <token>`, the token from the sign-in reply field `token`"],
         _drop("POST /visits", "sample"), "takes request fields but gives no sample request"),
        (_TOLD_UPLOADS,
         ["Sent as: multipart", 'Sample request: {"day": "2025-02-03"}', "## Test facts", "- App entry: `app.main:app`"],
         _drop("POST /sheets", "sent_as"), "is not sent as multipart"),
    ],
)
def test_the_writer_is_told_the_test_facts_and_a_plan_written_to_them_passes_and_shows_them(told, shown, left_out, reason):
    system = messages()[0]["content"]
    for name in ("request_types", "reply_types", "id_sources", "sample", "sent_as", "needs_first",
                 "refuses_sample_person", "sent_to_person", "data_dir_setting", "app_entry", "credential"):
        assert f'"{name}"' in system, f"the Writer is not shown {name} in the plan's shape"
    for type_name in wp.FIELD_TYPES:
        assert type_name in system.split("closed list:", 1)[1].split(".", 1)[0]
    good = plan(**told)
    kept = draft(ORDER, COLLECTION, Llm(good))
    text = wp.render_plan(kept, ORDER)
    for line in shown:
        assert line in text
    bad = json.loads(json.dumps(good))
    left_out(bad)
    llm = Llm(bad, good)
    assert draft(ORDER, COLLECTION, llm).routes == kept.routes
    assert reason in llm.seen[1][-1]["content"]

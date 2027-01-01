"""Seat calibration, steps 0 to 4 (FMTAKE 11:40Z and 12:10Z, points 1-9, 15,
17, 18): every fault comes back in one return, the user's out-of-scope words
cross the seam to the Architect and the brief, a block the Store does not
hold says so in the manifest, and a pulled block's imports and declared
input values reach the brief as facts. No model is called: every model is a
scripted callable. Each name is read from its module inside the test, so a
name the module does not have fails that test alone."""

from __future__ import annotations

import hashlib
import json

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.brief_compiler as brief_compiler
import app.factory.flow.chat as chat
import app.factory.flow.chat_brief as cb
import app.factory.flow.chat_session as cs
import app.factory.flow.collector as collector
import app.factory.flow.levels as levels
import app.factory.flow.plan_review as plan_review
import app.factory.flow.rules as rules
import app.factory.flow.work_plan as wp
from app.factory.flow.architect_order import validate_order
from app.factory.flow.store import MANIFEST, REGISTRY
from tests.factory.flow.store_certificates import certify

LEVELS = levels.level_ids()


class _Model:
    """A scripted model: its replies in order; records what it saw."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def _session(level_id, *lines):
    session = cs.ChatSession()
    cs.set_level(session, level_id)
    for line in lines:
        cs.record_turn(session, cs.Role.user, line)
    return session


# ---- points 1, 18: the chat sends every fault back in one return ------------


@pytest.mark.parametrize("level_id,cite", [(LEVELS[0], 9), (LEVELS[1], 12)])
def test_a_draft_with_three_faults_goes_back_once_with_all_three_numbered(level_id, cite):
    session = _session(level_id, "a tool to log visits", "only me tests it")
    bad = {
        "action": "draft_platform",
        "answered": [{"question_id": "not_a_question", "turn_index": 0}],
        "features": "the visit log",
        "out_of_scope": [cite],
    }
    model = _Model(bad, {"action": "reply", "message": "ok"})
    chat.decide(session, "draft it", model)
    refused = model.seen[1][-1]["content"]
    assert refused.startswith("REFUSED: 1) ")
    assert '"features" must be a list' in refused
    assert "'not_a_question' is not one of" in refused
    assert f"cites user turn {cite}" in refused
    assert "2) " in refused and "3) " in refused


@pytest.mark.parametrize(
    "raw,reasons",
    [
        ({"action": "draft_platform", "features": "x", "out_of_scope": "y"},
         ['"features" must be a list', '"out_of_scope" must be a list']),
        ({"action": "reply", "message": 3, "level": "no_such_level"},
         ['"message" must be a string', "'no_such_level' is not a build level"]),
    ],
)
def test_every_shape_fault_is_named_in_one_return(raw, reasons):
    with pytest.raises(chat.DecisionInvalid) as info:
        chat.decision_of(raw)
    text = str(info.value)
    for n, reason in enumerate(reasons, 1):
        assert f"{n}) " in text and reason in text
    assert len(chat.read_decision(raw)[1]) == len(reasons)


@pytest.mark.parametrize("saved,proposed", [(LEVELS[0], LEVELS[1]), (LEVELS[1], LEVELS[2])])
def test_a_refusal_with_several_reasons_names_them_all_numbered(saved, proposed):
    session = _session(saved, "x")
    session.blueprint_approved = True
    decision = chat.Decision(chat.Action.draft_platform, level=proposed)
    assert chat.decision_refusal(session, decision) == (
        "1) the blueprint is approved: the build level is frozen; propose no level. "
        "2) the blueprint is approved: the brief is frozen and nothing is drafted."
    )


@pytest.mark.parametrize("level_id,before", [(LEVELS[0], 0), (LEVELS[1], 2)])
def test_the_chat_brief_collects_every_citation_fault(level_id, before):
    turns = [f"early {i}" for i in range(before)] + ["an answer", "another"]
    with pytest.raises(cb.ChatBriefError) as info:
        cb.build_chat_brief(level_id, turns, [cb.Citation("nope", before)], [len(turns) + 3], [-1])
    faults = info.value.faults
    assert len(faults) == 3
    assert "'nope' is not one of" in faults[0]
    assert f"a feature cites user turn {len(turns) + 3}" in faults[1]
    assert "an out-of-scope item cites user turn -1" in faults[2]


# ---- point 2: a question cited twice is told how to cite ---------------------


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_a_question_cited_twice_is_told_to_cite_once_and_put_the_rest_in_features(level_id):
    qid = levels.questions_for(level_id)[0]["id"]
    turns = ["first answer", "a name added later"]
    with pytest.raises(cb.ChatBriefError) as info:
        cb.build_chat_brief(level_id, turns, [cb.Citation(qid, 0), cb.Citation(qid, 1)], [], [])
    assert info.value.faults == [
        f"question {qid!r} is cited twice: cite it once, with the USER TURN that holds most of its "
        "answer, and put a later turn that adds to it (a name, a detail) in features"
    ]


@pytest.mark.parametrize("level_id", LEVELS[:2])
def test_the_kernel_teaches_to_cite_a_question_once(level_id):
    system = chat.chat_messages(_session(level_id, "x"), "x")[0]["content"]
    assert "Cite each question once, with the USER TURN that holds most of its answer" in system


# ---- points 3, 4: the user's out-of-scope words reach the Architect ---------


def _brief(lines, out_at):
    turns = [{"turn_index": 2 * i + 1, "text": t} for i, t in enumerate(lines)]
    return {
        "level": "x",
        "answers": [],
        "user_turns": turns,
        "features": [],
        "out_of_scope": [turns[n] for n in out_at],
        "text": " / ".join(lines),
    }


def _draft(level_id, refs=(1,)):
    return {
        "level": level_id, "product_name": "P", "summary": "s",
        "capabilities": [{"id": "c0", "description": "d", "origin": "user",
                          "requirement_refs": list(refs), "blocks": []}],
    }


@pytest.mark.parametrize(
    "lines,out_at,expected",
    [
        (["log visits", "no login please", "a CSV out"], [1], "lines 2"),
        (["only A", "no payments", "no maps", "go on"], [1, 2], "lines 2, 3"),
    ],
)
def test_out_of_scope_lines_are_named_to_the_architect_and_kept_on_the_order(lines, out_at, expected):
    brief = _brief(lines, out_at)
    user = architect_draft.draft_messages(brief, "pilot", [])[1]["content"]
    assert f"OUT OF SCOPE (the user's words): {expected}" in user
    order = architect_draft.draft_order(brief, "pilot", [], _Model(_draft("pilot")))
    assert order.out_of_scope == [lines[n] for n in out_at]


@pytest.mark.parametrize("lines", [["one ask"], ["a", "b"]])
def test_no_out_of_scope_line_reads_none(lines):
    user = architect_draft.draft_messages(_brief(lines, []), "pilot", [])[1]["content"]
    assert "OUT OF SCOPE (the user's words): lines (none)" in user


@pytest.mark.parametrize(
    "sentence",
    [
        "Never draft what an OUT OF SCOPE line rules out.",
        "A USER LINE that only asks to start or to go on needs no capability.",
        "A block whose purpose reads \"(not declared)\": judge it from its inputs and\n  outputs",
        "is yours only when it stays inside the\n  level and no USER LINE rules it out; otherwise drop it.",
    ],
)
def test_the_architect_teaching_carries_the_scope_sentences(sentence):
    system = architect_draft.draft_messages(_brief(["x"], []), "pilot", [])[0]["content"]
    assert sentence in system


@pytest.mark.parametrize(
    "seat, sentence",
    [
        (architect_draft._TEACHING, "A rule line carries its whole condition, because the line is what gets tried"),
        (architect_draft._TEACHING, "What you add yourself never loosens a rule of the user."),
        (plan_review._TEACHING, "for each rule line ask which route of the plan refuses it when it is broken"),
        (rules.PLAN_RULES, "Each rule line has a route that refuses the call that would break it"),
        (rules.OWN_TESTS_RULES, "Each rule of each record in the brief is tried by a test that breaks it and is refused"),
        (rules.OWN_TESTS_RULES, "what it shows and sends is read from the plan, never guessed"),
    ],
)
def test_each_seat_is_taught_that_a_rule_keeps_its_condition_and_is_tried_broken(seat, sentence):
    """The one who writes the rule lines, the one who reviews the plan against them, and the one who builds."""
    assert sentence in " ".join(seat.replace("\\\n", "").split())


@pytest.mark.parametrize("lines", [["log visits", "a CSV out"], ["only ask"]])
def test_an_unbacked_capability_is_told_to_cite_or_drop_never_to_relabel(lines):
    model = _Model(_draft("pilot", refs=()), _draft("pilot", refs=(1,)))
    architect_draft.draft_order(_brief(lines, []), "pilot", [], model)
    returned = model.seen[1][-1]["content"]
    assert "Cite the lines they serve. A capability no USER LINE asks for is yours only when" in returned
    assert "otherwise drop it" in returned
    assert "mark them" not in returned


# ---- points 4, 17: the brief carries the scope and the pulled facts ---------


def _order(out_of_scope):
    return validate_order({
        "level": "prototype", "product_name": "Visita", "summary": "logs visits",
        "capabilities": [{"id": "c1", "description": "log", "origin": "architect",
                          "blocks": [{"block_id": "alpha", "usage": "partial", "suggestion": "use it"}]}],
        "out_of_scope": out_of_scope,
    })


@pytest.mark.parametrize("words", [["no login please"], ["no payments", "no maps"]])
def test_the_brief_lists_the_users_out_of_scope_words(words):
    brief = brief_compiler.compile_brief(_order(words), collector.Collection(uses=[]))
    section = brief.split("## Out of scope (the user's words; build none of it)\n")[1].split("\n\n")[0]
    assert section.splitlines() == [brief_compiler.quoted(w) for w in words]


@pytest.mark.parametrize(
    "block,facts,expected",
    [
        ({"description": "registry", "inputs": [{"name": "action", "options": ["create", "read", "list"]}]},
         {"imports_outside": ["app.blocks.alpha"], "unread": []},
         ["declared input values: action: create, read, list",
          "imports from outside its folder (not pulled): app.blocks.alpha"]),
        ({"description": "forms", "inputs": [{"name": "kind", "options": ["a"]}, {"name": "free"}]},
         {"imports_outside": [], "unread": ["broken.py (SyntaxError)"]},
         ["declared input values: kind: a", "files not read for imports: broken.py (SyntaxError)"]),
    ],
)
def test_a_pulled_block_line_carries_its_declared_values_and_import_facts(block, facts, expected):
    entry = {"block": block, "path": "vendor/blocks/alpha", **facts}
    line = brief_compiler.pulled_line("alpha", entry)
    for text in expected:
        assert text in line
    assert line.endswith("files: vendor/blocks/alpha")
    pulled = collector.Collection(uses=[], pulled={"alpha": entry})
    assert line in brief_compiler.compile_brief(_order([]), pulled)


# ---- point 17: the Collector records what a pulled block imports ------------


def _store(root, files):
    folder = root / REGISTRY / "alpha"
    folder.mkdir(parents=True)
    digests = {MANIFEST: "0" * 64}
    digests.update({name: hashlib.sha256(body.encode("utf-8")).hexdigest() for name, body in files.items()})
    manifest = {"id": "alpha", "description": "does alpha", "digests": digests}
    (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    certify(folder)
    for name, body in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(body, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "files,outside,unread",
    [
        ({"block.py": "from app.blocks.alpha import Alpha\nimport json\nfrom . import helper\n",
          "helper.py": "import os\n"}, ["app.blocks.alpha"], []),
        ({"block.py": "import helper\nimport requests\nfrom pkg.deep import x\n", "helper.py": "X = 1\n",
          "bad.py": "def (:\n"}, ["pkg.deep", "requests"], ["bad.py (SyntaxError)"]),
        ({"block.py": "import json\nfrom .helper import y\n"}, [], []),
    ],
)
def test_a_pulled_block_records_its_outside_imports_as_facts(tmp_path, files, outside, unread):
    store = _store(tmp_path / "store", files)
    order = validate_order({
        "level": "prototype", "product_name": "P",
        "capabilities": [{"id": "c1", "description": "d", "origin": "architect",
                          "blocks": [{"block_id": "alpha", "usage": "partial", "suggestion": "s"}]}],
    })
    got = collector.collect(order, store, tmp_path / "ws")
    assert got.pulled["alpha"]["imports_outside"] == outside
    assert got.pulled["alpha"]["unread"] == unread


# ---- point 7: a block the Store does not hold says so in the manifest --------


@pytest.mark.parametrize(
    "uses,scratch",
    [
        ([("ghost", "partial", "a PDF writer"), ("alpha", "whole", "")], ["ghost"]),
        ([("ghost", "whole", "x"), ("spirit", "partial", "y"), ("ghost", "none", "z")], ["ghost", "spirit"]),
    ],
)
def test_a_manifest_line_for_a_block_not_in_the_store_says_so(uses, scratch):
    order = validate_order({
        "level": "prototype", "product_name": "P",
        "capabilities": [{"id": "c1", "description": "d", "origin": "architect",
                          "blocks": [{"block_id": b, "usage": u, "suggestion": s} for b, u, s in uses]}],
    })
    lines = collector.Collection(uses=collector.block_uses(order), from_scratch=scratch).manifest_lines()
    note = collector.NOT_IN_STORE
    for (bid, usage, _), line in zip(uses, lines):
        assert line.endswith(note) == (bid in scratch and usage != "none")
        read = plan_review._MANIFEST_LINE.match(line)
        assert (read["id"], read["usage"]) == (bid, usage)


# ---- points 8, 18: the plan comes back once with every fault ----------------

ORDER = validate_order({
    "level": "prototype", "product_name": "P",
    "capabilities": [{"id": "c1", "description": "d", "origin": "architect"},
                     {"id": "c2", "description": "d", "origin": "architect"}],
})
COLLECTION = collector.Collection(
    uses=[], pulled={"alpha": {"block": {"id": "alpha"}, "path": "vendor/blocks/alpha"}}, from_scratch=["ghost"]
)


def _source(order=ORDER, collection=COLLECTION):
    return (brief_compiler.compile_brief(order, collection),
            json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n")


def plan(**change):
    base = {
        "files": [{"path": "app/main.py", "purpose": "the app"}, {"path": "app/visits.py", "purpose": "visits"},
                  {"path": "scratch_blocks/ghost/block.json", "purpose": "ghost spec"}],
        "routes": [{"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "list"}],
        "capabilities": [
            {"capability_id": "c1", "files": ["app/visits.py"], "routes": ["GET /visits"], "approach": "a"},
            {"capability_id": "c2", "files": ["app/main.py"], "routes": [], "approach": "b"},
        ],
        "blocks": [{"block_id": "alpha", "decision": "use_part", "how": "wrap it"},
                   {"block_id": "ghost", "decision": "build_new", "how": "write it"}],
        # QA generator facts, required for a route-ful plan (owner's 6:43 PM ruling).
        "data_dir_setting": "DATA_DIR",
        "app_entry": "app.main:app",
    }
    base.update(change)
    return base


@pytest.mark.parametrize(
    "raw,reasons",
    [
        (plan(files=plan()["files"] + [{"path": "app/main.py", "purpose": "again"}],
              blocks=[{"block_id": "ghost", "decision": "build_new", "how": "h"}]),
         ["planned more than once: app/main.py", "these blocks have no decision: alpha"]),
        (plan(capabilities=[{"capability_id": "c1", "files": ["app/visits.py"], "approach": "a"}],
              blocks=[{"block_id": "alpha", "decision": "build_new", "how": "h"},
                      {"block_id": "ghost", "decision": "build_new", "how": "h"}]),
         ["these capabilities are not mapped: c2", "block 'alpha' was pulled from the Store"]),
    ],
)
def test_a_plan_with_faults_in_two_checks_comes_back_once_with_all_of_them(raw, reasons):
    model = _Model(raw, plan())
    wp.draft_plan(*_source(), ORDER, COLLECTION, model)
    returned = model.seen[1][-1]["content"]
    for n, reason in enumerate(reasons, 1):
        assert f"{n}) " in returned and reason in returned
    assert len(model.seen) == 2


# ---- points 9, 15: route fields by name, and the readiness files ------------


@pytest.mark.parametrize(
    "request_fields,reply_fields,expected",
    [
        (["site", "visited_at"], ["id"], " Request fields: site, visited_at. Reply fields: id."),
        ([], ["visits", "total"], " Reply fields: visits, total."),
    ],
)
def test_a_route_with_named_fields_carries_them_on_its_plan_line(request_fields, reply_fields, expected):
    routes = [{"method": "GET", "path": "/visits", "file": "app/visits.py", "purpose": "list",
               "request": request_fields, "reply": reply_fields}]
    parsed = wp.parse_plan(plan(routes=routes))
    text = wp.render_plan(parsed, ORDER)
    line = next(row for row in text.splitlines() if row.startswith("- `GET /visits`"))
    assert line == f"- `GET /visits` -> `app/visits.py`: list.{expected} Capability: c1"
    read = plan_review.read_work_plan(text)
    assert read.routes[0].purpose == f"list.{expected[:-1]}"


@pytest.mark.parametrize(
    "sentence",
    [
        "For each route, give its request fields and its reply fields by name",
        "Plan the files the brief's Environment readiness list needs",
        '"request": ["<each field name the route takes>"]',
    ],
)
def test_the_writer_teaching_asks_for_route_fields_and_readiness_files(sentence):
    system = wp.plan_messages(*_source(), ORDER, COLLECTION, "prototype")[0]["content"]
    assert sentence in " ".join(system.split())

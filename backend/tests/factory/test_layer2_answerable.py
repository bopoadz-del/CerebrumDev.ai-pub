"""FG-6: each Layer 2 question is shown the files it is about, whole and
nothing else, and only answerable questions are asked.

Every case runs on two inputs: two invented blueprints and two workspaces
whose names differ, so no answer can come from a baked name.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.build import grader
from app.factory.build.factory_owned import factory_owned_paths
from app.factory.build.formula_resolution import WRITER_DEFINITIONS_REL as RECORD
from app.factory.build.product_grader import grade_record
from app.factory.build.product_grader import layer2 as l2
from app.factory.build.ui_surface import _safe

INPUTS = {"compiled_brief": "brief", "rendered_product": "plain render", "layer1": {"ok": True}}

#: Two invented blueprints: different capabilities, different screens.
BPS = [
    {
        "capabilities": [{"id": "tally-bins", "description": "Tally the bins."}],
        "ui_modules": ["Yard Board"],
    },
    {
        "capabilities": [{"id": "route_vans", "description": "Route the vans."}],
        "ui_modules": ["dispatch"],
    },
]


def _factory_py() -> str:
    """A Factory-owned path the render shows (a .py file), read from the one
    declared list -- never named here."""
    return next(p for p in factory_owned_paths() if p.endswith(".py"))


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _tree(root: Path, bp, *, screens: bool = True) -> Path:
    for c in bp["capabilities"]:
        _write(root, f"app/actions/{c['id'].replace('-', '_')}.py", "def handle(payload):\n    return payload\n")
    if screens:
        for m in bp["ui_modules"]:
            _write(root, f"frontend/src/modules/{_safe(m)}.tsx", "export default function S() { return null; }\n")
    _write(root, _factory_py(), "# factory\n" * 50)
    return root


def _blocks(view: str):
    return [line[len("## file: "):] for line in view.splitlines() if line.startswith("## file: ")]


# --- each view holds the files its question is about, whole ---------------


@pytest.mark.parametrize("writer_rel", ["zz_late/handler.py", "app/zeta/writer_mod.py"])
def test_the_plain_view_holds_the_writers_files_and_not_the_factorys(writer_rel, tmp_path):
    _write(tmp_path, writer_rel, "def f():\n    return 1\n")
    _write(tmp_path, _factory_py(), "# factory\n")
    view = grader.render_product(tmp_path)
    assert _blocks(view) == [writer_rel] and view.withheld == {}


@pytest.mark.parametrize(("stem", "other"), [("tally_bins", "route_vans"), ("route_vans", "tally_bins")])
def test_a_named_view_holds_only_the_files_carrying_its_name(stem, other, tmp_path):
    for name in (stem, other):
        _write(tmp_path, f"app/actions/{name}.py", f"NAME = '{name}'\n")
    _write(tmp_path, f"frontend/src/modules/{stem}.tsx", "export default function S() { return null; }\n")
    view = grader.render_product(tmp_path, first=[stem])
    assert _blocks(view) == [f"app/actions/{stem}.py", f"frontend/src/modules/{stem}.tsx"]
    assert other not in view and view.withheld == {}


@pytest.mark.parametrize("stem", ["rate_calc", "dock_log"])
def test_a_directory_carrying_the_name_is_not_a_file_and_withholds_nothing(stem, tmp_path):
    """Must not fire: a directory whose path carries the name is skipped,
    not listed as withheld; the file inside it is shown."""
    _write(tmp_path, f"app/{stem}.py/inner.py", "X = 1\n")
    view = grader.render_product(tmp_path, first=[stem])
    assert view.withheld == {} and _blocks(view) == [f"app/{stem}.py/inner.py"]


@pytest.mark.parametrize(
    ("stem", "vendored"),
    [("rate_calc", "frontend/node_modules/rate_calc/index.js"), ("dock_log", ".venv/lib/dock_log.py")],
)
def test_a_scaffold_file_carrying_the_name_is_not_in_the_named_view(stem, vendored, tmp_path):
    """A file under a scaffold directory is not one the question is about,
    even when its path carries the name; the writer's file with the name
    is still shown, and nothing is withheld."""
    _write(tmp_path, vendored, "VENDORED = 'should never appear'\n")
    _write(tmp_path, f"app/actions/{stem}.py", f"NAME = '{stem}'\n")
    view = grader.render_product(tmp_path, first=[stem])
    assert _blocks(view) == [f"app/actions/{stem}.py"] and view.withheld == {}
    assert "should never appear" not in view and vendored not in view.files


@pytest.mark.parametrize("lines", [600, 30_000])
def test_every_file_of_a_view_is_whole_whatever_its_size(lines, tmp_path):
    """No count of characters cuts a file or drops one: twelve writer
    modules of any size and the record all reach the plain view whole."""
    bodies = {f"app/actions/m{i:02d}.py": f"PRICE_{i} = {100 + i}.5\n" + "# note\n" * lines + f"TAIL_{i} = 1\n" for i in range(12)}
    for rel, body in bodies.items():
        _write(tmp_path, rel, body)
    _write(tmp_path, RECORD, _rows(lines // 10))
    view = grader.render_product(tmp_path)
    assert all(view.files[rel] == body for rel, body in bodies.items())
    assert view.files[RECORD] == _rows(lines // 10) and view.withheld == {}
    assert "truncated" not in view
    out, sent = _grade(tmp_path, {"capabilities": [{"id": "m00", "description": "p"}], "ui_modules": []})
    assert len(_grounding(sent)) == 1 and out["unasked"] == []
    assert "TAIL_11 = 1" in _grounding(sent)[0]["rendered_product"]


# --- each question leads with the files it is about -----------------------


@pytest.mark.parametrize("bp", BPS)
def test_each_screen_question_leads_with_its_screen_file(bp, tmp_path):
    root = _tree(tmp_path, bp)
    seen = {}

    def complete(messages):
        body = json.loads(messages[-1]["content"])
        for q in body["questions"]:
            seen[q["id"]] = body["rendered_product"]
        return "[]"

    l2.run_layer2(INPUTS, bp, complete, render=lambda stems: grader.render_product(root, first=stems))
    screens = [q for q in l2.layer2_questions(bp) if q["about"] and not q["capability"]]
    assert screens
    for q, m in zip(screens, bp["ui_modules"]):
        assert _blocks(seen[q["id"]])[0] == f"frontend/src/modules/{_safe(m)}.tsx"


@pytest.mark.parametrize("bp", BPS)
def test_every_question_is_its_own_call(bp):
    calls = []
    l2.run_layer2(INPUTS, bp, lambda m: calls.append(json.loads(m[-1]["content"])["questions"]) or "[]")
    assert all(len(c) == 1 for c in calls)
    assert len(calls) == len(l2.layer2_questions(bp))


# --- only answerable questions are asked -----------------------------------


@pytest.mark.parametrize("bp", BPS)
def test_a_screen_with_no_file_in_view_is_not_asked_and_blocks_as_unasked(bp, tmp_path):
    root = _tree(tmp_path, bp, screens=False)
    asked = []

    def complete(messages):
        qs = json.loads(messages[-1]["content"])["questions"]
        asked.extend(q["id"] for q in qs)
        return json.dumps([{"id": q["id"], "verdict": "PASS", "evidence": "quoted"} for q in qs])

    out = l2.run_layer2(INPUTS, bp, complete, render=lambda stems: grader.render_product(root, first=stems))
    screen_q = [q for q in l2.layer2_questions(bp) if q["about"] == _safe(bp["ui_modules"][0])]
    assert screen_q and screen_q[0]["id"] not in asked
    assert out["ran"] is True
    assert [u for u in out["unasked"] if screen_q[0]["text"] in u]
    assert screen_q[0]["text"] not in out["open_fails"]
    grade = grade_record.build_grade(
        product_id="p", functions={"ok": True}, ui={"ok": True}, layer2=out
    )
    assert grade["certified"] is False
    assert grade_record.open_fails(grade["layer2"]) == []


@pytest.mark.parametrize("bp", BPS)
def test_with_every_file_in_view_every_question_is_asked(bp, tmp_path):
    root = _tree(tmp_path, bp)
    asked = []

    def complete(messages):
        qs = json.loads(messages[-1]["content"])["questions"]
        asked.extend(q["id"] for q in qs)
        return json.dumps([{"id": q["id"], "verdict": "PASS", "evidence": "quoted"} for q in qs])

    out = l2.run_layer2(INPUTS, bp, complete, render=lambda stems: grader.render_product(root, first=stems))
    assert sorted(asked) == sorted(q["id"] for q in l2.layer2_questions(bp))
    assert out["unasked"] == []
    grade = grade_record.build_grade(product_id="p", functions={"ok": True}, ui={"ok": True}, layer2=out)
    assert grade["certified"] is True


@pytest.mark.parametrize(
    ("files", "about", "expected"),
    [
        ({"app/x.py": "body"}, "y_mod", True),
        ({"frontend/src/modules/y_mod.tsx": "body"}, "y_mod", False),
        ({"app/x.py": "import y_mod"}, "y_mod", False),
        ({}, "y_mod", True),
        ({"app/x.py": "body"}, "", False),
    ],
)
def test_unanswerable_reads_only_the_files_in_view(files, about, expected):
    view = grader.RenderedProduct("".join(f"{rel}\n{text}\n" for rel, text in files.items()), files)
    assert bool(l2.unanswerable(view, about)) is expected


@pytest.mark.parametrize("view", ["a fixed render that names y_mod nowhere", None])
def test_a_view_that_does_not_say_what_it_shows_is_always_asked(view):
    assert l2.unanswerable(view, "y_mod") == ""


# --- the record and the reason classes ------------------------------------


@pytest.mark.parametrize("question", ["layer 2 not asked (no rendered file is about 'a'): q1", "layer 2 not asked: q2"])
def test_an_unasked_question_is_refused_by_the_store_gate(question, tmp_path):
    layer2 = {"ran": True, "verdicts": [{"question": "other", "verdict": "PASS", "evidence": "e"}], "open_fails": []}
    grade = grade_record.build_grade(
        product_id="p", functions={"ok": True}, ui={"ok": True}, layer2=dict(layer2, unasked=[question])
    )
    grade_record.write_grade_json(tmp_path, grade)
    assert grade_record.certification_refusal(tmp_path) == "product grade Layer 2 left 1 question(s) not checked, owed by the Factory: handover blocked"
    clean = grade_record.build_grade(product_id="p", functions={"ok": True}, ui={"ok": True}, layer2=layer2)
    grade_record.write_grade_json(tmp_path, clean)
    assert grade_record.certification_refusal(tmp_path) is None


@pytest.mark.parametrize("bad", [[1], "q1"])
def test_an_unasked_list_that_is_not_strings_is_not_a_record(bad, tmp_path):
    layer2 = {"ran": True, "verdicts": [{"question": "q", "verdict": "PASS", "evidence": "e"}], "open_fails": [], "unasked": bad}
    grade = {
        "schema": grade_record.SCHEMA, "product_id": "p", "certified": False, "next_tasks": [],
        "layer1": {"ok": True, "functions": {"ok": True}, "ui": {"ok": True}}, "layer2": layer2,
    }
    grade_record.write_grade_json(tmp_path, grade)
    assert grade_record.certification_refusal(tmp_path) == "product grade unreadable: build not certified"


@pytest.mark.parametrize("cid", ["tally-bins", "route_vans"])
def test_an_unasked_question_is_ungraded_never_a_layer2_fail(cid):
    text = f"layer 2 not asked (no rendered file is about 'x'): Does the product deliver capability '{cid}' as asked?"
    grade = {
        "layer1": {"functions": {"functions": [{"capability_id": cid, "ok": True}], "ungraded": []}, "ui": {"ran": True, "steps": []}},
        "layer2": {"ran": True, "verdicts": [], "open_fails": [], "unasked": [text]},
    }
    rows = grader.reason_classes(grade, [cid])
    assert {"capability": cid, "class": "ungraded", "layer": "layer2"} in rows
    assert not [r for r in rows if r["class"] == "layer2_fail"]


# --- the grounding question reads the writer's sources whole ----------------

GROUNDING = "Is every number the product shows grounded in a kernel computation or a cited source?"


def _rows(n: int) -> str:
    """``n`` writer rows, each with its own citation."""
    return "".join(json.dumps({"id": f"formula_{i}_rate", "source": f"Cited work {i}, p. {i + 1}"}) + "\n" for i in range(n))


def _grade(root: Path, bp):
    """The public Layer-2 path over ``root``: (result, bodies sent)."""
    sent: list = []

    def complete(messages):
        sent.append(json.loads(messages[-1]["content"]))
        return json.dumps([{"id": q["id"], "verdict": "PASS", "evidence": "e"} for q in sent[-1]["questions"]])

    inputs = dict(INPUTS, rendered_product=grader.render_product(root))
    out = l2.run_layer2(inputs, bp, complete, render=lambda stems: grader.render_product(root, first=stems))
    return out, sent


def _grounding(sent):
    return [b for b in sent if any(q["text"] == GROUNDING for q in b["questions"])]


@pytest.mark.parametrize("n", [80, 2000])
def test_a_long_record_reaches_the_grounding_call_whole(tmp_path, n):
    _write(tmp_path, "app/actions/rate_calc.py", "def run(a, b):\n    return a * b\n")
    _write(tmp_path, RECORD, _rows(n))
    view = grader.render_product(tmp_path)
    assert view.files[RECORD] == _rows(n) and view.withheld == {}
    out, sent = _grade(tmp_path, {"capabilities": [{"id": "rate_calc", "description": "r"}], "ui_modules": []})
    assert f"Cited work {n - 1}, p. {n}" in _grounding(sent)[0]["rendered_product"]
    assert out["unasked"] == [] and out["ran"] is True


@pytest.mark.parametrize("rel", ["frontend/data/rates.jsonl", "app/data/rate_calc_table.jsonl"])
def test_a_jsonl_that_is_not_the_record_is_not_rendered_and_withholds_nothing(tmp_path, rel):
    """A 58,000-char data file whose path names the capability is not a
    source file: it never joins a view and withholds nothing."""
    _write(tmp_path, "app/rate_calc.py", "PRICE = 1\n")
    _write(tmp_path, rel, _rows(60) + "#" * 58_000 + "\n")
    for view in (grader.render_product(tmp_path), grader.render_product(tmp_path, first=["rate_calc"])):
        assert rel not in view.files and "Cited work" not in view and view.withheld == {}
        assert "app/rate_calc.py" in view.files


@pytest.mark.parametrize("stem", ["formulas", "writer_definitions"])
def test_a_record_that_is_also_in_the_lead_renders_once(tmp_path, stem):
    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, RECORD, _rows(80))
    view = grader.render_product(tmp_path, first=[stem])
    assert view.count(f"## file: {RECORD}") == 1
    assert view.files[RECORD] == _rows(80) and view.withheld == {}


@pytest.mark.parametrize("rel", ["data/zz_seed.py", "data/vendor/blob.py"])
def test_a_file_the_writer_did_not_write_is_not_in_the_plain_view(tmp_path, rel):
    """Must not fire: a file outside the writer's files and the record is
    not what the grounding question is about; it is not shown there and
    withholds nothing."""
    from app.factory.build.runner import rework_seed_paths

    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, rel, "Z = 1\n" * 900)
    assert rel not in rework_seed_paths(tmp_path)
    view = grader.render_product(tmp_path)
    assert rel not in view.files and "app/main.py" in view.files and view.withheld == {}


def _put(root: Path, rel: str, kind: str, readable: bool) -> None:
    """``rel`` as a readable file, or its unreadable twin: bytes that are not
    UTF-8, or a directory where the file should be."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if readable:
        path.write_text('{"id": "formula_0_rate", "source": "Cited work 7"}\n', encoding="utf-8")
    elif kind == "bad_utf8":
        path.write_bytes(b'{"id": "formula_0_rate", "source": "Cited work \xff\xfe 7"}\n')
    else:
        path.mkdir()


@pytest.mark.parametrize("readable", [False, True])
@pytest.mark.parametrize("kind", ["bad_utf8", "directory"])
def test_an_unreadable_record_is_withheld_with_its_reason_and_its_readable_twin_is_shown(tmp_path, kind, readable):
    _write(tmp_path, "app/actions/rate_calc.py", "PRICE = 12.5\n")
    _put(tmp_path, RECORD, kind, readable)
    view = grader.render_product(tmp_path)
    out, sent = _grade(tmp_path, {"capabilities": [{"id": "rate_calc", "description": "r"}], "ui_modules": []})
    assert any("rate_calc" in q["text"] for b in sent for q in b["questions"])
    if readable:
        assert "Cited work 7" in view.files[RECORD] and view.withheld == {}
        assert len(_grounding(sent)) == 1 and out["unasked"] == []
    else:
        assert RECORD not in view.files and list(view.withheld) == [RECORD]
        assert view.withheld[RECORD].startswith("cannot be read: ") and "Cited work" not in view
        assert _grounding(sent) == [] and len(out["unasked"]) == 1
        assert f"{RECORD} (cannot be read: " in out["unasked"][0] and not out["open_fails"]


@pytest.mark.parametrize("readable", [False, True])
@pytest.mark.parametrize("rel", ["app/actions/rate_calc.py", "app/services/pricing.py"])
def test_an_unreadable_writer_file_is_withheld_and_its_readable_twin_is_shown(tmp_path, rel, readable):
    """Read strictly, so no character of a number is replaced: in the plain
    render and when the file leads its own call."""
    _write(tmp_path, "app/main.py", "X = 1\n")
    _put(tmp_path, rel, "bad_utf8", readable)
    for first in ((), [Path(rel).stem]):
        view = grader.render_product(tmp_path, first=first)
        assert (rel in view.files) is readable
        assert view.withheld == ({} if readable else {rel: "cannot be read: UnicodeDecodeError"})
    out, _sent = _grade(tmp_path, {"capabilities": [], "ui_modules": []})
    assert out["unasked"] == ([] if readable else [
        f"layer 2 not asked (files it is about not shown whole: {rel} (cannot be read: UnicodeDecodeError)): {GROUNDING}"
    ])


@pytest.mark.parametrize("rel", ["data/zz_seed.py", "data/vendor/blob.py"])
def test_an_unreadable_file_withholds_only_the_view_it_is_about(tmp_path, rel):
    """An unreadable file outside the writer's files does not hold back the
    grounding question (it is not about it), and is withheld from the view
    whose name it carries, whoever owns it."""
    _write(tmp_path, "app/main.py", "X = 1\n")
    _put(tmp_path, rel, "bad_utf8", False)
    view = grader.render_product(tmp_path)
    assert view.withheld == {} and rel not in view.files
    out, sent = _grade(tmp_path, {"capabilities": [], "ui_modules": []})
    assert out["unasked"] == [] and len(_grounding(sent)) == 1
    named = grader.render_product(tmp_path, first=[Path(rel).stem])
    assert named.withheld == {rel: "cannot be read: UnicodeDecodeError"} and rel not in named.files


@pytest.mark.parametrize(
    ("withheld", "about", "expected"),
    [
        ({"app/a.py": "cannot be read: OSError"}, "", "files it is about not shown whole: app/a.py (cannot be read: OSError)"),
        ({"x.jsonl": "cannot be read: OSError", "b.py": "r"}, "main", "files it is about not shown whole: x.jsonl (cannot be read: OSError), b.py (r)"),
        ({}, "", ""),
        ({}, "main", ""),
    ],
)
def test_any_withheld_file_holds_back_the_question_its_view_is_for(withheld, about, expected):
    view = grader.RenderedProduct("app/main.py\nX = 1\n", {"app/main.py": "X = 1"}, withheld)
    assert l2.unanswerable(view, about) == expected

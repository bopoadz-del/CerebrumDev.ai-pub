"""Layer 2's grounding question can see the sources the writer cited.

The Factory has the writer record each formula it authored, with its cited
source, as JSON lines under ``app/`` (``formula_resolution.
WRITER_DEFINITIONS_REL``). For a capability with no kernel or Store formula
that row is the only thing a number can be grounded in. The render Layer 2
reads used to skip ``.jsonl``, so the grader was asked "is every number
grounded in a kernel computation or a cited source?" without being shown the
citations. These tests pin that the rows are rendered, that the grounding
question's own call carries them, and that the widening reaches no other
file: the source records are admitted by exact path, and any other
``.jsonl`` stays unrendered, so a data file cannot join a capability's lead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.build.grader as grader
from app.factory.build.product_grader import layer2 as l2


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _row(fid: str, source: str) -> str:
    return json.dumps({"id": fid, "expression": "a * b", "source": source}) + "\n"


@pytest.mark.parametrize(
    ("rel", "fid", "source"),
    [
        ("app/formulas/writer_definitions.jsonl", "tank_volume", "Handbook of Tanks, 3rd ed., table 4"),
        ("app/formulas/writer_definitions.jsonl", "daily_rate", "Regional tariff notice 2025-11"),
    ],
)
def test_the_source_record_is_rendered_whole(tmp_path, rel, fid, source):
    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, rel, _row(fid, source))
    view = grader.render_product(tmp_path)
    assert f"## file: {rel}" in view
    assert source in view and fid in view
    assert source in view.files[rel]


@pytest.mark.parametrize(
    "rel",
    [
        "defs.jsonl",  # top level: not in the product's app/ or frontend/ tree
        ".factory/writer_formula_findings.jsonl",  # the Factory's own record
        "app/formulas/writer_definitions.csv",  # a suffix the render does not read
        "app/node_modules/pkg/rows.jsonl",  # an excluded scaffold directory
        "frontend/data/rates.jsonl",  # a .jsonl that is not a source record
        "app/data/tank_volume_table.jsonl",  # nor is a data file in app/
    ],
)
def test_a_cited_row_outside_the_rendered_set_is_not_shown(tmp_path, rel):
    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, rel, _row("hidden_formula", "Should Not Be Rendered, vol. 9"))
    view = grader.render_product(tmp_path)
    assert "Should Not Be Rendered" not in view
    assert rel not in view.files
    assert "app/main.py" in view.files


@pytest.mark.parametrize(
    ("fid", "source"),
    [
        ("tank_volume", "Handbook of Tanks, 3rd ed., table 4"),
        ("crew_hours", "Labour norms circular 7/2024, clause 2"),
    ],
)
def test_the_grounding_question_call_carries_the_cited_row(tmp_path, fid, source):
    """Through the public Layer-2 path: the call that asks the grounding
    question is sent a render that holds the writer's cited source."""
    _write(tmp_path, "app/actions/compute.py", f"def {fid}(a, b):\n    return a * b\n")
    _write(tmp_path, "app/formulas/writer_definitions.jsonl", _row(fid, source))
    bp = {"capabilities": [{"id": fid, "description": "compute it"}], "ui_modules": []}
    sent: list = []

    def complete(messages):
        sent.append(json.loads(messages[1]["content"]))
        return json.dumps([{"id": q["id"], "verdict": "PASS", "evidence": "e"} for q in sent[-1]["questions"]])

    inputs = {"compiled_brief": "brief", "rendered_product": grader.render_product(tmp_path), "layer1": {"ok": True}}
    out = l2.run_layer2(inputs, bp, complete, render=lambda stems: grader.render_product(tmp_path, first=stems))
    grounding = [b for b in sent if any("grounded" in q["text"] for q in b["questions"])]
    assert len(grounding) == 1
    assert source in grounding[0]["rendered_product"]
    assert out["ran"] is True and not out["open_fails"]


_SOURCES_REL = "app/formulas/writer_definitions.jsonl"
_MARK = "truncated by the grader"


def _rows(n: int) -> str:
    """``n`` writer rows in the prompt's shape, each with its own citation."""
    return "".join(
        json.dumps({"id": f"formula_{i}_rate", "label": "improvised, no Store coverage", "source": f"Cited work {i}, p. {i + 1}"}) + "\n"
        for i in range(n)
    )


def _sent_by(tmp_path, bp):
    sent: list = []

    def complete(messages):
        sent.append(json.loads(messages[1]["content"]))
        return json.dumps([{"id": q["id"], "verdict": "PASS", "evidence": "e"} for q in sent[-1]["questions"]])

    inputs = {"compiled_brief": "brief", "rendered_product": grader.render_product(tmp_path), "layer1": {"ok": True}}
    out = l2.run_layer2(inputs, bp, complete, render=lambda stems: grader.render_product(tmp_path, first=stems))
    return out, sent


@pytest.mark.parametrize("n", [40, 200])
def test_every_cited_row_of_a_long_source_record_reaches_every_call(tmp_path, n):
    """A source record past the per-file cap is rendered whole: the last
    row's citation is in the grounding call AND in that formula's own
    capability call, with no truncation marker."""
    text = _rows(n)
    assert len(text) > 4000
    last = f"formula_{n - 1}_rate"
    _write(tmp_path, f"app/actions/{last}.py", "def run(a, b):\n    return a * b\n")
    _write(tmp_path, _SOURCES_REL, text)
    bp = {"capabilities": [{"id": last, "description": "rate"}], "ui_modules": []}
    out, sent = _sent_by(tmp_path, bp)
    assert len(sent) == 2 and out["ran"] is True
    assert not out["open_fails"] and not out["unasked"]
    for body in sent:
        assert f"Cited work {n - 1}, p. {n}" in body["rendered_product"]
        assert _MARK not in body["rendered_product"]
    view = grader.render_product(tmp_path)
    assert view.files[_SOURCES_REL] == text and view.withheld == ()


@pytest.mark.parametrize(
    "rel", ["frontend/data/rates.jsonl", "app/formulas/new_domain_candidates.jsonl"]
)
def test_a_jsonl_that_is_not_a_source_record_is_not_rendered_anywhere(tmp_path, rel):
    """Only the source records are rendered among .jsonl files: any other
    is shown neither in the plain render nor in a call whose lead its path
    names, and withholds nothing."""
    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, rel, _rows(60))
    stem = Path(rel).stem
    for view in (grader.render_product(tmp_path), grader.render_product(tmp_path, first=[stem])):
        assert rel not in view.files and f"## file: {rel}" not in view
        assert "Cited work" not in view and view.withheld == ()
        assert "app/main.py" in view.files


@pytest.mark.parametrize("n", [3, 7])
def test_a_short_source_record_is_rendered_verbatim_with_no_marker(tmp_path, n):
    text = _rows(n)
    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, _SOURCES_REL, text)
    view = grader.render_product(tmp_path)
    assert view.files[_SOURCES_REL] == text
    assert _MARK not in view


@pytest.mark.parametrize("cap", ["rate_calc", "tank_volume"])
def test_a_capability_named_data_jsonl_never_pushes_the_handler_out_of_its_call(tmp_path, cap):
    """A 58,000-char data file ``app/data/<cap>_table.jsonl`` beside the
    handler ``app/<cap>.py``: the capability's own call carries the handler
    and not the data file, and nothing is withheld or left unasked."""
    _write(tmp_path, f"app/{cap}.py", f"def {cap}(a, b):\n    return a * b  # HANDLER_{cap}\n")
    _write(tmp_path, f"app/data/{cap}_table.jsonl", "#" * 58_000 + "\n")
    view = grader.render_product(tmp_path, first=[cap])
    assert list(view.files) == [f"app/{cap}.py"] and view.withheld == ()
    out, sent = _sent_by(tmp_path, {"capabilities": [{"id": cap, "description": "compute"}], "ui_modules": []})
    own = [b for b in sent if any(cap in q["text"] for q in b["questions"])]
    assert own and all(f"HANDLER_{cap}" in b["rendered_product"] for b in own)
    assert all(f"{cap}_table.jsonl" not in b["rendered_product"] for b in sent)
    assert out["unasked"] == [] and out["ran"] is True


@pytest.mark.parametrize("n", [700, 1000])
def test_a_source_record_that_cannot_fit_whole_is_withheld_and_grounding_is_not_asked(tmp_path, n, caplog):
    """Never a partial record: one larger than the whole render is not
    shown, is listed as withheld, and the grounding question goes to
    ``unasked`` (the render's gap), not to an answer over citations the
    grader never saw. The capability's own question is still asked."""
    _write(tmp_path, "app/actions/rate_calc.py", "def run(a, b):\n    return a * b\n")
    _write(tmp_path, _SOURCES_REL, _rows(n))
    view = grader.render_product(tmp_path)
    assert _SOURCES_REL not in view.files and view.withheld == (_SOURCES_REL,)
    assert "Cited work" not in view
    bp = {"capabilities": [{"id": "rate_calc", "description": "rate"}], "ui_modules": []}
    out, sent = _sent_by(tmp_path, bp)
    asked = [q["text"] for body in sent for q in body["questions"]]
    assert not any("grounded" in t for t in asked)
    assert any("rate_calc" in t for t in asked)
    assert len(out["unasked"]) == 1 and "grounded" in out["unasked"][0]
    assert _SOURCES_REL in out["unasked"][0]
    assert not out["open_fails"] and out["ran"] is True
    # The emptied tail is not sent at all: no failed call, no warning.
    assert len(sent) == 1 and "did not answer" not in caplog.text


@pytest.mark.parametrize("lead_chars", [56_000, 59_000])
def test_a_record_crowded_out_of_one_capability_call_is_still_whole_in_the_grounding_call(tmp_path, lead_chars):
    """A large lead file can leave a capability's own call no room for the
    record (withheld there), but the grounding question rides the default
    render, where the record fits whole, so it is asked over every row."""
    _write(tmp_path, "app/actions/rate_calc.py", "def run(a, b):\n    return a * b\n" + "#" * lead_chars + "\n")
    _write(tmp_path, _SOURCES_REL, _rows(40))
    assert grader.render_product(tmp_path, first=["rate_calc"]).withheld == (_SOURCES_REL,)
    bp = {"capabilities": [{"id": "rate_calc", "description": "rate"}], "ui_modules": []}
    out, sent = _sent_by(tmp_path, bp)
    grounding = [b for b in sent if any("grounded" in q["text"] for q in b["questions"])]
    assert len(grounding) == 1 and "Cited work 39, p. 40" in grounding[0]["rendered_product"]
    assert out["unasked"] == [] and not out["open_fails"]


@pytest.mark.parametrize("extra", ["", "frontend/data/rates.jsonl"])
def test_with_no_source_record_nothing_is_withheld_and_grounding_is_asked(tmp_path, extra):
    _write(tmp_path, "app/main.py", "X = 1\n")
    if extra:
        _write(tmp_path, extra, _rows(60))
    assert grader.render_product(tmp_path).withheld == ()
    out, sent = _sent_by(tmp_path, {"capabilities": [], "ui_modules": []})
    assert [q["text"] for body in sent for q in body["questions"] if "grounded" in q["text"]]
    assert out["unasked"] == [] and out["ran"] is True


@pytest.mark.parametrize("own_files", [16, 30])
def test_the_writers_files_render_before_the_source_record(tmp_path, own_files):
    """The record never takes room from what the writer wrote: writer files
    that fill the budget are shown first, and the record, which then cannot
    fit whole, is withheld (never partly shown). The writer's files the
    budget itself cannot hold are listed as withheld as well."""
    for i in range(own_files):
        _write(tmp_path, f"app/a_{i:02d}.py", "#" * 3990 + "\n")
    _write(tmp_path, _SOURCES_REL, _rows(40))
    view = grader.render_product(tmp_path)
    assert _SOURCES_REL not in view.files and _SOURCES_REL in view.withheld
    assert all(f"app/a_{i:02d}.py" in view.files for i in range(14))
    crowded = tuple(f"app/a_{i:02d}.py" for i in range(own_files) if f"app/a_{i:02d}.py" not in view.files)
    assert crowded and view.withheld == (*crowded, _SOURCES_REL)
    assert "Cited work" not in view


def _modules(root: Path, count: int) -> None:
    """``count`` writer modules of about 3.5k chars, each showing a figure."""
    for i in range(count):
        _write(root, f"app/actions/m{i:02d}.py", f"PRICE_{i} = {100 + i}.5\n" + "# note\n" * 500)


@pytest.mark.parametrize(("rows", "shown_whole"), [(0, True), (500, False), (640, False)])
def test_no_record_size_changes_which_writer_files_the_grounding_call_shows(tmp_path, rows, shown_whole):
    """12 writer modules and a record of 0, 500 or 640 rows: the grounding
    call shows 12 of 12 modules every time. A record that does not fit whole
    after them is withheld and the grounding question goes to ``unasked``
    naming it, never asked; the capability's own question is asked."""
    _modules(tmp_path, 12)
    _write(tmp_path, _SOURCES_REL, _rows(rows))
    view = grader.render_product(tmp_path)
    assert sorted(r for r in view.files if r.startswith("app/actions/")) == [f"app/actions/m{i:02d}.py" for i in range(12)]
    assert (_SOURCES_REL in view.files) is shown_whole
    assert view.withheld == (() if shown_whole else (_SOURCES_REL,))
    bp = {"capabilities": [{"id": "m00", "description": "price"}], "ui_modules": []}
    out, sent = _sent_by(tmp_path, bp)
    grounding = [b for b in sent if any("grounded" in q["text"] for q in b["questions"])]
    assert any("m00" in q["text"] for body in sent for q in body["questions"])
    if shown_whole:
        assert len(grounding) == 1 and out["unasked"] == []
        assert all(f"PRICE_{i} = {100 + i}.5" in grounding[0]["rendered_product"] for i in range(12))
    else:
        assert grounding == []
        assert len(out["unasked"]) == 1 and "grounded" in out["unasked"][0]
        assert f"not shown whole: {_SOURCES_REL}" in out["unasked"][0]


@pytest.mark.parametrize("count", [12, 5])
def test_a_small_record_is_shown_whole_after_the_modules_and_grounding_is_asked(tmp_path, count):
    """Must not fire: a 40-row record fits whole after the writer's modules,
    so nothing is withheld and the grounding question IS asked, with every
    module and the last row's citation in its call."""
    _modules(tmp_path, count)
    _write(tmp_path, _SOURCES_REL, _rows(40))
    view = grader.render_product(tmp_path)
    assert view.withheld == () and view.files[_SOURCES_REL] == _rows(40)
    assert all(f"app/actions/m{i:02d}.py" in view.files for i in range(count))
    assert view.index(f"## file: app/actions/m{count - 1:02d}.py") < view.index(f"## file: {_SOURCES_REL}")
    out, sent = _sent_by(tmp_path, {"capabilities": [], "ui_modules": []})
    grounding = [b for b in sent if any("grounded" in q["text"] for q in b["questions"])]
    assert len(grounding) == 1 and "Cited work 39, p. 40" in grounding[0]["rendered_product"]
    assert out["unasked"] == []


@pytest.mark.parametrize("filler", [57_000, 59_000])
def test_a_file_the_writer_did_not_write_that_is_crowded_out_is_not_withheld(tmp_path, filler):
    """Must not fire: only the writer's files and records are the grounding
    question's to read. A file outside them that the budget cannot hold is
    dropped as before and withholds nothing."""
    from app.factory.build.runner import rework_seed_paths

    _write(tmp_path, _SOURCES_REL, "#" * filler + "\n")
    _write(tmp_path, "data/zz_seed.py", "Z = 1\n" * 900)
    assert "data/zz_seed.py" not in rework_seed_paths(tmp_path)
    view = grader.render_product(tmp_path)
    assert "data/zz_seed.py" not in view.files and view.withheld == ()
    # The same file is rendered once the budget can hold it.
    _write(tmp_path, _SOURCES_REL, "#" * (filler // 100) + "\n")
    assert "data/zz_seed.py" in grader.render_product(tmp_path).files


@pytest.mark.parametrize("stem", ["formulas", "writer_definitions"])
def test_a_record_that_is_also_in_the_lead_renders_once(tmp_path, stem):
    _write(tmp_path, "app/main.py", "X = 1\n")
    _write(tmp_path, _SOURCES_REL, _rows(40))
    view = grader.render_product(tmp_path, first=[stem])
    assert view.count(f"## file: {_SOURCES_REL}") == 1
    assert view.files[_SOURCES_REL] == _rows(40) and view.withheld == ()


@pytest.mark.parametrize("lead_chars", [100, 2500])
def test_a_record_exactly_filling_the_remaining_budget_is_shown_one_more_is_withheld(tmp_path, lead_chars):
    """The boundary: a record block equal to what the lead leaves of the
    total cap is shown whole; one char more and it is withheld, never
    partly shown."""
    lead = "#" * lead_chars + "\n"
    _write(tmp_path, "app/actions/rate_calc.py", lead)
    left = grader._TOTAL_CHARS - len(f"## file: app/actions/rate_calc.py\n{lead}\n")
    head_len = len(f"## file: {_SOURCES_REL}\n\n")
    _write(tmp_path, _SOURCES_REL, "#" * (left - head_len))
    view = grader.render_product(tmp_path, first=["rate_calc"])
    assert _SOURCES_REL in view.files and view.withheld == ()
    _write(tmp_path, _SOURCES_REL, "#" * (left - head_len + 1))
    view = grader.render_product(tmp_path, first=["rate_calc"])
    assert _SOURCES_REL not in view.files and view.withheld == (_SOURCES_REL,)

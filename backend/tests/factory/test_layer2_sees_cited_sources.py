"""Layer 2's grounding question can see the sources the writer cited.

The Factory has the writer record each formula it authored, with its cited
source, as JSON lines under ``app/`` (``formula_resolution.
WRITER_DEFINITIONS_REL``). For a capability with no kernel or Store formula
that row is the only thing a number can be grounded in. The render Layer 2
reads used to skip ``.jsonl``, so the grader was asked "is every number
grounded in a kernel computation or a cited source?" without being shown the
citations. These tests pin that the rows are rendered, that the grounding
question's own call carries them, and that the widening reaches no file
outside the product's ``app/`` and ``frontend/`` trees.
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
        ("frontend/data/rates.jsonl", "daily_rate", "Regional tariff notice 2025-11"),
    ],
)
def test_a_jsonl_file_in_the_product_tree_is_rendered_whole(tmp_path, rel, fid, source):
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

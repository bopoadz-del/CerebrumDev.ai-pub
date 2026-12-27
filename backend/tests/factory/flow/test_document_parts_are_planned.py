"""Each part of the user's documents has its files in the plan and a row with a test on
the Writer's sheet, so that none is lost between the brief and the product."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.work_plan as wp
from app.factory.flow import brief_compiler, build_run, close_declaration, plan_review
from app.factory.flow.architect_order import load_order, write_order
from tests.factory.flow.test_build_round_chain import FIRST, _product
from tests.factory.flow.test_documents_reach_everyone import CASES, NOTHING, _sorted


def _plan(**parts):
    return {"files": [{"path": "sums.py", "purpose": "the sums"}, {"path": "steps.json", "purpose": "the steps"}],
            "capabilities": [{"capability_id": "main", "files": ["sums.py", "steps.json"], "approach": "a"}], "document_parts": parts}


GOOD = {"the_sum": ["sums.py"], "the_rest": ["steps.json", "sums.py"]}


@pytest.mark.parametrize("told, said, formula, kind", CASES)
@pytest.mark.parametrize("parts, reason", [
    ({"the_sum": ["sums.py"]}, "document_parts lacks 'the_rest'"),
    ({**GOOD, "more": ["sums.py"]}, "document_parts names 'more', which is no part"),
    ({**GOOD, "the_rest": []}, "document_parts gives 'the_rest' no file"),
    ({**GOOD, "the_rest": ["gone.py"]}, "document_parts gives 'the_rest' file(s) that are not in files: gone.py"),
])
def test_a_plan_that_loses_a_part_goes_back_to_the_writer(told, said, formula, kind, parts, reason):
    order, _ = _sorted(told, said, kind)
    replies, seen = [_plan(**parts), _plan(**GOOD)], []

    def writer(messages):
        seen.append(messages)
        return replies.pop(0)

    brief = brief_compiler.compile_brief(order, NOTHING)
    plan = wp.draft_plan(brief, json.dumps(NOTHING.as_json()), order, NOTHING, writer)
    assert len(seen) == 2 and reason in seen[1][-1]["content"]
    text = wp.render_plan(plan, order)
    assert "- the_sum (formula): `sums.py`\n" in text and f"- the_rest ({kind}): `steps.json`, `sums.py`\n" in text
    assert plan_review.read_work_plan(text)


# ---- the Writer's sheet ------------------------------------------------


@pytest.mark.parametrize("told, said, formula, kind", CASES)
def test_each_part_is_a_row_of_the_sheet_that_asks_for_a_test_that_uses_it(tmp_path, told, said, formula, kind):
    product, _qa = _product(tmp_path, "prototype", FIRST)
    order = load_order(product)
    parts = [part.model_copy(update={"capability_id": order.capabilities[0].id}) for part in _sorted(told, said, kind)[0].document_parts]
    assert not [row for row, _ in build_run.sheet_rows(product) if row.startswith("D")]
    write_order(product, order.model_copy(update={"document_parts": parts}))
    rows = [(row, text) for row, text in build_run.sheet_rows(product) if row.startswith("D")]
    assert [row for row, _ in rows] == ["D1", "D2"] and all(text.startswith(build_run.PART_ROW) for _, text in rows)
    assert "the_sum (formula)" in rows[0][1] and f"the_rest ({kind})" in rows[1][1] and rows[1][1].endswith("the first page")
    assert all(f"- {row}: {text}" in build_run.sheet_section(product) for row, text in rows)
    assert close_declaration.sheet_gaps(product, rows) == [f"Row {row} has no test: {text}" for row, text in rows]

"""The Architect is told what the Grader is given, and it is what the Grader really gets.

In two real runs four items asked the Grader to compare the product with WORK_PLAN.md or with
the user's attached papers. He is given neither, and one build was held for it. Two products
here: a tool library and a flower shop.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.flow import collector, grader, own_files, plan_review, qa_brief
from app.factory.flow.architect_order import load_order

from .plan_review_fixtures import plan_text, write_inputs

TOLD = " ".join(qa_brief._TEACHING.split())
#: A product, a line of its own code, and a rule its plan states.
TOOLS = ("a tool library", "app/loans.py", "MOST_OPEN = 3", "at most three loans are open")
FLOWERS = ("a flower shop", "app/orders.py", "LATEST = '16:00'", "same-day orders close at four")


def _grader_reads(root, row, level):
    _, file, code, rule = row
    write_inputs(root, level, plan_text(extra_files=[file]).replace("extra file", rule))
    (root / file).parent.mkdir(parents=True, exist_ok=True)
    (root / file).write_text(code + "\n", encoding="utf-8")
    (root / plan_review.REVIEW_RELPATH).write_text('{"said": "in the review"}', encoding="utf-8")
    item = qa_brief.GradingItem(id="g0", covers=[{"document_part": "part_1"}], criterion=rule, evidence=file)
    given = {qa_brief.document_part_key("part_1"): f"the words of the paper of {row[0]}"}
    messages = grader.grading_messages(level, [item], grader.collect_evidence(root, max_bytes=100_000), given)
    return "\n".join(m["content"] for m in messages)


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=["tools", "flowers"])
@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_what_the_architect_is_told_of_the_grader_is_what_the_grader_gets(tmp_path, row, level):
    read = _grader_reads(tmp_path, row, level)
    assert row[2] in read and f"=== {row[1]} ===" in read and f"the words of the paper of {row[0]}" in read
    assert "# WORK PLAN" not in read and "in the review" not in read and collector.COLLECTION_RELPATH.name not in read
    assert all(line not in read for cap in load_order(tmp_path).capabilities for line in cap.requirements)
    assert "he never sees the WORK_PLAN, the user's documents, your review" in TOLD


@pytest.mark.parametrize("record", ["docs/WORK_PLAN.md", "docs/WORK_PLAN.json", "docs/PLAN_REVIEW.json", "docs/ARCHITECT_ORDER.json"])
def test_the_papers_he_is_told_of_are_kept_from_the_grader(record):
    assert own_files.is_factory_record(Path(record))


@pytest.mark.parametrize("rule", [
    "a criterion and its evidence name only what he can find in the product's files",
    "write what it says into the criterion, in its own words and figures",
    "a rule the server keeps is kept, whatever the page still offers",
])
def test_the_teaching_reaches_his_real_message(tmp_path, rule):
    assert rule in TOLD
    if "server" in rule:  # the Grader is told the same rule
        assert "a rule that the server keeps is kept, whatever the page still offers" in _grader_reads(tmp_path, TOOLS, "pilot")

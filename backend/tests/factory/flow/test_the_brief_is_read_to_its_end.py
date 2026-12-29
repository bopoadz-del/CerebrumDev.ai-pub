"""The Writer's brief starts with what matters in this pass, holds no list that is a file beside
it, and its opening message says how long it is.

In two real runs the brief was about 3,600 lines, 3,000 of them step 3's list, and what sent
the Writer back stood last: his reader cuts a long file and he never got there. Two products
here: a bakery and a reading room.
"""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from app.factory.flow import build_round as br
from app.factory.flow import build_run, close_declaration, collector, page_walk, rules, work_plan, writer_continuation
from app.factory.flow.prompt import WriterPrompt

from .test_build_round_chain import AFTER_RETRY, FIRST, ORDER_ONLY, _outcome, _product, _round
from .test_one_note_to_the_writer import PRODUCTS, Writer, _told

NOTE = "A note to you stands at docs/ARCHITECT_NOTE.md"
DECLARE = "When the pass is done, write your close declaration"


def _places(prompt, *texts):
    assert all(prompt.count(text) == 1 for text in texts), [(prompt.count(text), text[:60]) for text in texts]
    return [prompt.index(text) for text in texts]


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_what_sent_him_back_comes_first_then_the_note_the_walk_and_the_declaration(tmp_path, monkeypatch, paths, said):
    monkeypatch.setattr(page_walk, "instructions", lambda root: ["In the same file write the walk"])
    product, qa = _product(tmp_path, "pilot", AFTER_RETRY, paths)
    _told(product, qa, said)
    unread = Writer(paths, reads=False)
    _round(product, qa, unread, _outcome("RETRY", 1, [ORDER_ONLY]))
    first, second = unread.prompts[0], unread.prompts[1]
    order = _places(first, build_run.FACTS_HEADER, "Step 8, round 1", NOTE, "In the same file write the walk", DECLARE,
                    "HOW THIS BUILD PASS RUNS", "# BUILD BRIEF", build_run.APPROVED_PLAN_HEADER, build_run.SHEET_HEADER)
    assert order == sorted(order)
    # The pass did not close: why stands before everything else he is told.
    order = _places(second, build_run.FACTS_HEADER, br.NOT_CLOSED_LEAD, "Step 8, round 1", NOTE, DECLARE, "# BUILD BRIEF")
    assert order == sorted(order)


@pytest.mark.parametrize("paths, said", PRODUCTS)
@pytest.mark.parametrize("sent_back", [True, False], ids=["sent back", "second look"])
def test_a_product_of_many_files_does_not_push_the_reasons_down(tmp_path, paths, said, sent_back):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY if sent_back else FIRST, paths)
    for n in range(300):
        (product / "svc").mkdir(exist_ok=True)
        (product / f"svc/{paths[0].split('/')[0]}_{n:03}.py").write_text("A = 1\n", encoding="utf-8")
    writer = Writer(paths, sheet=None if sent_back else [])
    _round(product, qa, writer, _outcome("RETRY", 1, [ORDER_ONLY]) if sent_back else None)
    prompt = writer.prompts[-1]
    why = "Step 8, round 1" if sent_back else br.SHEET_LEAD
    order = _places(prompt, writer_continuation.ON_DISK[0], "Change what the Facts below name", build_run.FACTS_HEADER, why, DECLARE,
                    "Files on disk (", "HOW THIS BUILD PASS RUNS", "# BUILD BRIEF")
    assert order == sorted(order) and prompt[:order[3]].count("\n") < 12
    # What he is told to hold is the same text, line for line, but for the facts.
    at, held_at = prompt.after_facts
    assert prompt[at:] == prompt.held[held_at:] and prompt[at:].startswith("Files on disk (") and why not in prompt.held


@pytest.mark.parametrize("label", ["", "pass 2 of 3"])
def test_with_nothing_on_disk_the_brief_is_as_it_was(tmp_path, label):
    prompt = WriterPrompt("facts\n\nthe rest\n")
    prompt.held, prompt.after_facts = "- \0\n\nthe rest\n", (7, 5)
    assert br._continued(prompt, tmp_path, label) is prompt
    (tmp_path / "till.py").write_text("A = 1\n", encoding="utf-8")
    more = br._continued(prompt, tmp_path, label)
    head = more[: more.index("facts\n\n")]
    assert head.startswith("ALREADY DONE") and (label in head) and more == head + "facts\n\nFiles on disk (1):\n  till.py\n\nthe rest\n"
    assert more.held == head + "- \0\n\nFiles on disk (1):\n  till.py\n\nthe rest\n"


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_what_a_second_look_is_for_stands_before_the_plan(tmp_path, paths, said):
    product, qa = _product(tmp_path, "prototype", FIRST, paths)
    writer = Writer(paths, sheet=[])
    _round(product, qa, writer, None)
    assert len(writer.prompts) == 2
    order = _places(writer.prompts[1], build_run.FACTS_HEADER, br.SHEET_LEAD, DECLARE, build_run.APPROVED_PLAN_HEADER)
    assert order == sorted(order)


@pytest.mark.parametrize("block, reads", [("oven_timer", "minutes_left"), ("shelf_finder", "shelf_mark")])
def test_the_build_is_given_the_list_as_a_file_and_keeps_each_line(tmp_path, block, reads):
    card = {"id": block, "description": f"{block} for the people at work", "inputs": [{"name": reads}]}
    pulled = {block: {"block": card, "sha256": "a" * 64, "path": f"vendor/blocks/{block}"}}
    text = json.dumps({"pulled": pulled, "packs": {}, "from_scratch": [], "manifest": []}, indent=2)
    order = work_plan.ArchitectOrder(level="prototype", product_name="p", capabilities=[
        {"id": "cap", "description": "d", "requirements": ["r"], "origin": "user", "blocks": [{"block_id": block, "usage": "whole"}]}])
    got = collector.Collection(uses=collector.block_uses(order), pulled=pulled)
    from app.factory.flow.brief_compiler import compile_brief

    brief = compile_brief(order, got)
    build = work_plan.plan_messages(brief, text, order, got, "prototype", rules=rules.BUILD_RULES_BLOCK)[1]["content"]
    plan = work_plan.plan_messages(brief, text, order, got, "prototype")[1]["content"]
    assert json.dumps(reads) in plan and work_plan.BLOCKS_IN_THE_FILE not in plan
    assert json.dumps(reads) not in build and '"pulled": {' not in build and "a" * 64 not in build
    assert "docs/BLOCKS_COLLECTED.json" in build and work_plan.BLOCKS_IN_THE_FILE in build
    (line,) = [line for line in brief.splitlines() if line.startswith(f"- {block}: ")]
    assert line in build and f"{block} for the people at work" in line


@pytest.mark.parametrize("brief, lines", [("one\ntwo\nthree\n", 3), ("a\n\nb", 3), ("x\n" * 3600, 3600)], ids=["three", "no last break", "long"])
def test_the_opening_message_says_how_long_the_brief_is(tmp_path, monkeypatch, brief, lines):
    from app.factory.flow import codewhale_worker

    from ..test_codewhale_worker_phase5 import _binding

    seen = {}

    class Coder:
        def __init__(self, argv, **kw):
            seen["argv"] = argv
            self.stdout = io.StringIO('{"status": "completed", "termination_reason": "resolved"}\n')
            self.stderr, self.returncode = io.StringIO(""), 0

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = 9

    monkeypatch.setattr(subprocess, "Popen", Coder)
    monkeypatch.setattr(codewhale_worker, "worker_cli_path", lambda: "/usr/local/bin/codewhale")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "not-a-key")
    codewhale_worker.run_worker_job(brief, tmp_path, tenant_store=_binding("d-lines"))
    told = seen["argv"][-1]
    assert f"It has {lines} lines." in told and "until you have read its last line" in told
    assert len((tmp_path / "docs" / "writer_prompt.txt").read_text(encoding="utf-8").splitlines()) == lines


@pytest.mark.parametrize("facts", [[], ["one"], ["one", "two"]])
def test_the_rules_say_where_the_plan_is(facts):
    assert "The work plan further down in this brief is approved" in " ".join(rules.BUILD_RULES_BLOCK.split())
    assert build_run.FACTS_HEADER.startswith("## Facts") and close_declaration.declaration_instructions("prototype")[0].startswith(DECLARE)

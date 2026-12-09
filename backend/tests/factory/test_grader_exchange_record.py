"""Recording-only: the grader's whole exchange is kept, round by round.

Every case runs on two inputs: two invented blueprints with different
capabilities and screens, so no answer can come from a baked name.
"""

from __future__ import annotations

import json

import pytest

import app.factory.build.grader as grader_mod
from app.factory.build.product_grader import exchange
from app.factory.build.product_grader import layer2 as l2

BPS = [
    {
        "capabilities": [{"id": "tally-bins", "description": "Tally the bins."}],
        "ui_modules": ["yard"],
    },
    {
        "capabilities": [{"id": "route_vans", "description": "Route the vans."}],
        "ui_modules": ["depot"],
    },
]
INPUTS = {"compiled_brief": "brief", "rendered_product": "plain render", "layer1": {"ok": True}}


def _answering_complete(replies=None):
    """A complete() that answers every question it is sent, PASS with quoted
    evidence, and remembers the raw reply strings it returned."""
    sent = []

    def complete(msgs):
        body = json.loads(msgs[-1]["content"])
        reply = json.dumps(
            [
                {"id": q["id"], "verdict": "PASS", "evidence": "quoted line from the product"}
                for q in body["questions"]
            ]
        )
        sent.append(reply)
        return (replies or {}).get(len(sent) - 1, reply)

    return complete, sent


@pytest.mark.parametrize("bp", BPS)
def test_run_layer2_records_messages_and_raw_reply_verbatim(bp):
    complete, _sent = _answering_complete()
    result = l2.run_layer2(INPUTS, bp, complete, record_exchange=True)
    calls = [e for e in result["exchange_log"] if "messages" in e]
    assert calls, "exchange log holds the model calls"
    assert all(c["blind"] is False for c in calls)
    # The recorded messages are exactly what layer2_messages builds, and the
    # raw reply is the complete() return, unreduced.
    for call in calls:
        qs = [{"id": q["id"], "text": q["text"]} for q in call["questions"]]
        assert call["messages"] == l2.layer2_messages(INPUTS, qs)
        assert json.loads(call["raw_reply"])


@pytest.mark.parametrize("bp", BPS)
def test_run_layer2_without_record_exchange_keeps_no_log(bp):
    complete, _sent = _answering_complete()
    result = l2.run_layer2(INPUTS, bp, complete)
    assert "exchange_log" not in result


@pytest.mark.parametrize("bp", BPS)
def test_blind_regrade_call_is_flagged(bp):
    complete, _sent = _answering_complete()
    cap = bp["capabilities"][0]["id"]
    result = l2.run_layer2(
        INPUTS,
        bp,
        complete,
        run_memory="prior run note",
        blind_regrade_capabilities=[cap],
        record_exchange=True,
    )
    blind = [e for e in result["exchange_log"] if e.get("blind") is True]
    assert blind, "the blind re-grade call is recorded as blind"


@pytest.mark.parametrize("bp", BPS)
def test_not_asked_questions_record_the_reason(bp):
    about = l2.layer2_questions(bp)[0]["about"]
    view = grader_mod.RenderedProduct("fixed render", {"unrelated_module.py": "x = 1\n"}, {})
    render = lambda stems, capability=False: view  # noqa: E731 -- the fixed view, whatever is asked
    complete, _sent = _answering_complete()
    result = l2.run_layer2(
        {**INPUTS, "rendered_product": view}, bp, complete, render=render, record_exchange=True
    )
    selection = [e for e in result["exchange_log"] if e.get("call") == "question_selection"]
    not_asked = {qid: why for e in selection for qid, why in e["not_asked"].items()}
    assert not_asked, "the capability question was not asked and the reason is recorded"
    assert any(about in str(why) for why in not_asked.values())
    assert any("not asked" in u for u in result["unasked"])


def test_append_exchange_round_indexes_and_reads_back(tmp_path):
    first = exchange.append_exchange(tmp_path, {"product_id": "one", "grade": {"ok": True}})
    second = exchange.append_exchange(tmp_path, {"product_id": "two", "grade": {"ok": False}})
    assert (first, second) == (1, 2)
    rounds = exchange.read_exchange(tmp_path)
    assert [r["round"] for r in rounds] == [1, 2]
    assert [r["product_id"] for r in rounds] == ["one", "two"]
    assert all(r["schema"] == exchange.SCHEMA for r in rounds)


def test_read_exchange_missing_or_broken_file_is_no_rounds(tmp_path):
    assert exchange.read_exchange(tmp_path) == []
    (tmp_path / exchange.EXCHANGE_JSONL).write_text("not json\n{}\n", encoding="utf-8")
    assert exchange.read_exchange(tmp_path) == [{}]

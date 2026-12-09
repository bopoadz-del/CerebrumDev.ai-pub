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
from tests.factory.grader_contract import COMPUTES, write_models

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
    assert any("not asked" in u for u in result["not_asked"])
    assert result["unasked"] == []


@pytest.mark.parametrize(
    ("first_pid", "second_pid"),
    [("one", "two"), ("alpha", "beta")],
)
def test_append_exchange_round_indexes_and_reads_back(tmp_path, first_pid, second_pid):
    first = exchange.append_exchange(tmp_path, {"product_id": first_pid, "grade": {"ok": True}})
    second = exchange.append_exchange(tmp_path, {"product_id": second_pid, "grade": {"ok": False}})
    assert (first, second) == (1, 2)
    rounds = exchange.read_exchange(tmp_path)
    assert [r["round"] for r in rounds] == [1, 2]
    assert [r["product_id"] for r in rounds] == [first_pid, second_pid]
    assert all(r["schema"] == exchange.SCHEMA for r in rounds)


@pytest.mark.parametrize(
    "broken_content",
    [None, "not json\n{}\n"],
)
def test_read_exchange_missing_or_broken_file_is_no_rounds(tmp_path, broken_content):
    if broken_content is not None:
        (tmp_path / exchange.EXCHANGE_JSONL).write_text(broken_content, encoding="utf-8")
        assert exchange.read_exchange(tmp_path) == [{}]
    else:
        assert exchange.read_exchange(tmp_path) == []


IDS = ["intake_form", "invoice_total", "visit_log", "tenant_notice"]


def _workspace(tmp_path):
    actions = tmp_path / "app" / "actions"
    actions.mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text("")
    (actions / "__init__.py").write_text("")
    for cid in IDS:
        (actions / f"{cid}.py").write_text(COMPUTES)
    lines = ["from fastapi import APIRouter", ""]
    for cid in IDS:
        lines.append(f"from app.actions import {cid} as _{cid}_action")
    lines += ["", "router = APIRouter()", ""]
    for cid in IDS:
        lines += [
            f'@router.post("/{cid}")',
            f"async def {cid}_create(payload: dict):",
            f"    return _{cid}_action.handle(payload)",
            "",
        ]
    (tmp_path / "app" / "routes.py").write_text("\n".join(lines))
    write_models(tmp_path, IDS)
    return tmp_path


def _bp():
    return {
        "capabilities": [
            {"id": i, "description": f"record the {i} entry with owner and amount"} for i in IDS
        ]
    }


def _passing_l2():
    def complete(messages):
        questions = json.loads(messages[-1]["content"])["questions"]
        return json.dumps(
            [
                {"id": q["id"], "verdict": "PASS", "evidence": "the product delivers this (quoted)"}
                for q in questions
            ]
        )

    return complete


@pytest.fixture()
def independent_grader(monkeypatch):
    monkeypatch.setenv(grader_mod.GRADER_LLM_KEY_ENV, "grader-key")
    monkeypatch.setenv(grader_mod.GRADER_LLM_BASE_URL_ENV, "https://api.graderco.example/v1")
    monkeypatch.setenv(grader_mod.GRADER_LLM_MODEL_ENV, "grader-model-1")
    monkeypatch.setattr(grader_mod, "_grader_complete", _passing_l2())


@pytest.fixture()
def green_ui(monkeypatch):
    class _GreenUi:
        @property
        def ran(self):
            return True

        @property
        def failing(self):
            return []

        @property
        def errors(self):
            return []

        @property
        def ok(self):
            return True

        def to_dict(self):
            return {"ok": True, "ran": True, "failing": [], "steps": []}

    monkeypatch.setattr(
        grader_mod, "_grade_ui",
        lambda blueprint, root, gradroot, base_url, brief=None: (_GreenUi(), True, ""),
    )


WRITER_RUN = {"provider": "writerco", "model": "writer-model-1"}


#: One exchange record line per grade round, on every path the round can


@pytest.mark.parametrize("product_id", ["invented-product", "invented-product-two"])
def test_certified_round_records_exactly_one_exchange_line(tmp_path, independent_grader, green_ui, product_id):
    ws = _workspace(tmp_path)
    verdict = grader_mod.run_grader(
        plan_capabilities=IDS,
        blueprint=_bp(),
        workspace=ws,
        product_id=product_id,
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader_mod.CERTIFIED
    rounds = exchange.read_exchange(ws)
    assert len(rounds) == 1, "one grade round writes exactly one exchange line"
    assert rounds[0]["round"] == 1
    assert rounds[0]["handed_to_writer"]["items"] == []
    assert rounds[0]["layer2_exchange"], "the layer 2 exchange is recorded on the line"


@pytest.mark.parametrize("product_id", ["invented-product", "invented-product-two"])
def test_refusal_round_records_exactly_one_exchange_line(tmp_path, green_ui, product_id):
    """Self-grading is refused; the refusal round still records exactly one
    line. The refusal itself is the verdict's quoted item; the writer-item
    list the round computes is empty, and the line records exactly that."""
    ws = _workspace(tmp_path)
    verdict = grader_mod.run_grader(
        plan_capabilities=IDS, blueprint=_bp(), workspace=ws, product_id=product_id
    )
    assert verdict.tier == grader_mod.NOT_CERTIFIED
    assert any("may not grade the writer's tree" in i for i in verdict.items)
    assert verdict.writer_items == ()
    rounds = exchange.read_exchange(ws)
    assert len(rounds) == 1, "one grade round writes exactly one exchange line"
    assert rounds[0]["round"] == 1
    assert rounds[0]["handed_to_writer"]["items"] == list(verdict.writer_items)

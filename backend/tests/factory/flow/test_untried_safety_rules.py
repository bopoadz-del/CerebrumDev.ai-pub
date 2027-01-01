"""A safety rule that nobody tried keeps a finished product from being called pilot ready,
until its owner accepts that rule (``pilot_label``, ``flow_run.accept_untried``, the route).

Two unlike products' rules: a pour's approval and a ward's doses."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

import app.routers.flow_build as door
import app.routers.session_product as session_product
from app.factory.flow import flow_run, pilot_label, quality_report
from tests.factory.flow import test_flow_run_step8_9 as step8_9
from tests.factory.flow.test_flow_controls import _principal, _session
from tests.factory.flow.test_pilot_label import SAID, _record

POUR = {"id": "a7", "line": "a pour. When its place is corrected: the approval falls", "why": "no story tries it"}
DOSE = {"id": "r1 POST /doses", "line": "a dose. Only a nurse gives it", "why": "the story could not be run"}
DAY = datetime(2026, 12, 30, tzinfo=timezone.utc)


def _built(root, *rules, **more):
    flow_run.write_flow_run(root, _record(not_proven=["PostgreSQL"], safety_untried=list(rules), **more))
    return root


@pytest.mark.parametrize("first, second", [(POUR, DOSE), (DOSE, POUR)], ids=["pour", "dose"])
def test_it_is_not_pilot_ready_until_every_one_is_accepted(tmp_path, first, second):
    root = _built(tmp_path, first, second)
    said = pilot_label.label(flow_run.load_flow_run(root), "pilot")
    assert said["text"] == SAID["words"]["blocked"] and said["blocked"] == [first, second] and said["not_proven"] == ["PostgreSQL"]
    lines = pilot_label.as_text(said).split("\n")
    assert lines[1:-1] == [*(f"- {one['line']} ({one['why']})" for one in (first, second)), SAID["safety"]["also"], "- PostgreSQL"]
    flow_run.accept_untried(root, first["id"], now=DAY)
    said = pilot_label.label(flow_run.load_flow_run(root), "pilot")
    assert said["text"] == SAID["words"]["blocked"] and said["blocked"] == [second]
    flow_run.accept_untried(root, second["id"], now=DAY)
    said = pilot_label.label(flow_run.load_flow_run(root), "production")
    # What was accepted is still told, with the day.
    assert said["text"] == SAID["words"]["except"] and said["blocked"] == [] and said["not_proven"][0] == "PostgreSQL"
    assert [one["line"] in line and "2026-12-30" in line for one, line in zip((first, second), said["not_proven"][1:])] == [True, True]


@pytest.mark.parametrize("first, second", [(POUR, DOSE), (DOSE, POUR)], ids=["pour", "dose"])
def test_what_does_not_stand_cannot_be_accepted(tmp_path, first, second):
    root = _built(tmp_path, first)
    with pytest.raises(flow_run.NothingToAccept):
        flow_run.accept_untried(root, second["id"])
    done = flow_run.accept_untried(root, first["id"], now=DAY)
    with pytest.raises(flow_run.NothingToAccept):
        flow_run.accept_untried(root, first["id"])
    assert flow_run.load_flow_run(root) == done


def _report(named, *untried):
    return {"untried": [{**one, "safety": safety} for one, safety in untried], "safety_named": named}


@pytest.mark.parametrize("report, ids", [
    (None, ["no_report"]), (_report(False, (POUR, False), (DOSE, False)), ["not_named"]), (_report(False), []), ({**_report(False), "rules": 0}, ["no_rules"]), ({**_report(True), "rules": 4}, []),
    (_report(True, (POUR, True), (DOSE, False)), ["a7"]), (_report(True, (DOSE, True), (POUR, True)), ["r1 POST /doses", "a7"]),
    (_report(True, (POUR, False)), []),
])
def test_only_the_safety_rules_stand_and_not_knowing_them_stands_too(report, ids):
    told = pilot_label.safety_untried(report)
    assert [one["id"] for one in told] == ids and all(one["line"] and "{" not in one["line"] for one in told)


@pytest.mark.parametrize("wrong", ["a line", [{"line": "no id"}], [{"id": "a1", "line": ""}], [3]])
def test_a_list_that_names_no_rule_is_refused(wrong):
    with pytest.raises(flow_run.FlowRunInvalid, match="safety_untried"):
        flow_run.flow_run_record("b1", "store_green", _record()["steps"], [], wrong)


@pytest.mark.parametrize("level_id, rule", [("pilot", POUR), ("production", DOSE)])
@pytest.mark.parametrize("known", [True, False])
def test_step_9_takes_them_from_the_builds_report(tmp_path, monkeypatch, level_id, rule, known):
    from tests.factory.flow.test_store_gate_chain import _env_build

    product, qa, store, _ = _env_build(tmp_path, level_id)
    step8_9._run(product, [(5, "approved"), (6, "written"), (7, "BUILT"), (8, "PASS")])
    if known:
        build_id = flow_run.load_flow_run(product)["build_id"]
        (qa / quality_report.NAME).write_text(json.dumps({"build_id": build_id, **_report(True, (rule, True))}), encoding="utf-8")
    record, _ = flow_run.run_step9(product, qa, store)
    assert record["outcome"] == "store_green" and flow_run.load_flow_run(product) == record
    assert [one["id"] for one in record["safety_untried"]] == [rule["id"] if known else "no_report"]
    assert pilot_label.label(record, level_id)["text"] == SAID["words"]["blocked"]


def _open(monkeypatch, root, engine="flow"):
    monkeypatch.setattr(door, "_require_session", lambda sid, p: _session(root, engine))
    monkeypatch.setattr(session_product, "_require_build_tenant", lambda st, p: None)


@pytest.mark.parametrize("first, second", [(POUR, DOSE), (DOSE, POUR)], ids=["pour", "dose"])
def test_the_door_accepts_one_and_says_how_many_are_left(tmp_path, monkeypatch, first, second):
    root = _built(tmp_path, first, second)
    _open(monkeypatch, root)
    out = door.accept_untried_rule("s1", door.AcceptUntriedBody(id=first["id"]), principal=_principal())
    assert out == {"ok": True, "left": 1}
    assert [bool(one.get("accepted_at")) for one in flow_run.load_flow_run(root)["safety_untried"]] == [True, False]
    with pytest.raises(HTTPException) as info:
        door.accept_untried_rule("s1", door.AcceptUntriedBody(id=first["id"]), principal=_principal())
    assert info.value.status_code == 409 and info.value.detail["code"] == "NOTHING_TO_ACCEPT"


@pytest.mark.parametrize("engine, built", [("runner", True), ("flow", False)])
def test_the_door_is_not_there_without_a_flow_build(tmp_path, monkeypatch, engine, built):
    if built:
        _built(tmp_path, POUR)
    _open(monkeypatch, tmp_path, engine)
    with pytest.raises(HTTPException) as info:
        door.accept_untried_rule("s1", door.AcceptUntriedBody(id=POUR["id"]), principal=_principal())
    assert info.value.status_code == 404


@pytest.mark.parametrize("status, detail", [(403, "somebody else's"), (404, "no such session")])
def test_the_door_is_closed_to_somebody_else(tmp_path, monkeypatch, status, detail):
    root = _built(tmp_path, POUR)
    _open(monkeypatch, root)

    def refuse(state, principal):
        raise HTTPException(status_code=status, detail=detail)

    monkeypatch.setattr(session_product, "_require_build_tenant", refuse)
    with pytest.raises(HTTPException) as info:
        door.accept_untried_rule("s1", door.AcceptUntriedBody(id=POUR["id"]), principal=_principal())
    assert info.value.status_code == status and "accepted_at" not in flow_run.load_flow_run(root)["safety_untried"][0]


@pytest.mark.parametrize("first, second", [(POUR, DOSE), (DOSE, POUR)], ids=["pour", "dose"])
def test_the_page_reads_the_same_record_as_the_download(tmp_path, first, second):
    from app.factory import flow_adapter

    root = _built(tmp_path, first, second)
    page, paper = (pilot_label.label(read(root), "pilot") for read in (flow_adapter.read_flow_run, flow_run.load_flow_run))
    assert page == paper and page["text"] == SAID["words"]["blocked"] and page["blocked"] == [first, second]
    assert SAID["safety"]["before"] not in page["not_proven"]
    flow_run.accept_untried(root, first["id"], now=DAY)
    assert pilot_label.label(flow_adapter.read_flow_run(root), "pilot")["blocked"] == [second]

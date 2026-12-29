"""The quality report of a build (``quality_report``): what was tried, what was not, and the time.

Two unlike products: a desk for purchase orders and a ward's doses; and the whole of step 8 on
building sites and a shelf of papers. Tried here: ``_count``, ``_why_not``, ``_capabilities`` and
``_covered`` of the report, and what it reads: ``rule_doors``, ``doors_tried``, ``_doors_said``.
"""

from __future__ import annotations

import json

import pytest

from app.factory.flow import qa_brief, qa_receipts, qa_story, quality_report, roles, work_plan
from app.factory.flow.qa_receipts import JudgedFault, ProbeResult, TesterReceipt
from tests.factory.flow.audited_products import BUILD
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted
from tests.factory.flow.test_whose_is_the_red import SHELF, SITES, _step8
from tests.factory.flow.test_whose_is_the_story import Seat, _reported, _story_fails

from .test_stories_of_the_second_time import DESKS, WORDS, _root, _stories


def _plan(name):
    """The plan, with one rule that has two ways in."""
    plan, (thing, value, *_rest, approve) = DESKS[name].plan(), WORDS[name]
    one = f"/{thing}s/{{{thing}_id}}"
    plan.records[0].rules.doors = [work_plan.RuleDoors(rule="a settled one\n stays", routes=[f"PUT {one}/{value}", f"POST {one}/{approve}"])]
    return plan


class _Brief:
    def __init__(self, stories, safety=("a1", "r1"), not_tried=()):
        self.stories, self.safety, self.not_tried = stories, safety, [qa_brief.NotTried(**one) for one in not_tried]


def _receipt(*notes, judged=()):
    told = [ProbeResult(item_id=f"t.py::{qa_story.test_name(name)}", ran=ran, observation="", unmet=["not so"]) for name, ran in notes]
    receipt = TesterReceipt(build_id=BUILD, fingerprint="f", status="PASS", results=[ProbeResult(item_id="t", ran=True, observation="")], notes=told)
    return receipt.judged_with([JudgedFault(kind="story", key=f"k {n}", name=qa_story.test_name(n), said="it was so", why="w", **said) for n, said in judged])


def _left(name, receipt, stories=None, **brief):
    stories = _stories(name) if stories is None else stories
    came = quality_report._tests(receipt, [qa_story.test_name(s.id) for s in stories])
    return quality_report.untried(_plan(name), _Brief(stories, **brief), came, receipt)


@pytest.mark.parametrize("name", list(DESKS))
def test_what_no_story_has_shown_is_told_with_the_reason_and_safety_first(name):
    left = _left(name, _receipt(), not_tried=[{"answer": "a2", "why": "one desk\n does it"}])
    told = {one["id"]: one for one in left}
    # a1, a4 and a5 are tried by stories that held, and the rule on both of its ways in only where something was checked.
    assert not {"a1", "a4", "a5"} & set(told) and told["a2"]["why"] == "one desk does it" and told["a3"]["why"] == quality_report.NO_STORY
    doors = [key for key in told if key.startswith("r1")]
    assert doors and all(told[key]["safety"] and "a settled one stays" in told[key]["line"] for key in doors)
    assert [one["safety"] for one in left] == sorted((one["safety"] for one in left), reverse=True)


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("ran, said, why", [
    (False, None, quality_report.NOT_RUN), (True, None, quality_report.NOT_JUDGED),
    (True, {"whose": "plan"}, quality_report.NOT_SHOWN["plan"]), (True, {"whose": "story"}, quality_report.NOT_SHOWN["story"]),
    (True, {"whose": "factory"}, quality_report.NOT_SHOWN["factory"]), (True, {"whose": "product"}, quality_report.NOT_SHOWN["product"]),
])
def test_an_answer_whose_story_did_not_hold_was_not_tried(name, ran, said, why):
    left = {one["id"]: one for one in _left(name, _receipt(("sent_twice", ran), judged=[("sent_twice", said)] if said else ()))}
    assert left["a1"]["why"] == why and left["a1"]["safety"]
    assert ("k sent_twice" in left) is (said == {"whose": "product"})  # the plan's silence is on the list itself


@pytest.mark.parametrize("name", list(DESKS))
def test_an_answer_the_product_breaks_was_tried(name):
    broken = {"whose": "product", "rule_from": "plan", "rule": "one only"}
    left = {one["id"] for one in _left(name, _receipt(("sent_twice", True), judged=[("sent_twice", broken)]))}
    assert "a1" not in left and "k sent_twice" not in left


@pytest.mark.parametrize("name", list(DESKS))
def test_another_story_that_held_has_shown_it_all_the_same(name):
    again = _stories(name)[0].model_copy(update={"id": "once_more"})
    left = {one["id"] for one in _left(name, _receipt(("sent_twice", True)), stories=[*_stories(name), again])}
    assert "a1" not in left


@pytest.mark.parametrize("name", list(DESKS))
def test_a_way_in_counts_only_for_a_story_that_held(name):
    thing, value, *_rest = WORDS[name]
    approve, key = WORDS[name][-1], f"POST /{thing}s/{{{thing}_id}}/{WORDS[name][-1]}"
    held = {one["id"] for one in _left(name, _receipt())}
    not_run = {one["id"]: one["why"] for one in _left(name, _receipt(("approved_then_corrected", False)))}
    assert approve and f"r1 {key}" not in held and not_run[f"r1 {key}"] == quality_report.NOT_RUN


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_step_8_writes_the_report_of_its_round(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    _record, outcome = _step8(root, qa, row, Seat(lambda line: {"whose": "story"}))
    said = quality_report.load(qa, BUILD)
    names = [entry["id"] for entry in qa_brief.load_testing_manifest(qa)]
    twice = sum(name.startswith(qa_story.TWICE_LEAD) for name in names)
    assert said["round"] == 1 and said["limit_s"] == 120 and 0 <= said["seconds"] < 120 and outcome.tester.seconds == said["seconds"]
    assert said["stories"] == {"held": 0, "failed": 1, "not_run": 0} and said["sent_at_once"]["held"] == twice
    assert said["routes"] == {"held": len(names) - twice - 1, "failed": 0, "not_run": 0}
    assert [one["whose"] for one in said["faults"]] == ["story"] and said["pages"] is None and said["safety_named"] is False
    caps = {cap["id"]: cap for cap in said["capabilities"]}
    assert all(cap["read_in_the_code"] == {"met": 1, "not_met": 0} for cap in caps.values())
    # One whose only route must refuse the sample person has no test that shows it works, and the report says so.
    alone = {"sites": "sealing", "shelf": "shredding"}[row["name"]]
    assert sum(caps[alone]["routes"].values()) == 0 and all(cap["routes"]["held"] for name, cap in caps.items() if name != alone)
    assert quality_report.load(qa, "another") is None


@pytest.mark.parametrize("name", ["test_twice_post_orders", "test_twice_post_doses"])
def test_a_call_sent_at_once_that_showed_nothing_is_not_counted_as_held(name):
    receipt = _receipt().model_copy(update={"not_shown": [name]})
    assert quality_report._tests(receipt, [name, "test_the_app_boots"]) == {name: "not_run", "test_the_app_boots": "held"}


@pytest.mark.parametrize("text", ["{", "[]"])
def test_a_report_that_cannot_be_read_is_none(tmp_path, text):
    (tmp_path / quality_report.NAME).write_text(text, encoding="utf-8")
    assert quality_report.load(tmp_path, BUILD) is None


@pytest.mark.parametrize("sealed", ["a-long-sealed-value-1", "another-sealed-value-22"])
def test_a_sealed_value_is_covered_and_a_report_that_fails_leaves_none(tmp_path, monkeypatch, sealed):
    monkeypatch.setattr(quality_report, "made", lambda *a: {"build_id": BUILD, "untried": [{"line": f"it said {sealed}", "safety": True}], "seconds": 2.5})
    quality_report.write(tmp_path, tmp_path, 1, {}, ["", sealed])
    said = quality_report.load(tmp_path, BUILD)
    assert sealed not in json.dumps(said) and said["seconds"] == 2.5 and said["untried"][0]["safety"] is True
    monkeypatch.setattr(quality_report, "made", lambda *a: 1 / 0)
    quality_report.write(tmp_path, tmp_path, 1, {})
    assert quality_report.load(tmp_path, BUILD) is None


@pytest.mark.parametrize("name", ["sites", "shelf"])
@pytest.mark.parametrize("safety", [["a1", "r1"], [], None])
def test_the_architect_names_the_rules_that_guard_people(tmp_path, monkeypatch, name, safety):
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    rules = second_time() | {"doors": [{"rule": "nobody else\n sees it", "routes": [made], "page_actions": []}]}
    root, qa, reply, _answers = _root(tmp_path, monkeypatch, name, rules)
    reply.update({} if safety is None else {"safety": safety})
    seat = Scripted([reply])
    qa_brief.write_qa_brief(root, qa, seat, build_id=BUILD, reply_returns=0)
    system, user = (m["content"] for m in seat.prompts[0])
    assert f"- [r1] it. nobody else sees it Kept on: {made}\n" in user and '"safety" lists the ids' in system
    assert qa_brief.load_qa_brief(qa).safety == safety
    qa_brief.seal_again(root, qa, [])
    assert qa_brief.load_qa_brief(qa).safety == safety


@pytest.mark.parametrize("env, named", [
    ({"FLOW_WRITER_LLM_MODEL": " fast ", "FLOW_WRITER_LLM_API_KEY": "never-this", "FLOW_GRADER_LLM_MODEL": ""}, {"writer": "fast"}),
    ({"FLOW_ARCHITECT_LLM_MODEL": "deep", "FLOW_SECOND_INSPECTOR_LLM_MODEL": "other", "FLOW_ARCHITECT_LLM_BASE_URL": "http://x"}, {"architect": "deep", "second_inspector": "other"}),
])
def test_only_the_name_of_each_seats_model_is_told(env, named):
    assert roles.models(env) == named


@pytest.mark.parametrize("old", [{"build_id": "b1", "status": "PASS"}, {"build_id": "b2", "status": "PASS", "reason": "r"}])
def test_a_receipt_from_before_has_no_time(old):
    told = qa_receipts.TesterReceipt.model_validate(
        {"schema": "qa_receipt.v1", "fingerprint": "f", "results": [{"item_id": "t", "ran": True, "observation": ""}], **old})
    assert told.seconds is None and told.limit_s is None

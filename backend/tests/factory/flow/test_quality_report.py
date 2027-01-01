"""The quality report of a build (``quality_report``): what was tried, what was not, and the time.

Two unlike products: a desk for purchase orders and a ward's doses; and the whole of step 8 on
building sites and a shelf of papers. Tried here: ``_count``, ``_why_not``, ``_capabilities`` and
``_covered`` of the report, and what it reads: ``rule_doors``, ``doors_tried``, ``_doors_said``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.factory.flow import flow_run, page_findings, pilot_label, qa_brief, qa_receipts, qa_story, quality_report, roles, work_plan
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
    def __init__(self, stories, safety=("a1", "r1"), not_tried=(), fixed=()):
        self.fixed = list(fixed)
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
@pytest.mark.parametrize("kind, to_inspector, blocks", [
    ("no_route", True, True), ("no_room", True, True), ("plan_contradicts", False, True), ("does_not_apply", False, False), (None, False, True),
])
def test_why_no_story_can_try_it_says_where_it_goes(tmp_path, monkeypatch, name, kind, to_inspector, blocks):
    plan, receipt = _plan(name), _receipt()
    brief = _Brief([], safety=("a2",), not_tried=[{"answer": "a2", "why": "the Architect's own reason", **({"kind": kind} if kind else {})}])
    (tmp_path / work_plan.PLAN_JSON_RELPATH).parent.mkdir(parents=True)
    (tmp_path / work_plan.PLAN_JSON_RELPATH).write_text(plan.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(qa_brief, "load_qa_brief", lambda _qa: brief)
    monkeypatch.setattr(qa_brief, "load_testing_manifest", lambda _qa: [{"id": "t"}])
    monkeypatch.setattr(page_findings, "load", lambda _qa: None)
    left = quality_report.untried(plan, brief, quality_report._tests(receipt, []), receipt)
    (entry,) = [one for one in left if one["id"] == "a2"]
    assert (entry["kind"], entry["safety"], entry["guards"]) == (kind or "", blocks, True)
    # No route and no room: the inspector tries it on the running product. What the plan contradicts, or no word, stays with the stories.
    assert ("a2" in [one["id"] for one in quality_report.left_by_stories(tmp_path, tmp_path, receipt)]) is to_inspector
    report = {"untried": left, "safety_named": True, "rules": len(left)}
    assert ("a2" in [one["id"] for one in pilot_label.safety_untried(report)]) is blocks
    # What he said does not apply keeps nothing back, and the label names it all the same.
    told = pilot_label.said_not_to_apply(report)
    assert told == ([pilot_label.kernel()["safety"]["said_not_to_apply"].format(rules=entry["line"])] if kind == "does_not_apply" else [])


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
@pytest.mark.parametrize("in_turn", [True, False])
def test_a_story_whose_calls_were_taken_in_turn_keeps_all_it_showed_but_the_same_moment(name, in_turn):
    stories = _stories(name)
    stories[0] = stories[0].model_copy(update={"tries": ["a1", "a2", "a3"]})
    said = (qa_story.IN_TURN + "POST /x: of 2 calls sent at once no two were inside the product together" if in_turn
            else "not run: POST /x, which must come first, answered 500")
    note = ProbeResult(item_id=f"t.py::{qa_story.test_name(stories[0].id)}", ran=False, observation="", unmet=[said])
    receipt = TesterReceipt(build_id=BUILD, fingerprint="f", status="PASS", results=[ProbeResult(item_id="t", ran=True, observation="")], notes=[note])
    told = {one["id"]: one["why"] for one in _left(name, receipt, stories)}
    assert list(work_plan.same_moment_answers(_plan(name))) == ["a2"]
    if in_turn:  # what the story tried one after the other is shown; only the same moment is not
        assert "a1" not in told and "a3" not in told and told["a2"] == quality_report.IN_TURN
    else:
        assert told["a1"] == told["a2"] == told["a3"] == quality_report.NOT_RUN


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("whole", [True, False])
def test_a_door_he_said_no_call_can_try_is_told_with_his_reason(name, whole):
    first, second = _plan(name).records[0].rules.doors[0].routes
    untold = _left(name, _receipt())
    doors = {one["id"]: one["why"] for one in untold if one["id"].startswith("r1 ")}
    assert set(doors) == {f"r1 {first}", f"r1 {second}"} and set(doors.values()) == {quality_report.NO_STORY}
    left = _left(name, _receipt(), not_tried=[{"answer": f"[r1 {first}]" if whole else "r1", "why": "it does not\n apply here"}])
    told = {one["id"]: one["why"] for one in left}
    assert told[f"r1 {first}"] == "it does not apply here"
    assert told[f"r1 {second}"] == (quality_report.NO_STORY if whole else "it does not apply here")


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
    assert approve and f"r1 {key}" in held  # a story that uses this door for something else has not tried its rule
    stories = [story.model_copy(update={"tries": [*story.tries, "r1"]}) for story in _stories(name)]
    held = {one["id"] for one in _left(name, _receipt(), stories=stories)}
    not_run = {one["id"]: one["why"] for one in _left(name, _receipt(("approved_then_corrected", False)), stories=stories)}
    assert f"r1 {key}" not in held and not_run[f"r1 {key}"] == quality_report.NOT_RUN


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("came", ["held", "not_run", "failed"])
def test_what_was_sent_at_once_and_not_shown_to_be_kept_stands_among_the_safety_rules(name, came):
    receipt, twice = _receipt(), f"{qa_story.TWICE_LEAD}post_{WORDS[name][0]}s"
    left = quality_report.untried(_plan(name), _Brief(_stories(name)), {**quality_report._tests(receipt, [qa_story.test_name(s.id) for s in _stories(name)]),
                                  twice: came}, receipt)
    said = [one for one in left if one["id"] == quality_report.SENT_AT_ONCE]
    assert len(said) == (0 if came == "held" else 1) and all(one["safety"] and f"post_{WORDS[name][0]}s" in one["line"] for one in said)


def _inspected(key, status):
    """One inspection that tried ``key`` on the running product, as ``status``."""
    item = {"key": key, "status": status, "seen": "tried", "steps": [] if status == "could_not_try" else [{"do": "start"}]}
    if status == "fault":
        item.update(expected="refused", reason="user_words", replayed=True)
    return qa_receipts.InspectionReceipt(build_id=BUILD, fingerprint="f", status="FAIL" if status == "fault" else "PASS", items=[item])


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("status, shown", [("held", True), ("could_not_try", False), ("fault", False)])
def test_what_an_inspector_held_on_the_running_product_is_shown(name, status, shown):
    receipt = _receipt(("sent_twice", False))
    came = quality_report._tests(receipt, [qa_story.test_name(s.id) for s in _stories(name)])
    before = {one["id"] for one in quality_report.untried(_plan(name), _Brief(_stories(name)), came, receipt)}
    after = {one["id"] for one in quality_report.untried(_plan(name), _Brief(_stories(name)), came, receipt,
                                                         inspections=[_inspected(quality_report.plan_key("a1"), status)])}
    assert "a1" in before and ("a1" in after) is not shown and before - {"a1"} == after - {"a1"}


@pytest.mark.parametrize("says", ["the field 'Bed' was lost", "a person reads the id 'o7f3a9c2'"])
def test_a_finding_nobody_judged_is_told_with_its_words(says):
    page = {"check": page_findings.IDS, "where": "Step 3", "says": says, "about": "x"}
    for name in DESKS:
        receipt = _receipt()
        came = quality_report._tests(receipt, [qa_story.test_name(s.id) for s in _stories(name)])
        left = quality_report.untried(_plan(name), _Brief(_stories(name)), came, receipt, {"found": [page, {**page, "says": "3", "may_be_chance": True}]})
        assert [one["line"] for one in left if one["why"] == quality_report.NOBODY_JUDGED] == [says]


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
    # The Architect said that none of the plan's answers guards people ("safety": []): that is named.
    assert [one["whose"] for one in said["faults"]] == ["story"] and said["pages"] is None and said["safety_named"] is True
    caps = {cap["id"]: cap for cap in said["capabilities"]}
    assert all(cap["read_in_the_code"] == {"met": 1, "not_met": 0} for cap in caps.values())
    # One whose only route must refuse the sample person has no test that shows it works, and the report says so.
    alone = {"sites": "sealing", "shelf": "shredding"}[row["name"]]
    assert sum(caps[alone]["routes"].values()) == 0 and all(cap["routes"]["held"] for name, cap in caps.items() if name != alone)
    assert quality_report.load(qa, "another") is None


@pytest.mark.parametrize("name", ["sites", "shelf"])
@pytest.mark.parametrize("status", ["held", "could_not_try"])
def test_the_report_says_what_the_running_product_showed_and_the_label_is_not_blocked_by_it(tmp_path, monkeypatch, name, status):
    row = {"sites": SITES, "shelf": SHELF}[name]
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    plan = work_plan.parse_plan((root / work_plan.PLAN_JSON_RELPATH).read_bytes())
    record = work_plan.PlannedRecord.model_validate({"record": "it", "states": [{"name": "kept", "end": True}], "rules": second_time(
        doors=[{"rule": "one only", "routes": [plan.routes[1].key()]}])})
    monkeypatch.setattr(work_plan, "parse_plan", lambda _raw: plan.model_copy(update={"records": [record]}))
    brief = qa_brief.load_qa_brief(qa).model_copy(update={"safety": ["a1", "r1"]})
    monkeypatch.setattr(qa_brief, "load_qa_brief", lambda _qa: brief)
    monkeypatch.setattr(qa_receipts, "load_receipts", lambda _qa: (_receipt(), SimpleNamespace(verdicts=[])))
    before = quality_report.made(root, qa, 1, {})
    rule = next(one for one in before["untried"] if one["safety"])
    said = quality_report.made(root, qa, 1, {}, inspections=[_inspected(quality_report.plan_key(rule["id"]), status)])
    held = status == "held"
    assert before["shown_on_the_running_product"] == [] and said["shown_on_the_running_product"] == ([rule["id"]] if held else [])
    assert (rule in said["untried"]) is not held and {**said, "untried": before["untried"], "shown_on_the_running_product": []} == before
    blocked = [one["id"] for one in pilot_label.safety_untried(said)]
    label = pilot_label.label({**_label_record(), "safety_untried": pilot_label.safety_untried(said)}, "pilot")
    assert (rule["id"] in blocked) is not held and (rule["id"] in [one["id"] for one in label["blocked"]]) is not held


def _label_record():
    from tests.factory.flow.test_pilot_label import _record

    return _record(not_proven=[])


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_step_8_gives_the_report_what_its_inspectors_found(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    found = _inspected(quality_report.plan_key("a1"), "held")
    given = []

    def inspector(tester, booted):
        qa_receipts.write_inspection_receipt(qa, found)
        return found

    made = quality_report.made
    monkeypatch.setattr(flow_run.inspection_round, "inspectors", lambda *a, **k: [inspector])
    monkeypatch.setattr(quality_report, "made", lambda *a: given.append(a[4]) or made(*a))
    _step8(root, qa, row, Seat(lambda line: {"whose": "story"}))
    assert [list(one) for one in given] == [[found]] and quality_report.load(qa, BUILD)["shown_on_the_running_product"] == []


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
    reply.pop("safety") if safety is None else reply.update({"safety": safety})
    seat = Scripted([reply, {"stories": [], "not_tried": []}])
    if safety is None:  # a reply that does not say goes back to him
        with pytest.raises(qa_brief.QaRefused, match='"safety" is missing'):
            qa_brief.write_qa_brief(root, qa, seat, build_id=BUILD, reply_returns=0)
        return
    qa_brief.write_qa_brief(root, qa, seat, build_id=BUILD, reply_returns=0)
    system, user = (m["content"] for m in seat.prompts[0])
    assert f"- [r1] it. nobody else sees it Kept on: {made}\n" in user and '"safety" lists the ids' in system
    assert qa_brief.load_qa_brief(qa).safety == safety
    qa_brief.seal_again(root, qa, [])
    assert qa_brief.load_qa_brief(qa).safety == safety


@pytest.mark.parametrize("name", ["sites", "shelf"])
# None: a brief sealed before the safety list was asked for. Nobody said which rules guard people, and the label says so.
@pytest.mark.parametrize("safety, named", [(["a1", "r1"], True), ([], True), (["A1"], False), (["a1", "[r1]"], False), (["two at once"], False), (None, False)])
def test_a_safety_rule_named_by_an_id_that_is_none_is_not_lost(tmp_path, monkeypatch, name, safety, named):
    row = {"sites": SITES, "shelf": SHELF}[name]
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    plan = work_plan.parse_plan((root / work_plan.PLAN_JSON_RELPATH).read_bytes())
    record = work_plan.PlannedRecord.model_validate({"record": "it", "states": [{"name": "kept", "end": True}], "rules": second_time(
        doors=[{"rule": "one only", "routes": [plan.routes[1].key()]}])})
    monkeypatch.setattr(work_plan, "parse_plan", lambda _raw: plan.model_copy(update={"records": [record]}))
    brief = qa_brief.load_qa_brief(qa).model_copy(update={"safety": safety})
    monkeypatch.setattr(qa_brief, "load_qa_brief", lambda _qa: brief)
    monkeypatch.setattr(qa_receipts, "load_receipts", lambda _qa: (_receipt(), SimpleNamespace(verdicts=[])))
    said = quality_report.made(root, qa, 1, {})
    assert said["safety_named"] is named and said["rules"] == 5
    blocked = pilot_label.safety_untried(said)
    assert blocked if safety or not named else not [one for one in blocked if one["id"] != quality_report.SENT_AT_ONCE and not one["id"].startswith("fixed ")]
    assert named or (blocked[0]["id"] == "not_named" and "Must never happen" in blocked[0]["why"])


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

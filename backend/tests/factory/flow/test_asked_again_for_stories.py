"""The Architect is asked again for the answers he said guard people that still have no story."""
import json

import pytest

from app.factory.flow import qa_brief
from tests.factory.flow import audited_products as running
from tests.factory.flow.audited_products import NAMES
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted
from tests.factory.flow.test_stories_of_the_second_time import _root


def _again(reply, story_id, tries):
    return json.loads(json.dumps({**reply["stories"][0], "id": story_id, "tries": tries}))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("count, refused", [(12, False), (13, True)])
def test_twelve_is_the_most_in_one_reply(tmp_path, monkeypatch, name, count, refused):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"] = [_again(reply, f"s{n}", []) for n in range(count)]
    if refused:
        with pytest.raises(qa_brief.QaError, match="13 stories in one reply; at most 12"):
            qa_brief.check_qa_reply(reply, qa_brief.coverage_targets(qa_brief.architect_order.load_order(root), "prototype"), plan=qa_brief.work_plan.parse_plan((root / qa_brief.work_plan.PLAN_JSON_RELPATH).read_bytes()))
    else:
        qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
        assert len(qa_brief.load_qa_brief(qa).stories) == 12


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("count, kept", [(13, 12), (15, 12)])
def test_of_a_reply_with_too_many_the_first_twelve_are_kept(tmp_path, monkeypatch, name, count, kept):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"] = [_again(reply, f"s{n}", []) for n in range(count)]
    seat = Scripted([reply, reply])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert [story.id for story in qa_brief.load_qa_brief(qa).stories] == [f"s{n}" for n in range(kept)]
    assert f"{count} stories in one reply; at most 12" in seat.prompts[1][-1]["content"]


@pytest.mark.parametrize("name", NAMES)
def test_two_replies_make_one_brief(tmp_path, monkeypatch, name):
    root, qa, reply, answers = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["safety"] = ["a1", "a2", "a3"]
    reply["not_tried"] = [{"answer": "a2", "why": "no room", "kind": "no_room"}]
    more = {"stories": [_again(reply, "second", ["a2"])], "not_tried": [{"answer": "a3", "why": "it does not apply to this product"}]}
    seat = Scripted([reply, more])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    brief = qa_brief.load_qa_brief(qa)
    assert [s.id for s in brief.stories] == ["tried_twice", "second"] and len(seat.prompts) == 2
    asked = seat.prompts[1][-1]["content"]
    assert f"- [a2] {answers['a2']}" in asked and f"- [a3] {answers['a3']}" in asked and "[a1]" not in asked and "[a4]" not in asked
    assert brief.answers_untried == [f"{answers['a3']} Not tried: it does not apply to this product",
                                     *(f"{answers[k]} Not tried: no reason was given" for k in answers if k not in ("a1", "a2", "a3"))]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("safety, calls", [(["a1"], 1), (None, 1), ([], 1), (["a1", "a2"], 2)])
def test_he_is_asked_again_only_for_what_he_said_guards_people(tmp_path, monkeypatch, name, safety, calls):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    if safety is not None:
        reply["safety"] = safety
    seat = Scripted([reply, {"stories": [], "not_tried": []}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    assert len(seat.prompts) == calls


@pytest.mark.parametrize("name", NAMES)
def test_the_asking_goes_on_and_ends(tmp_path, monkeypatch, name):
    root, qa, reply, answers = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["safety"] = ["a1", "a2", "a3", "a4"]
    replies = [reply, {"stories": [_again(reply, "second", ["a2"])]}, {"not_tried": [{"answer": "a3", "why": "no route of the plan can do it"}]},
               {"stories": [_again(reply, "never_asked", ["a4"])]}]
    seat = Scripted(replies)
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    brief = qa_brief.load_qa_brief(qa)
    # three were left, so at most two further replies: the fourth scripted reply is never asked for
    assert len(seat.prompts) == 3 and [s.id for s in brief.stories] == ["tried_twice", "second"]
    assert "[a2]" not in seat.prompts[2][-1]["content"] and "[a3]" in seat.prompts[2][-1]["content"]
    assert f"{answers['a3']} Not tried: no route of the plan can do it" in brief.answers_untried


@pytest.mark.parametrize("name", NAMES)
def test_a_further_story_that_cannot_be_run_falls_away(tmp_path, monkeypatch, name):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["safety"] = ["a1", "a2", "a3"]
    broken = _again(reply, "broken", ["a3"])
    broken["steps"][0]["call"] = "POST /nowhere"
    seat = Scripted([reply, {"stories": [_again(reply, "second", ["a2"]), broken]}, {"stories": [], "not_tried": []}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    assert [s.id for s in qa_brief.load_qa_brief(qa).stories] == ["tried_twice", "second"]


@pytest.mark.parametrize("name", NAMES)
def test_a_door_is_asked_for_by_its_rule_and_route(tmp_path, monkeypatch, name):
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    rules = second_time() | {"doors": [{"rule": "nobody else sees it", "routes": [made], "page_actions": []}]}
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, rules)
    reply["safety"] = ["r1"]
    seat = Scripted([reply, {"stories": [_again(reply, "door", ["r1"])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    assert f"- [r1 {made}] it. nobody else sees it Kept on: {made}" in seat.prompts[1][-1]["content"]
    assert qa_brief.load_qa_brief(qa).doors_untried == [] and len(seat.prompts) == 2


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("fault, said", [
    ("no JSON here", "Your reply could not be read: "),
    ({"steps": []}, "Your reply was returned: "),
    ({"covers": [{"level_item": 999}]}, "story second: covers what is not a target"),
    ({"steps": [{"name": "one", "call": "POST /nowhere"}, {"name": "two", "call": "POST /nowhere", "outcome": "refused"}]}, "calls 'POST /nowhere', which is not a route of the plan"),
])
def test_a_further_reply_that_is_wrong_goes_back_once_and_a_right_one_does_not(tmp_path, monkeypatch, name, fault, said):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["safety"] = ["a1", "a2"]
    right = _again(reply, "second", ["a2"])
    wrong = fault if isinstance(fault, str) else {"stories": [{**right, **fault}]}
    seat = Scripted([reply, wrong, {"stories": [right]}, {"stories": []}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=2)
    assert said in seat.prompts[2][-1]["content"] and len(seat.prompts) == 3
    assert [story.id for story in qa_brief.load_qa_brief(qa).stories] == ["tried_twice", "second"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("count, kept", [(12, 12), (14, 12)])
def test_of_a_further_reply_twelve_are_taken_too(tmp_path, monkeypatch, name, count, kept):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["safety"] = ["a1"]
    seat = Scripted([reply, {"stories": [_again(reply, f"s{n}", ["a1"]) for n in range(count)]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    assert [story.id for story in qa_brief.load_qa_brief(qa).stories] == ["tried_twice", *(f"s{n}" for n in range(kept))]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("named", ["r1", "r1 {made}", "[r1 {made}]", " [r1   {made}] ", "- [r1 {made}] it. nobody else sees it Kept on: {made}", "\t[r1 {made}]."])
def test_a_door_he_says_no_call_can_try_is_asked_for_once(tmp_path, monkeypatch, name, named):
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    rules = second_time() | {"doors": [{"rule": "nobody else sees it", "routes": [made], "page_actions": []}]}
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, rules)
    reply["safety"] = ["r1"]
    cannot = {"not_tried": [{"answer": named.format(made=made), "why": "it does not apply to this product"}]}
    seat = Scripted([reply, cannot, {"stories": [_again(reply, "never_asked", ["r1"])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    brief = qa_brief.load_qa_brief(qa)
    assert len(seat.prompts) == 2 and [s.id for s in brief.stories] == ["tried_twice"]
    assert [(one.answer, one.why) for one in brief.not_tried] == [("r1" if named == "r1" else f"r1 {made}", "it does not apply to this product")]


@pytest.mark.parametrize("name", NAMES)
def test_of_a_rule_with_two_doors_the_one_he_did_not_name_is_asked_for_again(tmp_path, monkeypatch, name):
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    other = next(route.key() for route in running.PRODUCTS[name].plan().routes if route.key() != made)
    rules = second_time() | {"doors": [{"rule": "nobody else sees it", "routes": [made, other], "page_actions": []}]}
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, rules)
    reply["safety"] = ["r1"]
    seat = Scripted([reply, {"not_tried": [{"answer": f"[r1 {other}]", "why": "no route of the plan can do it"}]}, {"stories": [_again(reply, "door", ["r1"])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    asked = seat.prompts[2][-1]["content"]
    assert len(seat.prompts) == 3 and f"- [r1 {made}]" in asked and f"- [r1 {other}]" not in asked
    assert [s.id for s in qa_brief.load_qa_brief(qa).stories] == ["tried_twice", "door"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("named", ["- [r1 {other}] it. nobody else sees it Kept on: {other}", "[r1] {other}", "[r1 {other}].",
                                   "[r1] it. nobody else sees it Kept on: {other}", "[r1]: {other}", "[r1] - {other}.", "[r1] ({other})"])
def test_a_door_copied_as_it_was_shown_settles_that_door_and_no_other(tmp_path, monkeypatch, name, named):
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    other = next(route.key() for route in running.PRODUCTS[name].plan().routes if route.key() != made)
    rules = second_time() | {"doors": [{"rule": "nobody else sees it", "routes": [made, other], "page_actions": []}]}
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, rules)
    reply["safety"] = ["r1"]
    cannot = {"not_tried": [{"answer": named.format(other=other), "why": "no route of the plan can do it"}]}
    seat = Scripted([reply, cannot, {"stories": [_again(reply, "door", ["r1"])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    asked = seat.prompts[2][-1]["content"]
    assert len(seat.prompts) == 3 and f"- [r1 {made}]" in asked and f"- [r1 {other}]" not in asked
    assert [(one.answer, one.why) for one in qa_brief.load_qa_brief(qa).not_tried] == [(f"r1 {other}", "no route of the plan can do it")]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("named", ["[r1] the second of the two", "[r1] {other} or {made}", "- [r1] it. nobody else sees it Kept on: {made}, {other}"])
def test_where_he_names_no_one_door_both_are_asked_for_again(tmp_path, monkeypatch, name, named):
    made = {"sites": "POST /sites", "shelf": "POST /papers"}[name]
    other = next(route.key() for route in running.PRODUCTS[name].plan().routes if route.key() != made)
    rules = second_time() | {"doors": [{"rule": "nobody else sees it", "routes": [made, other], "page_actions": []}]}
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, rules)
    reply["safety"] = ["r1"]
    cannot = {"not_tried": [{"answer": named.format(made=made, other=other), "why": "no route of the plan can do it"}]}
    seat = Scripted([reply, cannot, {"stories": [_again(reply, "door", ["r1"])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    asked = seat.prompts[2][-1]["content"]
    assert f"- [r1 {made}]" in asked and f"- [r1 {other}]" in asked


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("named", ["[a2]", " a2 ", "[ a2 ]"])
def test_an_answer_named_as_it_was_shown_keeps_its_reason(tmp_path, monkeypatch, name, named):
    root, qa, reply, answers = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["not_tried"] = [{"answer": named, "why": "one desk does it", "kind": "does_not_apply"}]
    qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
    assert f"{answers['a2']} Not tried: one desk does it" in qa_brief.load_qa_brief(qa).answers_untried


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("named", ["[]", "[ ]"])
def test_a_name_of_brackets_alone_is_kept_and_the_brief_is_still_read(tmp_path, monkeypatch, name, named):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["not_tried"] = [{"answer": named, "why": "one desk does it", "kind": "does_not_apply"}]
    qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
    assert [one.answer for one in qa_brief.load_qa_brief(qa).not_tried] == [named]


@pytest.mark.parametrize("name", NAMES)
def test_a_further_story_under_an_id_already_given_goes_back(tmp_path, monkeypatch, name):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["safety"] = ["a1", "a2"]
    seat = Scripted([reply, {"stories": [_again(reply, "tried_twice", ["a2"])]}, {"stories": [_again(reply, "second", ["a2"])]}])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert "story tried_twice: the id is used twice" in seat.prompts[2][-1]["content"]
    assert [s.id for s in qa_brief.load_qa_brief(qa).stories] == ["tried_twice", "second"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("kind, why", [("does_not_apply", "it does not apply to this product"), ("no_route", "no route of the plan can do it")])
def test_asked_again_a_reason_without_its_one_word_goes_back_and_the_word_is_kept(tmp_path, monkeypatch, name, kind, why):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"][0]["tries"] = ["a1"]
    reply["safety"] = ["a1", "a2"]
    bad = {"stories": [], "not_tried": [{"answer": "a2", "why": why}]}
    good = {"stories": [], "not_tried": [{"answer": "a2", "why": why, "kind": kind}]}
    seat = Scripted([reply, bad, good])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert "not_tried 'a2': \"kind\" says in one word why no story can try it" in seat.prompts[2][-1]["content"] and len(seat.prompts) == 3
    assert [(entry.answer, entry.kind) for entry in qa_brief.load_qa_brief(qa).not_tried] == [("a2", kind)]

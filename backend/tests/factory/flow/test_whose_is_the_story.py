"""A story that did not hold and a page finding hold a build only when the Architect says the
product is at fault and quotes the rule it breaks (``fault_sorting``). Two products go through
step 8: building sites, and a shelf of papers. Where the chain itself is tried they really run;
elsewhere each test's report is given (``_reported``), and all that reads it is the real thing.
"""

from __future__ import annotations

import json

import pytest

from app.factory.flow import fault_sorting, flow_run, page_findings, plan_review, qa_brief, qa_receipts, qa_round, qa_tester, red_sorting, story_again, work_plan
from app.factory.flow.architect_order import load_order
from app.factory.flow.build_receipt import RECEIPT_RELPATH
from app.factory.flow.llm import CallStopped, NoJsonObject
from app.factory.flow.qa_receipts import JudgedFault, ProbeResult, TesterReceipt
from app.factory.flow_status_facts import qa_findings
from tests.factory.flow.audited_products import BUILD
from tests.factory.flow.test_whose_is_the_red import SHELF, SITES, Architect, _call, _sample, _step8, _world

#: A thing the pages showed, of each product.
FOUND = {"sites": {"check": page_findings.AGAIN, "where": "Step 4", "says": "The visit is decided again. No button says Decide.", "about": "a3"},
         "shelf": {"check": page_findings.RELOAD, "where": "Step 9", "says": "the field 'Shelf' held 'B'; now it holds ''", "about": "Shelf"}}
ON_THE_PAGES = "Seen on the pages"


class Seat:
    """The Architect: asked of the routes he answers as ``routes`` does; of the stories and the
    pages with ``say(number, line)`` or with the next of ``first``."""

    def __init__(self, say, *, routes=None, first=(), again=None):
        self.say, self.routes, self.first, self.asked, self.order = say, routes or Architect({}), list(first), [], []
        #: Asked to write stories again he writes none, or what ``again`` gives for each asking in turn.
        self.again, self.written = list(again or []), []

    def __call__(self, messages):
        if messages[0]["content"] == story_again._TEACHING:
            self.order.append("again")
            self.written.append(messages)
            said = self.again.pop(0) if self.again else {"stories": [], "not_tried": []}
            if isinstance(said, BaseException):
                raise said
            return said
        mine = messages[0]["content"] == fault_sorting._TEACHING
        self.order.append("stories" if mine else "routes")
        if not mine:
            return self.routes(messages)
        self.asked.append(messages)
        if self.first:
            said = self.first.pop(0)
            if isinstance(said, BaseException):
                raise said
            return said
        told = messages[1]["content"].split("WHAT CAME OUT OTHERWISE THAN WAS EXPECTED:\n")[1]
        lines = [line for line in told.splitlines() if line[:1].isdigit()]
        return {"judged": [{"number": n, "why": "because", **self.say(line)} for n, line in enumerate(lines, 1)]}


def _story_fails(tmp_path, monkeypatch, row, **more):
    return _world(tmp_path, monkeypatch, row, **{"rule": False, "fault": False, **more}, told={"field": row["field"], "equals": row["never"]})


def _reported(monkeypatch, row):
    """Every generated test has passed but the story, which called and saw this."""
    def run(argv, *, env, **_more):
        name = argv[3].rsplit("::", 1)[-1]
        fails = name.startswith("test_story_")
        said = {"outcome": "failed", "longrepr": f"step 'two' of {row['name']} is not so", "calls": [_call(row["fault_call"], 200, as_planned=False)] * 2}
        report = {"id": argv[3], "outcome": "passed", "longrepr": "", "calls": [], **(said if fails else {})}
        with open(env[qa_tester.REPORT_ENV], "w", encoding="utf-8") as out:
            json.dump({"results": [report], "collect_errors": []}, out)
    monkeypatch.setattr(qa_tester, "run_product", run)


def _line(root, source):
    order = load_order(root)
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    lines = fault_sorting.rules(plan, order)[source]
    return max((line for line in lines if fault_sorting.is_rule(line, lines)), key=len).removeprefix("- ")


def _product(words, source="plan"):
    return {"whose": "product", "rule": {"from": source, "words": words}}


def _next_round(root, qa, record, number):
    """The Writer came back with the product as it was."""
    entry = {"step": 7, "status": "BUILT", "files": [{"file": "f", "sha256": "0" * 64}]}
    flow_run.write_flow_run(root, {**record, "steps": [*record["steps"], entry]})
    receipt = json.loads((root / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    (root / RECEIPT_RELPATH).write_text(json.dumps({**receipt, "round": number}), encoding="utf-8")


@pytest.mark.parametrize("name", ["test_story_paid_twice", "test_story_bed_taken"])
def test_a_receipt_with_such_a_fault_or_a_failed_test_cannot_say_pass(name):
    """``TesterReceipt._status_follows_results``: the status is what the results and the faults make it."""
    held = JudgedFault(kind="story", key="k", name=name, said="s", whose="product", rule_from="plan", rule="r", why="w")
    receipt = TesterReceipt(build_id=BUILD, fingerprint="f", status="PASS", results=[ProbeResult(item_id="t", ran=True, observation="")])
    failed = receipt.judged_with([held])
    assert failed.status == "FAIL" and name in failed.reason
    with pytest.raises(ValueError):
        TesterReceipt.model_validate({**failed.model_dump(by_alias=True), "status": "PASS"})
    unmet = ProbeResult(item_id=name, ran=True, observation="", unmet=["not so"])
    with pytest.raises(ValueError):
        TesterReceipt.model_validate({**receipt.model_dump(by_alias=True), "results": [unmet.model_dump()]})


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("source", ["plan", "level"])
def test_a_story_that_breaks_a_written_rule_sends_the_build_back_and_then_holds_it(tmp_path, monkeypatch, row, source):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    if source == "level":
        _reported(monkeypatch, row)
    rule = _line(root, source)
    seat = Seat(lambda line: _product(rule, source))
    record, outcome = _step8(root, qa, row, seat)
    (one,) = outcome.tester.judged
    assert (outcome.status, outcome.tester.status, one.holds(), one.rule_from) == ("RETRY", "FAIL", True, source)
    (told,) = [line for line in outcome.feedback if line.startswith(qa_round.MET_LEAD)]
    assert rule in told and one.said in told and not any(line.startswith(qa_round.NOTE_LEAD) for line in outcome.feedback)
    # What he was given: the story's steps, each call with its answer, and the lines he may quote.
    asked = seat.asked[0][1]["content"]
    assert "test_story_tried_twice" in asked and '"same_as"' not in asked and row["fault_call"] in asked and '"status": 200' in asked and rule in asked
    # The Writer is told the same after a restart, from the receipt that was kept.
    assert flow_run.retry_outcome(root, qa).feedback == outcome.feedback
    # The product comes back as it was: the same failure is not asked again, and the last round holds the build and lists it.
    _next_round(root, qa, record, 2)
    _record, last = _step8(root, qa, row, seat)
    assert last.status == "HOLD" and len(seat.asked) == 1 and any(rule in reason for reason in last.reasons)
    assert any(rule in found["text"] for found in qa_findings(last.tester, last.grader)["rows"])


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("said", [{"whose": "plan"}, {"whose": "story"}, {"whose": "factory"}, _product("", "none")], ids=["plan", "story", "factory", "silence"])
def test_what_breaks_no_written_rule_of_the_product_holds_nothing(tmp_path, monkeypatch, row, said):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    _record, outcome = _step8(root, qa, row, Seat(lambda line: said))
    (one,) = outcome.tester.judged
    assert (outcome.status, one.whose, one.rule_from, one.holds()) == ("PASS", said["whose"], "none", False)
    assert qa_receipts.load_receipts(qa)[0].judged == [one] and len(outcome.tester.notes) == 1
    # With a build that goes back for something else only the plan's silence goes along, as a note.
    grader = outcome.grader.model_copy(update={"level_breaches": ["something else"], "status": "FAIL"})
    order = load_order(root)
    back = qa_round.decide_round(
        1, outcome.tester, grader, qa_brief.load_testing_manifest(qa), qa_brief.load_grading_list(qa), booted=True,
        targets={t.key: t.text for t in qa_brief.coverage_targets(order, order.level)}, max_rounds=2)
    assert sum(line.startswith(qa_round.NOTE_LEAD) for line in back.feedback) == (1 if said["whose"] == "product" else 0)
    assert not any(line.startswith(qa_round.MET_LEAD) for line in back.feedback)


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("second_is_right", [True, False])
def test_a_rule_that_stands_nowhere_goes_back_once_and_holds_nothing(tmp_path, monkeypatch, row, second_is_right):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    right, wrong = _line(root, "plan"), "a rule that nobody wrote"
    made_up = {"judged": [{"number": 1, "why": "because", **_product(wrong)}]}
    seat = Seat(lambda line: _product(right), first=[made_up] if second_is_right else [made_up, made_up])
    _record, outcome = _step8(root, qa, row, seat)
    assert len(seat.asked) == 2 and "not the exact words of a line of the plan" in seat.asked[1][-1]["content"]
    (one,) = outcome.tester.judged
    assert (outcome.status, one.holds()) == (("RETRY", True) if second_is_right else ("PASS", False))
    assert (fault_sorting.NOT_THERE in one.why) is not second_is_right


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("first, told", [
    ("no JSON", ""), (NoJsonObject("the reply holds no JSON object"), "the reply holds no JSON object"),
    ({"judged": [{"number": 1, "whose": "nobody", "why": "w"}]}, "not in the form"), ({"judged": []}, "judged 0 times"),
    ({"judged": [{"number": n, "whose": "plan", "why": "w"} for n in (1, 7)]}, "no number 7"),
])
def test_a_reply_out_of_form_is_returned_once(tmp_path, monkeypatch, row, first, told):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    seat = Seat(lambda line: {"whose": "story"}, first=[first])
    _record, outcome = _step8(root, qa, row, seat)
    assert len(seat.asked) == 2 and told in seat.asked[1][-1]["content"] and [one.whose for one in outcome.tester.judged] == ["story"]


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("wrong", [[RuntimeError("gone")], [NoJsonObject("none"), NoJsonObject("none")]])
def test_when_he_cannot_be_asked_nothing_is_held_for_it(tmp_path, monkeypatch, row, wrong):
    """No answer, or none that can be read though he was asked again: nothing is held for it."""
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    _record, outcome = _step8(root, qa, row, Seat(None, first=wrong))
    assert outcome.status == "PASS" and outcome.tester.judged == [] and len(outcome.tester.notes) == 1


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_the_owners_stop_is_heard(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    with pytest.raises(CallStopped):
        _step8(root, qa, row, Seat(None, first=[CallStopped("stopped")]))
    assert len(flow_run.load_flow_run(root)["steps"]) == 6


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_the_stories_are_judged_on_the_run_after_a_bad_sample_was_put_right(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row, rule=True)
    seat = Seat(lambda line: {"whose": "story"}, routes=Architect(_sample(row)))
    _record, outcome = _step8(root, qa, row, seat)
    assert seat.order == ["routes", "stories", "again"] and outcome.status == "PASS" and len(outcome.tester.judged) == 1


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_page_finding_holds_by_the_same_rule_and_one_of_a_later_round_is_asked_then(tmp_path, monkeypatch, row):
    root, qa = _story_fails(tmp_path, monkeypatch, row)
    _reported(monkeypatch, row)
    rule, found = _line(root, "level"), FOUND[row["name"]]
    chance = {"check": page_findings.IDS, "where": "Step 1", "says": "a person reads '3', the id", "about": "id", "may_be_chance": True}

    def pages(*those):
        (qa / page_findings.NAME).write_text(json.dumps({"found": list(those)}), encoding="utf-8")

    pages(chance)
    seat = Seat(lambda line: _product(rule, "level"))
    record, first = _step8(root, qa, row, seat)
    assert first.status == "RETRY" and [one.kind for one in first.tester.judged] == ["story"] and ON_THE_PAGES not in seat.asked[0][1]["content"].split("OTHERWISE THAN")[1]
    pages(chance, found, {**found, "where": "Step 12"})
    _next_round(root, qa, record, 2)
    _record, last = _step8(root, qa, row, seat)
    asked = seat.asked[1][1]["content"].split("OTHERWISE THAN WAS EXPECTED:\n")[1]
    assert len(seat.asked) == 2 and asked.count(ON_THE_PAGES) == 1 and "A story:" not in asked and found["says"] in asked
    assert last.status == "HOLD" and [(one.kind, one.holds()) for one in last.tester.judged] == [("story", True), ("page", True)]
    assert sum(found["says"] in reason for reason in last.reasons) == 1


@pytest.mark.parametrize("route, field", [("POST /sites", "opened"), ("GET /papers", "filed_at")])
def test_a_story_that_shows_nothing_of_the_product_is_not_asked_about(route, field):
    def story(name, *calls, ran=True):
        return ProbeResult(item_id=f"t.py::test_story_{name}", ran=ran, observation="", unmet=["not so"], calls=list(calls))

    call = _call(route, 200, as_planned=False)
    notes = [story("late", ran=False), story("clock", {**call, "nearer_to_real": [field]}, call), story("moved", {**call, "nearer_to_real": []}), story("plain", call)]
    receipt = TesterReceipt(build_id=BUILD, fingerprint="f", status="PASS", results=[ProbeResult(item_id="t", ran=True, observation="")], notes=notes)
    # One whose product took a time from another clock is his to judge: he is given the fields it was seen in.
    asked = fault_sorting.seen(receipt, None)
    assert [one.name for one in asked] == ["test_story_clock", "test_story_moved", "test_story_plain"]
    assert f'"nearer_to_real": ["{field}"]' in "\n".join(fault_sorting._shown(1, asked[0], {}))


@pytest.mark.parametrize("rule_from, rule", [("plan", ""), ("none", "a line"), ("level", "")])
def test_a_judgment_is_a_rule_with_its_words_or_neither(rule_from, rule):
    with pytest.raises(ValueError):
        JudgedFault(kind="story", key="k", name="n", said="s", whose="product", rule_from=rule_from, rule=rule, why="w")


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_route_that_fails_first_in_the_second_round_is_judged_then_and_an_old_one_is_not(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row, rule=False)  # the product's own fault, and no bad sample yet
    seat = Architect({})
    record, first = _step8(root, qa, row, seat)
    assert first.status == "RETRY" and len(seat.asked) == 1
    text = (root / row["file"]).read_text(encoding="utf-8")
    for old, new in row["rule"]:  # the Writer now keeps a rule that the plan's sample breaks
        text = text.replace(old, new)
    (root / row["file"]).write_text(text, encoding="utf-8")
    _next_round(root, qa, record, 2)
    again = Architect(_sample(row))
    _record, last = _step8(root, qa, row, again)
    (asked,) = again.asked
    told = asked[1]["content"].split("WHAT DID NOT COME OUT AS THE PLAN SAYS:\n")[1]
    assert f". {row['route']}\n" in told and f". {row['fault_call']}\n" not in told
    assert last.status == "HOLD" and all(row["words"] not in reason for reason in last.reasons)
    assert red_sorting.load(qa, BUILD, 2).ours() and not red_sorting.load(qa, BUILD).ours()


@pytest.mark.parametrize("held, said", [
    ({"a pour": {"approved": True, "rules": ["one on a day", ["it falls when corrected"]], "limit": 3}}, ["one on a day", "it falls when corrected"]),
    ([{"dose": "a nurse gives it", "mg": 2.5, "note": None}, 7, "", "twice a day"], ["a nurse gives it", "", "twice a day"]),
    ({"nothing": {}}, []),
])
def test_only_the_words_of_the_plan_can_be_quoted_never_its_figures(held, said):
    assert list(fault_sorting._strings(held)) == said


def _notes(*told):
    """A receipt whose results held, with a story for each name and what it saw at its last call."""
    call = _call("POST /things", 200, as_planned=False)
    return TesterReceipt(
        build_id=BUILD, fingerprint="f", status="PASS", results=[ProbeResult(item_id="t", ran=True, observation="")],
        notes=[ProbeResult(item_id=f"t.py::test_story_{name}", ran=True, observation="", unmet=[said], calls=[call]) for name, said in told])


@pytest.fixture(params=[SITES, SHELF], ids=["sites", "shelf"])
def judged_alone(request, tmp_path, monkeypatch):
    """``fault_sorting.judge`` on a built product, with the receipt and the seat that a test gives it."""
    root, qa = _story_fails(tmp_path, monkeypatch, request.param)

    def judge(receipt, seat, before=()):
        return fault_sorting.judge(root, qa, receipt, llm=seat, before=before).judged
    return judge, _line(root, "plan"), qa


@pytest.mark.parametrize("first, then", [("story", "product"), ("product", "story")])
def test_the_same_story_that_fails_for_something_else_is_asked_about_again(judged_alone, first, then):
    judge, rule, _qa = judged_alone
    says = {"product": _product(rule), "story": {"whose": "story"}}
    before = judge(_notes(("one", "the label is not as expected")), Seat(lambda line: says[first]))
    seat = Seat(lambda line: says[then])
    assert [one.whose for one in judge(_notes(("one", "the label is not as expected")), seat, before)] == [first] and seat.asked == []
    (now,) = judge(_notes(("one", "what was paid is gone")), seat, before)
    assert (now.whose, now.said, len(seat.asked)) == (then, "what was paid is gone", 1)
    # When he cannot be asked, what stood there stands: a fault that was proven is not let go.
    (kept,) = judge(_notes(("one", "what was paid is gone")), Seat(None, first=[RuntimeError("gone")]), before)
    assert (kept.whose, kept.holds()) == (first, first == "product")


@pytest.mark.parametrize("second", [RuntimeError("gone"), "no JSON", {"judged": []}, "only the other"])
def test_what_was_sound_in_the_first_reply_is_not_lost_with_the_second(judged_alone, second):
    judge, rule, _qa = judged_alone
    bad = {"number": 2, "why": "w", **_product("a rule that nobody wrote")}
    if second == "only the other":
        second = {"judged": [{**bad, "whose": "plan", "rule": {"from": "none"}}]}
    seat = Seat(None, first=[{"judged": [{"number": 1, "why": "w", **_product(rule)}, bad]}, second])
    one, two = judge(_notes(("one", "gone"), ("two", "odd")), seat)
    assert one.holds() and one.rule == rule and not two.holds() and len(seat.asked) == 2


@pytest.mark.parametrize("scrap", ["e", "id", "text", "the  day"])
def test_a_word_out_of_a_line_is_no_rule(judged_alone, scrap):
    judge, rule, _qa = judged_alone
    assert not fault_sorting.is_rule(scrap, [rule, "text", "the day of it is the day"]) and fault_sorting.is_rule(rule, [rule])
    seat = Seat(lambda line: _product(scrap))
    (one,) = judge(_notes(("one", "gone")), seat)
    assert not one.holds() and len(seat.asked) == 2


@pytest.mark.parametrize("field, one, other", [("Status", "open", "held back"), ("Bed", "4", "none yet")])
def test_two_pages_that_lose_a_field_of_one_name_are_two_and_the_same_thing_twice_is_one(judged_alone, field, one, other):
    judge, _rule, qa = judged_alone
    lost = [{"check": page_findings.RELOAD, "about": field, "where": where, "says": f"the field {field!r} held {held!r}; now it holds ''"}
            for where, held in (("Step 2", one), ("Step 5", other), ("Step 9", one))]
    (qa / page_findings.NAME).write_text(json.dumps({"found": lost}), encoding="utf-8")
    told = judge(_notes(), Seat(lambda line: {"whose": "plan"}))
    assert [(one.name, one.said) for one in told] == [("Step 2, Step 9", lost[0]["says"]), ("Step 5", lost[1]["says"])]


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_sample_of_ours_that_was_corrected_and_is_wrong_again_is_asked_about_in_the_next_round(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row, fault=False)
    bad = {"sites": {"kind": "safety", "note": "again"}, "shelf": {"title": "Dee", "scan": {"filename": "deed.csv", "content": "a,b\n1,2\n"}}}[row["name"]]
    record, first = _step8(root, qa, row, Architect(_sample(row, {"sample": bad})))
    assert first.status == "RETRY"
    _next_round(root, qa, record, 2)
    right = Architect(_sample(row))
    _record, last = _step8(root, qa, row, right)
    assert len(right.asked) == 1 and last.status == "PASS"

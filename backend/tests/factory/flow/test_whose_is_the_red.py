"""The first run of the tests, before a round is judged: a red that is ours is put right by
the Architect, and only what is the product's reaches the Writer.

In a real run a right product was failed by the plan's own sample: the calls before it had
already added what the sample adds, and the plan says that is refused. In another the sealed
secret was too short. No Writer can put either right. Two products that really run through
the Tester: building sites, and a shelf of papers.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from app.factory.flow import build_round, flow_run, plan_audit, plan_review, qa_brief, qa_tester, red_sorting, work_plan, writer_note
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt, SelfTestResult
from app.factory.flow.llm import CallStopped, NoJsonObject
from app.factory.flow.qa_receipts import ProbeResult, TesterReceipt

from tests.factory.flow.audited_products import BUILD, UP_TO_5, product_with_a_plan
from tests.factory.flow.test_flow_run_step6 import _reply
from tests.factory.flow.test_qa_gen import PRODUCTS, _by_key

#: What the product really does (a rule of its records), the route whose sample breaks it with
#: which answer, the sample that is right, and a real fault of the product with its test.
SITES = {
    "name": "sites", "file": "main.py", "route": "POST /sites/{site_id}/visits", "status": 409, "words": "the first safety visit is open already",
    "rule": [('    if b.kind not in ("safety", "progress"):', '    if b.kind == "safety":\n        raise HTTPException(status_code=409, detail="the first safety visit is open already")\n    if b.kind not in ("safety", "progress"):')],
    "right": {"kind": "progress", "note": "gate checked"}, "waits": 1,
    "fault": ('return {"ok": True}', 'return {"ok": "yes"}'), "fault_call": "GET /health", "field": "ok", "never": False, "fault_says": "GET /health reply field 'ok' is not boolean",
}
SHELF = {
    "name": "shelf", "file": "shelf.py", "route": "POST /papers", "status": 422, "words": "a title has six letters or more",
    "rule": [('    pid = "paper-%d"', '    if len(title) < 6:\n        raise HTTPException(status_code=422, detail="a title has six letters or more")\n    pid = "paper-%d"')],
    "right": {"title": "Old deed", "scan": {"filename": "deed.csv", "content": "a,b\n1,2\n"}}, "waits": 3,
    "fault": ('    response.set_cookie("seat", "seat-of-" + name)\n    return {"name": name}', '    response.set_cookie("seat", "seat-of-" + name)\n    return {"name": 7}'),
    "fault_call": "POST /session", "field": "name", "never": "nobody at all", "fault_says": "POST /session reply field 'name' is not text",
}
#: The setting the product signs with, where it reads it, and whether it starts without a good one.
KEYS = {
    "sites": ("SITES_KEY", "main.py", [("def make_user(b: Who):\n", "def make_user(b: Who):\n    import os\n    if len(os.environ.get('SITES_KEY', '')) < 32:\n        raise HTTPException(status_code=500, detail='SITES_KEY needs 32 characters')\n")]),
    "shelf": ("SHELF_KEY", "shelf.py", [("PAPERS = {}\n", "PAPERS = {}\nimport os\nif len(os.environ.get('SHELF_KEY', '')) < 32:\n    raise RuntimeError('SHELF_KEY needs 32 characters')\n")]),
}
GOOD = "a-good-long-secret-of-forty-characters-x"


def _world(tmp_path, monkeypatch, row, *, rule=True, fault=True, key="", value="", told=None):
    product = PRODUCTS[row["name"]]
    edits = [*(row["rule"] if rule else []), *([row["fault"]] if fault else [])]
    plan = product.plan()
    if key:
        edits += KEYS[row["name"]][2]
        plan.files[0].purpose += f", reads {key}, which has 32 characters or more"
    files = dict(product.files)
    for old, new in edits:
        assert files[row["file"]].count(old) == 1, old
        files[row["file"]] = files[row["file"]].replace(old, new)
    monkeypatch.setitem(PRODUCTS, row["name"], dataclasses.replace(product, plan=lambda: plan.model_copy(deep=True), files=files))
    root, qa = product_with_a_plan(tmp_path / "product", row["name"], steps=[*UP_TO_5, (6, "written"), (7, "BUILT")]), tmp_path / "qa"
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    reply = _reply(root)
    reply["stories"] = [{**reply["stories"][0], "steps": [
        {"name": "one", "call": row["fault_call"]},
        {"name": "two", "call": row["fault_call"], "expect": [told or {"field": row["field"], "same_as": {"step": "one", "field": row["field"]}}]}]}]
    reply["settings"] = [{"name": key, "value": value}] if key else []
    qa_brief.write_qa_brief(root, qa, lambda m: {"corrections": []} if m[-1]["content"] == qa_brief._READING else reply, build_id=BUILD, reply_returns=0)
    receipt = BuildReceipt(
        build_id=BUILD, round=1, status="BUILT", level=product.level, work_plan_sha256="a" * 64, build_brief_sha256="c" * 64,
        files_written=[row["file"]], manifest_missing=[], start={"argv": ["x"], "port": 8000, "health": "/health"},
        selftest=SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1))
    (root / RECEIPT_RELPATH).write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")
    return root, qa


def _grader(row):
    """Finds every item met."""
    def judge(messages):
        items = [line[2:].split(":")[0] for line in messages[1]["content"].split("Grading List:\n")[1].splitlines() if line.startswith("- ")]
        return {"verdicts": [{"item_id": i, "verdict": "met", "evidence": "app = FastAPI()", "why": "w"} for i in items]}
    return judge


class Architect:
    """Judges each red by its call: ``ours`` holds what puts a call right, the rest is the product's."""

    def __init__(self, ours, before=()):
        self.ours, self.before, self.asked = ours, list(before), []

    def __call__(self, messages):
        self.asked.append(messages)
        if self.before:
            said = self.before.pop(0)
            if isinstance(said, BaseException):
                raise said
            return said(self, messages) if callable(said) else said
        return self.right(messages)

    def right(self, messages):
        told = messages[1]["content"].split("WHAT DID NOT COME OUT AS THE PLAN SAYS:\n")[1]
        calls = [line.split(". ", 1) for line in told.splitlines() if line[:1].isdigit()]
        return {"judged": [{"number": int(n), "whose": "ours", "why": "ours", **self.ours[call]} if call in self.ours
                           else {"number": int(n), "whose": "product", "why": "its own"} for n, call in calls]}


def _sample(row, values=None, why="what comes before it did this already"):
    values = {"sample": row["right"]} if values is None else values
    return {row["route"]: {"corrections": [{"part": "route", "name": row["route"], "set": values, "why": why, "weight": 1}]}}


def _step8(root, qa, row, architect):
    return flow_run.run_step8(root, qa, llm=_grader(row), evidence_max_bytes=200_000, boot_timeout_s=120, architect=architect)


def _result(test, calls, ran=True, said="it failed"):
    return ProbeResult(item_id=f"t.py::{test}", ran=ran, observation="", unmet=[said], calls=calls)


def _call(route, status, as_planned=True):
    return {"call": route, "address": route, "sent": {}, "status": status, "answered": "", "as_planned": as_planned}


def _sorted(root, qa, row, architect):
    """The sorting alone, on the one red the bad sample makes: whether anything was put right."""
    receipt = TesterReceipt(build_id=BUILD, fingerprint="f", status="FAIL", reason="r", results=[_result("a", [_call(row["route"], row["status"])])])
    return red_sorting.sort_out(root, qa, receipt, llm=architect)


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites-409", "shelf-422"])
def test_one_bad_sample_and_one_real_fault_only_the_real_one_reaches_the_writer(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row)
    before = (root / plan_review.PLAN_JSON_RELPATH).read_text(encoding="utf-8")
    architect = Architect(_sample(row))
    record, outcome = _step8(root, qa, row, architect)
    # He was asked once, of both, with the answer's words and what waited.
    (asked,) = architect.asked
    told = asked[1]["content"]
    assert f". {row['route']}\n" in told and f". {row['fault_call']}\n" in told and row["words"] in told and f'"status": {row["status"]}' in told
    assert f"{row['waits']} more could not be tried" in told or row["waits"] == 0
    # Only the product's own fault is the Writer's.
    assert outcome.status == "RETRY" and any(row["fault_says"] in line for line in outcome.feedback)
    assert not any(row["words"] in line or row["route"] in line for line in outcome.feedback)
    assert all(result.ran for result in outcome.tester.results)
    # Both rounds are still his.
    assert outcome.round == 1 and [e["status"] for e in record["steps"] if e["step"] == 8] == ["RETRY"]
    assert flow_run.rounds_allowed(record["steps"]) == flow_run.MAX_ROUNDS and record["outcome"] == "running"
    # The plan in force is the corrected one, it stands in his note, and the lists are sealed to it.
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    assert _by_key(plan, row["route"]).sample == row["right"] and (root / plan_review.PLAN_JSON_RELPATH).read_text(encoding="utf-8") != before
    note = writer_note.given(qa, BUILD)
    assert red_sorting.HEADING in note and row["route"] in note and "what comes before it did this already" in note
    brief = qa_brief.load_qa_brief(qa)
    assert brief.approved_plan_sha256 == plan_review.require_approved(root).plan_in_force and qa_brief.load_testing_module(qa)
    assert outcome.tester.fingerprint == brief.fingerprint and [s.id for s in brief.stories] == ["tried_twice"]
    retry = flow_run.retry_outcome(root, qa)
    assert retry.feedback == outcome.feedback and build_round.retry_facts(record, retry)


@pytest.mark.parametrize("name, start", [("sites", False), ("shelf", True)])
def test_a_sealed_secret_that_is_too_short_is_put_right_and_the_writer_is_not_called_again(tmp_path, monkeypatch, name, start):
    row = {"sites": SITES, "shelf": SHELF}[name]
    key = KEYS[name][0]
    root, qa = _world(tmp_path, monkeypatch, row, rule=False, fault=False, key=key, value="short-one")
    call = red_sorting.START if start else "POST /users"
    architect = Architect({call: {"settings": [{"name": key, "value": GOOD}]}})
    record, outcome = _step8(root, qa, row, architect)
    told = architect.asked[0][1]["content"]
    reds = told.split("WHAT DID NOT COME OUT AS THE PLAN SAYS:\n")[1]
    assert f"{key} needs 32 characters" in reds and "short-one" in told and reds.startswith(f"1. {call}\n") and "\n2. " not in reds
    assert outcome.status == "PASS" and record["steps"][-1]["status"] == "PASS" and len(architect.asked) == 1
    assert qa_brief.load_start_settings(qa) == {key: GOOD}
    # The setting is sealed: no word of it goes to the Writer, and nothing in the plan changed.
    assert writer_note.given(qa, BUILD) == "" and plan_review.load_review(root).locked_plan_sha256 is None


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_what_he_calls_the_products_all_goes_to_the_writer_from_the_same_run(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row)
    runs, real = [], qa_tester.run_generated_round
    monkeypatch.setattr(qa_tester, "run_generated_round", lambda *a, **k: runs.append(1) or real(*a, **k))
    _record, outcome = _step8(root, qa, row, Architect({}))
    assert len(runs) == 1 and outcome.status == "RETRY"
    assert any(row["words"] in line for line in outcome.feedback) and any(row["fault_says"] in line for line in outcome.feedback)
    assert red_sorting.load(qa, BUILD).ours() is False and red_sorting.load(qa, "another") is None


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_with_no_red_on_a_sample_of_ours_nobody_is_asked(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row)
    nobody = Architect({}, before=[AssertionError("he was asked")])
    receipt = TesterReceipt(build_id=BUILD, fingerprint="f", status="FAIL", reason="r", results=[_result("a", [_call(row["route"], 200, as_planned=False)])])
    assert red_sorting.sort_out(root, qa, receipt, llm=nobody) is False and nobody.asked == [] and red_sorting.load(qa, BUILD) is None


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_story_that_does_not_hold_stays_a_note_and_nobody_is_asked(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row, rule=False, fault=False, told={"field": row["field"], "equals": row["never"]})
    nobody = Architect({})
    _record, outcome = _step8(root, qa, row, nobody)
    assert outcome.status == "PASS" and nobody.asked == [] and red_sorting.load(qa, BUILD) is None
    (note,) = outcome.tester.notes
    assert "test_story_tried_twice" in note.item_id and note.calls[-1]["as_planned"] is False and note.calls[-1]["call"] == row["fault_call"]


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("bad, told", [
    ({"corrections": [], "settings": []}, "gives nothing that puts it right"),
    ({"corrections": [{"part": "route", "name": "GET /nowhere", "set": {"purpose": "x"}, "why": "w", "weight": 1}]}, "the plan has no route GET /nowhere"),
    ({"settings": [{"name": "NOT_THERE", "value": "x"}]}, "the plan names no such setting"),
    ({"whose": "product"}, "corrects what we gave"),
])
def test_what_code_cannot_take_goes_back_once_and_is_then_the_writers(tmp_path, monkeypatch, row, bad, told):
    root, qa = _world(tmp_path, monkeypatch, row, fault=False)
    whole = {**_sample(row)[row["route"]], **bad}
    architect = Architect({row["route"]: whole})
    before = (root / plan_review.PLAN_JSON_RELPATH).read_bytes()
    assert _sorted(root, qa, row, architect) is False
    assert len(architect.asked) == 2 and told in architect.asked[1][-1]["content"]
    assert (root / plan_review.PLAN_JSON_RELPATH).read_bytes() == before
    assert any(told in said for said in red_sorting.load(qa, BUILD).not_taken) and writer_note.given(qa, BUILD) == ""


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("first", [
    NoJsonObject("no object"), {"nothing": "of it"}, {"judged": []},
    lambda seat, m: {"judged": [*seat.right(m)["judged"], {"number": 9, "whose": "product", "why": "w"}]},
], ids=["no object", "no form", "none judged", "a number that is not there"])
def test_a_reply_that_is_put_right_is_taken(tmp_path, monkeypatch, row, first):
    root, qa = _world(tmp_path, monkeypatch, row, fault=False)
    architect = Architect(_sample(row), before=[first])
    assert _sorted(root, qa, row, architect) is True
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    assert _by_key(plan, row["route"]).sample == row["right"] and len(architect.asked) == 2 and red_sorting.load(qa, BUILD).not_taken == []


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("wrong", [[RuntimeError("the line broke")], [NoJsonObject("no"), NoJsonObject("no")]], ids=["no answer", "no object"])
def test_when_he_cannot_be_asked_all_goes_to_the_writer_as_before(tmp_path, monkeypatch, row, wrong):
    root, qa = _world(tmp_path, monkeypatch, row)
    before = (root / plan_review.PLAN_JSON_RELPATH).read_bytes()
    assert _sorted(root, qa, row, Architect(_sample(row), before=wrong)) is False
    assert red_sorting.load(qa, BUILD) is None and (root / plan_review.PLAN_JSON_RELPATH).read_bytes() == before


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_the_owners_stop_is_heard_and_nothing_is_recorded(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row)
    with pytest.raises(CallStopped):
        _step8(root, qa, row, Architect({}, before=[CallStopped("the owner pressed Stop")]))
    assert red_sorting.load(qa, BUILD) is None and len(flow_run.load_flow_run(root)["steps"]) == 6


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_run_cut_off_after_he_answered_does_the_same_again_and_asks_nobody(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row, fault=False)
    seal = qa_brief.seal_again
    monkeypatch.setattr(qa_brief, "seal_again", lambda *a: (_ for _ in ()).throw(OSError("the machine went away")))
    with pytest.raises(OSError):
        _step8(root, qa, row, Architect(_sample(row)))
    monkeypatch.setattr(qa_brief, "seal_again", seal)
    nobody = Architect({}, before=[AssertionError("he was asked again")])
    _record, outcome = _step8(root, qa, row, nobody)
    assert outcome.status == "PASS" and nobody.asked == [] and writer_note.given(qa, BUILD).count(row["route"]) == 1


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_he_is_asked_in_the_first_round_only(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row)
    record = flow_run.load_flow_run(root)
    entries = [*record["steps"], *({"step": s, "status": t, "files": [{"file": "f", "sha256": "0" * 64}]} for s, t in ((8, "RETRY"), (7, "BUILT")))]
    flow_run.write_flow_run(root, {**record, "steps": entries})
    receipt = json.loads((root / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    (root / RECEIPT_RELPATH).write_text(json.dumps({**receipt, "round": 2}), encoding="utf-8")
    architect = Architect(_sample(row))
    _record, outcome = _step8(root, qa, row, architect)
    assert architect.asked == [] and outcome.round == 2


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
def test_a_reason_that_holds_a_sealed_text_is_covered_in_the_note(tmp_path, monkeypatch, row):
    root, qa = _world(tmp_path, monkeypatch, row, fault=False)
    sealed = qa_brief.load_grading_list(qa)[0].criterion
    assert _sorted(root, qa, row, Architect(_sample(row, why=f"because {sealed} asks for it"))) is True
    note = writer_note.given(qa, BUILD)
    assert row["route"] in note and sealed not in note and "asks for it" in note


@pytest.mark.parametrize("results, expected", [
    # one that waited and one that ran are one call; what the one that ran says is shown
    ([_result("b", [_call("POST /a", 409)], ran=False, said="waited"), _result("a", [_call("POST /a", 409)])], [("POST /a", 409, "it failed", ["a"], ["b"])]),
    # the same call with two answers is two
    ([_result("a", [_call("POST /a", 409)]), _result("b", [_call("POST /a", 500)])], [("POST /a", 409, "it failed", ["a"], []), ("POST /a", 500, "it failed", ["b"], [])]),
    # a call the test itself had bent is the product's to answer
    ([_result("a", [_call("POST /a", 200), _call("POST /a", 200, as_planned=False)])], []),
    # a test that passed is no red
    ([ProbeResult(item_id="t.py::ok", ran=True, observation="", unmet=[], calls=[_call("POST /b", 200)]), _result("a", [_call("POST /a", 409)])], [("POST /a", 409, "it failed", ["a"], [])]),
    # no call at all: only a product that did not start
    ([_result("a", [])], []),
    ([_result(qa_tester.BOOT_TEST_ID, [], said="no key"), _result("a", [], said="no key")], [(red_sorting.START, None, "no key", [qa_tester.BOOT_TEST_ID, "a"], [])]),
])
def test_the_reds_are_gathered_by_the_call_that_failed(results, expected):
    receipt = TesterReceipt(build_id="b", fingerprint="f", status="FAIL", results=results, reason="r")
    assert [(r.call, r.status, r.said, r.failed, r.waited) for r in red_sorting.reds(receipt)] == expected


# ---- the audit's own question ------------------------------------------------------


@pytest.mark.parametrize("name, first, then", [
    ("sites", "POST /login", "POST /sites/{site_id}/visits"), ("shelf", "GET /papers/{paper_id}", "POST /papers"),
])
@pytest.mark.parametrize("moved", [True, False])
def test_who_changes_what_comes_first_may_correct_the_routes_after_it(tmp_path, monkeypatch, name, first, then, moved):
    monkeypatch.setattr(plan_audit, "ROUTES_AT_ONCE", 1)
    root = product_with_a_plan(tmp_path / "product", name)
    route = _by_key(PRODUCTS[name].plan(), first)
    new = {"sites": SITES, "shelf": SHELF}[name]["right"]
    said = [{"part": "route", "name": first, "set": {"needs_first": route.needs_first} if moved else {"purpose": "p"}, "why": "w", "weight": 1},
            {"part": "route", "name": then, "set": {"sample": new}, "why": "it is there by then", "weight": 1}]

    def architect(messages):
        mine = [line.split(": ", 1)[1] for line in messages[1]["content"].split("YOUR PART.")[1].splitlines()[1:]]
        return {"looked_at": mine, "corrections": said if first in mine else []}

    audit = plan_audit.audit_plan(root, BUILD, llm=architect, limit_s=30)
    assert [c.name for c in audit.changes if c.field == "sample"] == ([then] if moved else [])
    assert (audit.not_taken == []) is moved and (moved or "is not in your part" in audit.not_taken[0])


@pytest.mark.parametrize("name, key", [("sites", "POST /sites"), ("shelf", "POST /papers")])
def test_what_a_routes_own_part_says_wins_over_another_part(tmp_path, monkeypatch, name, key):
    monkeypatch.setattr(plan_audit, "ROUTES_AT_ONCE", 1)
    root = product_with_a_plan(tmp_path / "product", name)
    routes = [route.key() for route in PRODUCTS[name].plan().routes]
    other = next(route for route in reversed(routes) if route != key)

    def architect(messages):
        mine = [line.split(": ", 1)[1] for line in messages[1]["content"].split("YOUR PART.")[1].splitlines()[1:]]
        own = [{"part": "route", "name": key, "set": {"purpose": "its own part"}, "why": "w", "weight": 1}] if key in mine else []
        far = [{"part": "route", "name": other, "set": {"needs_first": _by_key(PRODUCTS[name].plan(), other).needs_first}, "why": "w", "weight": 1},
               {"part": "route", "name": key, "set": {"purpose": "another part"}, "why": "w", "weight": 1}] if other in mine else []
        return {"looked_at": mine, "corrections": own + far}

    audit = plan_audit.audit_plan(root, BUILD, llm=architect, limit_s=30)
    assert [c.now for c in audit.changes if c.name == key] == ["its own part"]


@pytest.mark.parametrize("rule", ["on the records that are there by then", "go through every route that is tried after the calls you put in"])
def test_the_audits_question_says_to_go_on_from_a_changed_order(rule):
    assert rule in " ".join(plan_audit._TEACHING.split())


@pytest.mark.parametrize("rule", ["correct the sample or the calls, never the rule", "never make a field open or a check softer", "never of tests, and name no setting's value"])
def test_the_sorting_question_keeps_the_users_rules(rule):
    assert rule in " ".join(red_sorting._TEACHING.split())

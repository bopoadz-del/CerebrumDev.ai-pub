"""Step 8 with the running product used as well: what passes a round, what sends it back,
what holds it, and what the Writer and the user are then told. The two products really
run; the inspector's answers are written here and the Tester's receipt is given."""

from __future__ import annotations

import json

import pytest

from app.factory import flow_adapter
from app.factory.flow import build_round, flow_run, inspection, inspection_round, llm, pilot_label, qa_brief, qa_receipts, qa_round, qa_story, qa_tester, quality_report, roles, run_flow
from app.factory.flow.architect_order import write_order
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import SelfTestResult
from app.factory.flow.llm import CallStopped
from app.factory.flow.work_plan import CapabilityPlan, Credential, PlannedFile, PlannedRoute, WorkPlan
from tests.factory.flow.role_post import RolePost, role_env
from tests.factory.flow.small_products import BAKERY, BOTH, LIBRARY, write_product
from tests.factory.flow.test_flow_run_step8_9 import BUILD_ID, CRIT, EVID, _run, seal_brief
from tests.factory.flow.test_inspection import KEY, SAID, _order, _twice, _work
from tests.factory.flow.test_quality_report import DESKS, _Brief, _plan as _desk_plan, _receipt as _tested, _stories
from tests.factory.flow.test_step8_grader_chain import quoted

BY_THING = dict(ids=lambda value: getattr(value, "things", None))
BEFORE = [(5, "approved"), (6, "written"), (7, "BUILT")]


def _plan(small) -> WorkPlan:
    things, one = f"/{small.things}", f"/{small.things}/{{thing_id}}/{small.act}"
    routes = [
        PlannedRoute(method="GET", path="/", file="main.py", purpose="the page"),
        PlannedRoute(method="POST", path="/sign-in", file="main.py", purpose="sign in", request=["name"], sample={"name": "ana"}),
        PlannedRoute(method="POST", path=things, file="main.py", purpose="write one down", request=["ref"], sample={"ref": "R1"}, reply=["id"]),
        PlannedRoute(method="GET", path=things, file="main.py", purpose="all of them", reply=["items"]),
        PlannedRoute(method="POST", path=one, file="main.py", purpose=small.act),
    ]
    return WorkPlan(
        files=[PlannedFile(path="main.py", purpose="the program")],
        routes=routes,
        capabilities=[CapabilityPlan(capability_id="book", routes=[r.key() for r in routes], approach="x")],
        readiness={"sign_in_route": "POST /sign-in"},
        data_dir_setting="DATA_DIR",
        app_entry="main:app",
        credential=Credential(reply_field="card", header="X-Reader", scheme="Card") if small.token else None,
    )


def _receipt_of(small, round_):
    return BuildReceipt(
        build_id=BUILD_ID, round=round_, status="BUILT", level="prototype", work_plan_sha256="a" * 64, build_brief_sha256="c" * 64,
        files_written=["main.py"], manifest_missing=[], start=small.start,
        selftest=SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1),
    )


def _close(product, small, round_):
    (product / RECEIPT_RELPATH).write_text(json.dumps(_receipt_of(small, round_).model_dump(by_alias=True)), encoding="utf-8")


def _world(tmp_path, small, *wrong, ran=BEFORE):
    product, qa = write_product(tmp_path / "product", small, *wrong), tmp_path / "qa"
    (product / "docs").mkdir(exist_ok=True)
    (product / "tests").mkdir(exist_ok=True)
    (product / "tests" / "test_own.py").write_text("OWN_TEST = 'what the product says of itself'\n", encoding="utf-8")
    (product / "docs" / "BUILD_BRIEF.md").write_text(f"# Brief\n\n{SAID[small.things]}\n", encoding="utf-8")
    (product / "docs" / "WORK_PLAN.md").write_text("# Work plan\n", encoding="utf-8")
    (product / PLAN_JSON_RELPATH).write_text(_plan(small).model_dump_json(), encoding="utf-8")
    write_order(product, _order(small))
    grading = [qa_brief.GradingItem(id="g1", covers=[qa_brief.Cover(capability_id="book", requirement=0)], criterion=CRIT, evidence=EVID)]
    from tests.factory.flow.test_flow_run_step8_9 import plan_for

    seal_brief(qa, plan=plan_for(cap_id="book"), order=_order(small), grading=grading)
    _run(product, ran)
    _close(product, small, sum(step == 8 for step, _ in ran) + 1)
    return product, qa


@pytest.fixture(autouse=True)
def tests_of_the_product(monkeypatch):
    """The Tester's half of the round: the products are no ASGI apps, so its receipt is given."""
    state = {"booted": True, "status": "PASS"}

    def tested(build, round_, product_root, qa_root, module, listed, *, fingerprint, **_):
        failed = state["status"] == "FAIL"
        receipt = qa_receipts.TesterReceipt(
            build_id=build.build_id, fingerprint=fingerprint, status=state["status"], reason="it failed" if failed else "",
            results=[qa_receipts.ProbeResult(item_id="test_it", ran=True, observation="saw", unmet=["it said no"] if failed else [])],
        )
        qa_receipts.write_tester_receipt(qa_root, receipt)
        qa_receipts.write_boot_receipt(qa_root, qa_receipts.BootReceipt(
            build_id=build.build_id, booted=state["booted"], host=qa_receipts.PLAIN_PROCESS, start_argv=["x"], health="/health", output_tail="",
        ))
        return qa_tester.GeneratedOutcome(receipt, could_not_run=False)

    monkeypatch.setattr(qa_tester, "run_generated_round", tested)
    monkeypatch.setattr(flow_run.qa_brief, "load_testing_manifest", lambda qa: [{"id": "test_it", "covers": []}])
    return state


class Inspector:
    """Does the main work, then settles whatever is open: the rule of the record as a
    fault when it counted double, and an item of the level as one there is no way to try."""

    def __init__(self, small, *, blind_to_faults=False, broken=0):
        self.small, self.blind, self.broken, self.seen = small, blind_to_faults, broken, []

    def __call__(self, messages):
        self.seen.append(messages)
        if self.broken:
            self.broken -= 1
            raise RuntimeError("the provider is away")
        if len(messages) == 2:
            return {"steps": _work(self.small)}
        told = json.loads(messages[-1]["content"])
        double = '"count": 2' in next((r["gave"] for r in told["results"] if r["name"] == "list"), "")
        return {"items": [self._item(key, double) for key in told["open_items"]]}

    def _item(self, key, double):
        if key.startswith(qa_receipts.LEVEL_KEY):
            return {"key": key, "status": "could_not_try", "seen": "there is no way to see it here"}
        if key == KEY[self.small.things] and double and not self.blind:
            return _twice(self.small)
        return {"key": key, "status": "held", "steps": ["make", "once", "twice", "list"], "seen": "it held"}


def _met(messages):
    return {"verdicts": [{"item_id": "g1", "verdict": "met", **quoted(messages), "why": "w"}]}


def _step8(product, qa, *inspectors, grader=_met):
    return flow_run.run_step8(product, qa, llm=grader, evidence_max_bytes=200_000, boot_timeout_s=60, inspector_llms=inspectors)


# ---- a round


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_a_round_passes_only_when_the_running_product_was_tried_and_held(tmp_path, small):
    product, qa = _world(tmp_path, small)
    inspector = Inspector(small)
    record, out = _step8(product, qa, inspector)
    assert (out.status, out.feedback, record["outcome"]) == ("PASS", [], "running")
    assert [f["file"] for f in record["steps"][-1]["files"]] == [*flow_run.ROUND_RECEIPTS, qa_receipts.INSPECTION_FILE]
    assert (qa / flow_run.ROUNDS_DIR / "1" / qa_receipts.INSPECTION_FILE).is_file()
    asked = inspector.seen[0][1]["content"]
    assert SAID[small.things] in asked and KEY[small.things] in asked and f"/{small.things}" in asked and "=== main.py ===" in asked
    assert "OWN_TEST" not in asked and CRIT not in asked and EVID not in asked
    log = json.loads((qa / inspection.log_name(qa_receipts.INSPECTION_FILE)).read_text(encoding="utf-8"))
    assert log["status"] == "PASS" and [turn["turn"] for turn in log["work"]] == [1, 2]


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_a_proven_fault_goes_back_to_the_writer_and_the_next_round_tries_the_whole_list_again(tmp_path, small):
    product, qa = _world(tmp_path, small, "twice")
    record, out = _step8(product, qa, Inspector(small))
    (line,) = out.feedback
    assert (out.status, record["outcome"]) == ("RETRY", "running") and out.tester.status == out.grader.status == "PASS"
    assert line.startswith(inspection.FOUND_LEAD) and "It should be: the second is refused" in line and f"/{small.act}" in line
    retry = flow_run.retry_outcome(product, qa)
    assert (retry.status, retry.feedback) == ("RETRY", out.feedback)
    assert build_round.retry_facts(record, retry)[1:] == out.feedback
    assert qa_brief.blind_leaks(line + "\n" + BLIND_SENTENCE, qa, flow_run.held_text(product)) == []

    _close(product, small, 2)
    flow_run.record_step7(product)
    again = Inspector(small)
    record, held = _step8(product, qa, again)
    first_message = again.seen[0][1]["content"]
    assert "The build before this one had this fault" in first_message and "requirement:book:0" in first_message
    assert (held.status, held.round, record["outcome"]) == ("HOLD", 2, "held_qa")
    assert any(reason.startswith(inspection.FOUND_LEAD) and "counts double" in reason for reason in held.reasons)
    record = flow_run.reopen(product, failed=False)
    assert flow_run.next_step(record) == 7 and flow_run.retry_outcome(product, qa).feedback == held.feedback


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_an_inspection_that_broke_off_is_taken_up_once_more_and_then_holds_no_round(tmp_path, small, monkeypatch):
    monkeypatch.setattr(inspection, "CALL_WAITS_S", (0.0, 0.0))  # the waits between calls are tried in test_inspection
    product, qa = _world(tmp_path, small)
    once = Inspector(small, broken=inspection.MOST_FAILED_CALLS)
    assert _step8(product, qa, once)[1].status == "PASS"
    assert (qa / inspection.log_name(qa_receipts.INSPECTION_FILE, 2)).is_file()

    # Both times the Factory's own call broke off: what it never came to says nothing of the product.
    product, qa = _world(tmp_path / "second", small)
    record, out = _step8(product, qa, Inspector(small, broken=99))
    assert (out.status, record["outcome"], out.feedback) == ("PASS", "running", []) and out.tester.status == out.grader.status == "PASS"
    (said,) = out.inspections
    assert said.status == "NOT_RUN" and "the provider is away" in said.ended_early and qa_receipts.must_be_tried(said) == []
    assert KEY[small.things] in said.not_come_to and "requirement:book:0" in said.not_come_to
    assert (qa / inspection.log_name(qa_receipts.INSPECTION_FILE, 2)).is_file()
    # ...and the label says what was not tried on the running product.
    lines = pilot_label.not_proven(product, "pilot", _receipt_of(small, 1), out.inspections)
    assert [c["unproven"] for c in pilot_label.kernel()["conditions"] if c["id"] in ("main_work", "record_rules", "no_loss")] == [
        line for line in lines if line in {c["unproven"] for c in pilot_label.kernel()["conditions"]} and "computer" not in line
    ]


class GivesUp(Inspector):
    """Says that the rule of the record cannot be tried (once, or again when asked), then his model is away for good."""

    def __init__(self, small, *, says_again):
        super().__init__(small)
        self.answers = [{"steps": _work(small)}, *[{"items": [{"key": KEY[small.things], "status": "could_not_try", "seen": "no second try is to be had"}]}] * (1 + says_again)]

    def __call__(self, messages):
        self.seen.append(messages)
        if self.answers:
            return self.answers.pop(0)
        raise RuntimeError("the provider is away")


@pytest.mark.parametrize("says_again", [True, False], ids=["taken", "asked_again"])
@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_what_he_himself_could_not_try_holds_the_round_though_the_inspection_broke_off(tmp_path, small, says_again, monkeypatch):
    monkeypatch.setattr(inspection, "CALL_WAITS_S", (0.0, 0.0))  # the waits between calls are tried in test_inspection
    product, qa = _world(tmp_path, small)
    record, out = _step8(product, qa, GivesUp(small, says_again=says_again))
    (said,) = out.inspections
    assert (out.status, record["outcome"]) == ("HOLD", "held_qa") and said.ended_early and KEY[small.things] not in said.not_come_to
    assert [item.key for item in qa_receipts.must_be_tried(said)] == [KEY[small.things]]
    assert any(r.startswith(inspection.NOT_TRIED_LEAD) and "no second try is to be had" in r for r in out.reasons)


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_a_product_that_does_not_start_is_not_inspected_and_goes_back(tmp_path, small, tests_of_the_product):
    tests_of_the_product.update(booted=False, status="FAIL")
    product, qa = _world(tmp_path, small)
    inspector = Inspector(small)
    _, out = _step8(product, qa, inspector)
    assert out.status == "RETRY" and inspector.seen == [] and out.feedback[0] == qa_round.BOOT_FAILURE_BEHAVIOUR
    assert out.inspections[0].status == "NOT_RUN"


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_one_return_to_the_writer_carries_what_all_of_them_found(tmp_path, small, tests_of_the_product):
    tests_of_the_product.update(status="FAIL")
    product, qa = _world(tmp_path, small, "twice")
    inspector = Inspector(small)
    _, out = _step8(product, qa, inspector)
    assert out.status == "RETRY" and "it said no" in out.feedback and out.feedback[-1].startswith(inspection.FOUND_LEAD)
    assert "A test saw: it said no" in inspector.seen[0][1]["content"]


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_the_owners_stop_ends_the_round_with_nothing_recorded(tmp_path, small):
    product, qa = _world(tmp_path, small)

    def stopped(messages):
        raise CallStopped("stop")

    before = flow_run.load_flow_run(product)
    with pytest.raises(CallStopped):
        _step8(product, qa, stopped)
    assert flow_run.load_flow_run(product) == before


# ---- what the stories left


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("whose, given", [(None, True), ("story", True), ("factory", True), ("plan", False), ("product", False)])
def test_the_inspector_is_given_each_safety_rule_a_story_left_for_a_reason_of_its_own(tmp_path, monkeypatch, name, whose, given):
    stories, plan = _stories(name), _desk_plan(name)
    (tmp_path / PLAN_JSON_RELPATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(), encoding="utf-8")
    # a2 guards people too, but the Architect said no story can try it; a3 guards nobody.
    brief = _Brief(stories, safety=("a1", "a2", "r1"), not_tried=[{"answer": "a2", "why": "no call\n can do it"}])
    monkeypatch.setattr(qa_brief, "load_qa_brief", lambda qa: brief)
    monkeypatch.setattr(qa_brief, "load_testing_manifest", lambda qa: [{"id": qa_story.test_name(s.id)} for s in stories])
    tester = _tested(("sent_twice", whose is not None), judged=[("sent_twice", {"whose": whose})] if whose else ())
    left = inspection_round.left_targets(tmp_path, tmp_path / "qa", tester)
    doors = [f"r1 {route}" for route in plan.records[0].rules.doors[0].routes]
    assert [t.key for t in left] == [quality_report.plan_key(key) for key in (["a1"] if given else []) + doors]
    assert all(t.key.count(":") == 1 and "(no story showed it: " in t.text for t in left)
    assert not given or left[0].text.endswith(f"(no story showed it: {quality_report._why_not(stories[0], {qa_story.test_name(stories[0].id): 'not_run' if whose is None else 'failed'}, {one.name: one for one in tester.judged})})")


class _LeftUntried(Inspector):
    """Settles the list as the Inspector does; a rule of the plan he finds no way to try."""

    def _item(self, key, double):
        if key.startswith(qa_receipts.PLAN_KEY):
            return {"key": key, "status": "could_not_try", "seen": "no call of the product reaches it"}
        return super()._item(key, double)


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_what_the_stories_left_is_on_both_lists_and_what_cannot_be_tried_there_holds_no_round(tmp_path, monkeypatch, small):
    product, qa = _world(tmp_path, small)
    entry = {"id": "r1 POST /" + small.things, "line": f"{SAID[small.things]}. Tried on POST /{small.things}", "why": quality_report.NO_STORY, "safety": True}
    monkeypatch.setattr(quality_report, "left_by_stories", lambda root, qa_root, tester: [entry])
    first, second = _LeftUntried(small), _LeftUntried(small)
    record, out = _step8(product, qa, first, second)
    key = quality_report.plan_key(entry["id"])
    assert (out.status, record["outcome"]) == ("PASS", "running") and [r.status for r in out.inspections] == ["PASS", "PASS"]
    assert all(f"- {key}: {entry['line']} (no story showed it: {entry['why']})" in seat.seen[0][1]["content"] for seat in (first, second))
    assert all(any(i.key == key and i.status == "could_not_try" for i in said.items) for said in out.inspections)


# ---- the second inspector


@pytest.mark.parametrize("small", BOTH, **BY_THING)
def test_the_second_inspector_looks_for_himself_and_what_he_proves_counts(tmp_path, small):
    product, qa = _world(tmp_path, small, "twice")
    first, second = Inspector(small, blind_to_faults=True), Inspector(small)
    record, out = _step8(product, qa, first, second)
    assert out.status == "RETRY" and [r.status for r in out.inspections] == ["PASS", "FAIL"]
    assert "WHAT IS KNOWN ALREADY (try it for yourself; take nothing over)\n- (nothing)" in second.seen[0][1]["content"]
    assert [f["file"] for f in record["steps"][-1]["files"]][-2:] == list(qa_receipts.INSPECTION_FILES)
    assert flow_run.retry_outcome(product, qa).feedback == out.feedback


@pytest.mark.parametrize("small, wrong, looked", [(BAKERY, (), True), (LIBRARY, ("twice",), False)], ids=["passed", "failed"])
def test_the_second_inspector_looks_only_at_what_passed(tmp_path, small, wrong, looked):
    product, qa = _world(tmp_path, small, *wrong)
    second = Inspector(small)
    _, out = _step8(product, qa, Inspector(small), second)
    assert bool(second.seen) is looked and out.status == ("PASS" if looked else "RETRY") and len(out.inspections) == 1 + looked


def _seat(model, provider="deepseek"):
    values = {"PROVIDER": provider, "BASE_URL": "https://t.second_inspector.example/v1", "MODEL": model, "API_KEY": "key-t"}
    return {roles.setting_key(roles.SECOND_INSPECTOR, name): value for name, value in values.items()}


@pytest.mark.parametrize("extra, seats", [
    ({}, 1), (_seat("model-t-second_inspector"), 2), (_seat("model-t-writer"), 1), (_seat("model-t-grader"), 1), (_seat(""), 1),
], ids=["nobody", "his own model", "the Writer's", "the Grader's", "half set"])
def test_nobody_sits_in_the_second_seat_until_a_model_of_its_own_is_named(extra, seats):
    env = {**role_env(), **extra}
    calls = {role: roles.role_call(role, env=env) for role in roles.ROLES}
    named = run_flow._inspectors(calls, env, None, lambda: False)
    assert len(named) == seats and named[0].config["model"] == "model-t-grader" and all(call.conversation for call in named)
    assert ("second_inspector" in calls) is (seats == 2) and calls["grader"].conversation is False


# ---- the decision by itself


def _said(status, *items, **more):
    return qa_receipts.InspectionReceipt(build_id="b", fingerprint="f", status=status, items=items, **more)


HELD = {"key": "requirement:book:0", "status": "held", "steps": [{"do": "start"}], "seen": "fine"}
LEFT = {"key": "level:x", "status": "could_not_try", "seen": "no way here"}
FAULT = {"key": "other:x", "status": "fault", "steps": [{"do": "start"}], "seen": "lost", "expected": "kept", "reason": "loss", "replayed": True}


@pytest.mark.parametrize("round_, receipts, status", [
    (1, [_said("PASS", HELD)], "PASS"),
    (2, [_said("PASS", HELD, LEFT)], "PASS"),
    (1, [_said("FAIL", HELD, FAULT)], "RETRY"),
    (2, [_said("FAIL", FAULT)], "HOLD"),
    (1, [_said("NOT_RUN", not_tried=["the browser is gone"])], "HOLD"),
    (1, [_said("PASS", HELD), _said("NOT_RUN", {**LEFT, "key": "requirement:book:0"}, not_tried=["x"])], "HOLD"),
    # What an inspection that ended early never came to holds nothing; what he said he could not try still holds.
    (1, [_said("NOT_RUN", not_tried=["the browser is gone"], ended_early="the browser is gone")], "PASS"),
    (1, [_said("PASS", HELD), _said("NOT_RUN", {**LEFT, "key": "record:a:ends:0", "come_to": False}, not_tried=["x"],
                                    ended_early="it broke off", not_come_to=["record:a:ends:0"])], "PASS"),
    (1, [_said("NOT_RUN", HELD, {**LEFT, "key": "record:a:ends:0"}, {**LEFT, "key": "record:b:ends:0", "come_to": False}, not_tried=["x"],
               ended_early="it broke off", not_come_to=["record:b:ends:0"])], "HOLD"),
    (2, [_said("FAIL", FAULT, {**LEFT, "key": "record:a:ends:0", "come_to": False}, ended_early="it broke off", not_come_to=["record:a:ends:0"])], "HOLD"),
])
def test_what_passes_a_round(round_, receipts, status):
    tester = qa_receipts.TesterReceipt(build_id="b", fingerprint="f", status="PASS", results=[
        qa_receipts.ProbeResult(item_id="t", ran=True, observation="o")])
    grader = qa_receipts.GraderReceipt(build_id="b", fingerprint="f", level="prototype", status="PASS", verdicts=[
        qa_receipts.ItemVerdict(item_id="g1", verdict="met", evidence="e", why="w")])
    items = [qa_brief.GradingItem(id="g1", covers=[qa_brief.Cover(unassigned=0)], criterion=CRIT, evidence=EVID)]
    out = qa_round.decide_round(round_, tester, grader, [], items, booted=True, targets={}, max_rounds=2, inspections=receipts)
    assert out.status == status and bool(out.feedback) is (status != "PASS") and bool(out.reasons) is (status == "HOLD")


@pytest.mark.parametrize("status, items, more, why", [
    ("PASS", [], {}, "every item"), ("PASS", [HELD, {**LEFT, "key": "record:a:ends:0"}], {}, "every item"), ("PASS", [FAULT], {}, "every item"),
    ("FAIL", [HELD], {}, "proven"), ("NOT_RUN", [FAULT], {"not_tried": ["x"]}, "proven"), ("NOT_RUN", [HELD], {}, "not tried"),
    ("PASS", [{**HELD, "seen": " "}], {}, "what was seen"), ("PASS", [{**HELD, "steps": []}], {}, "names no step"),
    ("FAIL", [{**FAULT, "expected": ""}], {}, "should have been"), ("PASS", [{**HELD, "replayed": True}], {}, "only a fault"),
    ("NOT_RUN", [{**HELD, "come_to": False}], {"not_tried": ["x"]}, "so it was come to"),
    ("NOT_RUN", [{**LEFT, "key": "record:a:ends:0", "come_to": False}], {"not_tried": ["x"], "ended_early": "it broke off"}, "not come to"),
    ("NOT_RUN", [{**LEFT, "key": "record:a:ends:0", "come_to": False}], {"not_tried": ["x"], "not_come_to": ["record:a:ends:0"]}, "not come to"),
])
def test_a_receipt_cannot_say_what_its_items_do_not(status, items, more, why):
    with pytest.raises(ValueError, match=why):
        _said(status, *items, **more)


# ---- the model's call


class _Post:
    def __init__(self, data):
        self.data, self.bodies = data, []

    def __call__(self, url, *, json, headers, timeout):
        self.bodies.append(json)
        return self

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


PICTURE = {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image", "source": {"type": "base64", "data": "AAAA"}}]}


@pytest.mark.parametrize("provider, data, used", [
    ("claude", {"content": [{"type": "text", "text": '{"a": 1}'}], "usage": {"input_tokens": 5, "output_tokens": 2, "service_tier": "x"}},
     {"calls": 2, "input_tokens": 10, "output_tokens": 4}),
    ("deepseek", {"choices": [{"message": {"content": '{"a": 1}'}}], "usage": {"prompt_tokens": 7, "completion_tokens": 1}},
     {"calls": 2, "prompt_tokens": 14, "completion_tokens": 2}),
])
def test_a_conversation_is_kept_by_the_provider_and_what_it_used_is_counted(provider, data, used):
    post = _Post(data)
    config = {"provider": provider, "base_url": "https://x.example/v1", "model": "m", "api_key": "k"}
    call = llm.JsonCall(config=config, post=post)
    assert call([PICTURE]) == {"a": 1} and "cache_control" not in post.bodies[0]
    call.conversation = True
    call([PICTURE])
    assert ("cache_control" in post.bodies[1]) is (provider == "claude") and call.used == used
    content = post.bodies[1]["messages"][0]["content"]
    assert content == PICTURE["content"] if provider == "claude" else content == "look\n(a picture that cannot be shown here)"


# ---- the switch


@pytest.mark.parametrize("said, on", [
    (None, True), ("", True), ("1", True), ("ON", True), ("on", True), ("yes", True),
    ("0", False), ("false", False), ("off", False), ("OFF", False), ("no", False), (" No ", False),
])
def test_the_inspection_is_on_until_it_is_switched_off(monkeypatch, said, on):
    monkeypatch.delenv("FACTORY_FLOW_INSPECTION", raising=False)
    if said is not None:
        monkeypatch.setenv("FACTORY_FLOW_INSPECTION", said)
    assert flow_adapter.flow_config_defaults()["inspection"] is on


@pytest.mark.parametrize("on", [False, True])
def test_the_driver_gives_step_8_its_inspectors_only_when_it_is_on(tmp_path, monkeypatch, on):
    given, installed = [], []

    def step8(root, qa, *, inspector_llms, llm, architect, **_):
        given.append((len(inspector_llms), llm.role, architect.role))
        raise build_round.RetryOutOfTurn("enough")

    product, qa = _world(tmp_path, BAKERY if on else LIBRARY)
    monkeypatch.setattr(flow_run, "run_step8", step8)
    monkeypatch.setattr(run_flow, "_install_for_step8", lambda root, _: installed.append(root))
    monkeypatch.setattr(run_flow, "WAITS_S", ())
    with pytest.raises(build_round.RetryOutOfTurn):
        run_flow.drive({}, product, qa, tmp_path, session_id="s", timeout_s=5, evidence_max_bytes=10, boot_timeout_s=5,
                       env=role_env(), post=RolePost(), inspection=on)
    # A run picked up at step 8 installs the product first; the Grader judges, and whose a red is the Architect says.
    assert given == [(1 if on else 0, "grader", "architect")] and installed == [product]


@pytest.mark.parametrize("path, own", [("tests/test_a.py", True), ("app/web/list.spec.ts", True), ("app/tests_of_blood.py", False), ("app/main.py", False)])
def test_the_products_own_tests_are_not_shown_to_him(path, own):
    assert inspection_round.is_test(path) is own

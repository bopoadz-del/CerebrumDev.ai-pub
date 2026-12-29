"""The Architect's one audit of the plan's technical part, and the locked version the tests come from.

Two unlike products that really run through the Tester (``audited_products``).
"""

from __future__ import annotations

import copy
import json
import threading
import time

import pytest

from app.factory.flow import build_run, plan_audit, plan_review, qa_brief, work_plan, writer_note
from app.factory.flow.architect_order import load_order
from app.factory.flow.llm import CallStopped, NoJsonObject
from app.factory.flow.qa_gen import generate_testing
from app.factory.flow.qa_tester import run_generated_round
from tests.factory.flow.audited_products import BUILD, NAMES, Architect, code_of, product_with_a_plan, the_forgotten_field
from tests.factory.flow import test_flow_run_step8_9 as step8_9
from tests.factory.flow.test_qa_gen import PRODUCTS, SEED, _Build, _Start
from tests.factory.flow.test_the_first_administrator_proves_it import CODE, PROOFS

PLAN_FILES = (plan_review.PLAN_RELPATH, plan_review.PLAN_JSON_RELPATH)


def _audited(tmp_path, name, architect, limit_s=30.0):
    root, qa = product_with_a_plan(tmp_path / "product", name), tmp_path / "qa"
    return root, qa, plan_audit.audit_and_lock(root, qa, BUILD, llm=architect, limit_s=limit_s)


def _plan(root):
    return work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())


def _tested(root, folder, name, plan):
    """The product's code through the real Tester, with the tests code writes from ``plan``."""
    (folder / "qa").mkdir(parents=True)
    order = load_order(root)
    tests = generate_testing(plan, order, order.level, SEED)
    assert CODE in tests.module_text
    build = _Build(build_id=BUILD, round=1, status="BUILT", start=_Start(argv=["x"], port=8000, health="/health"))
    done = run_generated_round(build, 1, folder / "code", folder / "qa", tests.module_text, [e["id"] for e in tests.manifest],
                               fingerprint="f" * 64, settings={PROOFS[name][1]: CODE}, tests_timeout_s=300)
    assert done.could_not_run is False, done.receipt.reason
    return done.receipt.status


@pytest.mark.parametrize("name", NAMES)
def test_a_correction_is_in_the_locked_plan_the_note_and_the_tests(tmp_path, name):
    key, _setting, field, *_ = PROOFS[name]
    root, qa, audit = _audited(tmp_path, name, Architect(the_forgotten_field(name)))
    route = next(r for r in _plan(root).routes if r.key() == key)
    assert route.sample[field] == CODE and field in route.required and audit.left == [] == audit.not_taken
    # the locked version is the one that is in force, for the Writer's next prompt too, and the approved one is kept
    review = plan_review.require_approved(root)
    assert review.plan_in_force == plan_review.sha256_of(root / PLAN_FILES[0]) != review.approved_plan_sha256
    assert f"sha256 {review.plan_in_force}" in build_run.execution_handoff(root, facts=[])
    assert field in (root / PLAN_FILES[0]).read_text(encoding="utf-8") and field not in audit.approved[PLAN_FILES[1]]
    # every difference is in the note, with its reason
    note = (root / writer_note.NOTE_RELPATH).read_text(encoding="utf-8")
    assert {c.field for c in audit.changes} == {"request", "required", "request_types", "sample"}
    assert all(plan_audit.change_line(c) in note and c.why in note for c in audit.changes)
    assert f'request_types: {field} was not there, is now "text"' in note and plan_audit.HEADING in note
    # the tests are made from the locked plan, and code that follows the note passes them
    code = tmp_path / "built" / "code"
    code.mkdir(parents=True)
    for path, text in code_of(name, corrected=True).items():
        (code / path).write_text(text, encoding="utf-8")
    assert _tested(root, tmp_path / "built", name, _plan(root)) == "PASS"


@pytest.mark.parametrize("name", NAMES)
def test_every_item_is_asked_about_once_with_the_plan_and_the_brief(tmp_path, monkeypatch, name):
    monkeypatch.setattr(plan_audit, "ROUTES_AT_ONCE", 3)
    architect = Architect()
    root, _qa, audit = _audited(tmp_path, name, architect)
    plan = _plan(root)
    asked = [item for messages in architect.asked for item in Architect.items(messages)]
    assert sorted(asked) == sorted([*(r.key() for r in plan.routes), *(f.path for f in plan.files), "plan"]) and audit.left == []
    brief = (root / plan_review.BRIEF_RELPATH).read_text(encoding="utf-8")
    assert all(m[0]["content"] == plan_audit._TEACHING and brief in m[1]["content"] for m in architect.asked)
    # looked at all of it and found nothing: only then it says so, and the plan is as it was approved
    assert "corrected nothing" in writer_note.given(tmp_path / "qa", BUILD)
    review = plan_review.require_approved(root)
    assert review.locked_plan_sha256 is None and review.plan_in_force == review.approved_plan_sha256


@pytest.mark.parametrize("change, said", [
    (lambda c: c["set"].update(path="/other"), "path cannot be set here"),
    (lambda c: c.update(name="POST /nowhere"), None),  # not in his part: he is asked about it by nobody
    (lambda c: c["set"].update(sample={}), "no longer holds"),
    (lambda c: c["set"].update(request_types=["text"]), "request_types"),
])
@pytest.mark.parametrize("name", NAMES)
def test_a_correction_code_cannot_take_goes_back_once_and_is_then_said(tmp_path, name, change, said):
    bad = copy.deepcopy(the_forgotten_field(name))
    change(bad)

    class Insists(Architect):
        def __call__(self, messages):
            reply = super().__call__(messages)
            return {**reply, "corrections": [bad] if bad not in reply["corrections"] else reply["corrections"]} if PROOFS[name][0] in self.items(messages) else reply

    architect = Insists(bad)
    root, qa, audit = _audited(tmp_path, name, architect)
    assert audit.changes == [] and plan_review.require_approved(root).locked_plan_sha256 is None
    again = [m for m in architect.asked if len(m) > 2]
    assert len(again) == 1 and (said or "is not in your part") in again[0][-1]["content"]
    assert len(audit.not_taken) == 1 and any(audit.not_taken[0] in line for line in plan_audit.open_lines(qa, BUILD))


@pytest.mark.parametrize("name", NAMES)
def test_a_reply_that_was_put_right_is_taken_and_the_first_one_is_forgotten(tmp_path, name):
    good, first = the_forgotten_field(name), []

    class Learns(Architect):
        def __call__(self, messages):
            if len(messages) == 2 and not first:
                first.append(1)
                raise NoJsonObject("no object in the reply")
            return super().__call__(messages)

    _root, _qa, audit = _audited(tmp_path, name, Learns(good))
    assert audit.not_taken == [] == audit.left and {c.name for c in audit.changes} == {good["name"]}


@pytest.mark.parametrize("reply", [{"looked_at": "all"}, {"looked_at": [], "verdict": "fine"}])
def test_a_reply_in_no_form_leaves_its_part_open_and_the_build_goes_on(tmp_path, reply):
    asked = []
    root, qa, audit = _audited(tmp_path, NAMES[0], lambda messages: asked.append(messages) or reply)
    parts = len(plan_audit.parts_of(_plan(root)))
    again = [m[-1]["content"] for m in asked if len(m) > 2]
    assert len(again) == parts == len(asked) - parts and all("is not in the form" in said for said in again)
    assert audit.changes == [] and len(audit.left) == len([i for part in plan_audit.parts_of(_plan(root)) for i in part])
    note = writer_note.given(qa, BUILD)
    assert "did not finish" in note and "corrected nothing" not in note


@pytest.mark.parametrize("name", NAMES)
def test_when_the_time_is_over_he_sends_what_he_has(tmp_path, monkeypatch, name):
    """One part never answers. What the others gave is in force; what was not looked at is said, to both."""
    monkeypatch.setattr(plan_audit, "ROUTES_AT_ONCE", 2)
    held, good = threading.Event(), the_forgotten_field(name)

    def before(items, _messages):
        if "plan" in items:
            held.wait(20)

    started = time.monotonic()
    root, qa, audit = _audited(tmp_path, name, Architect(good, before=before), limit_s=2.0)
    held.set()
    assert time.monotonic() - started < 10 and {c.name for c in audit.changes} == {good["name"]}
    assert "plan" in audit.left and not any(" /" in left for left in audit.left)
    note = writer_note.given(qa, BUILD)
    assert "did not finish" in note and "corrected nothing" not in note and good["why"] in note
    assert any("did not get to" in line and plan_audit.PLAN_FACTS in line for line in plan_audit.open_lines(qa, BUILD))
    assert plan_audit.open_lines(qa, "another build") == []
    kept = (root / PLAN_FILES[1]).read_bytes()
    time.sleep(0.2)  # the late answer comes to nobody
    assert (root / PLAN_FILES[1]).read_bytes() == kept


@pytest.mark.parametrize("name", NAMES)
def test_an_item_he_left_out_is_asked_for_once_and_then_said(tmp_path, name):
    architect = Architect(skips={"plan"})
    _root, _qa, audit = _audited(tmp_path, name, architect)
    assert audit.left == ["plan"] and sum(len(m) > 2 for m in architect.asked) == 1


@pytest.mark.parametrize("name, fault", [(NAMES[0], "no route closes a site"), (NAMES[1], "a paper can never be given back")])
def test_a_fault_in_the_plan_itself_is_said_and_changes_nothing(tmp_path, name, fault):
    root, qa, audit = _audited(tmp_path, name, Architect(faults=[fault]))
    assert audit.changes == [] and plan_review.require_approved(root).locked_plan_sha256 is None
    note = writer_note.given(qa, BUILD)
    assert "build what was approved" in note and f"- {fault}" in note
    assert plan_audit.open_lines(qa, BUILD) == [f"A fault in the plan itself, seen by the Architect while it was built: {fault}"]


@pytest.mark.parametrize("name", NAMES)
def test_the_weightiest_comes_first_and_two_corrections_of_one_route_are_both_told(tmp_path, name):
    good, file = the_forgotten_field(name), PRODUCTS[name].plan().files[0].path
    small = {"part": "file", "name": file, "weight": 3, "why": "it holds more than it says", "set": {"purpose": "keeps all that is written down"}}
    same = {"part": "route", "name": good["name"], "weight": 2, "why": "one answer is all it gives", "set": {"purpose": "makes the first person"}}
    _root, qa, audit = _audited(tmp_path, name, Architect(small, same, good))
    weights = [c.weight for c in audit.changes]
    assert weights == sorted(weights) and set(weights) == {1, 2, 3}
    note = writer_note.given(qa, BUILD)
    assert note.index(good["why"]) < note.index(same["why"]) < note.index(small["why"])


@pytest.mark.parametrize("name", NAMES)
def test_it_is_made_once_and_a_run_cut_off_while_locking_does_the_same_again(tmp_path, monkeypatch, name):
    root, qa = product_with_a_plan(tmp_path / "product", name), tmp_path / "qa"
    architect, deliver = Architect(the_forgotten_field(name)), writer_note.deliver
    monkeypatch.setattr(writer_note, "deliver", lambda *a, **k: (_ for _ in ()).throw(OSError("cut off")))
    with pytest.raises(OSError):
        plan_audit.audit_and_lock(root, qa, BUILD, llm=architect, limit_s=30)
    monkeypatch.setattr(writer_note, "deliver", deliver)
    asked = len(architect.asked)
    first = plan_audit.audit_and_lock(root, qa, BUILD, llm=architect, limit_s=30)
    again = plan_audit.audit_and_lock(root, qa, BUILD, llm=architect, limit_s=30)
    assert len(architect.asked) == asked and first == again and first.changes
    assert writer_note.has(qa, BUILD, plan_audit.BY) and plan_review.require_approved(root).locked_plan_sha256


def test_the_owners_stop_is_no_unfinished_audit(tmp_path):
    def stops(_messages):
        raise CallStopped("the owner pressed Stop")

    root, qa = product_with_a_plan(tmp_path / "product", NAMES[0]), tmp_path / "qa"
    with pytest.raises(CallStopped):
        plan_audit.audit_and_lock(root, qa, BUILD, llm=stops, limit_s=30)
    assert plan_audit.load(qa, BUILD) is None and not (root / writer_note.NOTE_RELPATH).exists()


@pytest.mark.parametrize("name", NAMES)
def test_the_lists_are_named_after_the_plan_in_force(tmp_path, name):
    root, _qa, _audit = _audited(tmp_path, name, Architect(the_forgotten_field(name)))
    review = plan_review.require_approved(root)
    assert qa_brief.qa_seed(BUILD, review.plan_in_force) != qa_brief.qa_seed(BUILD, review.approved_plan_sha256)
    (root / PLAN_FILES[1]).write_text(json.dumps({}), encoding="utf-8")
    with pytest.raises(plan_review.PlanNotApproved):
        plan_review.require_approved(root)


@pytest.mark.parametrize("name", NAMES)
def test_all_parts_are_asked_at_once_so_that_slow_replies_still_come(tmp_path, monkeypatch, name):
    """Replies of eight minutes and a limit of ten, a hundredth of a second for each second:
    were one part to wait for another, it could not be there in time."""
    monkeypatch.setattr(plan_audit, "ROUTES_AT_ONCE", 1)
    architect = Architect(the_forgotten_field(name), before=lambda _items, _messages: time.sleep(4.8))
    root, _qa, audit = _audited(tmp_path, name, architect, limit_s=6.0)
    assert len(architect.asked) == len(plan_audit.parts_of(_plan(root))) >= 6
    assert audit.left == [] and len({c.name for c in audit.changes}) == 1


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("late", ["never comes", "is an error", "is in no form"])
def test_a_first_reply_that_went_back_for_a_small_fault_keeps_what_was_good(tmp_path, monkeypatch, name, late):
    """It holds one good correction and one that code cannot take. The second reply is no use."""
    good, held = the_forgotten_field(name), threading.Event()
    bad = {**good, "name": "GET /nowhere"}

    class Architect2(Architect):
        def __call__(self, messages):
            if len(messages) == 2:
                return super().__call__(messages)
            if late == "never comes":
                held.wait(20)
            if late == "is an error":
                raise RuntimeError("the line broke")
            return {"nothing": "of it"}

    reply = Architect2(good)
    plain = reply.__call__
    seen = []

    def architect(messages):
        said = plain(messages)
        if len(messages) == 2 and said["corrections"]:
            seen.append(messages)
            said = {**said, "corrections": [*said["corrections"], bad]}
        return said

    _root, _qa, audit = _audited(tmp_path, name, architect, limit_s=3.0)
    held.set()
    assert len(seen) == 1 and {c.name for c in audit.changes} == {good["name"]} and audit.left == []
    assert len(audit.not_taken) == 1 and "GET /nowhere" in audit.not_taken[0]


@pytest.mark.parametrize("name", NAMES)
def test_nothing_more_is_asked_once_the_time_is_over(tmp_path, name):
    asked = []

    def slow_and_in_no_form(messages):
        asked.append(messages)
        time.sleep(0.6)
        return {"nothing": "of it"}

    root, _qa, audit = _audited(tmp_path, name, slow_and_in_no_form, limit_s=0.3)
    time.sleep(0.9)
    assert len(asked) == len(plan_audit.parts_of(_plan(root))) and audit.left


@pytest.mark.parametrize("name, fault", [(NAMES[0], "a visit ends before it starts"), (NAMES[1], "a paper is shown to a stranger")])
def test_a_note_with_a_text_of_the_sealed_lists_is_not_written(tmp_path, name, fault):
    root, qa = product_with_a_plan(tmp_path / "product", name), tmp_path / "qa"
    grading = [qa_brief.GradingItem(id="g1", covers=[{"level_item": 0}], criterion=fault, evidence="the product's files")]
    step8_9.seal_brief(qa, level=load_order(root).level, build_id=BUILD, grading=grading)
    with pytest.raises(qa_brief.QaError):
        plan_audit.audit_and_lock(root, qa, BUILD, llm=Architect(faults=[fault]), limit_s=30)
    assert not (root / writer_note.NOTE_RELPATH).exists() and plan_audit.load(qa, BUILD) is None
    plan_audit.audit_and_lock(root, qa, BUILD, llm=Architect(faults=["another thing"]), limit_s=30)
    assert "another thing" in writer_note.given(qa, BUILD)

"""Step 6 chain: approved plan + order on disk -> scripted Architect LLM -> QA_BRIEF.json read back.

Functions covered (module app.factory.flow.qa_brief): write_qa_brief, sealed_root, qa_seed,
coverage_targets, qa_messages, check_qa_reply, uncovered, fingerprint, load_qa_brief,
load_testing_manifest, load_grading_list, blind_leaks, cover_key, environment_key. The Architect
writes the Grading List only; code generates the Testing List. Synthetic ids; no model is called.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.qa_gen as qa_gen
from app.factory.flow import architect_order, build_run, level_checks, levels, plan_review, roles

PLAN = "# WORK_PLAN\n## File manifest\n- `a.py`: x. Capability: cap_1\n"


def _make(tmp_path: Path, level: str, n_caps: int, n_lines: int, build_id: str, plan: str = PLAN,
          tested_capability: str | None = None):
    """A real approved product: order, work plan, review. Returns (product, qa, lines)."""
    product, qa = tmp_path / "product", tmp_path / "qa"
    lines = [f"user line {i}" for i in range(1, n_lines + 1)]
    raw = {
        "level": level,
        "product_name": "p",
        "capabilities": [
            {"id": f"cap_{i}", "description": "d", "origin": "user", "requirement_refs": [i]}
            for i in range(1, n_caps + 1)
        ],
    }
    order = architect_order.order_from_draft(raw, lines, levels.max_capabilities(level))
    architect_order.write_order(product, order)
    (product / "docs").mkdir(parents=True, exist_ok=True)
    (product / "docs/WORK_PLAN.md").write_bytes(plan.encode())
    sha = hashlib.sha256(plan.encode()).hexdigest()
    # A valid route plan the QA generator can drive. The one route is in no
    # capability's route list, so the generated tests cover no target and the
    # Architect's Grading List must cover every target (what these tests exercise).
    json_plan = {
        "files": [{"path": "a.py", "purpose": "app"}],
        "routes": [{"method": "GET", "path": "/health", "file": "a.py", "purpose": "health",
                    "reply": ["ok"], "reply_types": {"ok": "boolean"}}],
        "capabilities": [{"capability_id": tested_capability or "cap_gen",
                          "routes": ["GET /health"] if tested_capability else [], "approach": "x"}],
        "data_dir_setting": "DATA_DIR", "app_entry": "a:app",
    }
    (product / plan_review.PLAN_JSON_RELPATH).write_text(json.dumps(json_plan), encoding="utf-8")
    (product / plan_review.BRIEF_RELPATH).write_text("# BUILD_BRIEF\n", encoding="utf-8")
    plan_review.write_review(
        product,
        plan_review.PlanReview(
            level=level,
            decision="approved",
            build_id=build_id,
            approved_plan_sha256=sha,
            approved_plan_json_sha256=plan_review.sha256_of(product / plan_review.PLAN_JSON_RELPATH),
            approved_order_sha256=plan_review.sha256_of(product / architect_order.ORDER_RELPATH),
            approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
            coder_trace="absent",
            rounds=[],
        ),
    )
    return product, qa, order, sha


def _full_reply(order, level, drop=()):
    """A grading-only reply covering every target (the generated tests cover
    none, since the plan's one route is in no capability). ``drop`` removes a
    cover to make a coverage gap."""
    covers = [{"capability_id": c.id, "requirement": i} for c in order.capabilities for i in range(len(c.requirements))]
    covers += [{"unassigned": i} for i in range(len(order.unassigned_requirements))]
    covers += [{"level_item": i} for i in range(len(levels.not_at_this_level(level)))]
    covers += [
        {"environment": e["id"]}
        for e in levels.environment_items(level)
        if e.get("proof") != qa_brief.BOOT_RECEIPT_PROOF
    ]
    covers = [k for k in covers if json.dumps(k, sort_keys=True) not in drop]
    grading = [
        {"id": f"g{n}", "covers": [k], "criterion": f"crit {n}", "evidence": f"ev {n}"}
        for n, k in enumerate(covers)
    ]
    step = {"call": "GET /health", "expect": [{"field": "ok", "equals": True}]}
    story = {"id": "asked_twice", "covers": covers[:1], "steps": [{"name": "one", **step}, {"name": "two", **step}]}
    return {"grading": grading, "settings": [], "stories": [story], "safety": []}


class Scripted:
    """Replays the lists, then the readings of the list against the plan; with none given
    a reading finds nothing to put right."""

    def __init__(self, replies, readings=()):
        self.replies, self.seen = list(replies), []
        self.readings, self.asked_to_read = list(readings), []

    def __call__(self, messages):
        if self.asked_to_read or messages[-1]["content"] == qa_brief._READING:
            self.asked_to_read.append(messages)
            said = self.readings.pop(0) if self.readings else {"corrections": []}
            if isinstance(said, Exception):
                raise said
            return said
        self.seen.append(messages)
        return self.replies.pop(0)


CASES = [("prototype", 2, 3, "b-one"), ("pilot", 3, 5, "b-two")]


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_chain_writes_the_brief_the_loaders_read(tmp_path, level, n_caps, n_lines, build_id):
    product, qa, order, sha = _make(tmp_path, level, n_caps, n_lines, build_id)
    reply = _full_reply(order, level)
    llm = Scripted([json.dumps(reply)])
    path = qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=2)
    assert path == qa.resolve() / "QA_BRIEF.json" and path.is_file()
    brief = qa_brief.load_qa_brief(qa)
    assert brief.seed == hashlib.sha256((build_id + sha).encode()).hexdigest()
    assert (brief.build_id, brief.level, brief.approved_plan_sha256) == (build_id, level, sha)
    manifest_ids = [e["id"] for e in qa_brief.load_testing_manifest(qa)]
    assert "test_the_app_boots" in manifest_ids and "test_route_get_health" in manifest_ids
    assert qa_brief.load_testing_module(qa).lstrip().startswith('"""')
    assert [g.criterion for g in qa_brief.load_grading_list(qa)] == [g["criterion"] for g in reply["grading"]]
    assert brief.seed in llm.seen[0][1]["content"]
    for line in order.unassigned_requirements + [r for c in order.capabilities for r in c.requirements]:
        assert line in llm.seen[0][1]["content"]
    for item in levels.not_at_this_level(level):
        assert item in llm.seen[0][1]["content"]
    assert len(llm.seen) == 1


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_the_architect_is_shown_what_the_writer_was_told_the_product_must_meet(tmp_path, level, n_caps, n_lines, build_id):
    """The level's requirements went to the Writer only, so nothing asked whether
    the product met them. The Architect's own request at step 6 carries every
    one the approved plan brings in at this level, with the line that says how
    to use them, and none of a higher level. They add no target."""
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    llm = Scripted([json.dumps(_full_reply(order, level))])
    qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=0)
    system, user = (m["content"] for m in llm.seen[0])
    owed = build_run.level_check_lines(product, level)
    assert owed and all(f"- {line}" in system.splitlines() for line in owed)
    assert "they are not targets, and no\n  Grading item asks for one of them." in system
    ids = levels.level_ids()
    above = [c.requirement for c in level_checks.load_checks() if ids.index(c.level) > ids.index(level)]
    assert above and not any(text in system for text in above)
    assert not any(line in user for line in owed)
    bare = qa_brief.qa_messages(order, PLAN, level, "s", qa_brief.coverage_targets(order, level))[0]["content"]
    assert qa_brief.KERNEL_HEADER in system and qa_brief.KERNEL_HEADER not in bare


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_coverage_gap_goes_back_to_the_llm_and_is_never_filled(tmp_path, level, n_caps, n_lines, build_id):
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    skipped = json.dumps({"capability_id": "cap_1", "requirement": 0}, sort_keys=True)
    bad = _full_reply(order, level, drop=(skipped,))
    good = _full_reply(order, level)
    llm = Scripted([json.dumps(bad), json.dumps(good)])
    qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=2)
    assert len(llm.seen) == 2
    assert "requirement:cap_1:0" in llm.seen[1][-1]["content"]
    assert "user line 1" in llm.seen[1][-1]["content"]
    assert [g.criterion for g in qa_brief.load_grading_list(qa)] == [g["criterion"] for g in good["grading"]]


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_allowance_spent_refuses_and_writes_nothing(tmp_path, level, n_caps, n_lines, build_id):
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    llm = Scripted(["not json"] * 5)
    with pytest.raises(qa_brief.QaRefused) as err:
        qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=1)
    assert err.value.attempts == 2 and len(llm.seen) == 2
    assert not (qa / "QA_BRIEF.json").exists()


def _seat(contents):
    """The Architect seat's real call (roles.role_call) over a transport that
    answers with these reply texts in order; returns the call and the bodies sent."""
    sent = []

    class _Resp:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": self.text}, "finish_reason": "stop"}]}

    def post(url, *, json=None, headers=None, timeout=None):
        sent.append(json)
        return _Resp(contents[len(sent) - 1])

    settings = {"PROVIDER": "deepseek", "BASE_URL": "https://h.invalid/v1", "MODEL": "m", "API_KEY": "k"}
    env = {roles.setting_key("architect", name): value for name, value in settings.items()}
    return roles.role_call("architect", env=env, post=post), sent


UNREADABLE = ['{"testing": [,]}', "no object here", '{"testing": [']


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
@pytest.mark.parametrize("bad", UNREADABLE)
def test_a_reply_the_seat_cannot_read_goes_back_to_the_model_and_the_brief_is_written(
    tmp_path, level, n_caps, n_lines, build_id, bad
):
    """Seat run, production, 19 Dec: the model's reply did not decode as JSON. The
    seat's own call raises on that, outside the return loop, and step 6 ended
    with no return to the model."""
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    good = _full_reply(order, level)
    llm, sent = _seat([bad, json.dumps(good), '{"corrections": []}'])
    qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=2)
    assert len(sent) == 3 and sent[2]["messages"][-1]["content"] == qa_brief._READING
    returned = sent[1]["messages"]
    assert returned[:-1] == sent[0]["messages"]
    assert returned[-1]["role"] == "user" and returned[-1]["content"].startswith("Your reply could not be read: ")
    assert [g.criterion for g in qa_brief.load_grading_list(qa)] == [g["criterion"] for g in good["grading"]]


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
@pytest.mark.parametrize("returns", [0, 2])
def test_unreadable_replies_spend_the_returns_and_nothing_is_written(tmp_path, level, n_caps, n_lines, build_id, returns):
    product, qa, _order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    llm, sent = _seat([UNREADABLE[0]] * 5)
    with pytest.raises(qa_brief.QaRefused) as err:
        qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=returns)
    assert err.value.attempts == returns + 1 == len(sent)
    assert "does not decode" in str(err.value)
    assert not (qa / "QA_BRIEF.json").exists()


def test_no_llm_writes_nothing(tmp_path):
    product, qa, order, _ = _make(tmp_path, "prototype", 2, 3, "b")
    with pytest.raises(qa_brief.QaUnavailable):
        qa_brief.write_qa_brief(product, qa, None, build_id="b", reply_returns=2)
    assert not (qa / "QA_BRIEF.json").exists()


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_qa_root_inside_product_refused_and_nothing_written(tmp_path, level):
    product, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    inside = product / "qa"
    llm = Scripted([json.dumps(_full_reply(order, level))])
    with pytest.raises(qa_brief.QaRootInsideProduct):
        qa_brief.write_qa_brief(product, inside, llm, build_id="b", reply_returns=2)
    assert not (inside / "QA_BRIEF.json").exists() and llm.seen == []


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_unapproved_plan_and_other_build_write_nothing(tmp_path, level):
    product, qa, order, sha = _make(tmp_path, level, 2, 3, "b")
    llm = Scripted([json.dumps(_full_reply(order, level))] * 2)
    with pytest.raises(qa_brief.BuildIdMismatch):
        qa_brief.write_qa_brief(product, qa, llm, build_id="other", reply_returns=2)
    (product / "docs/WORK_PLAN.md").write_bytes((PLAN + "edited").encode())
    with pytest.raises(plan_review.PlanNotApproved):
        qa_brief.write_qa_brief(product, qa, llm, build_id="b", reply_returns=2)
    assert not (qa / "QA_BRIEF.json").exists() and llm.seen == []


@pytest.mark.parametrize("sub", ["one", "two"])
def test_sealed_root_returns_resolved_outside_path(tmp_path, sub):
    got = qa_brief.sealed_root(tmp_path / "p", tmp_path / sub)
    assert got == (tmp_path / sub).resolve()
    with pytest.raises(qa_brief.QaRootInsideProduct):
        qa_brief.sealed_root(tmp_path / "p", tmp_path / "p" / sub)


@pytest.mark.parametrize("bid,sha", [("x", "y"), ("build", "plan")])
def test_seed_differs_per_input_and_refuses_empty(bid, sha):
    a, b = qa_brief.qa_seed(bid, sha), qa_brief.qa_seed(bid, sha + "z")
    assert a == hashlib.sha256((bid + sha).encode()).hexdigest() and a != b
    for args in (("", sha), (bid, "")):
        with pytest.raises(qa_brief.QaInputMissing):
            qa_brief.qa_seed(*args)


@pytest.mark.parametrize("level,n_caps,n_lines", [("prototype", 2, 5), ("pilot", 3, 3)])
def test_targets_count_and_unknown_level(tmp_path, level, n_caps, n_lines):
    _, _, order, _ = _make(tmp_path, level, n_caps, n_lines, "b")
    got = qa_brief.coverage_targets(order, level)
    env = [e for e in levels.environment_items(level) if e.get("proof") != qa_brief.BOOT_RECEIPT_PROOF]
    assert len(got) == n_lines + len(levels.not_at_this_level(level)) + len(env)
    assert len({t.key for t in got}) == len(got)
    with pytest.raises(qa_brief.UnknownBuildLevel):
        qa_brief.coverage_targets(order, "no-such-level")


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_check_reply_refuses_each_kind_of_fault(tmp_path, level):
    _, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    targets = qa_brief.coverage_targets(order, level)
    good = _full_reply(order, level)
    assert qa_brief.check_qa_reply(json.dumps(good), targets).grading[0].id == "g0"

    def mutate(fn):
        r = json.loads(json.dumps(good)); fn(r); return r

    faults = [
        # a cover that points at no real target
        mutate(lambda r: r["grading"][0]["covers"].__setitem__(0, {"capability_id": "cap_1", "requirement": 9})),
        # a grading item with no evidence
        mutate(lambda r: r["grading"][0].pop("evidence")),
        # a duplicate grading id
        mutate(lambda r: r["grading"][1].update(id="g0")),
        # an extra field the shape forbids
        mutate(lambda r: r["grading"][0].update(extra=1)),
        # an empty covers list
        mutate(lambda r: r["grading"][0].update(covers=[])),
        # a target left uncovered (a coverage gap, still a QaError)
        mutate(lambda r: r["grading"].pop(0)),
    ]
    for bad in faults:
        with pytest.raises(qa_brief.QaError):
            qa_brief.check_qa_reply(bad, targets)


@pytest.mark.parametrize("level,caps,lines", [("prototype", 2, 3), ("pilot", 3, 4)])
def test_fingerprint_ignores_ids_and_sees_content(tmp_path, level, caps, lines):
    _, _, order, _ = _make(tmp_path / level, level, caps, lines, "b")
    t = qa_brief.coverage_targets(order, level)
    a = qa_brief.check_qa_reply(_full_reply(order, level), t)
    renamed = _full_reply(order, level)
    for i, it in enumerate(renamed["grading"]):
        it["id"] = f"z{i}"
    b = qa_brief.check_qa_reply(renamed, t)
    changed = _full_reply(order, level)
    changed["grading"][0]["criterion"] = "a different criterion"
    c = qa_brief.check_qa_reply(changed, t)
    assert qa_brief.fingerprint(a.grading) == qa_brief.fingerprint(b.grading)
    assert qa_brief.fingerprint(a.grading) != qa_brief.fingerprint(c.grading)


def test_load_refuses_missing_and_tampered_brief(tmp_path):
    with pytest.raises(qa_brief.QaBriefNotFound):
        qa_brief.load_qa_brief(tmp_path / "nowhere")
    product, qa, order, _ = _make(tmp_path, "prototype", 2, 3, "b")
    path = qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(_full_reply(order, "prototype"))]), build_id="b", reply_returns=0)
    doc = json.loads(path.read_text())
    doc["grading"][0]["criterion"] = "tampered after sealing"
    path.write_text(json.dumps(doc))
    with pytest.raises(qa_brief.QaError):
        qa_brief.load_qa_brief(qa)


def _seal_as_written(doc):
    """The seal as the Factory of any day made it: over the lists as they stand in the file."""
    body = {"grading": [{k: v for k, v in item.items() if k != "id"} for item in doc["grading"]], "testing_sha256": doc["testing_sha256"]}
    if doc["settings"]:
        body["settings"] = [{k: v for k, v in setting.items() if v is not None} for setting in doc["settings"]]
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _sealed_doc(tmp_path, level, n_caps, n_lines, build_id):
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id, plan=PLAN + "The deploy sets `SHOP_NAME`.\n")
    reply = {**_full_reply(order, level), "settings": [{"name": "SHOP_NAME", "value": f"shop of {build_id}"}]}
    path = qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=build_id, reply_returns=0)
    return qa, path, json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("field", [name for name in qa_brief.Cover.model_fields if name != "unassigned"])
@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_brief_sealed_before_a_field_was_there_still_matches_its_seal(tmp_path, level, n_caps, n_lines, build_id, field):
    """Every brief sealed before a cover got a new field was refused, though nobody had touched it."""
    qa, path, doc = _sealed_doc(tmp_path, level, n_caps, n_lines, build_id)
    before = [item.criterion for item in qa_brief.load_grading_list(qa)]
    for item in doc["grading"]:
        item["covers"] = [{k: v for k, v in cover.items() if k != field or v is not None} for cover in item["covers"]]
    doc["fingerprint"] = _seal_as_written(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert [item.criterion for item in qa_brief.load_qa_brief(qa).grading] == before
    assert "test_the_app_boots" in qa_brief.load_testing_module(qa)


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_brief_sealed_before_safety_was_asked_for_still_loads(tmp_path, level, n_caps, n_lines, build_id):
    qa, path, doc = _sealed_doc(tmp_path, level, n_caps, n_lines, build_id)
    doc.pop("safety", None)
    doc["stories"][0]["tries"] = ["[a1]", "r1 POST /x", "a99"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    brief = qa_brief.load_qa_brief(qa)
    assert brief.safety is None and brief.stories[0].tries == ["a1", "r1", "a99"] and brief.fingerprint == doc["fingerprint"]


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_brief_sealed_before_the_reason_had_its_one_word_still_loads(tmp_path, level, n_caps, n_lines, build_id):
    qa, path, doc = _sealed_doc(tmp_path, level, n_caps, n_lines, build_id)
    doc["not_tried"] = [{"answer": "a1", "why": "the Architect's own reason"}]
    path.write_text(json.dumps(doc), encoding="utf-8")
    brief = qa_brief.load_qa_brief(qa)
    assert [(e.answer, e.kind) for e in brief.not_tried] == [("a1", None)] and brief.fingerprint == doc["fingerprint"]


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_brief_sealed_today_matches_with_its_empty_fields_and_under_other_ids(tmp_path, level, n_caps, n_lines, build_id):
    qa, path, doc = _sealed_doc(tmp_path, level, n_caps, n_lines, build_id)
    assert all(cover["document_part"] is None for item in doc["grading"] for cover in item["covers"])
    assert doc["settings"][0]["from_value"] is None and doc["fingerprint"] == _seal_as_written(doc)
    for n, item in enumerate(doc["grading"]):
        item["id"] = f"other_{n}"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert qa_brief.load_qa_brief(qa).fingerprint == doc["fingerprint"]


def _another_criterion(doc):
    doc["grading"][-1]["criterion"] = "changed after sealing"


def _another_start_value(doc):
    doc["settings"][0]["value"] = "changed after sealing"


def _other_tests(doc):
    doc["testing_sha256"] = "0" * 64


def _a_field_taken_out(doc):
    del doc["grading"][0]["covers"][0]["document_part"]


@pytest.mark.parametrize("change", [_another_criterion, _another_start_value, _other_tests, _a_field_taken_out])
@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_brief_changed_after_sealing_is_refused(tmp_path, level, n_caps, n_lines, build_id, change):
    qa, path, doc = _sealed_doc(tmp_path, level, n_caps, n_lines, build_id)
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(qa_brief.QaError, match="the fingerprint does not match"):
        qa_brief.load_qa_brief(qa)


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_brief_in_another_form_is_refused_by_field_and_none_of_its_text_is_told(tmp_path, level, n_caps, n_lines, build_id):
    qa, path, doc = _sealed_doc(tmp_path, level, n_caps, n_lines, build_id)
    secret = doc["grading"][0]["criterion"]
    doc["testing"] = [{"probe": secret}]
    del doc["testing_sha256"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(qa_brief.QaError, match="not in the form this Factory reads") as refused:
        qa_brief.load_qa_brief(qa)
    said = str(refused.value)
    assert "testing_sha256: missing" in said and "testing: extra_forbidden" in said and secret not in said
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(qa_brief.QaError, match="not readable text"):
        qa_brief.load_qa_brief(qa)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_blind_leaks_reports_missing_sentence_and_copied_text(tmp_path, level):
    product, qa, order, _ = _make(tmp_path, level, 2, 3, "b")
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(_full_reply(order, level))]), build_id="b", reply_returns=0)
    blind = f"# brief\n{qa_brief.BLIND_SENTENCE}\n"
    assert qa_brief.blind_leaks(blind, qa) == []
    assert qa_brief.blind_leaks("# brief\n", qa) == ["the blind sentence is missing"]
    leaked = blind + "crit 0 and ev 0"
    out = qa_brief.blind_leaks(leaked, qa)
    assert any("g0: criterion" in x for x in out) and any("g0: evidence" in x for x in out)
    # text that is already in the user's own order is the Writer's input, not a leak
    assert qa_brief.blind_leaks(leaked, qa, order_text="crit 0 and ev 0") == []


@pytest.mark.parametrize("cover", [
    {"capability_id": "cap_1"},
    {"requirement": 0},
    {"unassigned": 0, "level_item": 0},
    {"capability_id": "cap_1", "requirement": 0, "level_item": 0},
    {"environment": ""},
    {"environment": "x", "level_item": 0},
    {},
])
def test_a_cover_must_be_exactly_one_form(tmp_path, cover):
    _, _, order, _ = _make(tmp_path, "prototype", 2, 3, "b")
    targets = qa_brief.coverage_targets(order, "prototype")
    reply = _full_reply(order, "prototype")
    reply["grading"][0]["covers"] = [cover]
    with pytest.raises(qa_brief.QaError):
        qa_brief.check_qa_reply(reply, targets)


# ---- environment targets (ORDERS_ENGINE59 section 22: "present and valid" is the Grader's judgment) ----

ENV_CASES = [("prototype", 0), ("pilot", 2)]


def _env_targets(targets):
    return [t for t in targets if t.key.startswith("environment:")]


def _boot_proved(level):
    return [e["id"] for e in levels.environment_items(level) if e.get("proof") == qa_brief.BOOT_RECEIPT_PROOF]


@pytest.mark.parametrize("level", levels.level_ids())
def test_every_level_has_an_environment_item_the_boot_receipt_proves(level):
    assert len(_boot_proved(level)) == 1


@pytest.mark.parametrize(
    "items,expected",
    [
        (
            [{"id": "env_a", "text": "A ready.", "proof": "boot_receipt"}, {"id": "env_b", "text": "B ready."}],
            [("environment:env_b", "B ready.")],
        ),
        (
            [{"id": "env_a", "text": "A ready."}, {"id": "env_b", "text": "B ready.", "proof": "boot_receipt"}],
            [("environment:env_a", "A ready.")],
        ),
        (
            [{"id": "env_a", "text": "A ready."}, {"id": "env_b", "text": "B ready.", "proof": "other_fact"}],
            [("environment:env_a", "A ready."), ("environment:env_b", "B ready.")],
        ),
    ],
)
def test_the_left_out_environment_item_is_read_from_its_proof_not_its_id(tmp_path, monkeypatch, items, expected):
    _, _, order, _ = _make(tmp_path, "pilot", 2, 3, "b")
    monkeypatch.setattr(levels, "environment_items", lambda level_id: [dict(i) for i in items])
    env = _env_targets(qa_brief.coverage_targets(order, "pilot"))
    assert [(t.key, t.text) for t in env] == expected


@pytest.mark.parametrize("level,n_env", ENV_CASES)
def test_environment_targets_are_the_level_items_the_boot_does_not_prove(tmp_path, level, n_env):
    _, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    env = _env_targets(qa_brief.coverage_targets(order, level))
    assert len(env) == n_env
    expected = [
        (qa_brief.environment_key(e["id"]), e["text"])
        for e in levels.environment_items(level)
        if e.get("proof") != qa_brief.BOOT_RECEIPT_PROOF
    ]
    assert [(t.key, t.text) for t in env] == expected
    assert all(qa_brief.environment_key(i) not in [t.key for t in env] for i in _boot_proved(level))
    assert all(t.key == "environment:" + t.key.split(":", 1)[1] for t in env)


@pytest.mark.parametrize("level,n_env", ENV_CASES)
def test_chain_environment_targets_reach_the_llm_and_the_brief(tmp_path, level, n_env):
    product, qa, order, _ = _make(tmp_path, level, 2, 3, "b-env")
    llm = Scripted([json.dumps(_full_reply(order, level))])
    qa_brief.write_qa_brief(product, qa, llm, build_id="b-env", reply_returns=0)
    prompt = llm.seen[0][1]["content"]
    for e in levels.environment_items(level):
        line = f"[{qa_brief.environment_key(e['id'])}] {e['text']}"
        assert (line in prompt) == (e.get("proof") != qa_brief.BOOT_RECEIPT_PROOF)
    covered = [
        c.environment for g in qa_brief.load_grading_list(qa) for c in g.covers if c.environment is not None
    ]
    assert len(covered) == n_env


@pytest.mark.parametrize("level,n_env", ENV_CASES)
def test_environment_gap_goes_back_named_and_is_never_filled(tmp_path, level, n_env):
    product, qa, order, _ = _make(tmp_path, level, 2, 3, "b-gap")
    bad = _full_reply(order, level)
    bad["grading"] = [g for g in bad["grading"] if "environment" not in g["covers"][0]]
    good = _full_reply(order, level)
    llm = Scripted([json.dumps(bad), json.dumps(good)])
    qa_brief.write_qa_brief(product, qa, llm, build_id="b-gap", reply_returns=1)
    assert len(llm.seen) == 1 + (n_env > 0)
    if n_env:
        refusal = llm.seen[1][-1]["content"]
        for t in _env_targets(qa_brief.coverage_targets(order, level)):
            assert t.key in refusal and t.text in refusal


@pytest.mark.parametrize("level,n_env", ENV_CASES)
def test_an_environment_item_no_grading_item_covers_is_refused_as_the_graders(tmp_path, level, n_env):
    """An environment item is judged by the Grader, so it must be covered by a
    Grading item. A reply that covers it nowhere (the generated tests never cover
    an environment item) is refused, naming the Grader and the item."""
    _, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    targets = qa_brief.coverage_targets(order, level)
    reply = _full_reply(order, level)
    removed = [g["covers"][0] for g in reply["grading"] if "environment" in g["covers"][0]]
    reply["grading"] = [g for g in reply["grading"] if "environment" not in g["covers"][0]]
    if n_env:
        with pytest.raises(qa_brief.CoverageGap) as err:
            qa_brief.check_qa_reply(reply, targets)
        assert "Grader" in str(err.value)
        assert all(qa_brief.environment_key(c["environment"]) in str(err.value) for c in removed)
    else:
        assert qa_brief.check_qa_reply(reply, targets).grading


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_an_environment_id_the_level_lacks_is_not_a_target(tmp_path, level):
    _, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    targets = qa_brief.coverage_targets(order, level)
    for env_id in _boot_proved(level) + ["no_such_item"]:
        reply = _full_reply(order, level)
        reply["grading"][0]["covers"].append({"environment": env_id})
        with pytest.raises(qa_brief.QaError) as err:
            qa_brief.check_qa_reply(reply, targets)
        assert "not a target" in str(err.value)


# ---- seat calibration points 15, 16, 18 and 19 (seat run of 12 Dec) ----------------


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_qa_messages_teach_fields_go_ahead_and_store_gate_and_show_each_capability(tmp_path, level, n_caps, n_lines, build_id):
    """Points 15, 16 and 19: the teaching lines are there, and each requirement target
    shows its capability's statement; a line no capability carries shows none."""
    _, _, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    caps = [c.model_copy(update={"description": f"statement of {c.id}"}) for c in order.capabilities]
    order = order.model_copy(update={"capabilities": caps})
    targets = qa_brief.coverage_targets(order, level)
    system, user = (m["content"] for m in qa_brief.qa_messages(order, PLAN, level, "s", targets))
    assert "code generates it from the approved plan" in system and "Do not write a test of one route" in system
    assert "asks for nothing to build (a go-ahead, or who will try the product)" in system
    assert "A block-unchanged check (a fetched block against the Store's copy) is the Store gate's, not a Grading item" in system
    assert "Neither the criterion nor the evidence asks\n  that a Store block, a package or one way of building be used" in system
    assert "the country, the currency or a rate a route works a figure out with" in system
    assert "a country and a currency are the ones the user stated" in system
    for cap in caps:
        for index, text in enumerate(cap.requirements):
            assert f"- [{qa_brief.requirement_key(cap.id, index)}] ({cap.id}: statement of {cap.id}) {text}" in user
    for index, text in enumerate(order.unassigned_requirements):
        assert f"- [{qa_brief.unassigned_key(index)}] {text}" in user
    assert all(t.text == t.text.strip() and "statement of" not in t.text for t in targets)


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_check_qa_reply_names_every_fault_in_one_return(tmp_path, level, n_caps, n_lines, build_id):
    """Point 18. Wrong move (seat): an invented cover AND a dropped requirement. Both
    faults come back in one numbered return; the next reply, corrected, is taken."""
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    targets = qa_brief.coverage_targets(order, level)
    good = _full_reply(order, level)
    dropped = json.dumps({"capability_id": "cap_1", "requirement": 0}, sort_keys=True)
    bad = _full_reply(order, level, drop=(dropped,))
    bad["grading"][0]["covers"].append({"capability_id": "cap_invented", "requirement": 0})
    with pytest.raises(qa_brief.QaError) as err:
        qa_brief.check_qa_reply(bad, targets)
    assert not isinstance(err.value, qa_brief.CoverageGap)
    text = str(err.value)
    assert text.startswith("1) item ") and "requirement:cap_invented:0, which is not a target" in text
    assert "2) not covered: [requirement:cap_1:0]" in text
    gap_only = _full_reply(order, level, drop=(dropped,))
    with pytest.raises(qa_brief.CoverageGap) as gap:
        qa_brief.check_qa_reply(gap_only, targets)
    assert str(gap.value).startswith("1) not covered: [requirement:cap_1:0]") and "2)" not in str(gap.value)
    llm = Scripted([json.dumps(bad), json.dumps(good)])
    qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=1)
    returned = llm.seen[1][-1]["content"]
    assert returned.startswith("Your reply was returned: 1) item ") and "2) not covered" in returned
    assert qa_brief.numbered(["a", "b", "c"]) == "1) a 2) b 3) c"


# ---- the seal covers the settings and the generated tests; every target is graded


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_the_seal_covers_the_settings_and_the_generated_tests(tmp_path, level, n_caps, n_lines, build_id):
    _, _, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    targets = qa_brief.coverage_targets(order, level)
    named = _full_reply(order, level)
    named["settings"] = [{"name": "WORK_PLAN", "value": f"value-{n_caps}"}]
    reply = qa_brief.check_qa_reply(named, targets, PLAN)
    bare = qa_brief.fingerprint(reply.grading)
    with_settings = qa_brief.fingerprint(reply.grading, reply.settings)
    with_tests = qa_brief.fingerprint(reply.grading, reply.settings, build_id * 8)
    assert len({bare, with_settings, with_tests}) == 3
    unnamed = _full_reply(order, level)
    unnamed["settings"] = [{"name": f"NOT_IN_THE_PLAN_{n_lines}", "value": "v"}]
    with pytest.raises(qa_brief.QaError, match="names no such setting"):
        qa_brief.check_qa_reply(unnamed, targets, PLAN)
    assert qa_brief.check_qa_reply(unnamed, targets).settings[0].name == f"NOT_IN_THE_PLAN_{n_lines}"


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
@pytest.mark.parametrize("gone", [qa_gen.QA_TESTING_MODULE_NAME, qa_gen.QA_TESTING_MANIFEST_NAME])
def test_a_sealed_testing_list_that_is_changed_or_missing_is_refused(tmp_path, level, n_caps, n_lines, build_id, gone):
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(_full_reply(order, level))]), build_id=build_id, reply_returns=0)
    module = qa / qa_gen.QA_TESTING_MODULE_NAME
    sealed = module.read_text(encoding="utf-8")
    assert qa_brief.load_testing_module(qa) == sealed
    module.write_text(sealed + "\n# changed after sealing\n", encoding="utf-8")
    with pytest.raises(qa_brief.QaError, match="do not match the brief's seal"):
        qa_brief.load_testing_module(qa)
    module.write_text(sealed, encoding="utf-8")
    (qa / gone).unlink()
    with pytest.raises(qa_brief.QaError, match="missing"):
        qa_brief.load_testing_module(qa)
    if gone == qa_gen.QA_TESTING_MANIFEST_NAME:
        with pytest.raises(qa_brief.QaError, match="manifest is missing"):
            qa_brief.load_testing_manifest(qa)
    else:
        assert qa_brief.load_testing_manifest(qa)


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_target_is_covered_by_a_generated_test_or_a_grading_item_as_before(tmp_path, level, n_caps, n_lines, build_id):
    """The rule the two lists always had: a target is covered by an item of
    either list. The Architect is shown which targets the generated tests
    cover; a reply that grades none of those is accepted, and a reply that
    leaves out a target no test covers goes back."""
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id, tested_capability="cap_1")
    tested = [json.dumps({"capability_id": "cap_1", "requirement": i}, sort_keys=True)
              for i in range(len(order.capabilities[0].requirements))]
    other = next(c for c in order.capabilities if c.id != "cap_1")
    untested = json.dumps({"capability_id": other.id, "requirement": 0}, sort_keys=True)
    llm = Scripted([json.dumps(_full_reply(order, level, drop=tested + [untested])),
                    json.dumps(_full_reply(order, level, drop=tested))])
    qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=1)
    assert len(llm.seen) == 2
    back = llm.seen[1][-1]["content"]
    assert "not covered" in back and qa_brief.requirement_key(other.id, 0) in back
    assert qa_brief.requirement_key("cap_1", 0) not in back
    shown = llm.seen[0][1]["content"].splitlines()
    marked = [line for line in shown if line.endswith("[the generated tests already cover this]")]
    assert len(marked) == len(tested) and all(line.startswith("- [" + qa_brief.requirement_key("cap_1", 0)[:-1]) for line in marked)
    graded = {qa_brief.cover_key(c) for item in qa_brief.load_qa_brief(qa).grading for c in item.covers}
    assert qa_brief.requirement_key("cap_1", 0) not in graded and qa_brief.requirement_key(other.id, 0) in graded


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_a_feature_the_architect_added_is_a_target_an_item_can_name(tmp_path, level):
    """It quotes no line of the user's, so it had no target: an item about it was "not a target"
    in every reply and the build stopped (24 Dec)."""
    _, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    added = order.capabilities[0].model_copy(update={"id": "keeps_a_trail", "description": "Who changed what", "requirements": []})
    order = order.model_copy(update={"capabilities": [*order.capabilities, added]})
    targets = qa_brief.coverage_targets(order, level)
    key = qa_brief.requirement_key("keeps_a_trail", 0)
    assert [t.text for t in targets if t.key == key] == ["Who changed what"]
    reply = _full_reply(order, level)
    covers = {"capability_id": "keeps_a_trail", "requirement": 0}
    if not any(covers in item["covers"] for item in reply["grading"]):
        with pytest.raises(qa_brief.CoverageGap, match="Who changed what"):
            qa_brief.check_qa_reply(reply, targets)
        reply["grading"].append({**reply["grading"][0], "id": "trail", "covers": [covers]})
    assert qa_brief.check_qa_reply(reply, targets).grading


NO_ROUTE = {"id": "nowhere", "covers": [], "steps": [{"name": "one", "call": "POST /nowhere", "expect": [{"field": "ok", "equals": True}]}]}
WRONG_STORIES = [NO_ROUTE, {"id": "shapeless"}, "not a story", {**NO_ROUTE, "id": "covers_nothing_real", "covers": [{"unassigned": 99}]}]


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
@pytest.mark.parametrize("wrong", WRONG_STORIES)
def test_a_story_that_cannot_be_run_falls_away_after_the_returns_and_ends_no_build(tmp_path, level, n_caps, n_lines, build_id, wrong):
    """A story holds no build, and one that could not be run refused the whole reply until the build ended."""
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    good = _full_reply(order, level)
    llm = Scripted([{**good, "stories": [wrong, *good["stories"]]}] * 3)
    qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=2)
    assert len(llm.seen) == 3  # each return is still asked for
    brief = qa_brief.load_qa_brief(qa)
    assert [s.id for s in brief.stories] == ["asked_twice"] and [g.criterion for g in brief.grading] == [g["criterion"] for g in good["grading"]]
    alone = Scripted([{**good, "stories": [wrong]}])
    qa_brief.write_qa_brief(product, qa, alone, build_id=build_id, reply_returns=0)
    assert qa_brief.load_qa_brief(qa).stories == []


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_a_list_that_leaves_a_target_out_is_still_refused_beside_a_wrong_story(tmp_path, level, n_caps, n_lines, build_id):
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    short = _full_reply(order, level, drop=(json.dumps({"level_item": 0}, sort_keys=True),))
    with pytest.raises(qa_brief.QaRefused):
        qa_brief.write_qa_brief(product, qa, Scripted([{**short, "stories": [NO_ROUTE]}]), build_id=build_id, reply_returns=0)
    assert not (qa / "QA_BRIEF.json").exists()

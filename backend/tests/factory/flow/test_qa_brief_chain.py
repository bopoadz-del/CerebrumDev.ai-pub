"""Step 6 chain: approved plan + order on disk -> scripted Architect LLM -> QA_BRIEF.json read back.

Functions covered (module app.factory.flow.qa_brief): write_qa_brief, sealed_root, qa_seed,
coverage_targets, qa_messages, check_qa_reply, uncovered, fingerprint, load_qa_brief,
load_testing_list, load_grading_list, blind_leaks, cover_key. Synthetic ids; no model is called.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import app.factory.flow.qa_brief as qa_brief
from app.factory.flow import architect_order, levels, plan_review

PLAN = "# WORK_PLAN\n## File manifest\n- `a.py`: x. Capability: cap_1\n"


def _make(tmp_path: Path, level: str, n_caps: int, n_lines: int, build_id: str, plan: str = PLAN):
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
    (product / plan_review.BRIEF_RELPATH).write_text("# BUILD_BRIEF\n", encoding="utf-8")
    plan_review.write_review(
        product,
        plan_review.PlanReview(
            level=level,
            decision="approved",
            build_id=build_id,
            approved_plan_sha256=sha,
            approved_order_sha256=plan_review.sha256_of(product / architect_order.ORDER_RELPATH),
            approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
            coder_trace="absent",
            rounds=[],
        ),
    )
    return product, qa, order, sha


def _full_reply(order, level, drop=()):
    keys = [{"capability_id": c.id, "requirement": i} for c in order.capabilities for i in range(len(c.requirements))]
    keys += [{"unassigned": i} for i in range(len(order.unassigned_requirements))]
    gradings = [{"level_item": i} for i in range(len(levels.not_at_this_level(level)))]
    keys = [k for k in keys if json.dumps(k, sort_keys=True) not in drop]
    testing = [
        {
            "id": f"t{n}",
            "covers": [k],
            "probe": {"kind": "http", "method": "GET", "path": f"/r{n}"},
            "expect": {"status": 200},
        }
        for n, k in enumerate(keys)
    ]
    grading = [
        {"id": f"g{n}", "covers": [k], "criterion": f"crit {n}", "evidence": f"ev {n}"}
        for n, k in enumerate(gradings)
    ]
    grading.append({"id": "g_x", "covers": [], "criterion": "crit extra", "evidence": "ev extra"})
    grading[-1]["covers"] = gradings[:1] or keys[:1]
    return {"testing": testing, "grading": grading}


class Scripted:
    def __init__(self, replies):
        self.replies, self.seen = list(replies), []

    def __call__(self, messages):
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
    assert [t.id for t in qa_brief.load_testing_list(qa)] == [t["id"] for t in reply["testing"]]
    assert [g.criterion for g in qa_brief.load_grading_list(qa)] == [g["criterion"] for g in reply["grading"]]
    assert brief.seed in llm.seen[0][1]["content"]
    for line in order.unassigned_requirements + [r for c in order.capabilities for r in c.requirements]:
        assert line in llm.seen[0][1]["content"]
    for item in levels.not_at_this_level(level):
        assert item in llm.seen[0][1]["content"]
    assert len(llm.seen) == 1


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
    assert len(qa_brief.load_testing_list(qa)) == len(good["testing"])


@pytest.mark.parametrize("level,n_caps,n_lines,build_id", CASES)
def test_allowance_spent_refuses_and_writes_nothing(tmp_path, level, n_caps, n_lines, build_id):
    product, qa, order, _ = _make(tmp_path, level, n_caps, n_lines, build_id)
    llm = Scripted(["not json"] * 5)
    with pytest.raises(qa_brief.QaRefused) as err:
        qa_brief.write_qa_brief(product, qa, llm, build_id=build_id, reply_returns=1)
    assert err.value.attempts == 2 and len(llm.seen) == 2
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
    assert len(got) == n_lines + len(levels.not_at_this_level(level))
    assert len({t.key for t in got}) == len(got)
    with pytest.raises(qa_brief.UnknownBuildLevel):
        qa_brief.coverage_targets(order, "no-such-level")


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_check_reply_refuses_each_kind_of_fault(tmp_path, level):
    _, _, order, _ = _make(tmp_path, level, 2, 3, "b")
    targets = qa_brief.coverage_targets(order, level)
    good = _full_reply(order, level)
    assert qa_brief.check_qa_reply(json.dumps(good), targets).testing[0].id == "t0"
    def mutate(fn):
        r = json.loads(json.dumps(good)); fn(r); return r
    faults = [
        mutate(lambda r: r["testing"][0]["probe"].update(kind="grpc")),
        mutate(lambda r: r["testing"][0]["expect"].update(exit_code=0)),
        mutate(lambda r: r["testing"][0]["expect"].clear()),
        mutate(lambda r: r["testing"][0]["covers"].__setitem__(0, {"capability_id": "cap_1", "requirement": 9})),
        mutate(lambda r: r["testing"][1].update(id="t0")),
        mutate(lambda r: r["testing"][0].update(extra=1)),
    ]
    for bad in faults:
        with pytest.raises(qa_brief.QaError):
            qa_brief.check_qa_reply(bad, targets)
    cmd = mutate(lambda r: r["testing"][0].update(probe={"kind": "command", "argv": ["x"], "timeout_s": 5}, expect={"exit_code": 0}))
    assert qa_brief.check_qa_reply(cmd, targets).testing[0].probe.kind == "command"


@pytest.mark.parametrize("level,caps,lines", [("prototype", 2, 3), ("pilot", 3, 4)])
def test_fingerprint_ignores_ids_and_sees_content(tmp_path, level, caps, lines):
    if True:
        _, _, order, _ = _make(tmp_path / level, level, caps, lines, "b")
        t = qa_brief.coverage_targets(order, level)
        a = qa_brief.check_qa_reply(_full_reply(order, level), t)
        renamed = _full_reply(order, level)
        for i, it in enumerate(renamed["testing"]):
            it["id"] = f"z{i}"
        b = qa_brief.check_qa_reply(renamed, t)
        changed = _full_reply(order, level)
        changed["testing"][0]["expect"]["status"] = 201
        c = qa_brief.check_qa_reply(changed, t)
        assert qa_brief.fingerprint(a.testing, a.grading) == qa_brief.fingerprint(b.testing, b.grading)
        assert qa_brief.fingerprint(a.testing, a.grading) != qa_brief.fingerprint(c.testing, c.grading)


def test_load_refuses_missing_and_tampered_brief(tmp_path):
    with pytest.raises(qa_brief.QaBriefNotFound):
        qa_brief.load_qa_brief(tmp_path / "nowhere")
    product, qa, order, _ = _make(tmp_path, "prototype", 2, 3, "b")
    path = qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(_full_reply(order, "prototype"))]), build_id="b", reply_returns=0)
    doc = json.loads(path.read_text())
    doc["testing"][0]["expect"]["status"] = 500
    path.write_text(json.dumps(doc))
    with pytest.raises(qa_brief.QaError):
        qa_brief.load_qa_brief(qa)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_blind_leaks_reports_missing_sentence_and_copied_text(tmp_path, level):
    product, qa, order, _ = _make(tmp_path, level, 2, 3, "b")
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(_full_reply(order, level))]), build_id="b", reply_returns=0)
    blind = f"# brief\n{qa_brief.BLIND_SENTENCE}\n"
    assert qa_brief.blind_leaks(blind, qa) == []
    assert qa_brief.blind_leaks("# brief\n", qa) == ["the blind sentence is missing"]
    leaked = blind + "check /r0 and crit 0"
    out = qa_brief.blind_leaks(leaked, qa)
    assert any("t0: path" in x for x in out) and any("g0: criterion" in x for x in out)
    # text that is already in the user's own order is the Writer's input, not a leak
    assert qa_brief.blind_leaks(leaked, qa, order_text="check /r0 and crit 0 /r0 crit 0") != out
    assert qa_brief.blind_leaks(blind + "/r0", qa, order_text="serves /r0") == []


@pytest.mark.parametrize("cover", [
    {"capability_id": "cap_1"},
    {"requirement": 0},
    {"unassigned": 0, "level_item": 0},
    {"capability_id": "cap_1", "requirement": 0, "level_item": 0},
    {},
])
def test_a_cover_must_be_exactly_one_form(tmp_path, cover):
    _, _, order, _ = _make(tmp_path, "prototype", 2, 3, "b")
    targets = qa_brief.coverage_targets(order, "prototype")
    reply = _full_reply(order, "prototype")
    reply["testing"][0]["covers"] = [cover]
    with pytest.raises(qa_brief.QaError):
        qa_brief.check_qa_reply(reply, targets)

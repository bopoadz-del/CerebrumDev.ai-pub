"""The two-fails count runs inside the build runner (task_fails, 3a.3).

Each WRITER pass the role names the items an agent wrote
(``state[AGENT_DISPATCHED_KEY]``); each gate rework round the runner records
the round's typed findings as fails of those items, in the build's ledger. A
second fail of one item is a take-over, a fact in the ledger; an item failed
once stays with its agent. The check ids and reasons below are made up.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import app.factory.build.task_fails as task_fails
from app.factory.blueprint import load_blueprint
from app.factory.build import brief_gates
from app.factory.build import runner as runner_mod
from app.factory.build.authority import BuildRole
from app.factory.build.findings import Finding
from app.factory.build.gates import GateResult
from app.factory.build.ledger import EventKind
from app.factory.build.roles import ROLE_IMPLEMENTATIONS
from app.factory.build.runner import RoleRunner

ROOT = Path(__file__).resolve().parents[3]
SMOKE = ROOT / "blueprints/examples/runner_smoke.yaml"
BRIEF = '{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}'


@pytest.fixture(autouse=True)
def _no_paid_calls(monkeypatch):
    monkeypatch.setenv("FACTORY_CODER_ENABLED", "0")


def _verdict(cap: str, line: int) -> GateResult:
    """One typed finding on ``cap``; another line is another failure, so the
    runner's SAME_FAILURE_TWICE stop does not end the build first."""
    finding = Finding(
        "zorblat rule broken",
        check_id=brief_gates.WRITER_CONTRACT_CHECK,
        capability_id=cap,
        file="app/zorblat.py",
        line=line,
    )
    return GateResult(
        ok=False,
        gate=brief_gates.WRITER_CONTRACT_CHECK,
        reason="zorblat_reason",
        detail=f"zorblat_reason: {finding}",
        findings=[finding],
    )


def _run(tmp_path, monkeypatch, verdicts_of, dispatch_of):
    """Real roles and gates, except: the WRITER gate answers ``verdicts_of(caps)``
    first, and the WRITER pass names ``dispatch_of(caps)`` as agent-written."""
    real_gate = runner_mod.gate_for
    queue: list = []

    def gate_for(role):
        gate = real_gate(role)
        if BuildRole(role) is not BuildRole.WRITER:
            return gate
        return lambda ctx: queue.pop(0) if queue else gate(ctx)

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)
    real_writer = ROLE_IMPLEMENTATIONS[BuildRole.WRITER]
    roles = dict(ROLE_IMPLEMENTATIONS)

    def writer(ctx):
        out = real_writer(ctx)
        ctx.state[task_fails.AGENT_DISPATCHED_KEY] = dispatch_of(caps)
        return out

    roles[BuildRole.WRITER] = writer
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", roles=roles, brief=BRIEF)
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    assert len(caps) >= 2, caps
    queue.extend(verdicts_of(caps))
    runner.run()
    return runner, caps


def _events(runner, kind):
    return [e for e in runner.ledger.events() if e.kind is kind]


@pytest.mark.parametrize("taken_ix, kept_ix", [(0, 1), (1, 0)])
def test_an_item_red_twice_is_taken_over_and_one_red_once_stays(tmp_path, stub_coder, monkeypatch, taken_ix, kept_ix):
    runner, caps = _run(
        tmp_path,
        monkeypatch,
        lambda c: [_verdict(c[taken_ix], 3), _verdict(c[kept_ix], 4), _verdict(c[taken_ix], 5)],
        lambda c: {cid: f"coder:{cid}" for cid in c},
    )
    taken, kept = caps[taken_ix], caps[kept_ix]
    fails = [(e.payload["work_item_id"], e.payload["round"]) for e in _events(runner, EventKind.TASK_FAILED)]
    assert [w for w, _ in fails] == [taken, kept, taken], fails
    # one build-wide round counter: three different rounds
    assert len({r for _, r in fails}) == 3, fails
    overs = _events(runner, EventKind.TASK_TAKEN_OVER)
    assert [e.payload["work_item_id"] for e in overs] == [taken]
    assert overs[0].payload["agent_name"] == f"coder:{taken}"
    assert overs[0].payload["build_id"] == runner.build_id
    assert overs[0].payload["plan_version"] == task_fails.plan_version_of(runner.plan)
    key = dict(build_id=runner.build_id, plan_version=task_fails.plan_version_of(runner.plan))
    with pytest.raises(task_fails.TaskRefused):
        task_fails.assert_dispatchable(runner.ledger, work_item_id=taken, **key)
    task_fails.assert_dispatchable(runner.ledger, work_item_id=kept, **key)


@pytest.mark.parametrize("dispatch", [lambda c: {}, lambda c: {c[1]: "coder:other"}])
def test_an_item_no_agent_wrote_is_nobodys_fail(tmp_path, stub_coder, monkeypatch, dispatch):
    runner, caps = _run(
        tmp_path,
        monkeypatch,
        lambda c: [_verdict(c[0], 3), _verdict(c[0], 4)],
        dispatch,
    )
    assert _events(runner, EventKind.TASK_FAILED) == []
    assert _events(runner, EventKind.TASK_TAKEN_OVER) == []
    # the rounds themselves still happened
    assert len(_events(runner, EventKind.REWORK)) >= 2


class _Cap:
    def __init__(self, cid, blocks):
        self.capability_id, self.block_ids = cid, blocks


class _Plan:
    def __init__(self, *caps):
        self.capabilities = list(caps)


@pytest.mark.parametrize(
    "a, b",
    [
        ((_Cap("x", ["b1", "b2"]), _Cap("y", [])), (_Cap("y", []), _Cap("x", ["b2", "b1"]))),
        ((_Cap("p", ["q"]),), (_Cap("p", ["q"]),)),
    ],
)
def test_plan_version_is_the_same_for_the_same_plan_in_any_order(a, b):
    assert task_fails.plan_version_of(_Plan(*a)) == task_fails.plan_version_of(_Plan(*b))
    assert len(task_fails.plan_version_of(_Plan(*a))) == 12


@pytest.mark.parametrize(
    "a, b",
    [
        ((_Cap("x", ["b1"]),), (_Cap("x", ["b2"]),)),  # another block
        ((_Cap("x", []),), (_Cap("x", []), _Cap("y", []))),  # another capability
    ],
)
def test_plan_version_changes_with_the_plan(a, b):
    assert task_fails.plan_version_of(_Plan(*a)) != task_fails.plan_version_of(_Plan(*b))


@pytest.mark.parametrize("plan", [_Plan(), object()])
def test_a_plan_with_no_capabilities_has_no_version(plan):
    with pytest.raises(ValueError):
        task_fails.plan_version_of(plan)


def _run_real_writer(tmp_path, monkeypatch, verdicts_of, agent_ixs, label, calls=None):
    """The REAL WRITER role names the agent's items itself: the coder call
    answers a body for the capabilities at ``agent_ixs`` and nothing for the
    rest, which the role writes without an agent."""
    import app.factory.build.roles_handlers as rh

    real_gate = runner_mod.gate_for
    queue: list = []
    agent_ids: set = set()

    def gate_for(role):
        gate = real_gate(role)
        if BuildRole(role) is not BuildRole.WRITER:
            return gate
        return lambda ctx: queue.pop(0) if queue else gate(ctx)

    def coder_body(ctx, cap, usable, spec, previous):
        if calls is not None:
            calls.append(cap.capability_id)
        if cap.capability_id not in agent_ids:
            return None
        return rh._capability_handler_body(cap.capability_id, usable), label

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)
    monkeypatch.setattr(rh, "_coder_body", coder_body)
    # the per-capability agent loop; the default brief dispatch is one Writer session
    monkeypatch.setenv("FACTORY_BRIEF_DISPATCH", "0")
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", brief=BRIEF)
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    agent_ids.update(caps[i] for i in agent_ixs)
    queue.extend(verdicts_of(caps))
    runner.outcome = runner.run()
    return runner, caps


@pytest.mark.parametrize("ix, label", [(0, "coder LLM (model-a)"), (1, "coder LLM (model-b)")])
def test_the_writer_role_names_the_agent_and_its_item_is_taken_over(tmp_path, stub_coder, monkeypatch, ix, label):
    runner, caps = _run_real_writer(
        tmp_path, monkeypatch, lambda c: [_verdict(c[ix], 3), _verdict(c[ix], 4)], [ix], label
    )
    overs = _events(runner, EventKind.TASK_TAKEN_OVER)
    assert [e.payload["work_item_id"] for e in overs] == [caps[ix]]
    assert overs[0].payload["agent_name"] == label
    # the other capability was written without an agent: none of its fails
    assert {e.payload["work_item_id"] for e in _events(runner, EventKind.TASK_FAILED)} == {caps[ix]}


@pytest.mark.parametrize("red_ix", [0, 1])
def test_an_item_the_writer_role_wrote_without_an_agent_is_nobodys_fail(tmp_path, stub_coder, monkeypatch, red_ix):
    runner, caps = _run_real_writer(
        tmp_path, monkeypatch, lambda c: [_verdict(c[red_ix], 3), _verdict(c[red_ix], 4)], [], "coder LLM (model-a)"
    )
    assert _events(runner, EventKind.TASK_FAILED) == []
    assert runner.state[task_fails.AGENT_DISPATCHED_KEY] == {}
    assert len(_events(runner, EventKind.REWORK)) >= 2


@pytest.mark.parametrize("ix, label", [(0, "coder LLM (model-a)"), (1, "coder LLM (model-b)")])
def test_a_third_dispatch_of_a_taken_over_item_is_refused(tmp_path, stub_coder, monkeypatch, ix, label):
    calls: list = []
    runner, caps = _run_real_writer(
        tmp_path, monkeypatch, lambda c: [_verdict(c[ix], 3), _verdict(c[ix], 4)], [ix], label, calls
    )
    # dispatched on the first pass and on the rework pass, never a third time
    assert calls.count(caps[ix]) == 2
    assert runner.state[task_fails.REFUSED_DISPATCH_KEY] == [caps[ix]]
    (over,) = runner.state[task_fails.TAKE_OVERS_KEY]
    assert (over["work_item_id"], over["agent_name"]) == (caps[ix], label)
    assert [f["fail_no"] for f in over["fails"]] == [1, 2]
    # no Writer session on this path: the refused item is not templated, the
    # WRITER phase fails with the item named (the existing fail path)
    assert runner.outcome.failed_phase is BuildRole.WRITER
    assert caps[ix] in runner.outcome.detail


@pytest.mark.parametrize("ix, label", [(0, "coder LLM (model-a)"), (1, "coder LLM (model-b)")])
def test_a_refused_item_left_unwritten_is_recorded_as_failed(tmp_path, stub_coder, monkeypatch, ix, label):
    runner, caps = _run_real_writer(
        tmp_path, monkeypatch, lambda c: [_verdict(c[ix], 3), _verdict(c[ix], 4)], [ix], label
    )
    rows = [e.payload for e in _events(runner, EventKind.TASK_FAILED)]
    # the two agent fails, then one typed row by the Writer for the abort
    assert [(r["work_item_id"], r["fail_no"], r["by"]) for r in rows] == [
        (caps[ix], 1, "agent"),
        (caps[ix], 2, "agent"),
        (caps[ix], 3, "writer"),
    ]
    assert rows[2]["check"] == task_fails.TAKE_OVER_UNWRITTEN
    assert caps[ix] in rows[2]["reason"]
    assert task_fails.state_of(
        runner.ledger,
        build_id=runner.build_id,
        plan_version=task_fails.plan_version_of(runner.plan),
        work_item_id=caps[ix],
    ) == task_fails.STATE_FAILED
    # recorded before the abort, and the build still goes down the fail path
    seq_failed = _events(runner, EventKind.TASK_FAILED)[2].seq
    (aborted,) = _events(runner, EventKind.PHASE_ABORTED)
    assert seq_failed < aborted.seq
    assert aborted.payload["location"] == caps[ix]
    assert runner.outcome.failed_phase is BuildRole.WRITER


@pytest.mark.parametrize("ix", [0, 1])
def test_an_abort_with_no_published_take_over_is_refused(tmp_path, stub_coder, monkeypatch, ix):
    runner, caps = _run_real_writer(tmp_path, monkeypatch, lambda c: [], [], "coder LLM (model-a)")
    wid = caps[ix]
    with pytest.raises(RuntimeError, match=wid):
        runner._record_take_over_failed(task_fails.TakeOverUnwritten(wid, f"{wid} unwritten"))
    assert _events(runner, EventKind.TASK_FAILED) == []


def _bare_runner(tmp_path):
    return RoleRunner(
        load_blueprint(SMOKE), tmp_path / "build", roles=dict(ROLE_IMPLEMENTATIONS), brief=BRIEF
    )


@pytest.mark.parametrize("taken_ix", [0, 1])
def test_publish_take_overs_names_only_the_item_failed_twice(tmp_path, taken_ix):
    """``RoleRunner._publish_take_overs`` reads the ledger: the item with two
    recorded fails is refused a third dispatch and published as a take-over;
    the item with one fail is not."""
    runner = _bare_runner(tmp_path)
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    taken, kept = caps[taken_ix], caps[1 - taken_ix]
    version = task_fails.plan_version_of(runner.plan)
    for item, rounds in ((taken, (1, 2)), (kept, (1,))):
        for r in rounds:
            task_fails.record_fail(
                runner.ledger, build_id=runner.build_id, plan_version=version,
                work_item_id=item, agent_name="agent-q", round_no=r,
                check="zorblat-check", reason="red",
            )
    runner._publish_take_overs()
    assert runner.state[task_fails.REFUSED_DISPATCH_KEY] == [taken]
    published = runner.state[task_fails.TAKE_OVERS_KEY]
    assert [t["work_item_id"] for t in published] == [taken]
    assert [f["fail_no"] for f in published[0]["fails"]] == [1, 2]


@pytest.mark.parametrize("dispatched", [None, {}])
def test_record_agent_fails_with_nothing_dispatched_records_nothing(tmp_path, dispatched):
    """``RoleRunner._record_agent_fails``: no agent wrote anything, so no fail
    is recorded, even on a plan with no capabilities (which has no version)."""
    runner = _bare_runner(tmp_path)
    runner.plan = _Plan()
    if dispatched is not None:
        runner.state[task_fails.AGENT_DISPATCHED_KEY] = dispatched
    finding = Finding("red", check_id="zorblat-check", capability_id="x", file="a.py", line=1)
    runner._record_agent_fails([GateResult(ok=False, gate="g", reason="r", detail="d", findings=[finding])], round_no=1)
    assert [e for e in runner.ledger.events() if e.kind is EventKind.TASK_FAILED] == []


@pytest.mark.parametrize("ix", [0, 1])
def test_record_agent_fails_counts_a_dispatched_items_finding(tmp_path, ix):
    runner = _bare_runner(tmp_path)
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    runner.state[task_fails.AGENT_DISPATCHED_KEY] = {caps[ix]: "agent-q"}
    finding = Finding("red", check_id="zorblat-check", capability_id=caps[ix], file="a.py", line=1)
    runner._record_agent_fails([GateResult(ok=False, gate="g", reason="r", detail="d", findings=[finding])], round_no=1)
    failed = [e for e in runner.ledger.events() if e.kind is EventKind.TASK_FAILED]
    assert [e.payload.get("work_item_id") for e in failed] == [caps[ix]]


def _run_writer_returning(tmp_path, monkeypatch, empty_ix, label, *, call_made):
    """The REAL WRITER role on the per-capability agent loop: the coder call
    for the capability at ``empty_ix`` returns nothing, every other one a
    body. ``call_made`` mirrors ``_coder_body``: a call that was made and came
    back empty records its failure under the item; no call records none."""
    import app.factory.build.roles_handlers as rh

    empty: set = set()

    def coder_body(ctx, cap, usable, spec, previous):
        cid = cap.capability_id
        if cid not in empty:
            return rh._capability_handler_body(cid, usable), label
        if call_made:
            ctx.state.setdefault("coder_failures", {})[cid] = "zorblat completion was empty"
        return None

    monkeypatch.setattr(rh, "_coder_body", coder_body)
    monkeypatch.setenv("FACTORY_BRIEF_DISPATCH", "0")
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", brief=BRIEF)
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    empty.add(caps[empty_ix])
    runner.outcome = runner.run()
    return runner, caps, rh


@pytest.mark.parametrize("ix, label", [(0, "coder LLM (model-a)"), (1, "coder LLM (model-b)")])
def test_a_dispatch_that_returns_nothing_is_a_fail_not_a_template(tmp_path, stub_coder, monkeypatch, ix, label):
    runner, caps, rh = _run_writer_returning(tmp_path, monkeypatch, ix, label, call_made=True)
    wid = caps[ix]
    # the dispatch is named when it is made, not only when a body came back
    dispatched = runner.state[task_fails.AGENT_DISPATCHED_KEY]
    assert dispatched[wid] == rh.PER_CAPABILITY_AGENT
    assert {v for k, v in dispatched.items() if k != wid} <= {label}
    rows = [e.payload for e in _events(runner, EventKind.TASK_FAILED)]
    assert [(r["work_item_id"], r["fail_no"], r["check"], r["agent_name"]) for r in rows] == [
        (wid, 1, task_fails.AGENT_RETURNED_NOTHING, rh.PER_CAPABILITY_AGENT)
    ]
    assert "zorblat completion was empty" in rows[0]["reason"]
    # not templated: the WRITER phase fails with the item named, after the row
    (aborted,) = _events(runner, EventKind.PHASE_ABORTED)
    assert aborted.payload["location"] == wid
    assert aborted.payload["reason"] == task_fails.AGENT_RETURNED_NOTHING
    assert _events(runner, EventKind.TASK_FAILED)[0].seq < aborted.seq
    assert runner.outcome.failed_phase is BuildRole.WRITER


@pytest.mark.parametrize("ix, label", [(0, "coder LLM (model-a)"), (1, "coder LLM (model-b)")])
def test_an_item_whose_call_was_never_made_is_no_agents_fail(tmp_path, stub_coder, monkeypatch, ix, label):
    runner, caps, _ = _run_writer_returning(tmp_path, monkeypatch, ix, label, call_made=False)
    assert caps[ix] not in runner.state[task_fails.AGENT_DISPATCHED_KEY]
    assert [
        e for e in _events(runner, EventKind.TASK_FAILED)
        if e.payload["work_item_id"] == caps[ix]
    ] == []
    assert [
        e for e in _events(runner, EventKind.PHASE_ABORTED)
        if e.payload.get("reason") == task_fails.AGENT_RETURNED_NOTHING
    ] == []


@pytest.mark.parametrize("ix, agent", [(0, "agent-q"), (1, "agent-r")])
def test_record_agent_returned_nothing_records_one_fail_of_the_item(tmp_path, ix, agent):
    """``RoleRunner._record_agent_returned_nothing``: one typed fail of the
    named item, by its agent, in the build's current round."""
    runner = _bare_runner(tmp_path)
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    runner._record_agent_returned_nothing(
        task_fails.AgentReturnedNothing(caps[ix], agent, f"{caps[ix]} came back empty")
    )
    (row,) = [e.payload for e in _events(runner, EventKind.TASK_FAILED)]
    assert (row["work_item_id"], row["agent_name"], row["check"], row["round"]) == (
        caps[ix], agent, task_fails.AGENT_RETURNED_NOTHING, 1,
    )
    assert row["plan_version"] == task_fails.plan_version_of(runner.plan)
    assert row["reason"] == f"{caps[ix]} came back empty"


# -- the default path: one Writer session is handed the whole brief ----------

ALERT_HEAD = "[SYSTEM ALERT:"


def _run_default(tmp_path, monkeypatch, verdicts_of):
    """Real roles, gates and brief dispatch (the default path, one session
    given the whole brief), except the WRITER gate answers ``verdicts_of``
    first. Returns the runner, the sorted capability ids and every brief the
    session was handed, with the REWORK rounds recorded before it."""
    import app.factory.coder as coder_mod

    real_gate = runner_mod.gate_for
    queue: list = []
    briefs: list = []
    holder: dict = {}

    def gate_for(role):
        gate = real_gate(role)
        if BuildRole(role) is not BuildRole.WRITER:
            return gate
        return lambda ctx: queue.pop(0) if queue else gate(ctx)

    session = coder_mod.generate_from_compiled_brief

    def handed(**kwargs):
        briefs.append((len(_events(holder["runner"], EventKind.REWORK)), str(kwargs.get("brief") or "")))
        return session(**kwargs)

    monkeypatch.setattr(runner_mod, "gate_for", gate_for)
    monkeypatch.setattr(coder_mod, "generate_from_compiled_brief", handed)
    monkeypatch.delenv("FACTORY_BRIEF_DISPATCH", raising=False)
    runner = RoleRunner(load_blueprint(SMOKE), tmp_path / "build", brief=BRIEF)
    holder["runner"] = runner
    caps = sorted(c.capability_id for c in runner.plan.capabilities)
    queue.extend(verdicts_of(caps))
    runner.outcome = runner.run()
    assert briefs, "the default path handed no brief to the session"
    return runner, caps, briefs


def _count(runner, wid):
    return task_fails.fail_count(
        runner.ledger,
        build_id=runner.build_id,
        plan_version=task_fails.plan_version_of(runner.plan),
        work_item_id=wid,
    )


def _no_finding(line: int) -> GateResult:
    finding = Finding(
        "zorblat infrastructure broken", check_id=brief_gates.WRITER_CONTRACT_CHECK,
        capability_id=None, file="app/zorblat.py", line=line,
    )
    return GateResult(
        ok=False, gate=brief_gates.WRITER_CONTRACT_CHECK, reason="zorblat_reason",
        detail=f"zorblat_reason: {finding}", findings=[finding],
    )


@pytest.mark.parametrize("ix", [0, 1])
def test_one_fail_on_the_default_path_counts_one_and_alerts_nothing(tmp_path, stub_coder, monkeypatch, ix):
    runner, caps, briefs = _run_default(tmp_path, monkeypatch, lambda c: [_verdict(c[ix], 3)])
    wid = caps[ix]
    # every item of the brief was handed to the one session, under its label
    handed = runner.state[task_fails.AGENT_DISPATCHED_KEY]
    assert set(caps) <= set(handed)
    assert _count(runner, wid) == 1
    (row,) = [e.payload for e in _events(runner, EventKind.TASK_FAILED)]
    assert (row["work_item_id"], row["agent_name"]) == (wid, handed[wid])
    assert _events(runner, EventKind.TASK_TAKEN_OVER) == []
    assert all(ALERT_HEAD not in text for _, text in briefs)


@pytest.mark.parametrize("ix", [0, 1])
def test_a_second_fail_of_the_same_item_puts_the_owners_line_in_the_next_brief(tmp_path, stub_coder, monkeypatch, ix):
    from app.factory.build.brief_compiler import TAKE_OVER_ALERT

    runner, caps, briefs = _run_default(
        tmp_path, monkeypatch, lambda c: [_verdict(c[ix], 3), _verdict(c[ix], 4)]
    )
    wid = caps[ix]
    label = runner.state[task_fails.AGENT_DISPATCHED_KEY][wid]
    (over,) = _events(runner, EventKind.TASK_TAKEN_OVER)
    assert (over.payload["work_item_id"], over.payload["agent_name"]) == (wid, label)
    block = TAKE_OVER_ALERT.format(agent_name=label) + "\n" + f"Work item: {wid}."
    after = [text for rounds, text in briefs if rounds >= 2]
    before = [text for rounds, text in briefs if rounds < 2]
    assert after and all(block in text for text in after)
    assert before and all(ALERT_HEAD not in text for text in before)


@pytest.mark.parametrize("first, second", [(0, 1), (1, 0)])
def test_two_items_failing_once_each_trigger_nothing(tmp_path, stub_coder, monkeypatch, first, second):
    runner, caps, briefs = _run_default(
        tmp_path, monkeypatch, lambda c: [_verdict(c[first], 3), _verdict(c[second], 4)]
    )
    assert (_count(runner, caps[first]), _count(runner, caps[second])) == (1, 1)
    assert _events(runner, EventKind.TASK_TAKEN_OVER) == []
    assert runner.state[task_fails.REFUSED_DISPATCH_KEY] == []
    assert all(ALERT_HEAD not in text for _, text in briefs)


@pytest.mark.parametrize("ix", [0, 1])
def test_a_third_fail_of_a_taken_over_item_ends_the_build_with_no_more_rework(tmp_path, stub_coder, monkeypatch, ix):
    runner, caps, _ = _run_default(
        tmp_path, monkeypatch, lambda c: [_verdict(c[ix], 3), _verdict(c[ix], 4), _verdict(c[ix], 5)]
    )
    wid = caps[ix]
    rows = [e.payload for e in _events(runner, EventKind.TASK_FAILED)]
    assert [(r["work_item_id"], r["fail_no"], r["by"]) for r in rows] == [
        (wid, 1, "agent"), (wid, 2, "agent"), (wid, 3, "writer"),
    ]
    assert task_fails.state_of(
        runner.ledger,
        build_id=runner.build_id,
        plan_version=task_fails.plan_version_of(runner.plan),
        work_item_id=wid,
    ) == task_fails.STATE_FAILED
    # the existing fail path, and no third rework round
    assert runner.outcome.ok is False
    assert task_fails.TAKEN_OVER_ITEM_FAILED in runner.outcome.detail
    assert wid in runner.outcome.detail
    assert len(_events(runner, EventKind.REWORK)) == 2


@pytest.mark.parametrize("lines", [(3,), (3, 4)])
def test_a_finding_with_no_item_id_is_not_counted(tmp_path, stub_coder, monkeypatch, lines):
    runner, caps, _ = _run_default(tmp_path, monkeypatch, lambda c: [_no_finding(n) for n in lines])
    assert len(_events(runner, EventKind.REWORK)) >= len(lines)
    assert _events(runner, EventKind.TASK_FAILED) == []

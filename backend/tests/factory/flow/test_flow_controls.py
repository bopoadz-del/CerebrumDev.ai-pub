"""The flow's Stop, Try again, restart and step log pieces, one by one, and
their two doors (``/product/coder-control`` and ``/product/flow/try-again``).

Every value test takes two or more inputs. No network, no model: the routes
are called as functions with the session guard monkeypatched at the seam."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException

import app.factory.flow.build_receipt as build_receipt
import app.factory.flow.flow_run as flow_run
import app.factory.flow.run_flow as run_flow
import app.factory.flow.step_events as step_events
import app.factory.flow_adapter as flow_adapter
import app.routers.flow_build as flow_build_router
import app.routers.session_product as session_product
from app.factory.flow.ledger import Ledger
from tests.factory.flow.role_post import role_env


def _entry(step, status="written"):
    return {"step": step, "status": status, "files": [{"file": f"S{step}", "sha256": "0" * 64}]}


def _run(root, outcome="running", steps=()):
    record = flow_run.start_run(root)
    entries = [_entry(*s) if isinstance(s, tuple) else _entry(s) for s in steps]
    flow_run.write_flow_run(root, flow_run.flow_run_record(record["build_id"], outcome, entries))
    return flow_run.load_flow_run(root)


# ---- the Stop record --------------------------------------------------------


@pytest.mark.parametrize(
    "press,expected",
    [(None, False), ("stop", True), ("clear", False), ("stop_then_clear", False)],
)
def test_stop_requested_reads_the_run_record(tmp_path, press, expected):
    root = tmp_path / "product"
    root.mkdir()
    if press in ("stop", "stop_then_clear"):
        build_receipt.request_stop(root, by="acct", at=5.0)
    if press in ("clear", "stop_then_clear"):
        build_receipt.clear_stop(root)
    assert build_receipt.stop_requested(root) is expected


@pytest.mark.parametrize("text", ["not json", '{"requested": "yes"}'])
def test_an_unreadable_stop_record_is_not_read_as_no_stop(tmp_path, text):
    root = tmp_path / "product"
    folder = build_receipt.run_record_dir(root)
    folder.mkdir(parents=True)
    (folder / "stop.json").write_text(text, encoding="utf-8")
    with pytest.raises(build_receipt.ReceiptInvalid):
        build_receipt.stop_requested(root)


@pytest.mark.parametrize("by,at", [("acct-1", 10.0), (None, None)])
def test_the_stop_record_keeps_who_and_when(tmp_path, by, at):
    root = tmp_path / "product"
    build_receipt.request_stop(root, by=by, at=at)
    record = build_receipt.stop_record(root)
    assert (record.requested, record.by, record.at) == (True, by, at)


# ---- the run record: next step, end, reopen ---------------------------------


@pytest.mark.parametrize(
    "outcome,steps,expected",
    [
        ("running", [], 2),
        ("running", [2, 3], 4),
        ("running", [2, 3, 4, (5, "approved")], 6),
        ("plan_blocked", [2, 3, 4, (5, "blocked")], None),
        ("running", [2, 3, 4, (5, "blocked")], None),
        ("running", [2, 3, 4, (5, "approved"), 6, (7, "BUILT"), (8, "RETRY")], 7),
        ("running", [2, 3, 4, (5, "approved"), 6, (7, "BUILT"), (8, "PASS")], 9),
        ("held_qa", [2, 3, 4, (5, "approved"), 6, (7, "BUILT"), (8, "HOLD")], None),
        ("store_green", [2, 3, 4, (5, "approved"), 6, (7, "BUILT"), (8, "PASS"), (9, "STORE_GREEN")], None),
        ("owner_stopped", [2, 3], None),
    ],
)
def test_next_step_follows_the_records_own_entries(tmp_path, outcome, steps, expected):
    assert flow_run.next_step(_run(tmp_path, outcome, steps)) == expected


@pytest.mark.parametrize("outcome", ["owner_stopped", "interrupted"])
def test_end_run_keeps_the_steps_and_sets_the_stopped_outcome(tmp_path, outcome):
    before = _run(tmp_path, "running", [2, 3])
    after = flow_run.end_run(tmp_path, outcome)
    assert (after["outcome"], after["steps"], after["build_id"]) == (outcome, before["steps"], before["build_id"])
    assert flow_run.load_flow_run(tmp_path) == after


@pytest.mark.parametrize("outcome,start", [("held_qa", "running"), ("owner_stopped", "store_green")])
def test_end_run_refuses_any_other_outcome_or_an_ended_run(tmp_path, outcome, start):
    _run(tmp_path, start, [2] if start == "running" else [2, 3, 4, (5, "approved"), 6, 7, (8, "PASS"), 9])
    with pytest.raises(flow_run.FlowRunInvalid):
        flow_run.end_run(tmp_path, outcome)
    assert flow_run.load_flow_run(tmp_path)["outcome"] == start


@pytest.mark.parametrize(
    "outcome,failed,steps",
    [("owner_stopped", False, [2, 3]), ("interrupted", False, []), ("running", True, [2])],
)
def test_reopen_sets_a_stopped_or_failed_run_running_with_its_steps(tmp_path, outcome, failed, steps):
    before = _run(tmp_path, outcome, steps)
    after = flow_run.reopen(tmp_path, failed=failed)
    assert (after["outcome"], after["steps"], after["build_id"]) == ("running", before["steps"], before["build_id"])


BUILT = [2, 3, 4, (5, "approved"), 6, (7, "BUILT")]


@pytest.mark.parametrize("outcome,steps,goes_on", [
    ("plan_blocked", [2, 3, 4, (5, "plan_blocked")], 5),
    ("not_built", [*BUILT[:-1], (7, "NOT_BUILT")], 7),
    ("held_qa", [*BUILT, (8, "RETRY"), (7, "BUILT"), (8, "HOLD")], 7),
    ("not_ready", [*BUILT, (8, "PASS"), (9, "NOT_READY")], 7),
])
def test_a_build_a_verdict_ended_goes_on_from_there_and_nothing_starts_from_scratch(tmp_path, outcome, steps, goes_on):
    """The owner, 24 December: a build that was held could only be started from scratch."""
    before = _run(tmp_path, outcome, steps)
    assert flow_run.next_step(before) is None
    after = flow_run.reopen(tmp_path, failed=False)
    assert (after["outcome"], after["steps"], after["build_id"]) == ("running", before["steps"], before["build_id"])
    assert flow_run.next_step(after) == goes_on
    for other in {5, 6, 7, 8, 9} - {goes_on}:  # no step but that one
        with pytest.raises(flow_run.FlowRunInvalid):
            flow_run.require_next(after, other, max_rounds=flow_run.MAX_ROUNDS)


@pytest.mark.parametrize("times", [1, 2, 3])
def test_each_time_the_user_goes_on_the_build_gets_as_many_rounds_again(times):
    entry = lambda s: _entry(*(s if isinstance(s, tuple) else (s, "written")))
    round_, held = [(7, "BUILT"), (8, "RETRY")], [(7, "BUILT"), (8, "HOLD")]
    steps = [entry(s) for s in [*BUILT[:-1], *(round_ + held) * times]]
    flow_run.check_steps(steps, max_rounds=2)
    assert flow_run.rounds_allowed(steps) == 2 * (times + 1)
    more = [entry(s) for s in [*round_, *round_, (7, "BUILT")]]  # a third round in one go is one too many
    flow_run.check_steps(steps + more[:3], max_rounds=2)
    with pytest.raises(flow_run.FlowRunInvalid, match="cannot run again"):
        flow_run.check_steps(steps + more, max_rounds=2)


@pytest.mark.parametrize(
    "outcome,failed,steps",
    [
        ("running", False, [2]),
        ("store_green", False, [*BUILT, (8, "PASS"), (9, "STORE_GREEN")]),
        ("store_green", True, [*BUILT, (8, "PASS"), (9, "STORE_GREEN")]),
    ],
)
def test_reopen_refuses_a_run_that_did_not_stop(tmp_path, outcome, failed, steps):
    _run(tmp_path, outcome, steps)
    with pytest.raises(flow_run.RunNotStopped):
        flow_run.reopen(tmp_path, failed=failed)
    assert flow_run.load_flow_run(tmp_path)["outcome"] == outcome


@pytest.mark.parametrize("step,relpath", [(2, "docs/ARCHITECT_ORDER.json"), (3, "docs/BUILD_BRIEF.md")])
def test_record_planned_step_records_one_step_from_its_file(tmp_path, step, relpath):
    _run(tmp_path, "running", list(range(2, step)))
    (tmp_path / relpath).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / relpath).write_text(f"step {step}", encoding="utf-8")
    record = flow_run.record_planned_step(tmp_path, step)
    assert record["steps"][-1]["step"] == step
    assert record["steps"][-1]["files"][0]["file"] == relpath


@pytest.mark.parametrize("step,ran,write", [(3, [], True), (2, [], False), (5, [2, 3, 4], True)])
def test_record_planned_step_refuses_out_of_turn_or_without_its_file(tmp_path, step, ran, write):
    _run(tmp_path, "running", ran)
    if write:
        for _, rel in flow_run.PLANNED:
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text("x", encoding="utf-8")
    with pytest.raises(flow_run.FlowRunInvalid):
        flow_run.record_planned_step(tmp_path, step)
    assert [e["step"] for e in flow_run.load_flow_run(tmp_path)["steps"]] == ran


@pytest.mark.parametrize("kind,step", [("owner_stopped", 4), ("interrupted", 7)])
def test_write_flow_stop_writes_the_stopped_runs_facts(tmp_path, kind, step):
    record = _run(tmp_path, kind, [2, 3])
    path = flow_run.write_flow_stop(tmp_path, kind=kind, step=step, by="acct", at=3.0)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "build_id": record["build_id"], "kind": kind, "step": step, "by": "acct", "at": 3.0
    }


@pytest.mark.parametrize("outcome,kind,step", [("running", "owner_stopped", 4), ("owner_stopped", "owner_stopped", 1),
                                               ("owner_stopped", "interrupted", 4)])
def test_write_flow_stop_refuses_a_run_not_ended_that_way_or_a_step_out_of_range(tmp_path, outcome, kind, step):
    _run(tmp_path, outcome, [2])
    with pytest.raises(flow_run.FlowRunInvalid):
        flow_run.write_flow_stop(tmp_path, kind=kind, step=step, by=None, at=None)
    assert not (tmp_path / flow_run.FLOW_STOP_RELPATH).exists()


@pytest.mark.parametrize("last", [(8, "PASS"), (7, "BUILT")])
def test_retry_outcome_is_none_unless_step8_asked_for_a_retry(tmp_path, last):
    base = [2, 3, 4, (5, "approved"), 6, (7, "BUILT")]
    _run(tmp_path, "running", base + ([last] if last[0] == 8 else []))
    assert flow_run.retry_outcome(tmp_path, tmp_path / "qa") is None


@pytest.mark.parametrize("kept", ["missing", "changed"])
def test_retry_outcome_refuses_kept_receipts_that_are_not_the_recorded_ones(tmp_path, kept):
    _run(tmp_path, "running", [2, 3, 4, (5, "approved"), 6, (7, "BUILT"), (8, "RETRY")])
    folder = tmp_path / "qa" / flow_run.ROUNDS_DIR / "1"
    folder.mkdir(parents=True)
    if kept == "changed":
        (folder / "S8").write_text("another round", encoding="utf-8")
    with pytest.raises(flow_run.StepOutOfTurn):
        flow_run.retry_outcome(tmp_path, tmp_path / "qa")


# ---- step events: ledger and server log -------------------------------------


@pytest.mark.parametrize("session,build", [("sess-a", "build-1"), ("sess-b", "build-2")])
def test_every_step_event_is_one_ledger_line_and_one_log_line_with_typed_facts_only(tmp_path, caplog, session, build):
    events = step_events.StepEvents(tmp_path, session, build)
    secret = "sk-live-0123456789abcdef"
    with caplog.at_level(logging.INFO, logger="cerebrumdev.factory.flow"):
        events.started(4)
        events.refused(4, ValueError(f"the list says 'probe /admin' and the key is {secret}"))
        events.started(5)
        events.ended(5, "approved")
        events.stopped(6, "owner_stopped")
    lines = [r.getMessage() for r in caplog.records if r.name == "cerebrumdev.factory.flow"]
    assert lines == [
        f"flow step event=started session={session} build={build} step=4 outcome=-",
        f"flow step event=refused session={session} build={build} step=4 outcome=ValueError",
        f"flow step event=started session={session} build={build} step=5 outcome=-",
        f"flow step event=done session={session} build={build} step=5 outcome=approved",
        f"flow step event=stopped session={session} build={build} step=6 outcome=owner_stopped",
    ]
    ledger = [(r["step"], r["event"], r["detail"]) for r in Ledger(tmp_path).read()]
    assert ledger == [(4, "STEP_STARTED", ""), (4, "STEP_REFUSED", "ValueError"), (5, "STEP_STARTED", ""),
                      (5, "STEP_DONE", "approved"), (6, "STEP_STOPPED", "owner_stopped")]
    assert secret not in (tmp_path / "docs" / "FLOW_LEDGER.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("error", [RuntimeError("step 5 broke"), KeyError("missing")])
def test_the_driver_records_a_raising_step_as_refused_and_raises_it_unchanged(tmp_path, monkeypatch, error):
    _run(tmp_path, "running", [2, 3, 4])

    def raise_it(*a, **k):
        raise error

    monkeypatch.setattr(flow_run, "run_step5", raise_it)
    with pytest.raises(type(error)):
        run_flow.drive({}, tmp_path, tmp_path / "qa", tmp_path / "store", session_id="s", timeout_s=1,
                       evidence_max_bytes=1, boot_timeout_s=1,
                       env=role_env())
    assert Ledger(tmp_path).read()[-1]["detail"] == type(error).__name__
    assert flow_run.load_flow_run(tmp_path)["outcome"] == "running"


# ---- status, live runs, Try again -------------------------------------------


@pytest.mark.parametrize("stop,action", [({"kind": "owner_stopped", "step": 4}, "stop"), (None, "run")])
def test_the_status_reports_the_stop_and_the_last_control(tmp_path, stop, action):
    _run(tmp_path, "owner_stopped" if stop else "running", [2, 3])
    if stop:
        (tmp_path / flow_run.FLOW_STOP_RELPATH).write_text(json.dumps(stop), encoding="utf-8")
    (tmp_path / "docs" / "coder_control.json").write_text(json.dumps({"action": action}), encoding="utf-8")
    status = flow_adapter.flow_build_status(tmp_path)
    assert (status["stopped"], status["control"]) == (stop, action)


@pytest.mark.parametrize("hold", [True, False])
def test_a_run_is_live_only_while_its_worker_thread_runs(tmp_path, hold):
    inside, release = threading.Event(), threading.Event()

    def worker():
        with flow_adapter.live_run(tmp_path):
            inside.set()
            release.wait(10)

    thread = threading.Thread(target=worker)
    thread.start()
    inside.wait(10)
    if not hold:
        release.set()
        thread.join(10)
    assert flow_adapter.run_is_live(tmp_path) is hold
    release.set()
    thread.join(10)
    assert flow_adapter.run_is_live(tmp_path) is False


@pytest.mark.parametrize("live", [True, False])
def test_try_again_refuses_a_live_run_and_a_run_that_did_not_stop(tmp_path, live):
    _run(tmp_path, "owner_stopped" if live else "store_green", [*BUILT, (8, "PASS"), (9, "STORE_GREEN")][: 2 if live else 8])
    inside, release = threading.Event(), threading.Event()

    def worker():
        with flow_adapter.live_run(tmp_path):
            inside.set()
            release.wait(10)

    thread = threading.Thread(target=worker)
    if live:
        thread.start()
        inside.wait(10)
    expected = flow_adapter.FlowRunLive if live else flow_run.RunNotStopped
    try:
        with pytest.raises(expected):
            flow_adapter.try_again_flow(tmp_path)
    finally:
        release.set()
        if live:
            thread.join(10)
    assert flow_run.load_flow_run(tmp_path)["outcome"] == ("owner_stopped" if live else "store_green")


@pytest.mark.parametrize("rounds", [1, 2])
def test_each_try_again_keeps_the_stop_and_error_it_answered(tmp_path, rounds):
    _run(tmp_path, "running", [2])
    for n in range(1, rounds + 1):
        flow_run.end_run(tmp_path, "owner_stopped")
        flow_run.write_flow_stop(tmp_path, kind="owner_stopped", step=3, by=f"acct{n}", at=float(n))
        (tmp_path / "docs" / "FLOW_ERROR.json").write_text(json.dumps({"error": f"E{n}"}), encoding="utf-8")
        build_receipt.request_stop(tmp_path, by=f"acct{n}")
        assert flow_adapter.try_again_flow(tmp_path)["step"] == 3
        kept = json.loads((tmp_path / "docs" / "flow_stops" / f"{n}.json").read_text(encoding="utf-8"))
        assert (kept["stop"]["by"], kept["error"]["error"]) == (f"acct{n}", f"E{n}")
        assert not (tmp_path / "docs" / "FLOW_ERROR.json").exists()
        assert build_receipt.stop_requested(tmp_path) is False


# ---- the two doors -----------------------------------------------------------


def _principal(account="acct1"):
    from app.core.auth import Principal

    return Principal(kind="user", account_id=account)


def _session(output_dir: Path, engine: str):
    pd = SimpleNamespace(generation={"engine": engine, "output_dir": str(output_dir)}, last_error="old",
                         build_level="prototype", platform_id=None)
    return SimpleNamespace(session_id="s1", product_design=pd, user_id="acct1")


@pytest.mark.parametrize("engine,action,stopped", [("flow", "stop", True), ("runner", "stop", False),
                                                  ("flow", "pause", False)])
def test_coder_control_stops_a_flow_build_through_its_own_record(tmp_path, monkeypatch, engine, action, stopped):
    tmp_path.joinpath("docs").mkdir()
    monkeypatch.setattr(session_product, "_require_session", lambda sid, p: _session(tmp_path, engine))
    out = session_product.set_coder_control("s1", SimpleNamespace(action=action), principal=_principal("acct9"))
    assert out["control"]["action"] == action
    assert build_receipt.stop_requested(tmp_path) is stopped
    if stopped:
        assert build_receipt.stop_record(tmp_path).by == "acct9"


@pytest.mark.parametrize("session", ["s1", "s2"])
def test_the_try_again_door_picks_the_build_up_and_queues_it(tmp_path, monkeypatch, session):
    root = tmp_path / "flow_x"
    _run(root, "owner_stopped", [2, 3])
    (root / "docs" / "CHAT_BRIEF.json").write_text(json.dumps({"level": "prototype", "s": session}), encoding="utf-8")
    state = _session(root, "flow")
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: state)
    monkeypatch.setattr(session_product, "_require_build_tenant", lambda st, p: None)
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: True)
    monkeypatch.setattr(flow_build_router, "resolve_blocks_root", lambda: tmp_path / "store")
    monkeypatch.setattr(flow_build_router, "update_session", lambda sid, st: None)
    tasks = BackgroundTasks()
    out = flow_build_router.try_again_flow_build(session, tasks, principal=_principal())
    assert (out["status"], out["step"]) == ("queued", 4)
    assert flow_run.load_flow_run(root)["outcome"] == "running"
    task = tasks.tasks[0]
    assert task.func is flow_build_router._run_flow_build
    assert task.args[0] == {"level": "prototype", "s": session} and task.args[1] == root
    assert json.loads((root / "docs" / "coder_control.json").read_text(encoding="utf-8"))["action"] == "run"
    assert state.product_design.last_error is None


@pytest.mark.parametrize(
    "outcome,engine,code",
    [("store_green", "flow", 409), ("owner_stopped", "runner", 404)],
)
def test_the_try_again_door_refuses_by_code(tmp_path, monkeypatch, outcome, engine, code):
    root = tmp_path / "flow_x"
    _run(root, outcome, [*BUILT, (8, "PASS"), (9, "STORE_GREEN")] if outcome == "store_green" else [2])
    (root / "docs" / "CHAT_BRIEF.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: _session(root, engine))
    monkeypatch.setattr(session_product, "_require_build_tenant", lambda st, p: None)
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: True)
    monkeypatch.setattr(flow_build_router, "resolve_blocks_root", lambda: tmp_path / "store")
    with pytest.raises(HTTPException) as info:
        flow_build_router.try_again_flow_build("s1", BackgroundTasks(), principal=_principal())
    assert info.value.status_code == code
    assert flow_run.load_flow_run(root)["outcome"] == outcome


@pytest.mark.parametrize("ran,step_fn", [([2, 3, 4], "run_step5"), ([2, 3, 4, (5, "approved")], "run_step6")])
def test_the_driver_refuses_a_step_that_ran_and_recorded_nothing(tmp_path, monkeypatch, ran, step_fn):
    _run(tmp_path, "running", ran)
    monkeypatch.setattr(flow_run, step_fn, lambda *a, **k: None)
    with pytest.raises(flow_run.StepOutOfTurn, match="recorded nothing"):
        run_flow.drive({}, tmp_path, tmp_path / "qa", tmp_path / "store", session_id="s", timeout_s=1,
                       evidence_max_bytes=1, boot_timeout_s=1,
                       env=role_env())
    assert [e["step"] for e in flow_run.load_flow_run(tmp_path)["steps"]] == [s if isinstance(s, int) else s[0] for s in ran]


def _recorder(step, status, outcome="running"):
    def record(root, *a, **k):
        current = flow_run.load_flow_run(root)
        updated = flow_run.flow_run_record(current["build_id"], outcome, current["steps"] + [_entry(step, status)])
        flow_run.write_flow_run(root, updated)
        return updated

    return record


@pytest.mark.parametrize(
    "ran,patch,expected",
    [
        ([2, 3, 4], {"run_step5": _recorder(5, "blocked", "plan_blocked")}, ("plan_blocked", 5)),
        ([2, 3, 4, (5, "approved"), 6, (7, "BUILT"), (8, "PASS")],
         {"run_step9": _recorder(9, "STORE_GREEN", "store_green")}, ("store_green", 9)),
    ],
)
def test_the_driver_ends_when_no_step_comes_next(tmp_path, monkeypatch, ran, patch, expected):
    _run(tmp_path, "running", ran)
    for name, fn in patch.items():
        monkeypatch.setattr(flow_run, name, fn)
    record = run_flow.drive({}, tmp_path, tmp_path / "qa", tmp_path / "store", session_id="s", timeout_s=1,
                            evidence_max_bytes=1, boot_timeout_s=1, env=role_env())
    assert (record["outcome"], record["steps"][-1]["step"]) == expected
    assert Ledger(tmp_path).read()[-1]["event"] == "STEP_DONE"


@pytest.mark.parametrize("hold", ["main", "thread"])
def test_a_finished_live_run_leaves_the_register(tmp_path, hold):
    with flow_adapter.live_run(tmp_path):
        assert flow_adapter.run_is_live(tmp_path) is True
    assert flow_adapter.run_is_live(tmp_path) is False
    if hold == "thread":
        thread = threading.Thread(target=lambda: flow_adapter.live_run(tmp_path).__enter__())
        thread.start()
        thread.join(10)
        assert flow_adapter.run_is_live(tmp_path) is False


@pytest.mark.parametrize("sweep_fails", [False, True])
def test_the_server_start_sweeps_runs_left_running(tmp_path, monkeypatch, sweep_fails):
    import asyncio

    import app.factory.paths as paths
    import app.main as main
    from app.cerebrum_product_kernel.ingestion import engine_install
    from app.factory.build import orphan_recovery
    from app.factory.flow import agent_process

    monkeypatch.setattr(engine_install, "install_default_engine", lambda: None)
    monkeypatch.setattr(main.backup_scheduler, "start", lambda: None)
    monkeypatch.setattr(agent_process, "guard_exit_signals", lambda: None)
    monkeypatch.setattr(orphan_recovery, "recover_orphaned_model_calls", lambda: None)
    monkeypatch.setattr(orphan_recovery, "recover_stranded_n3_handoffs", lambda: None)
    monkeypatch.setattr(paths, "factory_outputs_root", lambda: tmp_path)
    left = tmp_path / "sessions" / "s1" / "flow_left"
    _run(left, "running", [2, 3])
    if sweep_fails:
        def broken(root):
            raise OSError("disk gone")

        monkeypatch.setattr(flow_adapter, "sweep_interrupted_runs", broken)

    async def boot():
        async with main._lifespan(main.app):
            pass

    asyncio.run(boot())
    assert flow_run.load_flow_run(left)["outcome"] == ("running" if sweep_fails else "interrupted")


@pytest.mark.parametrize("action,engine_on,starts,code", [
    ("continue", True, False, 403), ("approve", True, False, 403), ("continue", False, True, 403),
    ("not-an-action", True, False, 422),
])
def test_the_chat_door_guards_try_again_like_approve(monkeypatch, action, engine_on, starts, code):
    import asyncio

    import app.routers.chat as chat_router

    monkeypatch.setattr(chat_router, "require_llm_rate", lambda *a: None)
    monkeypatch.setattr(chat_router, "flow_engine_selected", lambda: engine_on)
    monkeypatch.setattr(chat_router, "_chat_starts_generation", lambda st, a: starts)

    def refuse(state, principal):
        raise HTTPException(status_code=403, detail="no_tenant")

    monkeypatch.setattr(session_product, "_require_build_tenant", refuse)
    state = SimpleNamespace(session_id="s1", user_id="acct1", product_design=SimpleNamespace())
    body = SimpleNamespace(action=action, message="", value=None)
    with pytest.raises(HTTPException) as info:
        asyncio.run(chat_router.chat(body, state=state, principal=_principal()))
    assert info.value.status_code == code


@pytest.mark.parametrize("engine_on,store,code", [(False, True, 409), (True, False, 503)])
def test_the_try_again_door_is_closed_without_the_flow_engine_or_the_store(tmp_path, monkeypatch, engine_on, store, code):
    root = tmp_path / "flow_x"
    _run(root, "owner_stopped", [2])
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: _session(root, "flow"))
    monkeypatch.setattr(session_product, "_require_build_tenant", lambda st, p: None)
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: engine_on)
    monkeypatch.setattr(flow_build_router, "resolve_blocks_root", lambda: (tmp_path / "store") if store else None)
    with pytest.raises(HTTPException) as info:
        flow_build_router.try_again_flow_build("s1", BackgroundTasks(), principal=_principal())
    assert info.value.status_code == code
    assert flow_run.load_flow_run(root)["outcome"] == "owner_stopped"


@pytest.mark.parametrize("generation,code", [(None, 409), ({"engine": "flow", "output_dir": "/nonexistent/flow_x"}, 404)])
def test_coder_control_needs_a_build_on_disk(monkeypatch, generation, code):
    state = SimpleNamespace(product_design=SimpleNamespace(generation=generation))
    monkeypatch.setattr(session_product, "_require_session", lambda sid, p: state)
    with pytest.raises(HTTPException) as info:
        session_product.set_coder_control("s1", SimpleNamespace(action="stop"), principal=_principal())
    assert info.value.status_code == code

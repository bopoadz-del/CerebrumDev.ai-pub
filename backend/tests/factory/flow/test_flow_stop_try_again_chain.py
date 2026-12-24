"""Chain: the owner's Stop in step 4, Try again, and a run left running by a
server that went away, through the run's one driver (``run_flow.drive``) on a
real Store folder, with scripted Architect and Writer models behind the real
role calls (``roles.role_call`` -> ``llm.JsonCall`` -> the fake transport).

What is proven:
- a Stop pressed while the Writer plans ends the run ``owner_stopped`` in
  step 4: no further model call, steps 2 and 3 kept, the stop written
  (``docs/FLOW_STOP.json``), one STEP_STOPPED line, the status reports it;
- Try again picks the run up at step 4 with the same build id: the
  Architect is not asked again, steps 2 and 3 keep their files, step 4 runs;
- a run left ``running`` with no worker is ended ``interrupted`` by the
  restart sweep at the step it would have run next, and Try again picks it up
  there; a run that has a live worker, an error file or has ended is left alone.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

import app.factory.flow.build_receipt as build_receipt
import app.factory.flow.build_selftest as build_selftest
import app.factory.flow.flow_run as flow_run
import app.factory.flow.run_flow as run_flow
import app.factory.flow_adapter as flow_adapter
from app.core.model_ladder import ModelUnavailable
from app.factory.flow.collector import COLLECTION_RELPATH, load_seal
from app.factory.flow.ledger import Ledger
from app.factory.flow.llm import CallTimedOut, NoJsonObject
from tests.factory.flow.role_post import RolePost, role_env
from tests.factory.flow.test_flow_step4_writer import PLAN, Scripted, _chat_brief, _order, store_root  # noqa: F401

LEVEL = "prototype"
# A plan that leaves a capability unmapped: the Writer is asked again.
UNMAPPED = dict(PLAN, capabilities=PLAN["capabilities"][:1])


class StopOnCall:
    """The Writer's fake model: on call ``press`` the owner presses Stop while
    the model answers; every reply before the Stop needs a re-ask."""

    def __init__(self, root: Path, press: int, by: str) -> None:
        self.root, self.press, self.by, self.calls = root, press, by, 0

    def __call__(self, messages):
        self.calls += 1
        if self.calls == self.press:
            build_receipt.request_stop(self.root, by=self.by, at=1000.0 + self.press)
        return UNMAPPED


def _drive(root, store, post, session="sess"):
    return run_flow.drive(
        _chat_brief(LEVEL),
        root,
        root.parent / "qa",
        store,
        session_id=session,
        timeout_s=30,
        evidence_max_bytes=10_000,
        boot_timeout_s=5,
        env=role_env(),
        post=post,
    )


def _events(root):
    return [(r["step"], r["event"], r["detail"]) for r in Ledger(root).read()]


def _shas(record, steps):
    return {e["step"]: e["files"][0]["sha256"] for e in record["steps"] if e["step"] in steps}


@pytest.mark.parametrize("press,by", [(1, "acct-one"), (2, "acct-two")])
def test_a_stop_while_the_writer_plans_ends_the_run_in_step4_and_try_again_picks_it_up(
    tmp_path, store_root, monkeypatch, press, by  # noqa: F811
):
    root = tmp_path / "sessions" / "sess" / "flow_a"
    flow_run.start_run(root)
    architect = Scripted(_order(LEVEL))
    writer = StopOnCall(root, press, by)
    post = RolePost(architect=architect, writer=writer)

    record = _drive(root, store_root, post)

    # The call after the Stop never went out; steps 2 and 3 stay recorded.
    assert writer.calls == press
    assert record["outcome"] == "owner_stopped"
    assert [e["step"] for e in record["steps"]] == [2, 3]
    stop = json.loads((root / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))
    assert stop == {"build_id": record["build_id"], "kind": "owner_stopped", "step": 4, "by": by, "at": 1000.0 + press}
    assert _events(root)[-1] == (4, "STEP_STOPPED", "owner_stopped")
    assert build_receipt.model_call_open(root) is False
    status = flow_adapter.flow_build_status(root, root.parent / "qa")
    assert (status["outcome"], status["stopped"]["step"], status["current_step"]) == ("owner_stopped", 4, 3)

    # Try again: same build, steps 2 and 3 kept as they were, step 4 runs.
    kept = _shas(record, (2, 3))
    picked = flow_adapter.try_again_flow(root)
    assert picked == {"build_id": record["build_id"], "step": 4}
    assert build_receipt.stop_requested(root) is False
    assert not (root / flow_run.FLOW_STOP_RELPATH).exists()
    assert json.loads((root / "docs" / "flow_stops" / "1.json").read_text(encoding="utf-8"))["stop"] == stop

    def stop_in_step5(product_root, **kwargs):
        build_receipt.request_stop(product_root, by=by)
        raise build_receipt.OwnerStopped("stopped in step 5")

    monkeypatch.setattr(flow_run, "run_step5", stop_in_step5)
    resumed = _drive(root, store_root, RolePost(architect=Scripted(), writer=Scripted(PLAN)))
    assert resumed["build_id"] == record["build_id"]
    assert [e["step"] for e in resumed["steps"]] == [2, 3, 4]
    assert _shas(resumed, (2, 3)) == kept
    assert len(architect.seen) == 1  # the Architect was asked once, before the Stop
    assert json.loads((root / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))["step"] == 5
    events = _events(root)
    assert (4, "STEP_STARTED", "") in events[events.index((4, "STEP_STOPPED", "owner_stopped")):]
    assert events[-1] == (5, "STEP_STOPPED", "owner_stopped")


def _record(root, outcome, steps):
    flow_run.start_run(root)
    record = flow_run.load_flow_run(root)
    entries = [{"step": s, "status": st, "files": [{"file": f"S{s}", "sha256": "0" * 64}]} for s, st in steps]
    flow_run.write_flow_run(root, flow_run.flow_run_record(record["build_id"], outcome, entries))
    return root


@pytest.mark.parametrize(
    "steps,next_step",
    [
        ([(2, "written"), (3, "written")], 4),
        ([(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")], 7),
    ],
)
def test_the_restart_sweep_ends_a_run_left_running_and_try_again_picks_it_up_there(tmp_path, steps, next_step):
    outputs = tmp_path / "outputs"
    left = _record(outputs / "sessions" / "s1" / "flow_left", "running", steps)
    live = _record(outputs / "sessions" / "s2" / "flow_live", "running", steps)
    failed = _record(outputs / "sessions" / "s3" / "flow_failed", "running", steps)
    (failed / "docs" / "FLOW_ERROR.json").write_text(json.dumps({"error": "X", "message": "m"}), encoding="utf-8")
    ended = _record(outputs / "sessions" / "s4" / "flow_ended", "held_qa", steps)

    release = threading.Event()
    holding = threading.Event()

    def worker():
        with flow_adapter.live_run(live):
            holding.set()
            release.wait(10)

    thread = threading.Thread(target=worker)
    thread.start()
    holding.wait(10)
    try:
        swept = flow_adapter.sweep_interrupted_runs(outputs)
    finally:
        release.set()
        thread.join(10)

    assert swept == [{"workspace": str(left), "step": next_step}]
    assert flow_run.load_flow_run(left)["outcome"] == "interrupted"
    stop = json.loads((left / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))
    assert (stop["kind"], stop["step"], stop["by"]) == ("interrupted", next_step, None)
    assert Ledger(left).read()[-1]["event"] == "STEP_STOPPED"
    assert [flow_run.load_flow_run(p)["outcome"] for p in (live, failed, ended)] == ["running", "running", "held_qa"]
    assert flow_adapter.flow_build_status(left)["stopped"]["kind"] == "interrupted"

    # Try again picks the interrupted run up at the step it would have run next.
    picked = flow_adapter.try_again_flow(left)
    assert picked["step"] == next_step
    assert flow_run.load_flow_run(left)["outcome"] == "running"
    assert [e["step"] for e in flow_run.load_flow_run(left)["steps"]] == [s for s, _ in steps]


@pytest.mark.parametrize(
    "broken_text,error",
    [("{not json", "JSONDecodeError"), (json.dumps({"schema": "another"}), "FlowRunInvalid")],
)
def test_the_restart_sweep_logs_a_record_it_cannot_read_and_still_sweeps_the_runs_after_it(
    tmp_path, caplog, broken_text, error
):
    outputs = tmp_path / "outputs"
    steps = [(2, "written"), (3, "written")]
    # "a_broken" sorts before "b_left": the sweep meets the unreadable record first.
    broken = _record(outputs / "sessions" / "s1" / "a_broken", "running", steps)
    (broken / flow_run.FLOW_RUN_RELPATH).write_text(broken_text, encoding="utf-8")
    left = _record(outputs / "sessions" / "s1" / "b_left", "running", steps)

    with caplog.at_level("WARNING", logger="cerebrumdev.factory.flow"):
        swept = flow_adapter.sweep_interrupted_runs(outputs)

    assert swept == [{"workspace": str(left), "step": 4}]
    assert flow_run.load_flow_run(left)["outcome"] == "interrupted"
    assert (broken / flow_run.FLOW_RUN_RELPATH).read_text(encoding="utf-8") == broken_text
    lines = [r.getMessage() for r in caplog.records if "unreadable_record" in r.getMessage()]
    assert lines == [f"flow sweep unreadable_record session=s1 error={error}"]


@pytest.mark.parametrize(
    "steps",
    [
        [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")],
        [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written"), (7, "BUILT")],
    ],
)
def test_the_restart_sweep_takes_away_what_step7_installed_for_each_run_it_ends(tmp_path, steps):
    outputs = tmp_path / "outputs"
    left = [_record(outputs / "sessions" / s / "flow_left", "running", steps) for s in ("s1", "s2")]
    live = _record(outputs / "sessions" / "s3" / "flow_live", "running", steps)
    for root in (*left, live):
        build_selftest.packages_dir(root).mkdir()
        (build_selftest.packages_dir(root) / "mod.py").write_text("X = 1\n", encoding="utf-8")

    release = threading.Event()
    holding = threading.Event()

    def worker():
        with flow_adapter.live_run(live):
            holding.set()
            release.wait(10)

    thread = threading.Thread(target=worker)
    thread.start()
    holding.wait(10)
    try:
        swept = flow_adapter.sweep_interrupted_runs(outputs)
    finally:
        release.set()
        thread.join(10)

    assert [s["workspace"] for s in swept] == [str(root) for root in left]
    assert [build_selftest.packages_dir(root).exists() for root in left] == [False, False]
    assert build_selftest.packages_dir(live).is_dir()


# ---- the Factory's own errors do not end a run ------------------------------


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr(run_flow, "WAITS_S", (0.0, 0.0))


@pytest.mark.parametrize("error", [CallTimedOut("no answer in time"), NoJsonObject("prose"), OSError("the disk was busy"), ModelUnavailable("unavailable", "503")])
@pytest.mark.parametrize("times", [1, 2])
def test_a_step_that_raised_is_run_again_by_the_factory_itself(tmp_path, store_root, no_waiting, monkeypatch, error, times):  # noqa: F811
    """The owner had to press Try again after every error of the Factory's own (24 December),
    though the step could simply be run again: nothing but the driver's rule stood in the way."""
    root = tmp_path / "ws"
    flow_run.start_run(root)
    seen = []
    real = run_flow.runner.planned_step

    def unwell(step, *args, **kwargs):
        seen.append(step)
        if step == 4 and seen.count(4) <= times:
            raise error
        return real(step, *args, **kwargs)

    monkeypatch.setattr(run_flow.runner, "planned_step", unwell)
    monkeypatch.setattr(flow_run, "run_step5", lambda product_root, **kwargs: flow_run.end_run(product_root, "owner_stopped"))
    record = _drive(root, store_root, RolePost(architect=Scripted(_order(LEVEL)), writer=Scripted(PLAN)))
    assert seen == [2, 3] + [4] * (times + 1)
    assert [e["step"] for e in record["steps"]][:3] == [2, 3, 4] and record["outcome"] == "owner_stopped"
    assert [d for s, e, d in _events(root) if e == "STEP_REFUSED"] == [type(error).__name__] * times
    # Step 3 left its seal beside the QA lists: without it the gate falls back to what it can tell of an older build.
    assert load_seal(root.parent / "qa")["list"] == hashlib.sha256((root / COLLECTION_RELPATH).read_bytes()).hexdigest()


@pytest.mark.parametrize("error,runs", [
    (CallTimedOut("never"), 3), (ModelUnavailable("payment_refused", "no credit"), 1), (ModelUnavailable("not_configured", "no key"), 1),
])
def test_what_no_repeat_helps_ends_the_run_with_its_own_error(tmp_path, store_root, no_waiting, monkeypatch, error, runs):  # noqa: F811
    root = tmp_path / "ws"
    flow_run.start_run(root)
    seen = []

    def always(step, *args, **kwargs):
        seen.append(step)
        raise error

    monkeypatch.setattr(run_flow.runner, "planned_step", always)
    with pytest.raises(type(error)):
        _drive(root, store_root, RolePost(architect=Scripted(), writer=Scripted(PLAN)))
    assert seen == [2] * runs and flow_run.load_flow_run(root)["outcome"] == "running"


@pytest.mark.parametrize("by", ["owner", "acc_7"])
def test_the_owners_stop_is_heard_while_a_step_waits_to_run_again(tmp_path, store_root, monkeypatch, by):  # noqa: F811
    root = tmp_path / "ws"
    flow_run.start_run(root)
    monkeypatch.setattr(run_flow, "WAITS_S", (30.0, 30.0))

    def raises(step, *args, **kwargs):
        build_receipt.request_stop(root, by=by, at=1.0)
        raise CallTimedOut("slow")

    monkeypatch.setattr(run_flow.runner, "planned_step", raises)
    record = _drive(root, store_root, RolePost(architect=Scripted(), writer=Scripted(PLAN)))
    assert record["outcome"] == "owner_stopped"


@pytest.mark.parametrize("seconds,stopped,naps", [(3.0, False, 3), (0.0, False, 0), (3.0, True, 0)])
def test_between_two_runs_of_a_step_the_factory_waits_unless_the_owner_stops_it(tmp_path, monkeypatch, seconds, stopped, naps):
    clock, slept = [100.0], []

    def sleep(s):
        slept.append(s)
        clock[0] += s

    monkeypatch.setattr(run_flow.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(run_flow.time, "sleep", sleep)
    monkeypatch.setattr(build_receipt, "stop_requested", lambda root: stopped)
    run_flow._wait(tmp_path, seconds)
    assert len(slept) == naps and sum(slept) == (0 if stopped else seconds)

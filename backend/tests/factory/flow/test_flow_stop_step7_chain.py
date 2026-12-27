"""Chain: the owner's Stop while step 7's Writer runs, through the run's one
driver (``run_flow.drive``), the real step-7 round and the real CodeWhale
worker (``codewhale_worker.run_worker_job``) running a real program in its own
process group, then Try again.

Steps 2-6 are the real ones the one-chain test lays down (order, brief, plan,
plan review, sealed QA brief). At step 7 the worker starts a real program that
starts more programs and sleeps; the owner presses Stop. The worker's wait
reads the Stop, the whole process group is ended, the round writes no
receipt, and the run ends ``owner_stopped`` in step 7 with steps 2-6 kept.
Try again runs step 7 again under the same build id: a fresh receipt, round 1.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import app.factory.flow.agent_confine as agent_confine
import app.factory.flow.build_receipt as build_receipt
import app.factory.flow.build_round as build_round
import app.factory.flow.build_selftest as build_selftest
import app.factory.flow.codewhale_worker as codewhale_worker
import app.factory.flow.flow_run as flow_run
import app.factory.flow.qa_brief as qa_brief
from app.factory.flow.qa_round import BOOT_FAILURE_BEHAVIOUR
import app.factory.flow.run_flow as run_flow
import app.factory.flow_adapter as flow_adapter
from app.factory.build.tenant_bind import TenantStoreBinding
from app.factory.flow.ledger import Ledger
from tests.factory.flow.plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs
from tests.factory.flow.role_post import RolePost, role_env
from tests.factory.flow.test_flow_run_step6 import _reply
from tests.factory.flow.test_steps_1_to_9_one_chain import _fake_codewhale, _real_source

IDS = ("cap_a", "cap_b")
# What the look after a round holds here: the plan names a page and the stand-in Writer
# writes no walk. No product is started for it.
NO_WALK = 'The plan names a page (GET /cap_a) and the close declaration has no "walk"'
CLI = "/nonexistent/codewhale"
# The program the worker starts: it starts ``n`` more programs in its own
# group, names every pid it started, and sleeps.
PROGRAM = """
import json, subprocess, sys, time
kids = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(int(sys.argv[2]))]
open(sys.argv[1], "w").write(json.dumps([__import__("os").getpid(), *[k.pid for k in kids]]))
time.sleep(60)
"""


def _gone(pid: int) -> bool:
    """The process no longer runs (it is gone, or a zombie nobody reaped)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] == "Z"
    except OSError:
        return True


def _at_step7(tmp_path):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    write_inputs(product, "prototype", ids=IDS)
    _real_source(product, IDS)
    flow_run.start_run(product)
    flow_run.record_planned(product)
    flow_run.run_step5(product, reviewer=Scripted([verdict("feedback"), verdict("pass")]), writer_revise=Reviser(product, [plan_text(IDS)]))
    record = flow_run.run_step6(product, qa, llm=Scripted([_reply(product)]))
    return product, qa, record


def _grader(qa):
    """The Grader's fake model: every sealed grading item is not met."""

    def reply(messages):
        items = qa_brief.load_grading_list(qa)
        return {"verdicts": [{"item_id": i.id, "verdict": "not_met", "evidence": "", "why": "absent"} for i in items]}

    return reply


def _drive(product, qa, binding):
    return run_flow.drive(
        {},
        product,
        qa,
        product.parent / "store",
        session_id="sess",
        timeout_s=60,
        evidence_max_bytes=10_000_000,
        boot_timeout_s=5,
        env=role_env(),
        post=RolePost(grader=_grader(qa)),
        tenant_store=binding,
    )


@pytest.mark.parametrize("kids,by", [(1, "acct-one"), (2, "acct-two")])
def test_a_stop_while_the_writer_runs_ends_its_process_group_and_try_again_runs_step7_again(
    tmp_path, monkeypatch, kids, by
):
    product, qa, before = _at_step7(tmp_path)
    pids_file = tmp_path / "pids.json"
    real_popen = subprocess.Popen

    def program(argv, **kwargs):
        if argv[0] != CLI:  # any other program the worker starts runs as it is
            return real_popen(argv, **kwargs)
        return real_popen([sys.executable, "-c", PROGRAM, str(pids_file), str(kids)], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", program)
    monkeypatch.setattr(codewhale_worker, "worker_cli_path", lambda: CLI)
    monkeypatch.setattr(agent_confine, "confinement_popen_kwargs", lambda *a, **k: {})
    binding = TenantStoreBinding(tenant_key="key_stop", store_dir=tmp_path / "tenant", bound_at=0.0)

    def press_stop():
        deadline = time.monotonic() + 30
        while not pids_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        build_receipt.request_stop(product, by=by, at=2000.0)

    stopper = threading.Thread(target=press_stop)
    stopper.start()
    record = _drive(product, qa, binding)
    stopper.join(30)

    pids = json.loads(pids_file.read_text(encoding="utf-8"))
    assert len(pids) == kids + 1
    deadline = time.monotonic() + 5
    while not all(_gone(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert all(_gone(p) for p in pids)
    assert record["outcome"] == "owner_stopped"
    assert record["steps"] == before["steps"]
    assert not (product / build_receipt.RECEIPT_RELPATH).exists()
    stop = json.loads((product / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))
    assert (stop["step"], stop["by"], stop["build_id"]) == (7, by, before["build_id"])
    assert Ledger(product).read()[-1]["event"] == "STEP_STOPPED"
    assert build_receipt.model_call_open(product) is False

    # Try again: step 7 runs again under the same build, round 1, a fresh receipt.
    # Its product does not start, so step 8 asks for a retry; the driver gives
    # step 7 that round's failed behaviour, decided again from the receipts the
    # round kept on disk. The owner stops after the retry's pass. The plan names a
    # page and this Writer writes no walk, so each round is looked at once more.
    monkeypatch.setattr(subprocess, "Popen", real_popen)
    assert flow_adapter.try_again_flow(product)["step"] == 7
    prompts: list = []
    seen: dict = {}
    built = _fake_codewhale(seen, IDS)

    def writer(prompt, root, **kwargs):
        prompts.append(prompt)
        receipt = built(prompt, root, **kwargs)
        if BOOT_FAILURE_BEHAVIOUR in prompt:
            build_receipt.request_stop(root, by=by)
        return receipt

    monkeypatch.setattr(build_round, "run_worker_job_with_stall_retry", writer)
    resumed = _drive(product, qa, binding)
    assert resumed["build_id"] == before["build_id"]
    assert [(e["step"], e["status"]) for e in resumed["steps"][5:]] == [(7, "BUILT"), (8, "RETRY"), (7, "BUILT")]
    assert [BOOT_FAILURE_BEHAVIOUR in prompt for prompt in prompts] == [False, False, True, False]
    assert [build_round.WALK_LEAD in prompt and NO_WALK in prompt for prompt in prompts] == [False, True, False, True]
    assert not [prompt for prompt in prompts if "did not start" in prompt and build_round.WALK_LEAD in prompt]
    receipt = build_receipt.load_receipt(product)
    assert (receipt.build_id, receipt.round) == (before["build_id"], 2)
    assert json.loads((product / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))["step"] == 8


# The program writes into the Factory's own folder, or takes a file of it away when it is
# given no text, names its pid and sleeps.
OWNED_PROGRAM = """
import json, os, sys, time
path = sys.argv[2]
os.makedirs(os.path.dirname(path), exist_ok=True)
open(path, "w").write(sys.argv[3]) if sys.argv[3] else os.remove(path)
open(sys.argv[1] + ".part", "w").write(json.dumps([os.getpid()]))
os.replace(sys.argv[1] + ".part", sys.argv[1])
time.sleep(60)
"""


def _owned_tree(product):
    """Every file of the Factory's own folder with what it holds, and every folder in it."""
    stamped = product / "factory_stamped"
    return {p.relative_to(product).as_posix(): p.read_bytes() if p.is_file() else None for p in stamped.rglob("*")}


@pytest.mark.parametrize(
    "existing,written",
    [
        ({}, ("factory_stamped/probe_new.txt", "new")),
        ({}, ("factory_stamped/new_folder/deeper/probe.txt", "new")),
        ({"factory_stamped/kept.py": "A = 1\n"}, ("factory_stamped/kept.py", "A = 2\n")),
        ({"factory_stamped/kept.py": "A = 1\n"}, ("factory_stamped/kept.py", "")),
        ({"factory_stamped/inner/only.py": "B = 1\n"}, ("factory_stamped/inner/only.py", "")),
    ],
    ids=["a new file", "a new folder", "a changed file", "a file taken away", "the only file of a folder taken away"],
)
def test_a_stop_takes_back_what_the_writer_wrote_into_factory_owned_files(tmp_path, monkeypatch, existing, written):
    product, qa, _ = _at_step7(tmp_path)
    for rel, text in existing.items():
        (product / rel).parent.mkdir(parents=True, exist_ok=True)
        (product / rel).write_text(text, encoding="utf-8")
    before = _owned_tree(product)
    pids_file = tmp_path / "pids.json"
    real_popen = subprocess.Popen

    def program(argv, **kwargs):
        if argv[0] != CLI:
            return real_popen(argv, **kwargs)
        return real_popen([sys.executable, "-c", OWNED_PROGRAM, str(pids_file), str(product / written[0]), written[1]], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", program)
    monkeypatch.setattr(codewhale_worker, "worker_cli_path", lambda: CLI)
    monkeypatch.setattr(agent_confine, "confinement_popen_kwargs", lambda *a, **k: {})
    binding = TenantStoreBinding(tenant_key="key_owned", store_dir=tmp_path / "tenant", bound_at=0.0)
    at_stop: list = []

    def press_stop():
        deadline = time.monotonic() + 30
        while not pids_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        target = product / written[0]
        at_stop.append(target.read_text(encoding="utf-8") == written[1] if written[1] else not target.exists())
        at_stop.append(not _gone(json.loads(pids_file.read_text(encoding="utf-8"))[0]))
        build_receipt.request_stop(product, by="owner")

    stopper = threading.Thread(target=press_stop)
    stopper.start()
    record = _drive(product, qa, binding)
    stopper.join(30)

    assert at_stop == [True, True]  # the program had done its writing and was still running
    (pid,) = json.loads(pids_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _gone(pid)  # it would have slept a minute: the Stop ended it
    assert record["outcome"] == "owner_stopped"
    assert _owned_tree(product) == before


class Never:
    """A door the stopped run must not open."""

    def __init__(self, what):
        self.what = what

    def __call__(self, *args, **kwargs):
        raise AssertionError(f"{self.what} was started after the Stop")


@pytest.mark.parametrize("next_step", [7, 8])
def test_a_stop_written_before_the_driver_runs_ends_the_run_at_the_next_step_with_nothing_started(
    tmp_path, monkeypatch, next_step
):
    product, qa, _ = _at_step7(tmp_path)
    if next_step == 8:
        build_round.run_step7_round(product, qa, writer_job=_fake_codewhale({}, IDS), retry=None, timeout_s=60)
    before = flow_run.load_flow_run(product)
    assert flow_run.next_step(before) == next_step
    build_receipt.request_stop(product, by="owner", at=3000.0 + next_step)
    monkeypatch.setattr(build_round, "run_worker_job_with_stall_retry", Never("the Writer"))
    monkeypatch.setattr(subprocess, "Popen", Never("a process"))
    binding = TenantStoreBinding(tenant_key="key_early", store_dir=tmp_path / "tenant", bound_at=0.0)

    record = run_flow.drive(
        {}, product, qa, product.parent / "store", session_id="sess", timeout_s=60,
        evidence_max_bytes=10_000_000, boot_timeout_s=5, env=role_env(),
        post=Never("a model call"), tenant_store=binding,
    )

    assert record["outcome"] == "owner_stopped"
    assert record["steps"] == before["steps"]
    stop = json.loads((product / flow_run.FLOW_STOP_RELPATH).read_text(encoding="utf-8"))
    assert (stop["step"], stop["at"]) == (next_step, 3000.0 + next_step)
    assert [e["event"] for e in Ledger(product).read()][-1:] == ["STEP_STOPPED"]


def _rewrite(path, change):
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


@pytest.mark.parametrize(
    "name,change,rehash",
    [
        ("BOOT_RECEIPT.json", lambda d: d.update(booted=not d["booted"]), False),
        ("TESTER_RECEIPT.json", lambda d: None, False),
        ("GRADER_RECEIPT.json", lambda d: None, False),
        ("BOOT_RECEIPT.json", lambda d: d.update(build_id="another-build-0000"), True),
    ],
)
def test_a_retry_refuses_a_kept_round_receipt_that_is_not_the_one_the_run_recorded(
    tmp_path, monkeypatch, name, change, rehash
):
    product, qa, _ = _at_step7(tmp_path)
    calls: list = []
    built = _fake_codewhale({}, IDS)

    def writer(prompt, root, **kwargs):
        calls.append(prompt)
        return built(prompt, root, **kwargs)

    real_step8 = flow_run.run_step8

    def step8_then_stop(*args, **kwargs):
        result = real_step8(*args, **kwargs)
        build_receipt.request_stop(product, by="owner")
        return result

    monkeypatch.setattr(build_round, "run_worker_job_with_stall_retry", writer)
    monkeypatch.setattr(flow_run, "run_step8", step8_then_stop)
    binding = TenantStoreBinding(tenant_key="key_kept", store_dir=tmp_path / "tenant", bound_at=0.0)
    stopped = _drive(product, qa, binding)
    assert [(e["step"], e["status"]) for e in stopped["steps"][-2:]] == [(7, "BUILT"), (8, "RETRY")]
    assert [f["file"] for f in stopped["steps"][-1]["files"]] == list(flow_run.ROUND_RECEIPTS)
    # The round's own pass and the look after it: the plan names a page, this Writer writes no walk.
    assert [build_round.WALK_LEAD in call and NO_WALK in call for call in calls] == [False, True]

    kept = qa / flow_run.ROUNDS_DIR / "1" / name
    _rewrite(kept, change)
    if rehash:
        record = flow_run.load_flow_run(product)
        for named in record["steps"][-1]["files"]:
            if named["file"] == name:
                named["sha256"] = flow_run.plan_review.sha256_of(kept)
        flow_run.write_flow_run(product, record)
    assert flow_adapter.try_again_flow(product)["step"] == 7

    with pytest.raises(flow_run.StepOutOfTurn):
        _drive(product, qa, binding)
    assert len(calls) == 2


def _plant_packages(product):
    """What step 7's install leaves beside the product root."""
    packages = build_selftest.packages_dir(product)
    (packages / "pkg").mkdir(parents=True)
    (packages / "pkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    return packages


def _quiet_drive(product, qa, tmp_path, post):
    binding = TenantStoreBinding(tenant_key="key_pkgs", store_dir=tmp_path / "tenant", bound_at=0.0)
    return run_flow.drive(
        {}, product, qa, product.parent / "store", session_id="sess", timeout_s=60,
        evidence_max_bytes=10_000_000, boot_timeout_s=5, env=role_env(),
        post=post, tenant_store=binding,
    )


@pytest.mark.parametrize("next_step,ending", [(7, "stop"), (8, "stop"), (8, "raise")])
def test_what_step7_installed_is_taken_away_however_the_driver_ends(tmp_path, monkeypatch, next_step, ending):
    product, qa, _ = _at_step7(tmp_path)
    if next_step == 8:
        build_round.run_step7_round(product, qa, writer_job=_fake_codewhale({}, IDS), retry=None, timeout_s=60)
    packages = _plant_packages(product)
    if ending == "stop":
        build_receipt.request_stop(product, by="owner")
    else:
        monkeypatch.setattr(build_selftest, "install_requirements", lambda root, timeout_s: None)

        def step8_fails(*args, **kwargs):
            raise RuntimeError("the Tester's host went away")

        monkeypatch.setattr(flow_run, "run_step8", step8_fails)
    monkeypatch.setattr(build_round, "run_worker_job_with_stall_retry", Never("the Writer"))

    if ending == "raise":
        with pytest.raises(RuntimeError):
            _quiet_drive(product, qa, tmp_path, Never("a model call"))
    else:
        assert _quiet_drive(product, qa, tmp_path, Never("a model call"))["outcome"] == "owner_stopped"
    assert not packages.exists()


def _at_step8_after_a_stop(tmp_path):
    product, qa, _ = _at_step7(tmp_path)
    build_round.run_step7_round(product, qa, writer_job=_fake_codewhale({}, IDS), retry=None, timeout_s=60)
    build_selftest.remove_packages(product)
    assert flow_run.next_step(flow_run.load_flow_run(product)) == 8
    return product, qa


@pytest.mark.parametrize("timeout_s", [30, 75])
def test_try_again_at_step8_installs_the_requirements_before_the_tester_starts(tmp_path, monkeypatch, timeout_s):
    product, qa = _at_step8_after_a_stop(tmp_path)
    installs: list = []

    def install(root, timeout):
        installs.append((Path(root), timeout))
        _plant_packages(Path(root))
        return build_selftest.SelfTestResult(argv=["pip"], exit_code=0, timed_out=False, output_tail="", seconds=0.1)

    seen: list = []

    def step8(root, *args, **kwargs):
        seen.append(build_selftest.packages_dir(root).is_dir())
        raise build_receipt.OwnerStopped("stopped while the Tester ran")

    monkeypatch.setattr(build_selftest, "install_requirements", install)
    monkeypatch.setattr(flow_run, "run_step8", step8)
    binding = TenantStoreBinding(tenant_key="key_resume8", store_dir=tmp_path / "tenant", bound_at=0.0)
    record = run_flow.drive(
        {}, product, qa, product.parent / "store", session_id="sess", timeout_s=timeout_s,
        evidence_max_bytes=10_000_000, boot_timeout_s=5, env=role_env(),
        post=Never("a model call"), tenant_store=binding,
    )

    assert installs == [(product, timeout_s)]
    assert seen == [True]
    assert record["outcome"] == "owner_stopped"
    assert not build_selftest.packages_dir(product).exists()


@pytest.mark.parametrize("exit_code,timed_out", [(1, False), (None, True)])
def test_a_failed_install_before_a_resumed_step8_refuses_that_step_and_leaves_the_run_for_try_again(
    tmp_path, monkeypatch, exit_code, timed_out
):
    product, qa = _at_step8_after_a_stop(tmp_path)
    before = flow_run.load_flow_run(product)
    failed = build_selftest.SelfTestResult(
        argv=["python", "-I", "-m", "pip", "install"], exit_code=exit_code, timed_out=timed_out, output_tail="", seconds=0.1
    )
    monkeypatch.setattr(build_selftest, "install_requirements", lambda root, timeout_s: failed)
    monkeypatch.setattr(flow_run, "run_step8", Never("the Tester"))

    with pytest.raises(run_flow.RequirementsNotInstalled) as raised:
        _quiet_drive(product, qa, tmp_path, Never("a model call"))

    assert f"exit {exit_code}" in str(raised.value) and f"timed out: {timed_out}" in str(raised.value)
    record = flow_run.load_flow_run(product)
    assert (record["outcome"], record["steps"]) == ("running", before["steps"])
    last = Ledger(product).read()[-1]
    assert (last["event"], last["step"]) == ("STEP_REFUSED", 8)

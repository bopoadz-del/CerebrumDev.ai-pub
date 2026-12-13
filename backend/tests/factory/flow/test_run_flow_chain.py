"""Chain test of ``run_flow.run_flow``: steps 5 to 9 driven under one run, with
the host passed into every step-8 round. Each step is replaced by a recorder,
so the test sees which steps ran, in what order, and with what."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.factory.flow.run_flow as run_flow
from app.factory.flow import build_round, flow_run, product_host


def _docker_host(memory):
    host = product_host.DockerHost(
        "docker", memory=memory, cpus="1", runner=lambda *a, **k: None, tail_chars=200
    )
    return product_host.HostBoot(
        host, product_host.HostLimits(30, 20, 5, 5), poll_s=0.05, tail_chars=200
    )


def _wire(monkeypatch, *, plan="approved", rounds=("PASS",)):
    """Replace each step with a recorder. ``rounds`` are the step-8 statuses, in turn."""
    calls = []
    statuses = list(rounds)

    def step5(root, *, reviewer, writer_revise):
        calls.append((5, reviewer, writer_revise))
        return {"outcome": "running" if plan == "approved" else "plan_blocked"}

    def step6(root, qa, *, llm):
        calls.append((6, llm))
        return {"outcome": "running"}

    def step7(root, qa, *, retry, max_turns, selftest_argv, timeout_s, env, post):
        calls.append((7, retry, max_turns, selftest_argv, timeout_s, env, post))
        return {"outcome": "running"}, None

    def step8(root, qa, *, llm, evidence_max_bytes, boot_timeout_s, http_timeout_s, host_boot):
        status = statuses.pop(0)
        calls.append((8, llm, host_boot, evidence_max_bytes, boot_timeout_s, http_timeout_s))
        outcome = SimpleNamespace(status=status, round=len([c for c in calls if c[0] == 8]))
        return {
            "outcome": "held_qa" if status == "HOLD" else "running",
            "round": outcome.round,
        }, outcome

    def step9(root, qa, store):
        calls.append((9, store))
        return {"outcome": "store_green"}, None

    monkeypatch.setattr(flow_run, "run_step5", step5)
    monkeypatch.setattr(flow_run, "run_step6", step6)
    monkeypatch.setattr(build_round, "run_step7_from_roles", step7)
    monkeypatch.setattr(flow_run, "run_step8", step8)
    monkeypatch.setattr(flow_run, "run_step9", step9)
    return calls


def _run(tmp_path, host_boot, **over):
    kwargs = dict(
        reviewer="the-reviewer",
        writer_revise="the-revise",
        qa_llm="the-qa-llm",
        grader_llm="the-grader-llm",
        host_boot=host_boot,
        max_turns=6,
        selftest_argv=["python", "-m", "pytest"],
        timeout_s=40.0,
        evidence_max_bytes=4096,
        boot_timeout_s=20.0,
        http_timeout_s=5.0,
        env={"K": "v"},
        post="the-post",
    )
    kwargs.update(over)
    return run_flow.run_flow(tmp_path / "product", tmp_path / "qa", tmp_path / "store", **kwargs)


@pytest.mark.parametrize("memory", ["512m", "2g"])
def test_every_step8_round_boots_on_the_host_the_run_was_given(tmp_path, monkeypatch, memory):
    calls = _wire(monkeypatch, rounds=("RETRY", "PASS"))
    boot = _docker_host(memory)
    record = _run(tmp_path, boot)
    rounds = [c for c in calls if c[0] == 8]
    assert len(rounds) == 2
    assert all(c[2] is boot for c in rounds)
    assert record == {"outcome": "store_green"}


@pytest.mark.parametrize("rounds", [("PASS",), ("RETRY", "HOLD")])
def test_with_no_host_every_round_is_told_none(tmp_path, monkeypatch, rounds):
    calls = _wire(monkeypatch, rounds=rounds)
    _run(tmp_path, None)
    assert [c[2] for c in calls if c[0] == 8] == [None] * len(rounds)


@pytest.mark.parametrize("bad", [product_host.HostLimits(1, 1, 1, 1), "docker"])
def test_a_host_that_is_not_a_host_boot_is_refused_before_any_step(tmp_path, monkeypatch, bad):
    calls = _wire(monkeypatch)
    with pytest.raises(
        ValueError, match=f"host_boot must be a HostBoot or None, got a {type(bad).__name__}"
    ):
        _run(tmp_path, bad)
    assert calls == []


@pytest.mark.parametrize(
    "rounds, steps, outcome",
    [
        (("PASS",), [5, 6, 7, 8, 9], "store_green"),
        (("RETRY", "PASS"), [5, 6, 7, 8, 7, 8, 9], "store_green"),
        (("RETRY", "HOLD"), [5, 6, 7, 8, 7, 8], "held_qa"),
        (("HOLD",), [5, 6, 7, 8], "held_qa"),
    ],
)
def test_the_run_follows_each_rounds_typed_outcome(tmp_path, monkeypatch, rounds, steps, outcome):
    calls = _wire(monkeypatch, rounds=rounds)
    record = _run(tmp_path, _docker_host("1g"))
    assert [c[0] for c in calls] == steps
    assert record["outcome"] == outcome


@pytest.mark.parametrize("rounds", [("RETRY", "PASS"), ("RETRY", "HOLD")])
def test_a_retry_hands_the_rounds_own_outcome_to_the_next_step7(tmp_path, monkeypatch, rounds):
    calls = _wire(monkeypatch, rounds=rounds)
    _run(tmp_path, None)
    retries = [c[1] for c in calls if c[0] == 7]
    assert retries[0] is None
    assert retries[1].status == "RETRY" and retries[1].round == 1


@pytest.mark.parametrize(
    "over", [{}, {"max_turns": 3, "timeout_s": 9.0, "env": {"X": "y"}, "post": "p2"}]
)
def test_each_step_gets_its_own_inputs(tmp_path, monkeypatch, over):
    calls = _wire(monkeypatch)
    _run(tmp_path, None, **over)
    want = dict(max_turns=6, timeout_s=40.0, env={"K": "v"}, post="the-post")
    want.update(over)
    by_step = {c[0]: c for c in calls}
    assert by_step[5][1:] == ("the-reviewer", "the-revise")
    assert by_step[6][1:] == ("the-qa-llm",)
    assert by_step[7][2:] == (
        want["max_turns"],
        ["python", "-m", "pytest"],
        want["timeout_s"],
        want["env"],
        want["post"],
    )
    assert by_step[8][1] == "the-grader-llm" and by_step[8][3:] == (4096, 20.0, 5.0)
    assert by_step[9][1] == tmp_path / "store"


@pytest.mark.parametrize("plan", ["plan_blocked", "off_track"])
def test_a_plan_not_approved_ends_the_run_after_step5(tmp_path, monkeypatch, plan):
    calls = _wire(monkeypatch, plan=plan)
    record = _run(tmp_path, _docker_host("512m"))
    assert [c[0] for c in calls] == [5]
    assert record["outcome"] == "plan_blocked"

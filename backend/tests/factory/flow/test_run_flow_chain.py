"""Chain test of ``run_flow.run_flow``: steps 5 to 9 driven under one run, with
the host passed into every step-8 round. Each step is replaced by a recorder,
so the test sees which steps ran, in what order, and with what."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.factory.flow.run_flow as run_flow
from app.factory.flow import build_round, flow_run, product_host, roles, runner
from app.factory.flow.build_receipt import BUILT, NOT_BUILT


def _roles_env(tag="a", drop=()):
    """Only the flow's own role settings; no CEREBRUM_* and no LLM_* key."""
    env = {}
    for role in roles.ROLES:
        if role in drop:
            continue
        for name, value in (
            ("PROVIDER", "deepseek"),
            ("BASE_URL", f"https://{tag}.{role}.example/v1"),
            ("MODEL", f"model-{tag}-{role}"),
            ("API_KEY", f"key-{tag}"),
        ):
            env[roles.setting_key(role, name)] = value
    return env


def _docker_host(memory, limits=(30, 20, 5, 5)):
    host = product_host.DockerHost(
        "docker", memory=memory, cpus="1", runner=lambda *a, **k: None, tail_chars=200
    )
    return product_host.HostBoot(
        host, product_host.HostLimits(*limits), poll_s=0.05, tail_chars=200
    )


def _wire(monkeypatch, *, plan="approved", rounds=("PASS",), builds=()):
    """Replace each step with a recorder. ``rounds`` are the step-8 statuses, in
    turn; ``builds`` the step-7 receipt statuses, in turn (BUILT once they run
    out). A step 7 that did not close on the last round ends the run
    ``not_built``, as ``flow_run.record_step7`` records it."""
    calls = []
    statuses = list(rounds)
    receipts = list(builds)

    def step5(root, *, reviewer, writer_revise):
        calls.append((5, reviewer, writer_revise))
        return {"outcome": "running" if plan == "approved" else plan}

    def step6(root, qa, *, llm):
        calls.append((6, llm))
        return {"outcome": "running"}

    def step7(root, qa, *, retry, timeout_s, tenant_store, product_id):
        calls.append((7, retry, timeout_s, tenant_store, product_id))
        status = receipts.pop(0) if receipts else BUILT
        round_ = len([c for c in calls if c[0] == 7])
        spent = status == NOT_BUILT and round_ >= flow_run.MAX_ROUNDS
        return {"outcome": "not_built" if spent else "running"}, SimpleNamespace(status=status, round=round_)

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
        host_boot=host_boot,
        timeout_s=40.0,
        evidence_max_bytes=4096,
        env=_roles_env(),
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


@pytest.mark.parametrize("boot_s, http_s", [(30, 5), (90.0, 12.5)])
def test_a_run_with_no_host_boots_every_round_as_a_plain_process(tmp_path, monkeypatch, boot_s, http_s):
    calls = _wire(monkeypatch, rounds=("RETRY", "PASS"))
    record = _run(tmp_path, None, boot_timeout_s=boot_s, http_timeout_s=http_s)
    rounds = [c for c in calls if c[0] == 8]
    assert [(c[2], c[4], c[5]) for c in rounds] == [(None, boot_s, http_s)] * 2
    assert record == {"outcome": "store_green"}


@pytest.mark.parametrize("timeouts, named", [
    ({}, "boot_timeout_s"),
    ({"boot_timeout_s": 30}, "http_timeout_s"),
    ({"boot_timeout_s": 0, "http_timeout_s": 5}, "boot_timeout_s"),
    ({"boot_timeout_s": 30, "http_timeout_s": float("nan")}, "http_timeout_s"),
])
def test_a_run_with_no_host_and_an_unusable_timeout_is_refused_before_any_step(tmp_path, monkeypatch, timeouts, named):
    calls = _wire(monkeypatch)
    with pytest.raises(ValueError, match=f"{named} must be a positive number"):
        _run(tmp_path, None, **timeouts)
    assert calls == []


@pytest.mark.parametrize("timeouts", [{"boot_timeout_s": 30}, {"http_timeout_s": 5}])
def test_a_timeout_beside_a_host_is_refused_before_any_step(tmp_path, monkeypatch, timeouts):
    calls = _wire(monkeypatch)
    with pytest.raises(ValueError, match="the host's limits set the step-8 timeouts"):
        _run(tmp_path, _docker_host("1g"), **timeouts)
    assert calls == []


@pytest.mark.parametrize("bad", [product_host.HostLimits(1, 1, 1, 1), "docker"])
def test_a_host_boot_of_another_type_is_refused_before_any_step(tmp_path, monkeypatch, bad):
    calls = _wire(monkeypatch)
    with pytest.raises(
        ValueError, match=f"host_boot must be a HostBoot, got a {type(bad).__name__}: no step ran"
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


@pytest.mark.parametrize(
    "builds, rounds, steps, outcome",
    [
        ((NOT_BUILT, BUILT), ("PASS",), [5, 6, 7, 7, 8, 9], "store_green"),
        ((NOT_BUILT, BUILT), ("HOLD",), [5, 6, 7, 7, 8], "held_qa"),
        ((NOT_BUILT, NOT_BUILT), (), [5, 6, 7, 7], "not_built"),
        ((BUILT, NOT_BUILT), ("RETRY",), [5, 6, 7, 8, 7], "not_built"),
    ],
)
def test_a_step7_that_did_not_close_goes_back_to_step7_and_never_to_step8(
    tmp_path, monkeypatch, builds, rounds, steps, outcome
):
    """A not-built round is a round: its receipt is the next step 7's retry, no
    step 8 runs on it, and a last round that did not close ends the run."""
    calls = _wire(monkeypatch, rounds=rounds, builds=builds)
    record = _run(tmp_path, _docker_host("1g"))
    assert [c[0] for c in calls] == steps
    assert record["outcome"] == outcome
    sevens = [c for c in calls if c[0] == 7]
    if builds[0] == NOT_BUILT:
        assert sevens[1][1].status == NOT_BUILT and sevens[1][1].round == 1


@pytest.mark.parametrize("rounds", [("RETRY", "PASS"), ("RETRY", "HOLD")])
def test_a_retry_hands_the_rounds_own_outcome_to_the_next_step7(tmp_path, monkeypatch, rounds):
    calls = _wire(monkeypatch, rounds=rounds)
    _run(tmp_path, _docker_host("512m"))
    retries = [c[1] for c in calls if c[0] == 7]
    assert retries[0] is None
    assert retries[1].status == "RETRY" and retries[1].round == 1


@pytest.mark.parametrize(
    "over, limits",
    [
        ({}, (30, 20, 5, 5)),
        (
            {"timeout_s": 9.0, "env": _roles_env("b"), "post": "p2", "tenant_store": "a-store", "product_id": "p-9"},
            (40, 17, 3, 8),
        ),
    ],
)
def test_each_step_gets_its_own_inputs(tmp_path, monkeypatch, over, limits):
    """Step 8's boot and http timeouts are the host's own limits, from no other
    place. Step 7 gets the round's retry, the run's timeout, and the owner's
    tenant store and product id the run was given -- the moved Writer reads its
    own role settings, so the run passes it no env/post."""
    calls = _wire(monkeypatch)
    _run(tmp_path, _docker_host("1g", limits), **over)
    want = dict(timeout_s=40.0, env=_roles_env(), post="the-post", tenant_store=None, product_id="")
    want.update(over)
    by_step = {c[0]: c for c in calls}
    assert by_step[5][1].role == by_step[6][1].role == "architect"
    assert by_step[7][1:] == (None, want["timeout_s"], want["tenant_store"], want["product_id"])
    assert by_step[8][1].role == "grader" and by_step[8][3:] == (4096, limits[1], limits[2])
    assert by_step[9][1] == tmp_path / "store"


@pytest.mark.parametrize("plan", ["plan_blocked", "off_track"])
def test_a_plan_not_approved_ends_the_run_after_step5(tmp_path, monkeypatch, plan):
    calls = _wire(monkeypatch, plan=plan)
    record = _run(tmp_path, _docker_host("512m"))
    assert [c[0] for c in calls] == [5]
    assert record["outcome"] == plan


@pytest.mark.parametrize("tag, post", [("a", "the-post"), ("b", "p2")])
def test_each_llm_step_gets_its_own_roles_call_built_by_the_run(tmp_path, monkeypatch, tag, post):
    """Step 5 review and step 6 lists: architect. Step 8 Grader: grader. The caller passes env and post only."""
    calls = _wire(monkeypatch)
    _run(tmp_path, _docker_host("1g"), env=_roles_env(tag), post=post)
    by_step = {c[0]: c for c in calls}
    reviewer, qa_llm, grader_llm = by_step[5][1], by_step[6][1], by_step[8][1]
    assert (reviewer.role, qa_llm.role, grader_llm.role) == ("architect", "architect", "grader")
    assert reviewer.config["model"] == f"model-{tag}-architect"
    assert grader_llm.config["model"] == f"model-{tag}-grader"
    assert reviewer.post == grader_llm.post == post
    assert callable(by_step[5][2])


@pytest.mark.parametrize("tag", ["a", "b"])
def test_the_step5_revise_calls_the_writers_own_role(tmp_path, monkeypatch, tag):
    """The plan reviewer's revise entry reaches the Writer's role call, never another role's."""
    calls = _wire(monkeypatch)
    seen = []
    monkeypatch.setattr(runner, "revise", lambda workspace, feedback, *, writer_llm: seen.append((workspace, feedback, writer_llm)))
    _run(tmp_path, _docker_host("1g"), env=_roles_env(tag))
    writer_revise = {c[0]: c for c in calls}[5][2]
    writer_revise(f"feedback-{tag}")
    assert [(workspace, feedback) for workspace, feedback, _ in seen] == [(tmp_path / "product", f"feedback-{tag}")]
    writer_llm = seen[0][2]
    assert (writer_llm.role, writer_llm.config["model"]) == ("writer", f"model-{tag}-writer")


@pytest.mark.parametrize("role", roles.ROLES)
def test_an_unset_role_is_refused_by_name_before_any_step(tmp_path, monkeypatch, role):
    calls = _wire(monkeypatch)
    with pytest.raises(roles.RoleNotConfigured, match=f"for role {role}: FLOW_{role.upper()}_LLM_PROVIDER"):
        _run(tmp_path, _docker_host("1g"), env=_roles_env(drop=(role,)))
    assert calls == []


@pytest.mark.parametrize("caller_model", ["reviewer", "qa_llm", "grader_llm", "writer_revise"])
def test_the_caller_cannot_choose_a_model(tmp_path, monkeypatch, caller_model):
    _wire(monkeypatch)
    with pytest.raises(TypeError, match=caller_model):
        _run(tmp_path, _docker_host("1g"), **{caller_model: "a-model"})

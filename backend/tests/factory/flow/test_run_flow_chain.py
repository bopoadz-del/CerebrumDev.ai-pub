"""Chain test of ``run_flow.run_flow``: steps 5 to 9 driven under one run. Each
step is replaced by a recorder, so the test sees which steps ran, in what order,
and with what. Step 8 runs the code-generated Tester in-process (no host, no
port); the run gives one ``boot_timeout_s`` for that test run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.factory.flow.run_flow as run_flow
from app.factory.flow import build_round, flow_run, roles, runner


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


def _wire(monkeypatch, *, plan="approved", rounds=("PASS",)):
    """Replace each step with a recorder. ``rounds`` are the step-8 statuses, in turn."""
    calls = []
    statuses = list(rounds)

    def step5(root, *, reviewer, writer_revise):
        calls.append((5, reviewer, writer_revise))
        return {"outcome": "running" if plan == "approved" else plan}

    def step6(root, qa, *, llm):
        calls.append((6, llm))
        return {"outcome": "running"}

    def step7(root, qa, *, retry, timeout_s, tenant_store, product_id):
        calls.append((7, retry, timeout_s, tenant_store, product_id))
        return {"outcome": "running"}, None

    def step8(root, qa, *, llm, evidence_max_bytes, boot_timeout_s, architect, models):
        assert (models["grader"], models["architect"]) == (llm.config["model"], architect.config["model"])  # the report names the models at work
        assert architect is calls[0][1] or architect.role == "architect"  # whose a red is, he says; the Grader judges
        status = statuses.pop(0)
        calls.append((8, llm, evidence_max_bytes, boot_timeout_s))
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


def _run(tmp_path, **over):
    kwargs = dict(
        boot_timeout_s=20.0,
        timeout_s=40.0,
        evidence_max_bytes=4096,
        env=_roles_env(),
        post="the-post",
    )
    kwargs.update(over)
    return run_flow.run_flow(tmp_path / "product", tmp_path / "qa", tmp_path / "store", **kwargs)


@pytest.mark.parametrize("boot_s", [20.0, 90.0])
def test_every_step8_round_gets_the_runs_boot_timeout(tmp_path, monkeypatch, boot_s):
    calls = _wire(monkeypatch, rounds=("RETRY", "PASS"))
    record = _run(tmp_path, boot_timeout_s=boot_s)
    rounds = [c for c in calls if c[0] == 8]
    assert len(rounds) == 2
    assert [c[3] for c in rounds] == [boot_s, boot_s]
    assert record == {"outcome": "store_green"}


@pytest.mark.parametrize("boot_s", [None, 0, -1, float("nan")])
def test_an_unusable_boot_timeout_is_refused_before_any_step(tmp_path, monkeypatch, boot_s):
    calls = _wire(monkeypatch)
    with pytest.raises(ValueError, match="boot_timeout_s must be a positive number"):
        _run(tmp_path, boot_timeout_s=boot_s)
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
    record = _run(tmp_path)
    assert [c[0] for c in calls] == steps
    assert record["outcome"] == outcome


@pytest.mark.parametrize("rounds", [("RETRY", "PASS"), ("RETRY", "HOLD")])
def test_a_retry_hands_the_rounds_own_outcome_to_the_next_step7(tmp_path, monkeypatch, rounds):
    calls = _wire(monkeypatch, rounds=rounds)
    _run(tmp_path)
    retries = [c[1] for c in calls if c[0] == 7]
    assert retries[0] is None
    assert retries[1].status == "RETRY" and retries[1].round == 1


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"timeout_s": 9.0, "env": _roles_env("b"), "post": "p2", "tenant_store": "a-store", "product_id": "p-9"},
    ],
)
def test_each_step_gets_its_own_inputs(tmp_path, monkeypatch, over):
    """Step 8 gets the run's evidence budget and its one boot timeout. Step 7
    gets the round's retry, the run's timeout, and the owner's tenant store and
    product id the run was given -- the moved Writer reads its own role settings,
    so the run passes it no env/post."""
    calls = _wire(monkeypatch)
    _run(tmp_path, **over)
    want = dict(timeout_s=40.0, boot_timeout_s=20.0, tenant_store=None, product_id="")
    want.update(over)
    by_step = {c[0]: c for c in calls}
    assert by_step[5][1].role == by_step[6][1].role == "architect"
    assert by_step[7][1:] == (None, want["timeout_s"], want["tenant_store"], want["product_id"])
    assert by_step[8][1].role == "grader" and by_step[8][2:] == (4096, want["boot_timeout_s"])
    assert by_step[9][1] == tmp_path / "store"


@pytest.mark.parametrize("plan", ["plan_blocked", "off_track"])
def test_a_plan_not_approved_ends_the_run_after_step5(tmp_path, monkeypatch, plan):
    calls = _wire(monkeypatch, plan=plan)
    record = _run(tmp_path)
    assert [c[0] for c in calls] == [5]
    assert record["outcome"] == plan


@pytest.mark.parametrize("tag, post", [("a", "the-post"), ("b", "p2")])
def test_each_llm_step_gets_its_own_roles_call_built_by_the_run(tmp_path, monkeypatch, tag, post):
    """Step 5 review and step 6 lists: architect. Step 8 Grader: grader. The caller passes env and post only."""
    calls = _wire(monkeypatch)
    _run(tmp_path, env=_roles_env(tag), post=post)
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
    _run(tmp_path, env=_roles_env(tag))
    writer_revise = {c[0]: c for c in calls}[5][2]
    writer_revise(f"feedback-{tag}")
    assert [(workspace, feedback) for workspace, feedback, _ in seen] == [(tmp_path / "product", f"feedback-{tag}")]
    writer_llm = seen[0][2]
    assert (writer_llm.role, writer_llm.config["model"]) == ("writer", f"model-{tag}-writer")


@pytest.mark.parametrize("role", roles.ROLES)
def test_an_unset_role_is_refused_by_name_before_any_step(tmp_path, monkeypatch, role):
    calls = _wire(monkeypatch)
    with pytest.raises(roles.RoleNotConfigured, match=f"for role {role}: FLOW_{role.upper()}_LLM_PROVIDER"):
        _run(tmp_path, env=_roles_env(drop=(role,)))
    assert calls == []


@pytest.mark.parametrize("caller_model", ["reviewer", "qa_llm", "grader_llm", "writer_revise"])
def test_the_caller_cannot_choose_a_model(tmp_path, monkeypatch, caller_model):
    _wire(monkeypatch)
    with pytest.raises(TypeError, match=caller_model):
        _run(tmp_path, **{caller_model: "a-model"})


@pytest.mark.parametrize(
    "rounds,raises",
    [(("PASS",), False), (("HOLD",), False), (("RETRY", "PASS"), False), (("RETRY",), True)],
)
def test_what_step_7_installed_is_there_for_step_8_and_gone_when_the_rounds_end(tmp_path, monkeypatch, rounds, raises):
    """Step 7 installs the product's requirements beside the product root for
    the Factory's own runs of it. Step 8 finds them; when steps 7 and 8 end,
    by a PASS, a HOLD or an error, they are gone."""
    from app.factory.flow import build_selftest

    _wire(monkeypatch, rounds=rounds)
    packages = build_selftest.packages_dir(tmp_path / "product")
    step7, step8 = build_round.run_step7_from_roles, flow_run.run_step8
    seen = []

    def installing_step7(root, qa, **kwargs):
        packages.mkdir(parents=True, exist_ok=True)
        (packages / "installed.py").write_text("X = 1\n", encoding="utf-8")
        return step7(root, qa, **kwargs)

    def watching_step8(root, qa, **kwargs):
        seen.append(packages.is_dir())
        return step8(root, qa, **kwargs)

    monkeypatch.setattr(build_round, "run_step7_from_roles", installing_step7)
    monkeypatch.setattr(flow_run, "run_step8", watching_step8)
    if raises:
        with pytest.raises(IndexError):
            _run(tmp_path)
    else:
        _run(tmp_path)
    assert seen == [True] * (len(rounds) + (1 if raises else 0))
    assert not packages.exists()

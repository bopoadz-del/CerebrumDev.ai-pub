"""The run reads its model roles from the process environment alone.

The blind-rule-end-to-end and two-role proofs that once lived here tested the
old JSON loop (the Writer + coder sub-agent messages). The loop and the coder
role are gone, so those cases are retired with them (see the PR body); the Blind
Rule on the single step-7 prompt -- first round and every retry -- is proven in
``test_build_round_chain``.

What stays is the whole-environment proof of #422 for the run: with only the
``FLOW_<ROLE>_LLM_*`` keys in ``os.environ`` (every ``CEREBRUM_*`` and ``LLM_*``
key removed) and ``env=None``, every model call of the run is still built, each
from its own role, and an unset role is refused by name before any step ran."""

from __future__ import annotations

import os

import pytest

import app.factory.flow.roles as roles
from tests.factory.flow.role_post import role_env


def _only_flow_env(monkeypatch, tag):
    for key in list(os.environ):
        if key.startswith(("CEREBRUM_", "LLM_", "FLOW_")):
            monkeypatch.delenv(key)
    for key, value in role_env(tag).items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("tag", ["one", "two"])
def test_run_flow_builds_every_roles_call_from_the_process_environment_alone(
    tmp_path, monkeypatch, tag
):
    """The whole run with ``env=None``: no CEREBRUM_* and no LLM_* key. Each
    LLM step gets the call of its own role, with its own role's model."""
    from tests.factory.flow.test_run_flow_chain import _docker_host, _run, _wire

    _only_flow_env(monkeypatch, tag)
    assert not [k for k in os.environ if k.startswith(("CEREBRUM_", "LLM_"))]
    calls = _wire(monkeypatch)
    record = _run(tmp_path, _docker_host("1g"), env=None)
    assert record == {"outcome": "store_green"}
    by_step = {c[0]: c for c in calls}
    assert by_step[5][1].role == "architect" and by_step[6][1].role == "architect"
    assert by_step[8][1].role == "grader"
    models = {by_step[5][1].config["model"], by_step[8][1].config["model"]}
    assert models == {f"model-{tag}-architect", f"model-{tag}-grader"}


@pytest.mark.parametrize("drop", ["grader", "architect", "writer"])
def test_run_flow_with_one_role_missing_from_the_process_environment_runs_no_step(
    tmp_path, monkeypatch, drop
):
    from tests.factory.flow.test_run_flow_chain import _docker_host, _run, _wire

    _only_flow_env(monkeypatch, "gone")
    for key in list(os.environ):
        if key.startswith(f"FLOW_{drop.upper()}_"):
            monkeypatch.delenv(key)
    calls = _wire(monkeypatch)
    with pytest.raises(roles.RoleNotConfigured, match=f"role {drop}"):
        _run(tmp_path, _docker_host("1g"), env=None)
    assert calls == []

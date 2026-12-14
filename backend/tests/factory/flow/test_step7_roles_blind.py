"""Step 7 run from its role settings alone, with every model message read.

Two owed proofs of #422:
- the Blind Rule end to end: every message the Writer and the coder
  sub-agent are sent (``RolePost.sent``) carries none of the sealed QA
  lists' text, on a first round and on a retry whose outcome holds that text;
- the whole environment: ``os.environ`` holds only ``FLOW_<ROLE>_LLM_*``
  keys (every ``CEREBRUM_*`` and ``LLM_*`` key removed), the run is given
  ``env=None``, and both calls are built and answered."""

from __future__ import annotations

import os

import pytest

import app.factory.flow.build_round as br
from app.factory.flow import qa_brief
from app.factory.flow.build_receipt import RECEIPT_RELPATH
from tests.factory.flow.role_post import RolePost, role_env
from tests.factory.flow.test_build_round_chain import (
    AFTER_RETRY,
    CRITERION,
    FIRST,
    GREEN,
    ORDER_ONLY,
    START,
    _outcome,
    _product,
)

SECRET_REASON = f"t1: expected status 200 at /svc_a; {CRITERION}"


def _only_flow_env(monkeypatch, tag):
    for key in list(os.environ):
        if key.startswith(("CEREBRUM_", "LLM_", "FLOW_")):
            monkeypatch.delenv(key)
    for key, value in role_env(tag).items():
        monkeypatch.setenv(key, value)


def _writer_turns(paths):
    first, *rest = paths
    turns = [{"actions": [{"action": "write", "path": first, "content": f"{first}\n"}]}]
    if rest:
        turns[0]["actions"].append(
            {"action": "delegate", "paths": rest, "agent": "one", "task": "write these files"}
        )
        turns.append(
            {
                "actions": [
                    {"action": "accept", "paths": rest, "agent": "one"},
                    {"action": "close", "start": START},
                ]
            }
        )
    else:
        turns[0]["actions"].append({"action": "close", "start": START})
    return turns


def _post(paths):
    writer = iter(_writer_turns(paths))
    rest = paths[1:]
    coder = iter(
        [{"actions": [{"action": "write", "path": p, "content": f"{p}\n"} for p in rest]}]
    )
    return RolePost(writer=lambda _m: next(writer), coder_subagent=lambda _m: next(coder))


def _sealed_text(qa):
    brief = qa_brief.QaBrief.model_validate_json(
        (qa / qa_brief.QA_BRIEF_NAME).read_text(encoding="utf-8")
    )
    return [CRITERION, SECRET_REASON, brief.fingerprint, str(qa)]


CASES = [
    ("prototype", FIRST, None, ["svc/a.py"]),
    (
        "prototype",
        AFTER_RETRY,
        _outcome("RETRY", 1, [ORDER_ONLY], reasons=[SECRET_REASON, "g1: why"]),
        ["pkg/x.py", "pkg/y.py"],
    ),
]


@pytest.mark.parametrize("level,steps,retry,paths", CASES)
def test_no_writer_or_coder_message_carries_sealed_list_text(
    tmp_path, monkeypatch, level, steps, retry, paths
):
    _only_flow_env(monkeypatch, "blind")
    product, qa = _product(tmp_path, level, steps, paths)
    post = _post(paths)
    _record, receipt = br.run_step7_from_roles(
        product, qa, retry=retry, max_turns=3, selftest_argv=GREEN, timeout_s=30, post=post
    )
    assert receipt.status == "BUILT"
    roles_sent = {s["role"] for s in post.sent}
    assert "writer" in roles_sent
    assert ("coder_subagent" in roles_sent) == (len(paths) > 1)
    text = "\n".join(str(m["content"]) for s in post.sent for m in s["messages"])
    assert [s for s in _sealed_text(qa) if s in text] == []
    if retry is not None:
        assert ORDER_ONLY in text


@pytest.mark.parametrize("tag", ["one", "two"])
def test_step7_runs_with_only_flow_role_settings_in_the_process_environment(
    tmp_path, monkeypatch, tag
):
    _only_flow_env(monkeypatch, tag)
    assert not [k for k in os.environ if k.startswith(("CEREBRUM_", "LLM_"))]
    product, qa = _product(tmp_path, "prototype", FIRST, ["pkg/x.py", "pkg/y.py"])
    post = _post(["pkg/x.py", "pkg/y.py"])
    _record, receipt = br.run_step7_from_roles(
        product, qa, retry=None, max_turns=3, selftest_argv=GREEN, timeout_s=30, env=None, post=post
    )
    assert receipt.status == "BUILT" and (product / RECEIPT_RELPATH).is_file()
    assert [s["role"] for s in post.sent] == ["writer", "coder_subagent", "writer"]


@pytest.mark.parametrize("drop", ["writer", "coder_subagent"])
def test_a_role_missing_from_the_process_environment_is_refused_before_any_call(
    tmp_path, monkeypatch, drop
):
    _only_flow_env(monkeypatch, "gone")
    for key in list(os.environ):
        if key.startswith(f"FLOW_{drop.upper()}_"):
            monkeypatch.delenv(key)
    product, qa = _product(tmp_path, "prototype", FIRST)
    post = RolePost()
    with pytest.raises(br.roles.RoleNotConfigured, match=f"role {drop}"):
        br.run_step7_from_roles(
            product, qa, retry=None, max_turns=3, selftest_argv=GREEN, timeout_s=30, post=post
        )
    assert post.sent == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize("tag", ["one", "two"])
def test_run_flow_builds_every_roles_call_from_the_process_environment_alone(
    tmp_path, monkeypatch, tag
):
    """The whole run: no CEREBRUM_* and no LLM_* key, ``env`` not passed. Each
    step gets the call of its own role, with its own role's model."""
    from tests.factory.flow.test_run_flow_chain import _docker_host, _run, _wire

    _only_flow_env(monkeypatch, tag)
    calls = _wire(monkeypatch)
    record = _run(tmp_path, _docker_host("1g"), env=None)
    assert record == {"outcome": "store_green"}
    by_step = {c[0]: c for c in calls}
    assert by_step[5][1].role == "architect" and by_step[6][1].role == "architect"
    assert by_step[8][1].role == "grader" and by_step[7][5] is None
    models = {by_step[5][1].config["model"], by_step[8][1].config["model"]}
    assert models == {f"model-{tag}-architect", f"model-{tag}-grader"}


@pytest.mark.parametrize("drop", ["grader", "architect"])
def test_run_flow_with_one_role_missing_from_the_process_environment_runs_no_step(
    tmp_path, monkeypatch, drop
):
    from tests.factory.flow.test_run_flow_chain import _docker_host, _run, _wire

    _only_flow_env(monkeypatch, "gone")
    for key in list(os.environ):
        if key.startswith(f"FLOW_{drop.upper()}_"):
            monkeypatch.delenv(key)
    calls = _wire(monkeypatch)
    with pytest.raises(br.roles.RoleNotConfigured, match=f"role {drop}"):
        _run(tmp_path, _docker_host("1g"), env=None)
    assert calls == []

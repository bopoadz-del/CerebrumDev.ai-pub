"""A push to master is deployed only after the full test run of that same commit has passed."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SHA, OTHER = "a" * 40, "b" * 40


@pytest.fixture()
def gate():
    spec = importlib.util.spec_from_file_location("tested_before_deploy", ROOT / "scripts" / "tested_before_deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(status, conclusion=None, sha=SHA, number=1):
    return {"id": number, "head_sha": sha, "status": status, "conclusion": conclusion, "html_url": f"run/{number}"}


def _ask(gate, answers):
    """What the gate says when it is answered these, one at a time, the last one for ever."""
    clock = [0.0]

    def find():
        return answers.pop(0) if len(answers) > 1 else answers[0]

    ok, why = gate.passed(find, now=lambda: clock[0], wait=lambda s: clock.__setitem__(0, clock[0] + s))
    return ok, why, clock[0]


@pytest.mark.parametrize("conclusion,deployed", [
    ("success", True), ("failure", False), ("cancelled", False), ("timed_out", False), ("skipped", False), (None, False),
])
def test_only_a_run_that_passed_lets_the_deploy_go_on(gate, conclusion, deployed):
    ok, why, waited = _ask(gate, [None, _run("queued"), _run("in_progress"), _run("completed", conclusion)])
    assert ok is deployed and str(conclusion) in why and waited == 3 * gate.ASK_EVERY_S


@pytest.mark.parametrize("answers,limit", [([None], "APPEARS_S"), ([_run("queued")], "WAIT_S"), ([_run("in_progress"), None], "WAIT_S")])
def test_a_run_that_never_comes_or_never_ends_deploys_nothing(gate, answers, limit):
    ok, _why, waited = _ask(gate, answers)
    assert ok is False and waited >= getattr(gate, limit)


@pytest.mark.parametrize("runs,expected", [
    ([_run("completed", "success", OTHER, 9)], None),
    ([_run("completed", "success", SHA, 3), _run("completed", "failure", SHA, 7), _run("completed", "success", OTHER, 9)], 7),
])
def test_it_is_the_newest_run_of_this_very_commit(gate, monkeypatch, runs, expected):
    asked = []

    def gh(command, **kwargs):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps({"workflow_runs": runs}), "")

    monkeypatch.setattr(gate.subprocess, "run", gh)
    found = gate.newest_run("o/r", SHA)
    assert (found and found["id"]) == expected and SHA in asked[0][-1] and gate.TEST_WORKFLOW in asked[0][-1]


@pytest.mark.parametrize("conclusion,code", [("success", 0), ("failure", 1)])
def test_the_job_fails_when_the_tests_did(gate, monkeypatch, capsys, conclusion, code):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setattr(gate, "newest_run", lambda repo, sha: _run("completed", conclusion, sha))
    assert gate.main() == code
    assert ("::error::" in capsys.readouterr().out) is bool(code)


@pytest.mark.parametrize("event,tested,deployed", [
    ("push", "success", True), ("push", "failure", False), ("push", "cancelled", False), ("push", "skipped", False),
    ("workflow_dispatch", "skipped", True),
])
def test_the_deploy_job_needs_it_on_a_push(gate, event, tested, deployed):
    deploy = yaml.safe_load((WORKFLOWS / "deploy-aws.yml").read_text(encoding="utf-8"))["jobs"]["deploy"]
    assert deploy["needs"] == "tested"
    said = deploy["if"].strip().removeprefix("${{").removesuffix("}}")
    for theirs, ours in (("!cancelled()", "True"), ("&&", "and"), ("||", "or"), ("needs.tested.result", repr(tested)), ("github.event_name", repr(event))):
        said = said.replace(theirs, ours)
    assert eval(said, {"__builtins__": {}}) is deployed  # noqa: S307 -- our own workflow line


@pytest.mark.parametrize("job", ["tested", "deploy"])
def test_the_run_it_waits_for_starts_on_the_same_push_and_is_the_whole_suite(gate, job):
    deploy = yaml.safe_load((WORKFLOWS / "deploy-aws.yml").read_text(encoding="utf-8"))
    tests = yaml.safe_load((WORKFLOWS / gate.TEST_WORKFLOW).read_text(encoding="utf-8"))
    # YAML reads the key `on` as True.
    assert tests[True]["push"] == deploy[True]["push"] == {"branches": ["master"]}
    assert "--tests backend/tests" in str(tests["jobs"]) and "--fail-on-red" in str(tests["jobs"])
    assert job in deploy["jobs"]

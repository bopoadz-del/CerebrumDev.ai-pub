"""Chain: product root (steps 2 to 5 on disk) -> run_writer_loop -> the
Writer's prompt (gate + one door) -> a scripted Writer call -> parse_turn ->
apply_turn (writes, a fake coder sub-agent through the referee, verdicts) ->
the turn's facts in the next prompt -> close -> close_build -> the receipt and
the files read back from disk.

Modules: app.factory.flow.build_loop, build_actions, build_run, build_referee,
build_receipt, brief_compiler.
"""

from __future__ import annotations

import json
import sys
import typing

import pytest

import app.factory.flow.build_loop as bl
from app.factory.flow.brief_compiler import BLIND_SENTENCE, two_fails_alert
from app.factory.flow.build_actions import Turn
from app.factory.flow.build_receipt import RECEIPT_RELPATH, load_receipt
from app.factory.flow.build_referee import LEDGER_RELPATH
from app.factory.flow.plan_review import REVIEW_RELPATH, PlanNotApproved
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_actions_chain import FakeAgent
from tests.factory.flow.test_build_run import _approve

ENV_FILES = {"deploy_scripts": "ops/deploy.sh", "env_settings": "ops/app.env"}

START = {"argv": ["run"], "port": 8000, "health": "/health"}
GREEN = [sys.executable, "-c", "print('ok')"]


class FakeWriter(FakeAgent):
    """The Writer's call: scripted replies in order; keeps every prompt."""

    def prompts(self):
        return [m[0]["content"] for m in self.sent]


def _root(tmp_path, paths):
    make_root(tmp_path, paths, write_files=False)
    _approve(tmp_path)
    return tmp_path


def _loop(
    root,
    writer,
    agent=None,
    *,
    facts=(),
    max_turns=4,
    build_id="b1",
    round=1,
    check=lambda prompt: prompt,
):
    return bl.run_writer_loop(
        root,
        writer=writer,
        subagent=agent or FakeAgent([]),
        facts=list(facts),
        max_turns=max_turns,
        build_id=build_id,
        round=round,
        selftest_argv=GREEN,
        timeout_s=30,
        check_prompt=check,
    )


def _write(path, content):
    return {"action": "write", "path": path, "content": content}


def _close():
    return {"action": "close", "start": START}


@pytest.mark.parametrize(
    "paths,agent",
    [(["svc/a.py", "svc/b.py"], "one"), (["pkg/x.py", "pkg/y.py", "pkg/z.py"], "blue")],
)
def test_writer_writes_delegates_accepts_and_closes_built(tmp_path, paths, agent):
    root = _root(tmp_path, paths)
    own, given = paths[0], paths[1:]
    sub = FakeAgent([{"actions": [_write(p, f"sub {p}\n") for p in given]}])
    writer = FakeWriter(
        [
            {
                "actions": [
                    _write(own, f"own {own}\n"),
                    {
                        "action": "delegate",
                        "paths": given,
                        "agent": agent,
                        "task": f"build {given}",
                    },
                ]
            },
            {"actions": [{"action": "accept", "paths": given, "agent": agent}, _close()]},
        ]
    )
    receipt = _loop(root, writer, sub, facts=["retry: the probe failed"], build_id=f"b-{agent}")
    assert receipt.status == "BUILT" and receipt.build_id == f"b-{agent}"
    assert load_receipt(root).build_id == f"b-{agent}"
    assert (root / own).read_text(encoding="utf-8") == f"own {own}\n"
    assert [(root / p).read_text(encoding="utf-8") for p in given] == [f"sub {p}\n" for p in given]
    first, second = writer.prompts()
    for prompt in (first, second):
        assert BLIND_SENTENCE in prompt and "retry: the probe failed" in prompt
        assert all(line in prompt for line in bl.action_facts())
    assert all(f"code wrote {p}" in second for p in paths)
    assert f"code wrote {own}" not in first
    assert [d.outcome for d in receipt.dispatches] == ["delivered", "accepted"]


@pytest.mark.parametrize(
    "bad",
    ["not json at all", {"actions": []}],
)
def test_an_invalid_writer_reply_is_a_fact_on_the_next_turn(tmp_path, bad):
    root = _root(tmp_path, ["svc/a.py"])
    writer = FakeWriter(
        [
            bl.NoJsonObject("no JSON object in the reply") if isinstance(bad, str) else bad,
            {"actions": [_write("svc/a.py", "x = 1\n"), _close()]},
        ]
    )
    receipt = _loop(root, writer)
    assert receipt.status == "BUILT"
    first, second = writer.prompts()
    assert "your last reply was refused" not in first
    assert "your last reply was refused" in second


@pytest.mark.parametrize(
    "paths,blocker",
    [(["svc/a.py", "svc/b.py"], "refused"), (["pkg/x.py", "pkg/y.py"], "awaiting")],
)
def test_close_does_not_run_on_a_refused_action_or_an_open_delivery(tmp_path, paths, blocker):
    root = _root(tmp_path, paths)
    sub = FakeAgent([{"actions": [_write(paths[1], "y = 2\n")]}])
    if blocker == "refused":
        first = [
            _write(paths[0], "a\n"),
            _write(paths[1], "b\n"),
            _write("outside/x.py", "z\n"),
            _close(),
        ]
        settle = []
    else:
        first = [
            _write(paths[0], "a\n"),
            {"action": "delegate", "paths": [paths[1]], "agent": "one", "task": "write it"},
            _close(),
        ]
        settle = [{"action": "accept", "paths": [paths[1]], "agent": "one"}]
    writer = FakeWriter([{"actions": first}, {"actions": [*settle, _close()]}])
    receipt = _loop(root, writer, sub)
    second = writer.prompts()[1]
    assert "close not run" in second
    assert (
        ("refused" in second)
        if blocker == "refused"
        else ("awaiting your accept or reject" in second)
    )
    assert receipt.status == "BUILT" and len(writer.sent) == 2


@pytest.mark.parametrize("max_turns", [1, 3])
def test_no_close_within_max_turns_is_refused_and_writes_no_receipt(tmp_path, max_turns):
    root = _root(tmp_path, ["svc/a.py"])
    writer = FakeWriter(
        [{"actions": [_write("svc/a.py", f"v{n}\n")]} for n in range(max_turns + 1)]
    )
    with pytest.raises(bl.BuildNotClosed, match=f"in {max_turns} turn"):
        _loop(root, writer, max_turns=max_turns)
    assert len(writer.sent) == max_turns
    assert not (root / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize("max_turns", [0, True])
def test_max_turns_must_be_a_whole_number_of_at_least_one(tmp_path, max_turns):
    root = _root(tmp_path, ["svc/a.py"])
    writer = FakeWriter([])
    with pytest.raises(ValueError, match="max_turns"):
        _loop(root, writer, max_turns=max_turns)
    assert writer.sent == []


@pytest.mark.parametrize(
    "paths,agents",
    [(["svc/a.py", "svc/b.py"], ("one", "two")), (["pkg/x.py", "pkg/y.py"], ("red", "blue"))],
)
def test_two_rejects_put_the_alert_in_the_next_prompt_and_the_writer_takes_over(
    tmp_path, paths, agents
):
    root = _root(tmp_path, paths)
    item = [paths[1]]
    sub = FakeAgent([{"actions": [_write(item[0], f"try {n}\n")]} for n in range(2)])
    script = []
    for agent in agents:
        script.append(
            {"actions": [{"action": "delegate", "paths": item, "agent": agent, "task": "t"}]}
        )
        script.append(
            {"actions": [{"action": "reject", "paths": item, "agent": agent, "reason": "a stub"}]}
        )
    script.append({"actions": [_write(paths[0], "a\n"), _write(item[0], "own\n"), _close()]})
    writer = FakeWriter(script)
    receipt = _loop(root, writer, sub, max_turns=len(script))
    prompts = writer.prompts()
    alert = two_fails_alert(agents[1])
    assert alert not in prompts[3] and alert in prompts[4]
    assert receipt.status == "BUILT" and (root / item[0]).read_text(encoding="utf-8") == "own\n"
    assert [t.agent for t in receipt.takeovers] == [agents[1]]
    saved = json.loads((root / LEDGER_RELPATH).read_text(encoding="utf-8"))
    assert [d["outcome"] for d in saved["dispatches"]] == ["delivered", "failed"] * 2


@pytest.mark.parametrize("edit", ["remove_review", "edit_brief"])
def test_the_loop_makes_no_call_without_the_approved_plan(tmp_path, edit):
    root = _root(tmp_path, ["svc/a.py"])
    if edit == "remove_review":
        (root / REVIEW_RELPATH).unlink()
    else:
        brief = root / "docs" / "BUILD_BRIEF.md"
        brief.write_text(brief.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    writer = FakeWriter([])
    with pytest.raises(PlanNotApproved):
        _loop(root, writer)
    assert writer.sent == []


@pytest.mark.parametrize("path", [bl.CATALOGUE_PATH, None])
def test_the_action_catalogue_names_every_action_and_field_of_the_turn(tmp_path, path):
    if path is None:
        data = json.loads(bl.CATALOGUE_PATH.read_text(encoding="utf-8"))
        data["actions"][0]["fields"] = ["path"]
        path = tmp_path / "writer_actions.json"
        path.write_text(json.dumps(data), encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8"))
    union = typing.get_args(typing.get_args(Turn.model_fields["actions"].annotation)[0])[0]
    models = {m.model_fields["action"].annotation.__args__[0]: m for m in typing.get_args(union)}
    listed = {e["action"]: sorted(e["fields"]) for e in data["actions"]}
    wanted = {name: sorted(set(m.model_fields) - {"action"}) for name, m in models.items()}
    assert (listed == wanted) is (path == bl.CATALOGUE_PATH)
    assert len(bl.action_facts(path)) == 1 + len(data["actions"])


@pytest.mark.parametrize("turns", [1, 3])
def test_every_prompt_passes_the_callers_check_before_the_writer_sees_it(tmp_path, turns):
    root = _root(tmp_path, ["svc/a.py"])
    replies = [{"actions": [_write("svc/a.py", f"v{n}\n")]} for n in range(turns - 1)] + [
        {"actions": [_close()]}
    ]
    writer = FakeWriter(replies)
    seen = []

    def check(prompt):
        seen.append(prompt)
        return prompt + f"\nchecked {len(seen)}"

    _loop(root, writer, check=check)
    assert len(seen) == turns
    assert writer.prompts() == [p + f"\nchecked {n}" for n, p in enumerate(seen, 1)]


class _Refused(ValueError):
    pass


@pytest.mark.parametrize("refuse_at", [1, 2])
def test_a_prompt_the_check_refuses_reaches_no_writer_and_writes_no_receipt(tmp_path, refuse_at):
    root = _root(tmp_path, ["svc/a.py"])
    writer = FakeWriter([{"actions": [_write("svc/a.py", "v\n")]}, {"actions": [_close()]}])
    seen = []

    def check(prompt):
        seen.append(prompt)
        if len(seen) == refuse_at:
            raise _Refused(f"refused prompt {refuse_at}")
        return prompt

    with pytest.raises(_Refused, match=f"refused prompt {refuse_at}"):
        _loop(root, writer, check=check)
    assert len(writer.sent) == refuse_at - 1
    assert not (root / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize(
    "level,declared,start,round,status,missing",
    [
        ("pilot", ["deploy_scripts", "env_settings"], START, 1, "BUILT", []),
        (
            "production",
            ["env_settings"],
            {"argv": ["serve", "--fast"], "port": 9100, "health": "/ready"},
            2,
            "NOT_BUILT",
            ["deploy_scripts"],
        ),
    ],
)
def test_the_writers_close_carries_start_and_environment_to_the_receipt(
    tmp_path, level, declared, start, round, status, missing
):
    paths = ["svc/a.py", *ENV_FILES.values()]
    make_root(tmp_path, paths, level=level, write_files=False)
    _approve(tmp_path, level=level)
    environment = [{"id": i, "paths": [ENV_FILES[i]]} for i in declared]
    close = {"action": "close", "start": start, "environment": environment}
    writer = FakeWriter([{"actions": [*(_write(p, "x = 1\n") for p in paths), close]}])
    receipt = _loop(tmp_path, writer, round=round)
    for got in (receipt, load_receipt(tmp_path)):
        assert got.status == status and got.environment_missing == missing
        assert [e.model_dump() for e in got.environment] == environment
        assert got.start.model_dump() == start and got.round == round and got.level == level


@pytest.mark.parametrize("declared", [["deploy_scripts", "env_settings"], ["env_settings"]])
def test_apply_turn_hands_back_the_writers_close_with_its_environment(tmp_path, declared):
    root = _root(tmp_path, ["svc/a.py"])
    environment = [{"id": i, "paths": [ENV_FILES[i]]} for i in declared]
    turn = bl.parse_turn(
        {
            "actions": [
                _write("svc/a.py", "x = 1\n"),
                {"action": "close", "start": START, "environment": environment},
            ]
        }
    )
    result = bl.apply_turn(root, bl.open_ledger(root), turn, subagent=FakeAgent([]))
    assert result.written == ["svc/a.py"] and result.facts == []
    assert [e.model_dump() for e in result.close.environment] == environment
    assert result.close.start.model_dump() == START

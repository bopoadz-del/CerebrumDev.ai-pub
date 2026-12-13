"""Chain: product root (steps 2 to 5 on disk) -> the Writer's scripted JSON
reply -> parse_turn -> apply_turn (writes, delegation through the referee, a
fake coder sub-agent call, verdicts) -> ledger saved -> the Writer's next
prompt and the files on disk read back.

Modules: app.factory.flow.build_actions, build_referee, build_run.
"""

from __future__ import annotations

import json

import pytest

import app.factory.flow.build_actions as ba
from app.factory.flow.brief_compiler import BLIND_SENTENCE, two_fails_alert
from app.factory.flow.build_referee import LEDGER_RELPATH
from app.factory.flow.build_run import open_ledger, writer_prompt
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_run import _approve


class FakeAgent:
    """A coder sub-agent that returns its scripted replies in order and keeps
    the messages it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def __call__(self, messages):
        self.sent.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _root(tmp_path, paths):
    make_root(tmp_path, paths, write_files=False)
    _approve(tmp_path)
    return tmp_path


def _turn(tmp_path, actions, agent=None):
    ledger = open_ledger(tmp_path)
    return ba.apply_turn(
        tmp_path, ledger, ba.parse_turn({"actions": actions}), subagent=agent or FakeAgent([])
    )


def _writes(pairs):
    return {"actions": [{"action": "write", "path": p, "content": c} for p, c in pairs]}


@pytest.mark.parametrize(
    "paths,bad",
    [
        (["svc/a.py", "svc/b.py"], ["../escape.py", "svc/c.py"]),
        (["pkg/x.py", "pkg/y.py"], ["/abs/x.py", "docs/other.md"]),
    ],
)
def test_writer_writes_only_manifest_paths_inside_the_root(tmp_path, paths, bad):
    root = _root(tmp_path, paths)
    actions = [{"action": "write", "path": p, "content": f"# {p}\n"} for p in [paths[0], *bad]]
    out = _turn(root, actions)
    assert out.written == [paths[0]]
    assert (root / paths[0]).read_text(encoding="utf-8") == f"# {paths[0]}\n"
    assert len(out.facts) == len(bad)
    assert "not a path inside the product root" in out.facts[0]
    assert "not in the approved WORK_PLAN file manifest" in out.facts[1]
    assert not (root / bad[1]).exists()
    assert not (tmp_path.parent / "escape.py").exists()


@pytest.mark.parametrize(
    "paths,agents",
    [
        (["svc/a.py", "svc/b.py"], ("one", "two")),
        (["pkg/x.py", "pkg/y.py", "pkg/z.py"], ("red", "blue")),
    ],
)
def test_delegate_deliver_reject_twice_then_refused_and_alerted(tmp_path, paths, agents):
    root = _root(tmp_path, paths)
    item = paths[:2]
    for n, agent in enumerate(agents):
        fake = FakeAgent([_writes([(p, f"v{n} {p}\n") for p in item])])
        out = _turn(
            root,
            [{"action": "delegate", "paths": item, "agent": agent, "task": f"build {item}"}],
            fake,
        )
        assert out.facts == [] and out.written == item
        assert (root / item[0]).read_text(encoding="utf-8") == f"v{n} {item[0]}\n"
        sent = fake.sent[0]
        assert BLIND_SENTENCE in sent[0]["content"]
        body = json.loads(sent[1]["content"])
        assert body["paths"] == sorted(item) and body["task"] == f"build {item}"
        assert body["current"][item[0]] == (None if n == 0 else f"v{n - 1} {item[0]}\n")
        out = _turn(
            root,
            [
                {
                    "action": "reject",
                    "paths": item,
                    "agent": agent,
                    "reason": f"{agent}: its test is red",
                }
            ],
        )
        assert out.facts == []

    late = FakeAgent([_writes([(item[0], "late\n")])])
    out = _turn(
        root, [{"action": "delegate", "paths": item, "agent": "late", "task": "again"}], late
    )
    assert late.sent == [] and out.written == []
    assert "take over and write this code yourself" in out.facts[0]
    stored = json.loads((root / LEDGER_RELPATH).read_text(encoding="utf-8"))
    assert [d["outcome"] for d in stored["dispatches"]] == [
        "delivered",
        "failed",
        "delivered",
        "failed",
        "refused",
    ]
    assert stored["dispatches"][3]["reason"] == f"{agents[1]}: its test is red"
    assert two_fails_alert(agents[1]) in writer_prompt(root, facts=[])

    out = _turn(root, [{"action": "write", "path": item[0], "content": "mine\n"}])
    assert out.written == [item[0]] and (root / item[0]).read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize(
    "paths,stray",
    [
        (["svc/a.py", "svc/b.py"], "svc/b.py"),
        (["pkg/x.py", "pkg/y.py"], "../pkg/x.py"),
    ],
)
def test_a_delivery_off_its_paths_is_refused_whole_and_counts_as_a_fail(tmp_path, paths, stray):
    root = _root(tmp_path, paths)
    item = paths[:1]
    replies = [
        _writes([(item[0], "good\n"), (stray, "stray\n")]),
        {"actions": [{"action": "accept", "paths": item, "agent": "self"}]},
    ]
    for n, reply in enumerate(replies):
        out = _turn(
            root,
            [{"action": "delegate", "paths": item, "agent": f"ag{n}", "task": "t"}],
            FakeAgent([reply]),
        )
        assert out.written == [] and len(out.facts) == 1
        assert f"the delivery of 'ag{n}' was refused" in out.facts[0]
        assert ("a sub-agent may only write" in out.facts[0]) == (n == 1)
    assert not (root / item[0]).exists()
    assert open_ledger(root).takeovers() == [{"work_item_id": item[0], "agent": "ag1"}]
    assert two_fails_alert("ag1") in writer_prompt(root, facts=[])


@pytest.mark.parametrize(
    "paths,agent",
    [
        (["svc/a.py", "svc/b.py"], "one"),
        (["pkg/x.py", "pkg/y.py"], "two"),
    ],
)
def test_a_verdict_needs_a_delivery_and_a_delivery_needs_a_verdict(tmp_path, paths, agent):
    root = _root(tmp_path, paths)
    item = paths[:1]
    out = _turn(root, [{"action": "accept", "paths": item, "agent": agent}])
    assert "has no delivery" in out.facts[0]
    _turn(
        root,
        [{"action": "delegate", "paths": item, "agent": agent, "task": "t"}],
        FakeAgent([_writes([(item[0], "x\n")])]),
    )
    other = FakeAgent([_writes([(item[0], "y\n")])])
    out = _turn(root, [{"action": "delegate", "paths": item, "agent": "other", "task": "t"}], other)
    assert other.sent == [] and "awaiting your verdict" in out.facts[0]
    out = _turn(root, [{"action": "accept", "paths": item, "agent": agent}])
    assert out.facts == []
    out = _turn(root, [{"action": "accept", "paths": item, "agent": agent}])
    assert "has no delivery" in out.facts[0]
    assert [d.outcome for d in open_ledger(root).dispatches] == ["delivered", "accepted"]
    assert (root / item[0]).read_text(encoding="utf-8") == "x\n"


@pytest.mark.parametrize(
    "actions,fault",
    [
        ([{"action": "reject", "paths": ["a"], "agent": "x", "reason": "   "}], "reason"),
        ([{"action": "reject", "paths": ["a"], "agent": "x"}], "reason"),
        ([{"action": "delete", "path": "a"}], "does not match any of the expected tags"),
        ([{"action": "write", "path": "a", "content": "x", "mode": "0777"}], "Extra inputs"),
        ([{"action": "delegate", "paths": [], "agent": "x", "task": "t"}], "paths"),
        (
            [
                {"action": "close", "start": {"argv": ["run"], "port": 8000, "health": "/h"}},
                {"action": "write", "path": "a", "content": "x"},
            ],
            "close must be the last action",
        ),
        ([], "actions"),
    ],
)
def test_a_malformed_turn_is_refused_by_name(actions, fault):
    with pytest.raises(ba.ActionInvalid) as err:
        ba.parse_turn({"actions": actions})
    assert fault in str(err.value)


@pytest.mark.parametrize(
    "paths,start",
    [
        (["svc/a.py"], {"argv": ["python", "-m", "svc"], "port": 8000, "health": "/health"}),
        (["pkg/x.py", "pkg/y.py"], {"argv": ["node", "x.js"], "port": 3000, "health": "/ok"}),
    ],
)
def test_close_is_handed_back_after_the_writes(tmp_path, paths, start):
    root = _root(tmp_path, paths)
    out = _turn(
        root,
        [
            {"action": "write", "path": paths[-1], "content": "z\n"},
            {"action": "close", "start": start},
        ],
    )
    assert out.written == [paths[-1]]
    assert out.close is not None and out.close.start.model_dump() == start


@pytest.mark.parametrize(
    "paths,first,second,error",
    [
        (["svc/a.py", "svc/b.py", "svc/c.py"], ["svc/a.py"], ["svc/b.py", "svc/c.py"], OSError),
        (["pkg/x.py", "pkg/y.py"], ["pkg/y.py"], ["pkg/x.py"], TimeoutError),
    ],
)
def test_an_error_mid_turn_still_saves_the_delivery_already_on_disk(
    tmp_path, paths, first, second, error
):
    root = _root(tmp_path, paths)
    fake = FakeAgent([_writes([(p, f"done {p}\n") for p in first]), error("call failed")])
    actions = [
        {"action": "delegate", "paths": first, "agent": "one", "task": "first"},
        {"action": "delegate", "paths": second, "agent": "two", "task": "second"},
    ]
    with pytest.raises(error, match="call failed"):
        _turn(root, actions, fake)
    assert len(fake.sent) == 2
    assert (root / first[0]).read_text(encoding="utf-8") == f"done {first[0]}\n"
    stored = json.loads((root / LEDGER_RELPATH).read_text(encoding="utf-8"))
    assert [(d["agent"], d["outcome"]) for d in stored["dispatches"]] == [("one", "delivered")]
    out = _turn(
        root, [{"action": "accept", "paths": first, "agent": "one", "reason": "its test is green"}]
    )
    assert out.facts == []

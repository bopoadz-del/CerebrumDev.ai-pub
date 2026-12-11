"""The Blind Rule as access control: the QA brief is stored where no root
the Writer's confinement may be granted can reach it (common order 3a.1)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import app.factory.build.agent_confine as agent_confine
import app.factory.build.coder_session as coder_session
import app.factory.build.qa.brief as qa
import app.factory.build.runner as runner


def _brief(ids):
    return {
        "schema": qa.SCHEMA,
        "level": "prototype",
        "testing_list": [{"id": i, "capability_id": "cap_a", "kind": "http"} for i in ids],
        "grading_list": [],
    }


@pytest.mark.parametrize("parts", [("builds", "ws1"), ("a", "b", "deep ws")])
def test_no_writer_root_reaches_the_stored_qa_brief(tmp_path, parts):
    ws = tmp_path.joinpath(*parts)
    ws.mkdir(parents=True)
    root = qa.qa_root(ws)
    path = qa.store(_brief(["p1", "p2"]), root)
    target = os.path.realpath(path)
    for granted in runner.agent_rw_roots_for(ws):
        g = os.path.realpath(granted)
        assert not (target == g or target.startswith(g + os.sep)), granted


@pytest.mark.parametrize("parts", [("builds", "ws1"), ("x", "product")])
def test_confinement_narrowing_never_grants_the_qa_root(tmp_path, parts):
    """What the spawn really grants: ``narrow_rw_roots`` over each role's cwd
    and extras. The QA root, a same-parent sibling, is never among them."""
    ws = tmp_path.joinpath(*parts)
    ws.mkdir(parents=True)
    root = qa.qa_root(ws)
    root.mkdir()
    for role in runner.BuildRole:
        cwd = runner.role_staging_dir(ws, role) or ws
        cwd.mkdir(parents=True, exist_ok=True)
        extras = coder_session.agent_rw_extras(
            type("W", (), {"workspace": cwd, "destination": ws})()
        )
        granted = agent_confine.narrow_rw_roots(cwd, extras)
        assert os.path.realpath(root) not in {os.path.realpath(g) for g in granted}


@pytest.mark.parametrize("grant", ["grader_root", "grader_parent", "inside_grader"])
def test_qa_root_refused_when_the_writer_could_reach_it(tmp_path, monkeypatch, grant):
    ws = tmp_path / "builds" / "ws1"
    ws.mkdir(parents=True)
    leaked = ws.parent / (ws.name + ".grader")
    if grant == "grader_parent":
        leaked = ws.parent
    if grant == "inside_grader":
        leaked = leaked / "scratch"
    real = runner.agent_rw_roots_for
    monkeypatch.setattr(
        runner, "agent_rw_roots_for", lambda w: (*real(w), Path(leaked))
    )
    with pytest.raises(qa.BlindRuleBreach) as exc:
        qa.qa_root(ws)
    assert str(leaked) in str(exc.value)

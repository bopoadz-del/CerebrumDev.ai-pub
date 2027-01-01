"""Proof of step 3 in the new flow: step 1's chat brief, step 2's order from a
scripted LLM, then the Collector and Cloner and the brief compiler on a real
Store folder. A block the Store lacks never halts the run."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest

from app.factory.flow.roles import RoleNotConfigured
from tests.factory.flow.role_post import RolePost, role_env

import app.factory.flow.levels as levels
from app.factory.flow.brief_compiler import BRIEF_RELPATH, quoted
from app.factory.flow.chat_brief import Citation, build_chat_brief
from app.factory.flow.collector import VENDOR_RELPATH, CollectError, tree_sha256
from app.factory.flow.ledger import Ledger
from app.factory.flow.runner import ARCHITECT_STEP, COLLECT_STEP, run
from app.factory.flow.store import MANIFEST, REGISTRY
from tests.factory.flow.store_certificates import certify

TURNS = ["level please", "  A tool to log site visits — called Visita ", "Only me tests it", "CSV in, PDF out\twith totals"]
LEVELS = levels.level_ids()[:2]
SUGGESTED = [
    {"block_id": "neutral_alpha", "usage": "whole", "suggestion": "keep the records"},
    {"block_id": "not_in_store", "usage": "partial", "suggestion": "a PDF writer"},
    {"block_id": "neutral_beta", "usage": "none", "suggestion": "no summary needed"},
]


@pytest.fixture
def store_root(tmp_path):
    root = tmp_path / "store"
    for bid, code in {"neutral_alpha": "def run(x):\n    return x\n", "neutral_beta": "def run(y):\n    return [y]\n"}.items():
        folder = root / REGISTRY / bid
        folder.mkdir(parents=True)
        (folder / MANIFEST).write_text(json.dumps({
            "id": bid, "description": f"neutral {bid}",
            "digests": {MANIFEST: "0" * 64, "block.py": hashlib.sha256(code.encode("utf-8")).hexdigest()},
        }), encoding="utf-8")
        certify(folder)
        (folder / "block.py").write_text(code, encoding="utf-8")
    return root


def _chat_brief(level_id):
    questions = [q["id"] for q in levels.questions_for(level_id)]
    return build_chat_brief(level_id, TURNS, [Citation(q, i) for q, i in zip(questions, range(1, 4))], [1], [])


class ScriptedLlm:
    def __init__(self, reply):
        self.reply = reply

    def __call__(self, messages):
        return self.reply


def _draft(level_id):
    return {
        "level": level_id, "product_name": "Visita", "summary": "logs site visits",
        "capabilities": [
            {"id": "c1", "description": "log a visit", "origin": "user", "requirement_refs": [1, 3], "blocks": SUGGESTED},
            {"id": "c2", "description": "one tester", "origin": "user", "requirement_refs": [2], "blocks": []},
        ],
    }


def _events(workspace):
    return [(r["step"], r["event"]) for r in Ledger(workspace).read()]


@pytest.mark.parametrize("level_id", LEVELS)
def test_step3_pulls_what_the_store_has_and_lists_the_rest(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    result = run(_chat_brief(level_id), workspace=ws, store_root=store_root, env=role_env(), post=RolePost(architect=ScriptedLlm(_draft(level_id))), through=COLLECT_STEP)

    assert sorted(result.collection.pulled) == ["neutral_alpha"]
    assert result.collection.from_scratch == ["not_in_store"]
    assert tree_sha256(ws / VENDOR_RELPATH / "neutral_alpha") == tree_sha256(store_root / REGISTRY / "neutral_alpha")
    assert not (ws / VENDOR_RELPATH / "neutral_beta").exists()
    assert _events(ws) == [
        (ARCHITECT_STEP, "STEP_STARTED"), (ARCHITECT_STEP, "STEP_DONE"),
        (COLLECT_STEP, "STEP_STARTED"), (COLLECT_STEP, "STEP_DONE"),
    ]
    assert result.brief_path == ws / BRIEF_RELPATH


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_brief_carries_the_users_words_and_the_manifest(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    run(_chat_brief(level_id), workspace=ws, store_root=store_root, env=role_env(), post=RolePost(architect=ScriptedLlm(_draft(level_id))), through=COLLECT_STEP)
    brief = (ws / BRIEF_RELPATH).read_text(encoding="utf-8")

    for turn in TURNS[1:]:
        assert quoted(turn) in brief
    manifest = brief.split("## Block manifest\n")[1].strip().split("\n")
    assert manifest == [
        "Block: neutral_alpha. Usage: whole. Suggestion: keep the records",
        "Block: not_in_store. Usage: partial. Suggestion: a PDF writer (Not in the Store: it is on the Build from Scratch list.)",
        "Block: neutral_beta. Usage: none. Suggestion: no summary needed",
    ]
    scratch = brief.split("## Build from Scratch\n")[1].split("\n\n")[0].split("\n")
    assert scratch == [
        "Scratch: not_in_store. Capability: c1. Reason: the Store holds no block not_in_store.",
        "Scratch: c2. Capability: c2. Reason: no Store block was suggested for it.",
    ]
    assert levels.specs_text(level_id) in brief.split("## Build\n")[1]


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_refused_step2_never_starts_step3(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    with pytest.raises(RoleNotConfigured, match="for role architect"):
        run(_chat_brief(level_id), workspace=ws, store_root=store_root, env=role_env(drop=("architect",)), post=RolePost(), through=COLLECT_STEP)
    assert Ledger(ws).read() == []
    assert not (ws / BRIEF_RELPATH).exists()


@pytest.mark.parametrize("through, last", [(ARCHITECT_STEP, ARCHITECT_STEP), (COLLECT_STEP, COLLECT_STEP)])
def test_a_run_that_stops_before_the_writer_needs_no_writer_role(tmp_path, store_root, through, last):
    """Steps 2 and 3 read the Architect's role only: an unset Writer role does not refuse them."""
    ws = tmp_path / "ws"
    result = run(_chat_brief(LEVELS[0]), workspace=ws, store_root=store_root, env=role_env(drop=("writer",)),
                 post=RolePost(architect=ScriptedLlm(_draft(LEVELS[0]))), through=through)
    assert result.order_path.exists()
    assert _events(ws)[-1] == (last, "STEP_DONE")
    assert (result.brief_path is not None) == (through >= COLLECT_STEP)


@pytest.mark.parametrize("reason", ["disk full", "read-only"])
def test_a_failed_copy_refuses_step3_and_writes_no_brief(tmp_path, store_root, monkeypatch, reason):
    def refuse(src, dst):
        raise OSError(reason)

    monkeypatch.setattr(shutil, "copy2", refuse)
    ws = tmp_path / "ws"
    with pytest.raises(CollectError, match=reason):
        run(_chat_brief(LEVELS[0]), workspace=ws, store_root=store_root, env=role_env(), post=RolePost(architect=ScriptedLlm(_draft(LEVELS[0]))), through=COLLECT_STEP)
    assert _events(ws)[-1] == (COLLECT_STEP, "STEP_REFUSED")
    assert not (ws / BRIEF_RELPATH).exists()

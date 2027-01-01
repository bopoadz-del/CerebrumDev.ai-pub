"""Proof of step 4 in the new flow: chat brief (step 1) -> order (step 2) ->
pulled blocks and BUILD_BRIEF.md (step 3) -> the Writer's WORK_PLAN.md, on a
real Store folder with scripted Architect and Writer LLMs."""

from __future__ import annotations

import hashlib
import json

import pytest

from app.factory.flow.roles import RoleNotConfigured
from tests.factory.flow.role_post import RolePost, role_env

import app.factory.flow.levels as levels
from app.factory.flow.architect_draft import MAX_RETRIES
from app.factory.flow.brief_compiler import BRIEF_RELPATH
from app.factory.flow.collector import COLLECTION_RELPATH, shown
from app.factory.flow.chat_brief import Citation, build_chat_brief
from app.factory.flow.ledger import Ledger
from app.factory.flow.runner import (
    ARCHITECT_STEP,
    COLLECT_STEP,
    WRITER_STEP,
    UnknownStep,
    revise,
    run,
    writer_reviser,
)
from app.factory.flow.store import MANIFEST, REGISTRY
from app.factory.flow.work_plan import (
    PLAN_JSON_RELPATH,
    PLAN_RELPATH,
    BriefMissing,
    FeedbackEmpty,
    PlanMissing,
    PlanRefused,
    WriterProviderFailure,
    WriterUnavailable,
)
from tests.factory.flow.store_certificates import certify

TURNS = ["level please", "A tool to log site visits, called Visita", "Only me tests it", "CSV in, PDF out"]
LEVELS = levels.level_ids()[:2]


@pytest.fixture
def store_root(tmp_path):
    root = tmp_path / "store"
    folder = root / REGISTRY / "neutral_alpha"
    folder.mkdir(parents=True)
    (folder / MANIFEST).write_text(json.dumps({
        "id": "neutral_alpha", "description": "keeps records",
        "inputs": [{"name": "record"}],
        "digests": {MANIFEST: "0" * 64, "block.py": hashlib.sha256(b"def run(x):\n    return x\n").hexdigest()},
    }), encoding="utf-8")
    certify(folder)
    (folder / "block.py").write_text("def run(x):\n    return x\n", encoding="utf-8")
    return root


def _chat_brief(level_id):
    questions = [q["id"] for q in levels.questions_for(level_id)]
    return build_chat_brief(level_id, TURNS, [Citation(q, i) for q, i in zip(questions, range(1, 4))], [1], [])


def _order(level_id):
    return {
        "level": level_id, "product_name": "Visita",
        "capabilities": [
            {"id": "log_visit", "description": "log a visit", "origin": "user", "requirement_refs": [1],
             "blocks": [{"block_id": "neutral_alpha", "usage": "whole"},
                        {"block_id": "pdf_writer", "usage": "partial", "suggestion": "PDF out"}]},
            {"id": "export", "description": "CSV in, PDF out", "origin": "user", "requirement_refs": [3], "blocks": []},
        ],
    }


PLAN = {
    "files": [{"path": "app/visits.py", "purpose": "visit records"}, {"path": "app/pdf.py", "purpose": "PDF out"},
              {"path": "scratch_blocks/pdf_writer/block.json", "purpose": "pdf_writer spec"}],
    "routes": [{"method": "POST", "path": "/visits", "file": "app/visits.py", "purpose": "log a visit"},
               {"method": "GET", "path": "/export.pdf", "file": "app/pdf.py", "purpose": "the PDF"}],
    "capabilities": [
        {"capability_id": "log_visit", "files": ["app/visits.py"], "routes": ["POST /visits"], "approach": "store it"},
        {"capability_id": "export", "files": ["app/pdf.py"], "routes": ["GET /export.pdf"], "approach": "render it"},
    ],
    "blocks": [{"block_id": "neutral_alpha", "decision": "use_whole", "how": "call run()"},
               {"block_id": "pdf_writer", "decision": "build_new", "how": "write app/pdf.py"}],
    # The QA generator's facts, required for a route-ful plan (owner's 6:43 PM
    # ruling). These routes take no request/reply fields, so only these two.
    "data_dir_setting": "VISITS_DIR",
    "app_entry": "app.main:app",
}


class Scripted:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _events(ws, step=None):
    return [(r["step"], r["event"]) for r in Ledger(ws).read() if step is None or r["step"] == step]


@pytest.mark.parametrize("drop", [("writer",), ("architect", "writer")])
def test_an_unset_role_is_refused_by_name_before_step2(tmp_path, store_root, drop):
    """Steps 2 to 4 read the Architect and the Writer from their own settings only."""
    ws = tmp_path / "ws"
    with pytest.raises(RoleNotConfigured, match=f"for role {drop[0]}: FLOW_{drop[0].upper()}_LLM_PROVIDER"):
        run(_chat_brief(LEVELS[0]), workspace=ws, store_root=store_root,
            env=role_env(drop=drop), post=RolePost(architect=Scripted(_order(LEVELS[0])), writer=Scripted(PLAN)))
    assert Ledger(ws).read() == []


@pytest.mark.parametrize("level_id", LEVELS)
def test_step4_writes_the_work_plan_after_steps_2_and_3(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    writer = Scripted(PLAN)
    result = run(_chat_brief(level_id), workspace=ws, store_root=store_root,
                 env=role_env(), post=RolePost(architect=Scripted(_order(level_id)), writer=writer))

    assert result.plan_path == ws / PLAN_RELPATH
    text = (ws / PLAN_RELPATH).read_text(encoding="utf-8")
    for section in ("## File manifest", "## Route map", "## Capability mapping", "## Block execution"):
        assert section in text
    assert "- Scratch: pdf_writer. Capability: log_visit. Plan: write app/pdf.py" in text
    assert "- Block: neutral_alpha. Usage: whole. Plan: call run(). Adapter: none" in text
    assert "- `POST /visits` -> `app/visits.py`: log a visit. Capability: log_visit" in text
    assert json.loads((ws / PLAN_JSON_RELPATH).read_text(encoding="utf-8"))["routes"][0]["path"] == "/visits"
    assert _events(ws) == [(s, e) for s in (ARCHITECT_STEP, COLLECT_STEP, WRITER_STEP)
                           for e in ("STEP_STARTED", "STEP_DONE")]
    # The Writer reads the single source step 3 wrote: the brief and the collection verbatim.
    user = writer.seen[0][1]["content"]
    assert user.startswith((ws / BRIEF_RELPATH).read_text(encoding="utf-8").rstrip("\n"))
    assert shown((ws / COLLECTION_RELPATH).read_text(encoding="utf-8")).rstrip("\n") in user
    assert '"description": "keeps records"' in user


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_plan_that_never_maps_every_capability_is_refused(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    bad = {**PLAN, "capabilities": PLAN["capabilities"][:1]}
    with pytest.raises(PlanRefused, match="not mapped: export"):
        run(_chat_brief(level_id), workspace=ws, store_root=store_root,
            env=role_env(), post=RolePost(architect=Scripted(_order(level_id)), writer=Scripted(*[bad] * (MAX_RETRIES + 1))))
    assert not (ws / PLAN_RELPATH).exists()
    started = [(WRITER_STEP, "STEP_STARTED")] * (MAX_RETRIES + 1)  # the step, then each re-ask
    assert _events(ws, WRITER_STEP) == [*started, (WRITER_STEP, "STEP_REFUSED")]


def _no_json():
    from app.factory.flow.llm import NoJsonObject

    return Scripted(*[NoJsonObject("the reply is empty")] * (MAX_RETRIES + 1))


@pytest.mark.parametrize("make_writer, error", [(_no_json, WriterProviderFailure)])
def test_no_writer_plans_nothing(tmp_path, store_root, make_writer, error):
    ws = tmp_path / "ws"
    with pytest.raises(error):
        run(_chat_brief(LEVELS[0]), workspace=ws, store_root=store_root,
            env=role_env(), post=RolePost(architect=Scripted(_order(LEVELS[0])), writer=make_writer()))
    assert not (ws / PLAN_RELPATH).exists()
    assert (ws / BRIEF_RELPATH).exists()
    assert _events(ws, WRITER_STEP)[-1] == (WRITER_STEP, "STEP_REFUSED")


@pytest.mark.parametrize("level_id", LEVELS)
def test_the_writer_cannot_plan_before_step3_has_written_the_brief(tmp_path, store_root, monkeypatch, level_id):
    import app.factory.flow.runner as runner

    real_collect = runner._collect

    def collect_then_lose_the_brief(store, ws):
        out = real_collect(store, ws)
        (ws / BRIEF_RELPATH).unlink()
        return out

    monkeypatch.setattr(runner, "_collect", collect_then_lose_the_brief)
    ws = tmp_path / "ws"
    writer = Scripted(PLAN)
    with pytest.raises(BriefMissing):
        run(_chat_brief(level_id), workspace=ws, store_root=store_root, env=role_env(), post=RolePost(architect=Scripted(_order(level_id)), writer=writer))
    assert writer.seen == []


@pytest.mark.parametrize("through", [1, 5])
def test_the_runner_refuses_a_step_it_does_not_have(tmp_path, store_root, through):
    with pytest.raises(UnknownStep):
        run(_chat_brief(LEVELS[0]), workspace=tmp_path / "ws", store_root=store_root, env=role_env(drop=("architect",)), post=RolePost(), through=through)
    assert Ledger(tmp_path / "ws").read() == []


# ---- the Writer's revise entry (after a plan-review round) ------------------

REVISED = {**PLAN, "files": PLAN["files"] + [{"path": "app/health.py", "purpose": "health page"}]}


def _planned(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    run(_chat_brief(level_id), workspace=ws, store_root=store_root,
        env=role_env(), post=RolePost(architect=Scripted(_order(level_id)), writer=Scripted(PLAN)))
    return ws


@pytest.mark.parametrize("level_id", LEVELS)
def test_revise_rewrites_the_plan_against_the_feedback(tmp_path, store_root, level_id):
    ws = _planned(tmp_path, store_root, level_id)
    writer = Scripted(REVISED)
    writer_reviser(ws, writer)("add a health page")

    assert "- `app/health.py`: health page. Capability: none" in (ws / PLAN_RELPATH).read_text(encoding="utf-8")
    sent = writer.seen[0]
    assert sent[-2]["role"] == "assistant" and json.loads(sent[-2]["content"])["files"] == PLAN["files"]
    assert sent[-1]["content"].startswith("A plan review returned your plan with this feedback: add a health page")
    assert sent[1]["content"].startswith((ws / BRIEF_RELPATH).read_text(encoding="utf-8").rstrip("\n"))
    records = [r for r in Ledger(ws).read() if r["step"] == WRITER_STEP]
    assert [r["event"] for r in records][-2:] == ["STEP_STARTED", "STEP_DONE"]
    assert records[-1]["detail"] == "revise: docs/WORK_PLAN.md"


@pytest.mark.parametrize(
    "feedback, writer, error",
    [
        ("  ", lambda: Scripted(REVISED), FeedbackEmpty),
        ("add a health page", lambda: None, WriterUnavailable),
        ("add a health page", lambda: Scripted(*[{**PLAN, "capabilities": []}] * (MAX_RETRIES + 1)), PlanRefused),
    ],
)
def test_a_refused_revision_keeps_the_old_plan(tmp_path, store_root, feedback, writer, error):
    ws = _planned(tmp_path, store_root, LEVELS[0])
    before = (ws / PLAN_RELPATH).read_text(encoding="utf-8")
    with pytest.raises(error):
        revise(ws, feedback, writer_llm=writer())
    assert (ws / PLAN_RELPATH).read_text(encoding="utf-8") == before
    assert _events(ws, WRITER_STEP)[-1] == (WRITER_STEP, "STEP_REFUSED")


@pytest.mark.parametrize("level_id", LEVELS)
def test_there_is_nothing_to_revise_before_step_4(tmp_path, store_root, level_id):
    ws = tmp_path / "ws"
    run(_chat_brief(level_id), workspace=ws, store_root=store_root,
        env=role_env(), post=RolePost(architect=Scripted(_order(level_id))), through=COLLECT_STEP)
    with pytest.raises(PlanMissing):
        revise(ws, "add a health page", writer_llm=Scripted(REVISED))
    assert not (ws / PLAN_RELPATH).exists()


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_revision_with_no_json_is_the_providers_failure(tmp_path, store_root, level_id):
    ws = _planned(tmp_path, store_root, level_id)
    before = (ws / PLAN_RELPATH).read_text(encoding="utf-8")
    with pytest.raises(WriterProviderFailure, match="sent no JSON object"):
        revise(ws, "add a health page", writer_llm=_no_json())
    assert (ws / PLAN_RELPATH).read_text(encoding="utf-8") == before
    assert _events(ws, WRITER_STEP)[-1] == (WRITER_STEP, "STEP_REFUSED")


@pytest.mark.parametrize("reason", ["the reply is empty", "the reply is cut"])
def test_each_reask_of_the_writer_is_in_the_ledger_with_what_was_wrong(tmp_path, store_root, reason):
    from app.factory.flow.llm import NoJsonObject

    ws = tmp_path / "ws"
    writer = Scripted(*[NoJsonObject(reason)] * (MAX_RETRIES + 1))
    with pytest.raises(WriterProviderFailure, match=reason):
        run(_chat_brief(LEVELS[0]), workspace=ws, store_root=store_root,
            env=role_env(), post=RolePost(architect=Scripted(_order(LEVELS[0])), writer=writer))
    started = [r["detail"] for r in Ledger(ws).read() if r["step"] == WRITER_STEP and r["event"] == "STEP_STARTED"]
    assert started == ["", *(f"re-ask {n}: {reason}" for n in range(1, MAX_RETRIES + 1))]


@pytest.mark.parametrize("reason", ["the reply is empty", "the reply is cut"])
def test_each_reask_of_a_revision_is_in_the_ledger(tmp_path, store_root, reason):
    from app.factory.flow.llm import NoJsonObject

    ws = _planned(tmp_path, store_root, LEVELS[0])
    revise(ws, "add a health page", writer_llm=Scripted(NoJsonObject(reason), REVISED))
    details = [r["detail"] for r in Ledger(ws).read() if r["step"] == WRITER_STEP]
    assert f"re-ask 1: {reason}" in details


@pytest.mark.parametrize("reason", ["the reply is empty", "the reply is cut"])
def test_a_revision_with_no_recorder_keeps_each_reask_on_the_plan(tmp_path, store_root, reason):
    """The revise door called with no recorder: the re-asks ride on the plan it returns."""
    from app.factory.flow.llm import NoJsonObject
    from app.factory.flow.work_plan import PlanRefused, revise_plan

    ws = _planned(tmp_path, store_root, LEVELS[0])
    got = revise_plan(ws, "add a health page", Scripted(NoJsonObject(reason), REVISED))
    assert got.reasks == ((1, reason),)
    assert revise_plan(ws, "add a second page", Scripted(REVISED)).reasks == ()

    with pytest.raises(PlanRefused) as refused:
        revise_plan(ws, "add a third page", Scripted(NoJsonObject(reason), "{not json", "{not json"))
    assert [n for n, _ in refused.value.reasks] == [1, 2]
    assert refused.value.reasks[0] == (1, reason)

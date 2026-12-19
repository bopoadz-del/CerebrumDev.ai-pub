"""Chain: the route's background run -> ``run_new_engine`` -> ``run_flow`` ->
step 7's ``run_step7_from_roles`` -> the Writer worker.

Seat run, 19 Dec 2026: the live path ended at step 7 on ``no_authenticated_tenant``.
Every build-start door checked the tenant, but nothing handed the owner's
store down the run, and the worker refuses to run unbound. The existing chain
tests replaced step 7 with a recorder, so the missing hand-over was never seen.

Here only the model steps (2-6, 8, 9) and the step-7 round's own bookkeeping
are replaced; the hand-over itself runs through the real functions, and the
no-owner case reaches the real worker's refusal.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

import app.routers.flow_build as flow_build_router
from app.factory.flow import build_round, flow_run, roles, runner
from app.factory.flow.build_receipt import BUILT


def _state(owner):
    pd = SimpleNamespace(build_level=None, generation=None, last_error=None, platform_id=None)
    return SimpleNamespace(session_id="s", product_design=pd, chat_history=[], user_id=owner)


@pytest.fixture
def wired(tmp_path, monkeypatch):
    """Role settings and storage for the run; steps 2-6, 8, 9 as recorders; the
    step-7 round calls the Writer job it was given, once."""
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    for role in roles.ROLES:
        for name, value in (("PROVIDER", "deepseek"), ("BASE_URL", "https://h.invalid/v1"), ("MODEL", "m"), ("API_KEY", "k")):
            monkeypatch.setenv(roles.setting_key(role, name), value)
    monkeypatch.setattr(flow_build_router, "update_session", lambda sid, st: None)
    monkeypatch.setattr(runner, "run", lambda *a, **k: None)
    monkeypatch.setattr(runner, "writer_reviser", lambda root, call: None)
    monkeypatch.setattr(flow_run, "record_planned", lambda root: None)
    monkeypatch.setattr(flow_run, "run_step5", lambda root, **k: {"outcome": "running"})
    monkeypatch.setattr(flow_run, "run_step6", lambda root, qa, **k: {"outcome": "running"})
    monkeypatch.setattr(
        flow_run, "run_step8", lambda root, qa, **k: ({"outcome": "running"}, SimpleNamespace(status="PASS"))
    )
    monkeypatch.setattr(flow_run, "run_step9", lambda root, qa, store: ({"outcome": "store_green"}, None))

    def round_(product_root, qa_root, *, writer_job, retry, timeout_s):
        writer_job("the handoff", product_root)
        return {"outcome": "running"}, SimpleNamespace(status=BUILT)

    monkeypatch.setattr(build_round, "run_step7_round", round_)
    return tmp_path


def _start(tmp_path, session_id, owner):
    workspace = tmp_path / "product"
    flow_build_router._run_flow_build({"level": "prototype"}, workspace, tmp_path / "store", session_id, _state(owner))
    marker = workspace / "docs" / "FLOW_ERROR.json"
    return json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None


@pytest.mark.parametrize("owner,session_id", [("acct-one", "sess-a"), ("acct-two", "sess-b")])
def test_the_session_owners_tenant_store_reaches_the_writer_worker(wired, monkeypatch, owner, session_id):
    seen = []
    monkeypatch.setattr(build_round, "run_worker_job", lambda prompt, root, **k: seen.append((prompt, root, k)))
    assert _start(wired, session_id, owner) is None
    assert len(seen) == 1
    prompt, root, given = seen[0]
    assert (prompt, root) == ("the handoff", wired / "product")
    binding = given["tenant_store"]
    assert binding.tenant_key == hashlib.sha256(owner.encode("utf-8")).hexdigest()[:32]
    assert binding.store_dir == wired / "storage" / "tenant_stores" / binding.tenant_key
    assert given["product_id"] == session_id
    assert given["timeout_s"] == flow_build_router.flow_config_defaults()["timeout_s"]


@pytest.mark.parametrize("owner", [None, "", "   "])
def test_a_session_with_no_owner_is_refused_by_the_worker_itself(wired, owner):
    """Nothing is bound for a session with no owner, and the real worker refuses
    by name before it looks for its program: no build runs unisolated."""
    error = _start(wired, "sess", owner)
    assert error is not None and error["error"] == "WorkerError"
    assert error["message"].startswith("no_authenticated_tenant")

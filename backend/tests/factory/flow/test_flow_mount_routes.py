"""Tests for the flow mount's routing seam: the flow endpoints and the chat
flow branch, so every changed function has a covering test (CI-M mutation gate).

All value tests are parametrized (CI-M-b two-input lint). No Store, no network,
no DB: the session guard and the flow engine are monkeypatched at the seam.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException, Response

from app.factory.floor_actions import FloorAction
from app.factory.flow.chat_session import ChatSession, Role, Turn
from app.factory.flow_adapter import FlowBuildInFlight
import app.routers.chat as chat_router
import app.routers.flow_build as flow_build_router


def _state(level: str | None = None, output_dir: Path | None = None, session_id: str = "s1"):
    generation = (
        {"engine": "flow", "output_dir": str(output_dir), "build_id": "b1"} if output_dir else None
    )
    pd = SimpleNamespace(
        build_level=level,
        generation=generation,
        last_error=None,
        platform_id=None,
    )
    return SimpleNamespace(
        session_id=session_id, product_design=pd, chat_history=[], user_id="acct1"
    )


def _principal(kind: str = "user", account_id: str | None = "acct1"):
    from app.core.auth import Principal

    return Principal(kind=kind, account_id=account_id)


async def _collect(agen):
    return [chunk async for chunk in agen]


# ---- flow_build endpoints ---------------------------------------------------


@pytest.mark.parametrize("sid", ["s1", "s2"])
def test_flow_require_session(monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    sentinel = object()
    monkeypatch.setattr(flow_build_router, "owned_session_or_404", lambda s, p: sentinel)
    assert flow_build_router._require_session(sid, None) is sentinel


@pytest.mark.parametrize("sid", ["s1", "s2"])
def test_flow_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    monkeypatch.setenv("FACTORY_OUTPUTS_ROOT", str(tmp_path))
    ws = flow_build_router._flow_workspace(sid)
    assert ws.parent == tmp_path / "sessions" / sid
    assert ws.name.startswith("flow_")


@pytest.mark.parametrize("code", ["ValueError", "RuntimeError"])
def test_flow_error(tmp_path: Path, code: str) -> None:
    assert flow_build_router._flow_error(tmp_path) is None
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "FLOW_ERROR.json").write_text(
        json.dumps({"error": code, "message": "boom"}), encoding="utf-8"
    )
    got = flow_build_router._flow_error(tmp_path)
    assert got["error"] == code


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_start_flow_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str) -> None:
    import app.factory.flow.flow_run as flow_run_mod

    calls = []
    monkeypatch.setenv("FACTORY_OUTPUTS_ROOT", str(tmp_path))
    monkeypatch.setattr(flow_build_router, "update_session", lambda sid, st: calls.append((sid, st)))
    monkeypatch.setattr(flow_run_mod, "start_run", lambda ws: {"build_id": "b1"})
    state = _state()
    brief, ws, build_id, got_level = flow_build_router.start_flow_core(
        "s1", state, {"level": level, "text": "x"}, tmp_path
    )
    assert got_level == level
    assert build_id == "b1"
    assert brief["level"] == level
    assert (ws / "docs" / "CHAT_BRIEF.json").is_file()
    assert calls and calls[0][0] == "s1"


@pytest.mark.parametrize("brief", [{"level": None}, {"level": "nope"}])
def test_start_flow_core_refuses_no_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, brief: dict
) -> None:
    monkeypatch.setenv("FACTORY_OUTPUTS_ROOT", str(tmp_path))
    with pytest.raises(ValueError):
        flow_build_router.start_flow_core("s1", _state(), brief, tmp_path)


@pytest.mark.parametrize("session_id", ["s1", "s2"])
def test_start_flow_core_refuses_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_id: str
) -> None:
    ws = tmp_path / "prev"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "FLOW_RUN.json").write_text(
        json.dumps(
            {
                "schema": "flow_run.v1",
                "build_id": "b0",
                "outcome": "running",
                "steps": [{"step": 2, "status": "done", "files": [{"file": "S.json", "sha256": "a" * 64}]}],
            }
        ),
        encoding="utf-8",
    )
    state = SimpleNamespace(
        session_id=session_id,
        product_design=SimpleNamespace(
            build_level=None, generation={"engine": "flow", "output_dir": str(ws)}, last_error=None
        ),
        chat_history=[],
    )
    monkeypatch.setenv("FACTORY_OUTPUTS_ROOT", str(tmp_path))
    with pytest.raises(FlowBuildInFlight):
        flow_build_router.start_flow_core(session_id, state, {"level": "prototype"}, tmp_path)


@pytest.mark.parametrize("sid", ["s1", "s2"])
def test_start_flow_build_in_flight_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sid: str
) -> None:
    monkeypatch.setattr(flow_build_router, "_require_session", lambda s, p: _state())
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: True)
    monkeypatch.setattr(flow_build_router, "resolve_blocks_root", lambda: tmp_path)

    def boom(*a, **k):
        raise FlowBuildInFlight("a flow build is already running for this session")

    monkeypatch.setattr(flow_build_router, "start_flow_core", boom)
    with pytest.raises(HTTPException) as excinfo:
        flow_build_router.start_flow_build(
            sid,
            SimpleNamespace(chat_brief={"level": "prototype"}),
            BackgroundTasks(),
            principal=_principal(),
        )
    assert excinfo.value.status_code == 409


@pytest.mark.parametrize("text", ["one", "two"])
def test_run_flow_build_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    calls = []
    monkeypatch.setattr(
        flow_build_router, "run_new_engine", lambda *a, **k: calls.append((a, k)) or {}
    )
    monkeypatch.setattr(
        flow_build_router,
        "flow_config_defaults",
        lambda: {"timeout_s": 1.0, "evidence_max_bytes": 1, "boot_timeout_s": 1.0},
    )
    flow_build_router._run_flow_build(
        {"level": "prototype", "text": text}, tmp_path, tmp_path / "store", "s1", _state()
    )
    assert calls and calls[0][1]["run_started"] is True


@pytest.mark.parametrize("outcome", ["store_green", "held_qa", "owner_stopped", None])
def test_a_build_is_saved_however_it_ended_and_on_its_own_platforms_branch(tmp_path, monkeypatch, outcome):
    seen = []

    def run(*args, **kwargs):
        assert len(seen) == 1, "the branch is opened before the first step"
        kwargs["built"]()  # as the driver does after each step 7
        if outcome is None:
            raise RuntimeError("a step broke")
        return {"outcome": outcome}

    monkeypatch.setattr(flow_build_router, "run_new_engine", run)
    monkeypatch.setattr(flow_build_router, "flow_config_defaults", lambda: {})
    monkeypatch.setattr(flow_build_router.flow_package, "save_to_builds", lambda ws, pid: seen.append((ws, pid)))
    monkeypatch.setattr(flow_build_router, "update_session", lambda sid, st: None)
    monkeypatch.setenv("FACTORY_OUTPUTS_ROOT", str(tmp_path))
    state = _state()
    brief, workspace, _, _ = flow_build_router.start_flow_core("s1", state, {"level": "prototype"}, tmp_path)
    pid = state.product_design.platform_id
    assert pid.startswith("plt_")
    flow_build_router._run_flow_build(brief, workspace, tmp_path, "s1", state)
    assert seen == [(workspace, pid)] * 3
    assert (workspace / "docs" / "FLOW_ERROR.json").exists() is (outcome is None)


@pytest.mark.parametrize("held", [None, "plt_0123456789abcdef"])
def test_try_again_core_picks_the_build_up_on_its_platforms_one_branch(tmp_path, monkeypatch, held):
    """A build started before products were saved has no platform id: picked up
    again it gets one, and one it has is kept."""
    from app.factory.build import coder_session_status

    saved, controls = [], []
    monkeypatch.setattr(flow_build_router, "try_again_flow", lambda ws: {"build_id": "b1", "step": 7})
    monkeypatch.setattr(coder_session_status, "write_control", lambda ws, action, by: controls.append((ws, action, by)))
    monkeypatch.setattr(flow_build_router, "update_session", lambda sid, st: saved.append(st.product_design.platform_id))
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "CHAT_BRIEF.json").write_text('{"level": "pilot"}', encoding="utf-8")
    state = _state(output_dir=tmp_path)
    state.product_design.platform_id = held
    state.product_design.last_error = "stopped"
    picked = flow_build_router.try_again_core("s1", state, by="me")
    assert picked == {"chat_brief": {"level": "pilot"}, "workspace": tmp_path, "build_id": "b1", "step": 7}
    pid = state.product_design.platform_id
    assert pid == held if held else pid.startswith("plt_")
    assert (saved, state.product_design.last_error, controls) == ([pid], None, [(tmp_path, "run", "me")])


@pytest.mark.parametrize("missing", ["generation", "brief"])
def test_try_again_core_refuses_a_session_with_nothing_to_pick_up(tmp_path, missing):
    state = _state(output_dir=tmp_path if missing == "brief" else None)
    with pytest.raises(FileNotFoundError):
        flow_build_router.try_again_core("s1", state, by="me")


@pytest.mark.parametrize("exc", [RuntimeError("boom"), ValueError("bad")])
def test_run_flow_build_failure_writes_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(flow_build_router, "run_new_engine", boom)
    monkeypatch.setattr(flow_build_router, "flow_config_defaults", lambda: {})
    monkeypatch.setattr(flow_build_router, "update_session", lambda sid, st: None)
    state = _state()
    flow_build_router._run_flow_build(
        {"level": "prototype"}, tmp_path, tmp_path / "store", "s1", state
    )
    doc = json.loads((tmp_path / "docs" / "FLOW_ERROR.json").read_text(encoding="utf-8"))
    assert doc["error"] == type(exc).__name__
    assert state.product_design.last_error.startswith("FLOW_ERROR")


@pytest.mark.parametrize("prepare", ["none", "record"])
def test_get_flow_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: str
) -> None:
    state = _state(output_dir=tmp_path if prepare == "record" else None)
    if prepare == "record":
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "FLOW_RUN.json").write_text(
            json.dumps(
                {
                    "schema": "flow_run.v1",
                    "build_id": "b9",
                    "outcome": "running",
                    "steps": [
                        {"step": 2, "status": "done", "files": [{"file": "STEP2.json", "sha256": "a" * 64}]}
                    ],
                }
            ),
            encoding="utf-8",
        )
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: state)
    payload = flow_build_router.get_flow_status("s1", Response(), principal=None)
    if prepare == "none":
        assert payload["outcome"] == "not_started"
    else:
        assert payload["build_id"] == "b9"
        assert payload["artifact_link"] is None


@pytest.mark.parametrize("engine_open", [True, False])
def test_start_flow_build_door(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine_open: bool
) -> None:
    state = _state()
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: state)
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: engine_open)
    monkeypatch.setattr(flow_build_router, "resolve_blocks_root", lambda: tmp_path / "store")
    monkeypatch.setattr(
        flow_build_router,
        "start_flow_core",
        lambda *a, **k: ({"level": "prototype"}, tmp_path / "ws", "b1", "prototype"),
    )
    body = SimpleNamespace(chat_brief={"level": "prototype"})
    tasks = BackgroundTasks()
    owner = _principal()
    if engine_open:
        out = flow_build_router.start_flow_build("s1", body, tasks, principal=owner)
        assert out["build_id"] == "b1"
        assert out["status"] == "queued"
        assert len(tasks.tasks) == 1
    else:
        with pytest.raises(HTTPException) as excinfo:
            flow_build_router.start_flow_build("s1", body, tasks, principal=owner)
        assert excinfo.value.status_code == 409


@pytest.fixture
def flow_billing(monkeypatch, tmp_path):
    """An isolated account DB with billing enforcement ON (the paywall path)."""
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    monkeypatch.setenv("ACCOUNTS_DB_PATH", str(tmp_path / "accounts.db"))
    monkeypatch.delenv("ACCOUNTS_DATABASE_URL", raising=False)
    monkeypatch.setenv("BILLING_ENFORCEMENT", "1")
    from app.core.rate_limit import reset_rate_limits

    reset_rate_limits()
    return tmp_path


def _flow_start_client(principal):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.auth import require_api_key

    app = FastAPI()
    app.include_router(flow_build_router.router, prefix="/v1/sessions")
    app.dependency_overrides[require_api_key] = lambda: principal
    return TestClient(app)


@pytest.mark.parametrize("subscription", ["canceled", "past_due"])
def test_flow_start_route_refuses_unentitled(
    flow_billing, monkeypatch: pytest.MonkeyPatch, subscription: str
) -> None:
    from app.core import accounts_store

    account = accounts_store.create_account(f"{subscription}@example.com", "pw-12345678")
    accounts_store.set_subscription(account["account_id"], subscription)
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: _state(session_id=sid))
    client = _flow_start_client(_principal(account_id=account["account_id"]))
    r = client.post("/v1/sessions/s1/product/flow/start", json={"chat_brief": {"level": "prototype"}})
    assert r.status_code == 402
    assert r.json()["detail"] == "trial_expired"


@pytest.mark.parametrize("subscription", ["active", "trialing"])
def test_flow_start_route_allows_entitled(
    flow_billing, monkeypatch: pytest.MonkeyPatch, subscription: str
) -> None:
    from app.core import accounts_store

    account = accounts_store.create_account(f"{subscription}@example.com", "pw-12345678")
    accounts_store.set_subscription(account["account_id"], subscription)
    state = _state(session_id="s1")
    state.user_id = account["account_id"]
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: state)
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: True)
    monkeypatch.setattr(flow_build_router, "resolve_blocks_root", lambda: flow_billing)
    monkeypatch.setattr(
        flow_build_router,
        "start_flow_core",
        lambda *a, **k: ({"level": "prototype"}, flow_billing / "ws", "b1", "prototype"),
    )
    monkeypatch.setattr(flow_build_router, "_run_flow_build", lambda *a, **k: None)
    client = _flow_start_client(_principal(account_id=account["account_id"]))
    r = client.post("/v1/sessions/s1/product/flow/start", json={"chat_brief": {"level": "prototype"}})
    assert r.status_code == 202
    assert r.json()["build_id"] == "b1"


@pytest.mark.parametrize("kind,detail", [("admin", "no_tenant"), ("dev", "tenant_mismatch")])
def test_flow_start_route_refuses_cross_tenant_kind(
    flow_billing, monkeypatch: pytest.MonkeyPatch, kind: str, detail: str
) -> None:
    state = _state(session_id="s1")  # user_id is acct1, not the dev tenant
    monkeypatch.setattr(flow_build_router, "_require_session", lambda sid, p: state)
    monkeypatch.setattr(flow_build_router, "flow_engine_selected", lambda: True)
    client = _flow_start_client(_principal(kind=kind, account_id=None))
    r = client.post("/v1/sessions/s1/product/flow/start", json={"chat_brief": {"level": "prototype"}})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == detail


# ---- door switch / product view guards --------------------------------------


@pytest.mark.parametrize("generation", [None, {}])
def test_generation_with_live_build_empty(generation) -> None:
    from app.routers.session_product import generation_with_live_build

    assert generation_with_live_build(generation) == generation


@pytest.mark.parametrize("engine", ["flow", " Flow "])
def test_generate_product_refuses_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str
) -> None:
    import app.factory.compliance_gate as compliance_gate
    import app.factory.product_architect as product_architect
    from app.factory.blueprint import load_blueprint

    root = Path(__file__).resolve().parents[4]
    bp = load_blueprint(root / "blueprints" / "examples" / "runner_smoke.yaml")
    monkeypatch.setenv("FACTORY_BUILD_ENGINE", engine)

    class _FakePlanner:
        def __init__(self, blocks):
            self.blocks = blocks

        def plan(self, blueprint):
            return object()

    class _TemplateReached(RuntimeError):
        pass

    def _boom(*a, **k):
        raise _TemplateReached("the template generator was reached")

    monkeypatch.setattr(product_architect, "CapabilityPlanner", _FakePlanner)
    monkeypatch.setattr(product_architect, "ProductGenerator", _boom)
    monkeypatch.setattr(compliance_gate, "assert_compliant", lambda *a, **k: None)
    monkeypatch.setattr(compliance_gate, "load_trust_tiers", lambda: None)
    with pytest.raises(RuntimeError) as excinfo:
        product_architect.generate_product(bp, tmp_path / "out", blocks_root=tmp_path)
    assert "FACTORY_BUILD_ENGINE=flow" in str(excinfo.value)


# ---- chat flow branch -------------------------------------------------------


@pytest.mark.parametrize("sid", ["s1", "s2"])
def test_flow_session_for(monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {})
    state = _state(session_id=sid)
    first = chat_router._flow_session_for(state)
    second = chat_router._flow_session_for(state)
    assert first is second
    assert isinstance(first, ChatSession)


@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_flow_stream_saves_level(monkeypatch: pytest.MonkeyPatch, level: str) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {})
    monkeypatch.setattr(chat_router, "update_session", lambda sid, st: None)
    state = _state()
    chunks = asyncio.run(_collect(chat_router._flow_stream(state, "", FloorAction.SET_BUILD_LEVEL, level)))
    joined = "".join(chunks)
    assert "Build level saved" in joined
    assert "controls" in joined  # the reply's typed controls ride the info event
    assert state.product_design.build_level == level


@pytest.mark.parametrize("bad", ["nope", "bogus"])
def test_flow_stream_refuses_bad_level(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {})
    monkeypatch.setattr(chat_router, "update_session", lambda sid, st: None)
    state = _state()
    chunks = asyncio.run(_collect(chat_router._flow_stream(state, "", FloorAction.SET_BUILD_LEVEL, bad)))
    assert "not one of the available levels" in "".join(chunks)


@pytest.mark.parametrize("message", ["hello", "build a bakery"])
def test_flow_stream_chat_turn(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {})
    monkeypatch.setattr(chat_router, "update_session", lambda sid, st: None)
    monkeypatch.setattr(chat_router, "chat_llm", lambda: object())

    def fake_turn(state, session, msg, llm):
        state.chat_history = [{"role": "user", "content": msg}]
        return SimpleNamespace(message="ok", kind=None, controls=[], chat_brief=None)

    monkeypatch.setattr(chat_router, "flow_chat_turn", fake_turn)
    state = _state()
    chunks = asyncio.run(_collect(chat_router._flow_stream(state, message, None, None)))
    joined = "".join(chunks)
    assert "summary" in joined
    assert "event: delta" in joined
    assert message in state.chat_history[0]["content"]


@pytest.mark.parametrize(
    "brief",
    [{"schema": "chat_brief.v1", "level": "prototype"}, {"schema": "chat_brief.v1", "level": "pilot"}],
)
def test_flow_stream_emits_chat_brief(monkeypatch: pytest.MonkeyPatch, brief: dict) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {})
    monkeypatch.setattr(chat_router, "update_session", lambda sid, st: None)
    monkeypatch.setattr(chat_router, "chat_llm", lambda: object())
    monkeypatch.setattr(
        chat_router,
        "flow_chat_turn",
        lambda state, session, msg, llm: SimpleNamespace(
            message="drafted", kind=None, controls=[], chat_brief=brief
        ),
    )
    chunks = asyncio.run(_collect(chat_router._flow_stream(_state(), "brief", None, None)))
    joined = "".join(chunks)
    assert "event: chat_brief" in joined
    assert brief["level"] in joined


@pytest.mark.parametrize("sid", ["s1", "s2"])
def test_flow_stream_approve_without_brief(monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {sid: ChatSession()})
    state = _state(session_id=sid)
    chunks = asyncio.run(_collect(chat_router._flow_stream(state, "", FloorAction.APPROVE, None)))
    assert "nothing to build yet" in "".join(chunks)


@pytest.mark.parametrize("sid", ["s1", "s2"])
def test_flow_stream_approve_starts_build(monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    session = ChatSession()
    session.chat_brief = {"schema": "chat_brief.v1", "level": "prototype"}
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {sid: session})
    monkeypatch.setattr(chat_router, "update_session", lambda s, st: None)

    import app.factory.blocks_source as blocks_source

    monkeypatch.setattr(blocks_source, "resolve_blocks_root", lambda: Path("store"))
    monkeypatch.setattr(
        flow_build_router,
        "start_flow_core",
        lambda *a, **k: ({"schema": "chat_brief.v1", "level": "prototype"}, Path("ws"), "b1", "prototype"),
    )
    monkeypatch.setattr(flow_build_router, "_run_flow_build", lambda *a, **k: None)
    import app.factory.platform_chat_flow as platform_chat_flow

    monkeypatch.setattr(platform_chat_flow, "uploaded_docs_digest", lambda state: "")
    started: list = []
    core = flow_build_router.start_flow_core
    monkeypatch.setattr(flow_build_router, "start_flow_core", lambda *a, **k: started.append(a[2]) or core(*a, **k))
    session.level = "prototype"
    session.conversation = [Turn(Role.user, f"said to {sid} after the blueprint")]
    state = _state(session_id=sid)
    chunks = asyncio.run(_collect(chat_router._flow_stream(state, "", FloorAction.APPROVE, None)))
    joined = "".join(chunks)
    assert [turn["text"] for turn in started[0]["user_turns"]] == [f"said to {sid} after the blueprint"]
    assert "Build started" in joined
    assert "b1" in joined


@pytest.mark.parametrize("message", ["hi", "yo"])
def test_flow_stream_chat_model_unconfigured(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    monkeypatch.setattr(chat_router, "_FLOW_SESSIONS", {})
    monkeypatch.setattr(chat_router, "update_session", lambda sid, st: None)

    def boom():
        from app.factory.flow_adapter import MissingFlowRole

        raise MissingFlowRole("no chat model")

    monkeypatch.setattr(chat_router, "chat_llm", boom)
    chunks = asyncio.run(_collect(chat_router._flow_stream(_state(), message, None, None)))
    assert "no chat model" in "".join(chunks)

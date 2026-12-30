"""Session-scoped flow-engine endpoints (owner rulings 1 and 2, backend wiring).

GET  /v1/sessions/{id}/product/flow-status
POST /v1/sessions/{id}/product/flow/start
POST /v1/sessions/{id}/product/flow/try-again

The new flow engine's run is read straight off its files — ``docs/FLOW_RUN.json``
in the product root, the plan review, the QA receipts (in the QA root, outside
the Writer's workspace) and ``docs/STORE_GATE.json`` — and returned with the
engine's real vocabulary: outcome ``running | plan_blocked | held_qa | not_built
| not_ready | store_green``, QA round ``PASS | RETRY | HOLD``, tester/grader ``PASS | FAIL``,
gate ``STORE_GREEN | NOT_READY``. Nothing is renamed or folded into the old
``generation`` shape; the old ``/product/build-status`` route stays for legacy
builds only.

A step 2-4 failure (before the run record is minted) writes ``docs/FLOW_ERROR.json``;
the status endpoint surfaces it under ``error`` so the build never reads as
``not_started`` while it has actually failed.

The download is an action, not a link: ``actions`` lists ``download_platform``
once the run is store green, and ``GET /product/package`` serves it (the screen
asks for it signed in, which a bare link cannot do). ``artifact_link`` stays
``null``.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel

from app.core.auth import Principal, require_api_key
from app.core.billing import require_entitled
from app.core.session_guard import owned_session_or_404
from app.core.session_store import update_session
from app.factory import flow_package
from app.factory.blocks_source import resolve_blocks_root
from app.factory.build.platform_identity import ensure_platform_id, platform_id_of
from app.factory.flow import flow_run as flow_run_mod
from app.factory.flow_adapter import (
    FlowBuildInFlight,
    FlowRunLive,
    flow_build_status,
    flow_config_defaults,
    flow_engine_selected,
    flow_build_in_flight,
    live_run,
    qa_root_for,
    run_new_engine,
    try_again_flow,
    valid_level,
)
from app.factory.flow_status_facts import FACT_KEYS
from app.factory.paths import session_output_dir

logger = logging.getLogger(__name__)
router = APIRouter()


def _require_session(session_id: str, principal: Principal):
    """Same ownership rule as every other session-scoped router."""
    return owned_session_or_404(session_id, principal)


class FlowStartBody(BaseModel):
    chat_brief: Dict[str, Any]


class AcceptUntriedBody(BaseModel):
    """One safety rule that nobody tried, by its id: each is accepted by itself."""

    id: str


def _flow_workspace(session_id: str) -> Path:
    """A fresh product root per flow start, in the session's own folder."""
    return session_output_dir(session_id, f"flow_{uuid.uuid4().hex[:12]}")


def _flow_error(workspace: Path) -> Optional[Dict[str, Any]]:
    """A step 2-4 failure marker, or None."""
    path = workspace / "docs" / "FLOW_ERROR.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"error": "unreadable", "message": "FLOW_ERROR.json is not valid JSON"}


@router.get("/{session_id}/product/flow-status")
def get_flow_status(
    session_id: str,
    response: Response,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """Progress of a flow-engine build, off the run record and its receipts."""
    response.headers["Cache-Control"] = "no-store"
    state = _require_session(session_id, principal)
    pd = getattr(state, "product_design", None)
    gen = getattr(pd, "generation", None) or {}
    output_dir = gen.get("output_dir")

    if not output_dir or not Path(output_dir).is_dir():
        return {
            "ok": True,
            "project_id": getattr(pd, "platform_id", None),
            "outcome": "not_started",
        }

    status = flow_build_status(Path(output_dir), qa_root_for(Path(output_dir)))
    payload: Dict[str, Any] = {
        "ok": True,
        "project_id": getattr(pd, "platform_id", None),
        "build_id": status["build_id"],
        "outcome": status["outcome"],
        "level": status["level"],
        "current_step": status["current_step"],
        "blocked_reason": status["blocked_reason"],
        "restart_suggestion": status["restart_suggestion"],
        "qa_round": status["qa_round"],
        "gate": status["gate"],
        "receipts": status["receipts"],
        # The download is the ``download_platform`` action (see the module docstring).
        "artifact_link": None,
    }
    # The run's steps and the build screen's facts (flow_status_facts.FACT_KEYS).
    for key in ("steps", *FACT_KEYS):
        payload[key] = status[key]
    error = _flow_error(Path(output_dir))
    if error is not None:
        payload["error"] = error
    return payload


def _run_flow_build(
    chat_brief: Dict[str, Any],
    workspace: Path,
    store_root: Path,
    session_id: str,
    state: Any,
) -> None:
    """The background build: steps 2-4 then 5-9. A failure is recorded to disk.

    The build is isolated on its owner's tenant store: the session's recorded
    owner (the account every build-start door has already checked with
    ``_require_build_tenant``) is bound here and handed down to step 7's Writer
    worker, as the old engine's ``build_jobs`` does. A session with no owner
    binds nothing and the worker refuses by name (``no_authenticated_tenant``)."""
    try:
        from app.factory.build.tenant_bind import bind_tenant_store

        owner = getattr(state, "user_id", None)
        # This thread is the run's worker while it runs: Try again and the
        # restart sweep read that, so a live run is never picked up twice.
        platform_id = platform_id_of(getattr(state, "product_design", None)) or ""
        with live_run(workspace):
            # The branch is there from the start, so the work can be followed on it.
            flow_package.save_to_builds(workspace, platform_id)
            try:
                run_new_engine(
                    chat_brief,
                    workspace=workspace,
                    store_root=store_root,
                    qa_root=qa_root_for(workspace),
                    run_started=True,
                    tenant_store=bind_tenant_store(owner, owner=owner),
                    product_id=session_id,
                    session_id=session_id,
                    built=lambda: flow_package.save_to_builds(workspace, platform_id),
                    **flow_config_defaults(),
                )
            finally:
                # However it ended: a held or stopped build is looked at on its branch.
                flow_package.save_to_builds(workspace, platform_id)
    except Exception as exc:  # noqa: BLE001 — a build failure is a product fact, not a crash
        (workspace / "docs").mkdir(parents=True, exist_ok=True)
        (workspace / "docs" / "FLOW_ERROR.json").write_text(
            json.dumps({"error": type(exc).__name__, "message": str(exc)}),
            encoding="utf-8",
        )
        pd = getattr(state, "product_design", None)
        if pd is not None:
            pd.last_error = f"FLOW_ERROR: {type(exc).__name__}: {exc}"
            try:
                update_session(session_id, state)
            except Exception:  # noqa: BLE001 — the on-disk marker is the record of truth
                pass


def start_flow_core(session_id: str, state: Any, chat_brief: Dict[str, Any], store_root: Path):
    """Shared build-start for the HTTP door and the chat approve door.

    Validates level-first, writes ``docs/CHAT_BRIEF.json``, mints the run record
    (build_id known up front) and persists ``generation``. Returns
    ``(brief, workspace, build_id, level)``.
    """
    pd = getattr(state, "product_design", None)
    brief = dict(chat_brief) if isinstance(chat_brief, dict) else {}
    level = valid_level(brief.get("level")) or valid_level(getattr(pd, "build_level", None) if pd else None)
    if level is None:
        raise ValueError("a build level must be chosen before a build can start (level-first)")
    brief["level"] = level

    # Single flight: a second start while a flow run is still running is refused.
    previous = getattr(pd, "generation", None) if pd is not None else None
    if (
        isinstance(previous, dict)
        and previous.get("engine") == "flow"
        and previous.get("output_dir")
        and flow_build_in_flight(Path(str(previous["output_dir"])))
    ):
        raise FlowBuildInFlight("a flow build is already running for this session")

    workspace = _flow_workspace(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "docs").mkdir(parents=True, exist_ok=True)
    (workspace / "docs" / "CHAT_BRIEF.json").write_text(
        json.dumps(brief, indent=2, sort_keys=True), encoding="utf-8"
    )

    # Mint the run record up front so build_id is known before the slow steps
    # 2-4, and the status endpoint shows "running" immediately.
    from app.factory.flow import flow_run as flow_run_mod

    record = flow_run_mod.start_run(workspace)
    build_id = record["build_id"]

    if pd is not None:
        ensure_platform_id(pd)  # the builds repository keeps one branch for each platform
        pd.generation = {
            "engine": "flow",
            "output_dir": str(workspace),
            "build_id": build_id,
            "level": level,
            "chat_brief": brief,
        }
        pd.build_level = level
        pd.last_error = None
        update_session(session_id, state)
    return brief, workspace, build_id, level


@router.post("/{session_id}/product/flow/start", status_code=202)
def start_flow_build(
    session_id: str,
    body: FlowStartBody,
    background_tasks: BackgroundTasks,
    principal: Principal = Depends(require_entitled),
) -> Dict[str, Any]:
    """Start a flow build from a chat brief (steps 1-9, background).

    Guarded like every other build-start door: the entitlement paywall
    (``require_entitled``, the same dependency the old /product/generate uses)
    and the cross-tenant build guard (``_require_build_tenant``, the same one
    the chat approve door applies) both fire before any workspace or job is
    created.
    """
    state = _require_session(session_id, principal)
    from .session_product import _require_build_tenant

    _require_build_tenant(state, principal)
    if not flow_engine_selected():
        raise HTTPException(
            status_code=409,
            detail="FACTORY_BUILD_ENGINE is not flow — the flow door is closed",
        )
    store_root = resolve_blocks_root()
    if store_root is None:
        raise HTTPException(
            status_code=503,
            detail="the Store root is unavailable; the flow build cannot start",
        )
    try:
        brief, workspace, build_id, level = start_flow_core(session_id, state, body.chat_brief, store_root)
    except FlowBuildInFlight as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    background_tasks.add_task(
        _run_flow_build,
        brief,
        workspace,
        store_root,
        session_id,
        state,
    )
    return {
        "ok": True,
        "status": "queued",
        "build_id": build_id,
        "level": level,
        "status_url": f"/v1/sessions/{session_id}/product/flow-status",
    }


def try_again_core(session_id: str, state: Any, *, by: str) -> Dict[str, Any]:
    """Shared Try again for the HTTP door and the chat Continue door.

    Picks the session's flow build up at the step it stopped on
    (``flow_adapter.try_again_flow``) and marks the old control file ``run``
    as the old engine's Resume does. Returns ``{chat_brief, workspace,
    build_id, step}``; the caller runs ``_run_flow_build`` in the background.
    ``FileNotFoundError`` when the session has no flow build."""
    from app.factory.build.coder_session_status import write_control

    pd = getattr(state, "product_design", None)
    gen = getattr(pd, "generation", None) if pd is not None else None
    if not isinstance(gen, dict) or gen.get("engine") != "flow" or not gen.get("output_dir"):
        raise FileNotFoundError("this session has no flow build to pick up")
    workspace = Path(str(gen["output_dir"]))
    brief_path = workspace / "docs" / "CHAT_BRIEF.json"
    if not brief_path.is_file():
        raise FileNotFoundError("the flow build has no chat brief on disk")
    chat_brief = json.loads(brief_path.read_text(encoding="utf-8"))
    picked = try_again_flow(workspace)
    write_control(workspace, "run", by=by)
    if pd is not None:
        ensure_platform_id(pd)
        pd.last_error = None
        update_session(session_id, state)
    return {"chat_brief": chat_brief, "workspace": workspace, **picked}


@router.post("/{session_id}/product/flow/accept-untried")
def accept_untried_rule(
    session_id: str,
    body: AcceptUntriedBody,
    principal: Principal = Depends(require_entitled),
) -> Dict[str, Any]:
    """The owner accepts one safety rule of a finished product that nobody tried, under the
    same guards as ``/flow/start``. 409 ``NOTHING_TO_ACCEPT`` when no such rule stands."""
    state = _require_session(session_id, principal)
    from .session_product import _require_build_tenant

    _require_build_tenant(state, principal)
    gen = getattr(getattr(state, "product_design", None), "generation", None) or {}
    if gen.get("engine") != "flow" or not gen.get("output_dir"):
        raise HTTPException(status_code=404, detail="this session has no flow build")
    try:
        record = flow_run_mod.accept_untried(Path(str(gen["output_dir"])), body.id)
    except flow_run_mod.FlowRunNotFound as exc:
        raise HTTPException(status_code=404, detail="this session has no flow build") from exc
    except flow_run_mod.NothingToAccept as exc:
        raise HTTPException(status_code=409, detail={"code": "NOTHING_TO_ACCEPT", "message": str(exc)}) from exc
    logger.info("flow build %s: %s accepted the untried rule %s", record["build_id"], principal.account_id or principal.kind, body.id)
    return {"ok": True, "left": sum(not one.get("accepted_at") for one in record["safety_untried"])}


@router.post("/{session_id}/product/flow/try-again", status_code=202)
def try_again_flow_build(
    session_id: str,
    background_tasks: BackgroundTasks,
    principal: Principal = Depends(require_entitled),
) -> Dict[str, Any]:
    """Try again: pick a stopped, interrupted or failed flow build up at the
    step it stopped on, finished steps kept, under the same guards as
    ``/flow/start``. 409 ``FLOW_RUN_LIVE`` while the build still runs here,
    409 ``RUN_NOT_STOPPED`` when the run ended on a step's own verdict."""
    state = _require_session(session_id, principal)
    from .session_product import _require_build_tenant

    _require_build_tenant(state, principal)
    if not flow_engine_selected():
        raise HTTPException(
            status_code=409,
            detail="FACTORY_BUILD_ENGINE is not flow — the flow door is closed",
        )
    store_root = resolve_blocks_root()
    if store_root is None:
        raise HTTPException(
            status_code=503,
            detail="the Store root is unavailable; the flow build cannot start",
        )
    try:
        picked = try_again_core(session_id, state, by=principal.account_id or principal.kind)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FlowRunLive as exc:
        raise HTTPException(status_code=409, detail={"code": "FLOW_RUN_LIVE", "message": str(exc)}) from exc
    except flow_run_mod.RunNotStopped as exc:
        raise HTTPException(status_code=409, detail={"code": "RUN_NOT_STOPPED", "message": str(exc)}) from exc
    background_tasks.add_task(
        _run_flow_build,
        picked["chat_brief"],
        picked["workspace"],
        store_root,
        session_id,
        state,
    )
    return {
        "ok": True,
        "status": "queued",
        "build_id": picked["build_id"],
        "step": picked["step"],
        "status_url": f"/v1/sessions/{session_id}/product/flow-status",
    }

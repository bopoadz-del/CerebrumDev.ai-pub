"""Session-scoped flow-engine status (owner ruling 1, the new status endpoint).

GET /v1/sessions/{id}/product/flow-status

The new flow engine's run is read straight off its files — ``docs/FLOW_RUN.json``
in the product root, the plan review, the QA receipts (in the QA root, outside
the Writer's workspace) and ``docs/STORE_GATE.json`` — and returned with the
engine's real vocabulary: outcome ``running | plan_blocked | held_qa | not_ready
| store_green``, QA round ``PASS | RETRY | HOLD``, tester/grader ``PASS | FAIL``,
gate ``STORE_GREEN | NOT_READY``. Nothing is renamed or folded into the old
``generation`` shape; the old ``/product/build-status`` route stays for legacy
builds only.

``artifact_link`` is ``null`` for now: the existing ``/product/package`` route
reads the OLD build ledger, not the flow run record, so a flow-aware download
route is a separate slice (surfaced as a contract gap rather than reused).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, Response

from app.core.auth import Principal, require_api_key
from app.core.session_guard import owned_session_or_404
from app.factory.flow_adapter import flow_build_status, qa_root_for

router = APIRouter()


def _require_session(session_id: str, principal: Principal):
    """Same ownership rule as every other session-scoped router."""
    return owned_session_or_404(session_id, principal)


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
    return {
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
        # The old /product/package reads the old ledger; a flow-aware download
        # route is the next slice (see the module docstring).
        "artifact_link": None,
    }

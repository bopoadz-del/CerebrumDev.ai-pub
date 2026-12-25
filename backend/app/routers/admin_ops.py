"""Admin ops the owner runs from the settings page: switch the coder model,
reboot the service. Master-key only — the same gate as backups/metrics.

Why this exists: when the coding model stops responding, the only lever used
to be an env var on ECS the owner could not reach (live 2026-10-02, the
DeepSeek coder hung for hours). These two buttons put that lever in the owner's
hands: pick a different model and apply it, or restart the whole service.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.auth import Principal, require_master_key
from app.core import runtime_settings

logger = logging.getLogger(__name__)

router = APIRouter()

def _provider_options() -> List[str]:
    """The picker's provider options: the shared provider table's names
    (WK-2), never a second list. The model is free text (the operator names
    the exact id their provider serves)."""
    from app.core.llm_config import PROVIDER_TABLE

    return sorted(PROVIDER_TABLE)


def _provider_refusal(value: str) -> str:
    """Empty when ``value`` is blank (clears the override) or a table name
    (its alias included); otherwise the plain reason it is refused."""
    from app.core.llm_config import PROVIDER_TABLE, normalise_provider

    if not value.strip() or normalise_provider(value) in PROVIDER_TABLE:
        return ""
    return (
        f"provider {value.strip()!r} is not in the shared provider table; "
        f"choose one of {', '.join(_provider_options())}"
    )


class CoderModelBody(BaseModel):
    model: Optional[str] = None
    provider: Optional[str] = None


def _effective() -> Dict[str, Any]:
    from app.factory.flow.codewhale_worker import worker_provider
    from app.factory.code_cli import deepseek_code_model

    return {"model": deepseek_code_model(), "provider": worker_provider()}


@router.get("/coder-model")
def get_coder_model(_admin: Principal = Depends(require_master_key)) -> Dict[str, Any]:
    """What the next build will use, which overrides are set, and the options."""
    overrides = runtime_settings.get_all()
    return {
        "ok": True,
        "effective": _effective(),
        "overrides": overrides,
        "provider_options": _provider_options(),
        "note": "model is the exact id your provider serves; API keys stay in the deploy env",
    }


@router.post("/coder-model")
def set_coder_model(
    body: CoderModelBody, _admin: Principal = Depends(require_master_key)
) -> Dict[str, Any]:
    """Set (or clear, with a blank value) the coder model and/or provider. Takes
    effect on the NEXT build — no redeploy. A blank field clears that override."""
    refusal = _provider_refusal(body.provider) if body.provider is not None else ""
    if refusal:
        raise HTTPException(status_code=422, detail=refusal)
    changed = []
    if body.model is not None:
        runtime_settings.set_value(runtime_settings.CODER_MODEL, body.model)
        changed.append("model")
    if body.provider is not None:
        runtime_settings.set_value(runtime_settings.CODER_PROVIDER, body.provider)
        changed.append("provider")
    logger.info("admin set coder %s -> %s", changed, runtime_settings.get_all())
    return {
        "ok": True,
        "changed": changed,
        "effective": _effective(),
        "overrides": runtime_settings.get_all(),
        "message": "Applied. The next build uses it — no redeploy needed. "
        "Re-run the writer to pick it up.",
    }


@router.post("/reboot")
def reboot(_admin: Principal = Depends(require_master_key)) -> Dict[str, Any]:
    """Restart the service. The process exits shortly AFTER this response is
    sent; the orchestrator (ECS) brings a fresh task up in its place, clearing
    any wedged model-client state. There is a brief gap while it restarts."""

    def _bye() -> None:
        time.sleep(1.5)  # let the HTTP response flush first
        logger.warning("admin-triggered reboot: exiting so the orchestrator restarts")
        os._exit(0)

    threading.Thread(target=_bye, daemon=True).start()
    return {
        "ok": True,
        "message": "Rebooting now — the service will be back in a moment. "
        "Refresh in ~30–60s.",
    }


@router.get("/live-page")
def get_live_page(_admin: Principal = Depends(require_master_key)) -> Dict[str, Any]:
    """Open one page in the browser of THIS running server, at the size of a phone
    and of a computer, and say what was seen. A product's pages are looked at with
    it before the product is passed; a server where it fails cannot do that."""
    from app.factory.flow.live_page import prove_browser

    return prove_browser()


class InspectionBody(BaseModel):
    limit_usd: float
    #: Dollars for a million tokens, by the names the Grader's provider counts them under.
    usd_per_million: Dict[str, float]


def _built_product(session_id: str, admin: Principal) -> Path:
    from .session_product import _require_session

    made = getattr(_require_session(session_id, admin).product_design, "generation", None) or {}
    root = Path(str(made.get("output_dir") or ""))
    if made.get("engine") != "flow" or not made.get("output_dir") or not root.is_dir():
        raise HTTPException(status_code=404, detail="this session has no build of the new engine on this server")
    return root


@router.post("/inspection/{session_id}", status_code=202)
def start_inspection(session_id: str, body: InspectionBody, admin: Principal = Depends(require_master_key)) -> Dict[str, Any]:
    """Have the inspector use the finished product of a session, on a copy of it, for no
    more than ``limit_usd``. The build and its record stay as they are."""
    from app.factory import inspection_trial

    try:
        inspection_trial.start(_built_product(session_id, admin), body.usd_per_million, body.limit_usd)
    except inspection_trial.TrialRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "status_url": f"/v1/admin/inspection/{session_id}"}


@router.get("/inspection/{session_id}")
def get_inspection(session_id: str, whole: bool = False, admin: Principal = Depends(require_master_key)) -> Dict[str, Any]:
    """How that inspection stands, what it found and what it cost; ``whole`` with every step."""
    from app.factory import inspection_trial

    return inspection_trial.state(_built_product(session_id, admin), whole=whole)


@router.get("/builds-hygiene")
def get_builds_hygiene(_admin: Principal = Depends(require_master_key)) -> Dict[str, Any]:
    """cerebrum-builds at a glance: repo size and the nightly hygiene ledger.

    The size is GitHub's own figure for the repo (KB); the ledger is the
    ``hygiene-ledger`` branch the nightly branch-hygiene workflow appends one
    line to per action (archive tag + branch delete) and one per run."""
    import base64
    import json as _json

    from app.factory.build.builds_push import builds_token, github_request, parse_builds_repo

    env = dict(os.environ)
    token = builds_token(env)
    if not token:
        return {"ok": False, "detail": "CEREBRUM_BUILDS_GITHUB_TOKEN unset: cerebrum-builds not armed"}
    owner, repo, _url = parse_builds_repo(env)
    status, body = github_request("GET", f"/repos/{owner}/{repo}", token=token)
    size_kb = body.get("size") if status < 400 and isinstance(body, dict) else None
    status, body = github_request(
        "GET", f"/repos/{owner}/{repo}/contents/ledger.jsonl?ref=hygiene-ledger", token=token
    )
    lines: list = []
    if status < 400 and isinstance(body, dict) and body.get("content"):
        text = base64.b64decode(body["content"]).decode("utf-8", errors="replace")
        for raw in text.splitlines()[-50:]:
            try:
                lines.append(_json.loads(raw))
            except ValueError:
                continue
    runs = [line for line in lines if line.get("action") == "run"]
    return {
        "ok": True,
        "repo": f"{owner}/{repo}",
        "repo_size_kb": size_kb,
        "last_run": runs[-1] if runs else None,
        "recent_actions": [line for line in lines if line.get("action") != "run"][-20:],
    }

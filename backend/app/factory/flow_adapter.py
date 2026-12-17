"""The call-site switch that mounts the new nine-step flow engine.

This module is the single bridge between the production build door and the
``app.factory.flow`` engine (steps 1-9). It lives OUTSIDE the ``flow`` package
so the flow package keeps its isolation: no module of ``flow`` imports
``app.factory.build`` (``tests/factory/flow/test_flow_imports.py``). This
adapter may read the app's LLM config and the flow package; it never edits the
old pipeline and never imports old build code into ``flow``.

Rulings it encodes (owner, 2026-12-18):

* ``FACTORY_BUILD_ENGINE=flow`` selects the new engine; the old runner stays
  the default until the live end-to-end proof flips it. There is no silent
  fallback to ``ProductGenerator.generate``.
* Role models come from the app's existing ``llm_config`` (chat=flash,
  architect/writer=pro, grader=Sonnet/Claude), with ``FLOW_<ROLE>_LLM_*`` as an
  override. A required role with no configured model is refused by name before
  any step runs (``MissingFlowRole``).
* ``flow_build_status`` returns the engine's real vocabulary verbatim
  (``running | plan_blocked | held_qa | not_ready | store_green``); nothing is
  renamed or mapped into the old ``generation`` shape.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from app.core import llm_config
from app.factory.flow import flow_run, roles, run_flow, runner

FLOW = "flow"

#: The roles the flow's steps 2-9 call. Step 1 (chat) is not a flow role;
#: the chat model is the app's existing Floor chat config.
FLOW_ROLES = roles.ROLES


class MissingFlowRole(RuntimeError):
    """A required flow role has no configured model; ``str`` names the role."""


def flow_engine_selected() -> bool:
    """True when ``FACTORY_BUILD_ENGINE=flow`` makes the new engine the door."""
    return os.getenv("FACTORY_BUILD_ENGINE", "").strip().lower() == FLOW


# ---- role model mapping (ruling 3) ---------------------------------------


def _claude_config() -> Dict[str, str]:
    """The grader's Claude (Sonnet) config from the app's existing slots."""
    key = (
        os.getenv("ANTHROPIC_API_KEY", "").strip()
        or os.getenv("CLAUDE_API_KEY", "").strip()
        or os.getenv("CEREBRUM_LLM_API_KEY", "").strip()
    )
    base = (
        os.getenv("ANTHROPIC_BASE_URL", "").strip()
        or "https://api.anthropic.com/v1"
    )
    model = (
        os.getenv("ANTHROPIC_MODEL", "").strip()
        or os.getenv("CLAUDE_MODEL", "").strip()
        or "claude-sonnet-4-5"
    )
    return {
        "provider": "claude",
        "base_url": base,
        "model": model,
        "api_key": key,
    }


def _role_config(role: str) -> Dict[str, str]:
    """The app's existing config mapped to one flow role.

    ``architect`` / ``writer`` read ``get_factory_llm_config`` (the Architect
    and coder slot). ``grader`` reads the Claude slot (Sonnet). ``chat`` (step
    1, not a flow role) reads ``get_llm_config`` (the Floor chat slot).
    """
    if role == "chat":
        cfg = llm_config.get_llm_config()
    elif role == "grader":
        cfg = _claude_config()
    else:
        cfg = llm_config.get_factory_llm_config()
    return {
        "provider": str(cfg.get("provider") or "").lower(),
        "base_url": str(cfg.get("base_url") or ""),
        "model": str(cfg.get("model") or ""),
        "api_key": str(cfg.get("api_key") or ""),
    }


def flow_role_env(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """A role env mapping for the flow's roles.

    ``FLOW_<ROLE>_LLM_*`` already present in the environment wins (the
    operator's override). For any role missing a complete override, the values
    are synthesized from ``llm_config`` so the flow's ``roles.role_call`` has
    exactly one rung per role with no fall-through.
    """
    merged = dict(os.environ)
    if env:
        merged.update(env)
    for role in FLOW_ROLES:
        prefix = f"FLOW_{role.upper()}_LLM"
        present = {name: merged.get(f"{prefix}_{name}", "").strip() for name in roles.REQUIRED}
        if all(present.values()):
            continue  # the operator set the whole override; do not second-guess
        mapped = _role_config(role)
        merged[f"{prefix}_PROVIDER"] = mapped["provider"]
        merged[f"{prefix}_BASE_URL"] = mapped["base_url"]
        merged[f"{prefix}_MODEL"] = mapped["model"]
        merged[f"{prefix}_API_KEY"] = mapped["api_key"]
    return merged


def missing_flow_roles(env: Optional[Mapping[str, str]] = None) -> List[str]:
    """The flow roles with no complete config, by name (fail loudly at start)."""
    merged = flow_role_env(env)
    missing: List[str] = []
    for role in FLOW_ROLES:
        try:
            roles.role_config(role, merged)
        except (roles.RoleNotConfigured, roles.UnknownRole):
            missing.append(role)
    return missing


# ---- status reader (ruling 1) --------------------------------------------


def read_flow_run(workspace: Path) -> Dict[str, Any]:
    """The flow run record, or a ``not_started`` shape when none is written."""
    path = Path(workspace) / flow_run.FLOW_RUN_RELPATH
    if not path.is_file():
        return {"build_id": "", "outcome": "not_started", "steps": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    return flow_run.flow_run_record(
        data.get("build_id", ""),
        data.get("outcome", ""),
        data.get("steps", []),
    )


def flow_build_status(workspace: Path) -> Dict[str, Any]:
    """The new status endpoint's payload: the engine's real vocabulary only."""
    record = read_flow_run(workspace)
    steps = record["steps"]
    current_step = steps[-1]["step"] if steps else None
    return {
        "build_id": record["build_id"],
        "outcome": record["outcome"],
        "current_step": current_step,
        "steps": steps,
    }


# ---- orchestration (steps 2-9) -------------------------------------------


def run_new_engine(
    chat_brief: Dict[str, Any],
    *,
    workspace: Path,
    store_root: Path,
    qa_root: Path,
    timeout_s: float,
    evidence_max_bytes: int,
    boot_timeout_s: Optional[float] = None,
    http_timeout_s: Optional[float] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Run steps 2-4 (``runner.run``) then steps 5-9 (``run_flow.run_flow``).

    Fails loudly before any step runs when a required role has no model
    (``MissingFlowRole``). Returns the last ``flow_run.v1`` record written.
    """
    merged = flow_role_env(env)
    missing = missing_flow_roles(merged)
    if missing:
        raise MissingFlowRole(
            f"the flow build cannot start: no model configured for role(s) {', '.join(missing)}"
        )
    runner.run(
        chat_brief,
        workspace=Path(workspace),
        store_root=Path(store_root),
        through=4,
        env=merged,
    )
    return run_flow.run_flow(
        Path(workspace),
        Path(qa_root),
        Path(store_root),
        timeout_s=timeout_s,
        evidence_max_bytes=evidence_max_bytes,
        boot_timeout_s=boot_timeout_s,
        http_timeout_s=http_timeout_s,
        env=merged,
    )

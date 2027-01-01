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
* Role models come from the app's existing ``llm_config``: chat (step 1) and
  architect (draft, review, QA brief) read the architect/factory slot;
  **writer** (steps 4 and 7) reads the **chat slot** (flash); grader reads
  Claude. ``FLOW_<ROLE>_LLM_*`` is the operator override. A required role with
  no configured model is refused by name before any step runs
  (``MissingFlowRole``). The writer's seat is the one coupling to watch: it
  follows ``CEREBRUM_CHAT_LLM_MODEL``, so the deploy keeps that slot on flash.
* ``flow_build_status`` returns the engine's real vocabulary verbatim
  (``flow_run.OUTCOMES``: ``running | plan_blocked | held_qa | not_built |
  not_ready | store_green``); nothing is
  renamed or mapped into the old ``generation`` shape.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple

from app.core import llm_config
from app.factory.flow import chat as flow_chat
from app.factory.flow import build_receipt, build_round, build_selftest, flow_run, levels, roles, run_flow
from app.factory.flow.step_events import StepEvents
from app.factory.flow.chat_session import BuildState, ChatSession, Role, record_turn, set_level
from app.factory import flow_status_facts

logger = logging.getLogger("cerebrumdev.factory.flow")

FLOW = "flow"

#: The roles the flow's steps 2-9 call. Step 1 (chat) is not a flow role; its
#: model is read from the same architect/factory slot the architect uses
#: (``_role_config("chat")``), not the chat slot.
FLOW_ROLES = roles.ROLES


class MissingFlowRole(RuntimeError):
    """A required flow role has no configured model; ``str`` names the role."""


class FlowBuildInFlight(RuntimeError):
    """A flow build for this session is still running; a second start is refused."""


class FlowRunLive(RuntimeError):
    """Try again asked while this server still runs the build's worker."""


#: Where a picked-up run keeps the stop and error files it answered:
#: ``docs/flow_stops/<n>.json``, one per Try again, never deleted.
FLOW_STOPS_DIR = Path("docs") / "flow_stops"
FLOW_ERROR_RELPATH = Path("docs") / "FLOW_ERROR.json"


def flow_engine_selected() -> bool:
    """True when ``FACTORY_BUILD_ENGINE=flow`` makes the new engine the door."""
    return os.getenv("FACTORY_BUILD_ENGINE", "").strip().lower() == FLOW


def valid_level(level: Any) -> Optional[str]:
    """The build level id when it is one of the flow's levels, else None.

    Level-first: a build cannot start until a level has been chosen (the
    chat's level question must be answered and saved), so the build-start door
    refuses a brief with no valid level.
    """
    return level if isinstance(level, str) and level in levels.level_ids() else None


def qa_root_for(output_dir: Path) -> Path:
    """The QA root for a product root: a sibling directory, outside the
    Writer's product workspace (the Blind Rule's physical isolation).

    The build-start endpoint and the status endpoint both use this, so the two
    halves can never disagree about where the receipts live.
    """
    return Path(str(output_dir) + ".qa")


def history_entry(role: Role, text: str) -> Dict[str, str]:
    """One flow chat turn as the app's ``chat_history`` entry.

    The frontend reads ``chat_history`` as ``{role, content}`` rows (``user`` or
    ``assistant``); the flow's ``Role.floor`` is the Factory's own reply, so it
    maps to ``assistant``.
    """
    return {"role": "user" if role is Role.user else "assistant", "content": text}


def turns_to_history(turns: Any) -> List[Dict[str, str]]:
    """The flow's turns in the app's ``chat_history`` shape, in order."""
    return [history_entry(turn.role, turn.text) for turn in turns]


def read_build_state(state: Any) -> Tuple[BuildState, str]:
    """Where the session's flow build stands and at which step, read off its
    run record: running, finished (store green), or failed for every other end
    (a step's verdict, an error, the owner's Stop). ``none`` with no build."""
    nothing = (BuildState.none, "")
    generation = getattr(getattr(state, "product_design", None), "generation", None)
    if not isinstance(generation, dict) or generation.get("engine") != FLOW or not generation.get("output_dir"):
        return nothing
    workspace = Path(str(generation["output_dir"]))
    if not workspace.is_dir():
        return nothing
    try:
        status = flow_build_status(workspace, qa_root_for(workspace))
    except (OSError, ValueError) as exc:
        # A record that cannot be read is no fact: the chat goes on without it.
        logger.warning("flow chat unreadable_record error=%s", type(exc).__name__)
        return nothing
    if status["outcome"] == "not_started":
        return nothing
    if status["outcome"] == "store_green":
        state_now, step = BuildState.finished, status["steps_total"]
    elif status["stop"] is not None:
        state_now, step = BuildState.failed, status["stop"]["step_index"]
    else:
        state_now, step = BuildState.running, status["running_step"]
    return state_now, f"step {step} of {status['steps_total']}"


def flow_chat_turn(state: Any, flow_session: Any, message: str, llm: Any) -> Any:
    """One flow chat turn (step 1), written through to the app's session state.

    The flow's in-memory ``ChatSession`` is the working store; the app's
    ``chat_history`` and ``build_level`` are its durable mirror, so the
    frontend's existing chat-history read and the level gate keep working.
    The build's state is read off its run record before each turn, so the
    chat answers about the build from the fact. The digest of the uploaded
    documents is read off the session the same way.
    Returns the flow ``ChatReply``.
    """
    # The old chat's own digest of the session's uploads; the level decides
    # whether the chat may read it (``chat_session.uploads_digest``).
    from app.factory.platform_chat_flow import uploaded_docs_digest

    flow_session.uploaded_digest = uploaded_docs_digest(state)
    flow_session.build, flow_session.build_at = read_build_state(state)
    reply = flow_chat.chat_turn(flow_session, message, llm)
    state.chat_history = turns_to_history(flow_session.conversation)
    pd = getattr(state, "product_design", None)
    if pd is not None and flow_session.level is not None:
        pd.build_level = flow_session.level
        pd.features_reached = flow_session.features_so_far
    return reply


def reply_payload(reply: Any) -> Dict[str, Any]:
    """The SSE ``info`` payload for a flow ``ChatReply``.

    Carries the reply's text plus its ``kind`` and the typed ``controls`` the
    Floor can offer (``set_build_level`` / ``confirm_level`` / ``approve``),
    and the ``chat_brief`` once the chat has drafted it. Without these the
    flow intake could never reach the Approve control from the UI.
    """
    def _value(obj: Any) -> str:
        return str(getattr(obj, "value", obj))

    payload: Dict[str, Any] = {
        "summary": getattr(reply, "message", "") or "",
        "sse": "info",
        "kind": _value(getattr(reply, "kind", "")),
        "controls": [_value(c) for c in (getattr(reply, "controls", None) or [])],
    }
    brief = getattr(reply, "chat_brief", None)
    if brief is not None:
        payload["chat_brief"] = brief
    return payload


def flow_chat_session_from_state(state: Any) -> ChatSession:
    """Rebuild the flow step-1 ``ChatSession`` from the app's durable record.

    ``chat_history`` + ``build_level`` are the one persisted conversation; this
    is the cold-start reconstruction. It replays the turns in order and saves
    the level at the end of history (the ``questions_asked`` working counter
    is not separately persisted, so a warm in-memory session is preferred
    while it exists).
    """
    session = ChatSession()
    for entry in getattr(state, "chat_history", []) or []:
        role = Role.user if entry.get("role") == "user" else Role.floor
        record_turn(session, role, str(entry.get("content", "")))
    pd = getattr(state, "product_design", None)
    level = valid_level(getattr(pd, "build_level", None) if pd else None)
    if level is not None:
        set_level(session, level)
        session.features_so_far = getattr(pd, "features_reached", None)
    return session


def chat_llm() -> Any:
    """The step-1 chat model call, from the architect/factory slot (pro).

    Built as a ``JsonCall`` on the chat role's own config (provider, base_url,
    model, key); refused by name when the chat model is not configured.
    """
    from app.factory.flow.llm import JsonCall

    cfg = _role_config("chat")
    if not all(cfg.get(k) for k in ("provider", "base_url", "model", "api_key")):
        raise MissingFlowRole(
            "the chat model is not configured: set CEREBRUM_CHAT_LLM_API_KEY "
            "(and CEREBRUM_CHAT_LLM_BASE_URL / CEREBRUM_CHAT_LLM_MODEL) or the shared CEREBRUM_LLM_*"
        )
    return JsonCall(config=cfg)


def chat_brief_from_blueprint(blueprint: Any, brief: str = "") -> Dict[str, Any]:
    """A minimal ``chat_brief.v1`` built from an old ``ProductBlueprint``.

    Door bridge for the old ``/product/generate`` route when engine=flow: the
    flow's own chat (step 1) remains the primary intake; this turns an already
    drafted blueprint (capability descriptions + level + brief) into the brief
    step 2 reads.
    """
    def _get(obj: Any, key: str, default: Any = None) -> Any:
        return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)

    level = valid_level(_get(blueprint, "build_level"))
    caps = _get(blueprint, "capabilities", []) or []
    feature_texts: List[str] = []
    for cap in caps:
        if isinstance(cap, dict):
            text = cap.get("description") or cap.get("id") or ""
        else:
            text = getattr(cap, "description", "") or getattr(cap, "id", "")
        if text:
            feature_texts.append(str(text))
    user_turn = (brief or "").strip() or str(_get(blueprint, "product_name", "") or "the platform")
    features = [{"turn_index": 0, "text": t} for t in feature_texts]
    text = "\n".join([user_turn] + feature_texts)
    return {
        "schema": "chat_brief.v1",
        "level": level,
        "answers": [],
        "user_turns": [{"turn_index": 0, "text": user_turn}],
        "features": features,
        "out_of_scope": [],
        "text": text,
    }


# ---- role model mapping (ruling 3) ---------------------------------------


def _claude_config() -> Dict[str, str]:
    """The grader's Claude (Sonnet) config from the app's existing slots.

    Production keeps the independent grader under ``CEREBRUM_GRADER_LLM_*``
    (the same slot the old kernel's product grader reads via
    ``app.factory.build.grader.grader_llm_config``); read that first, then the
    ANTHROPIC/CLAUDE fallback, so the flow grader resolves wherever the grader
    already lives. Without any of these the grader role is missing and the
    build-start fails loudly (``MissingFlowRole``) — never silently re-graded
    by the writer's model.
    """
    key = (
        os.getenv("CEREBRUM_GRADER_LLM_API_KEY", "").strip()
        or os.getenv("ANTHROPIC_API_KEY", "").strip()
        or os.getenv("CLAUDE_API_KEY", "").strip()
        or os.getenv("CEREBRUM_LLM_API_KEY", "").strip()
    )
    base = (
        os.getenv("CEREBRUM_GRADER_LLM_BASE_URL", "").strip()
        or os.getenv("ANTHROPIC_BASE_URL", "").strip()
        or "https://api.anthropic.com/v1"
    )
    model = (
        os.getenv("CEREBRUM_GRADER_LLM_MODEL", "").strip()
        or os.getenv("ANTHROPIC_MODEL", "").strip()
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
    """The app's existing config mapped to one flow role (owner ruling).

    ``chat`` (step 1) and ``architect`` (draft, review, QA brief) read
    ``get_factory_llm_config`` — the architect/factory slot (pro).
    ``writer`` (step-4 plan and step-7 build) reads ``get_llm_config`` — the
    **chat slot** (flash). That is the code mapping the owner approved: the
    writer stays on the cheap chat model and the deploy leaves the chat slot
    alone. The writer therefore follows ``CEREBRUM_CHAT_LLM_MODEL``: setting
    it to the pro model would silently promote the writer, which the tests
    name (``test_flow_adapter``: writer seat + coupling). ``grader`` reads the
    Claude slot (Sonnet).

    The provider is whatever the app resolved (``cursor`` names the coding
    family; the real HTTP host rides in ``base_url``). The flow engine only
    dispatches on ``claude`` vs chat-completions, and ``JsonCall`` never posts
    to ``api.cursor.com`` (its ``_is_cursor_chat_host`` guard), so a ``cursor``
    label is safe and needs no re-mapping here.
    """
    if role == "grader":
        cfg = _claude_config()
    elif role == "writer":
        cfg = llm_config.get_llm_config()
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


def flow_config_defaults() -> Dict[str, Any]:
    """The build-run limits, read from config with defaults (never hardwired in callers)."""
    def _num(name: str, default: float) -> float:
        raw = os.getenv(name, "").strip()
        try:
            return float(raw) if raw else default
        except ValueError:
            return default

    return {
        "timeout_s": _num("FACTORY_FLOW_TIMEOUT_S", 3600.0),
        # The Grader's model reads about 2.5 million characters at once (1M tokens); the rest is for its answer.
        # What does not fit is named to it; no build stops for its size.
        "evidence_max_bytes": int(_num("FACTORY_FLOW_EVIDENCE_MAX_BYTES", 2_000_000)),
        "boot_timeout_s": _num("FACTORY_FLOW_BOOT_TIMEOUT_S", 300.0),
        # How long the Architect has to go through the approved plan's technical part, once.
        "audit_s": _num("FACTORY_FLOW_AUDIT_S", 600.0),
        # A plan the Architect passes is gone through once more for faults in the plan itself, before anything is built.
        "plan_faults": True,
        # Whether step 8 also uses the running product before it may pass.
        "inspection": os.getenv("FACTORY_FLOW_INSPECTION", "").strip().lower() in ("1", "true", "on", "yes"),
    }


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
        data.get("not_proven"),
        data.get("safety_untried"),
    )


def _read_json(path: Path) -> Optional[Any]:
    """A JSON file's object, or None when absent or unreadable (never raises)."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def flow_build_status(workspace: Path, qa_root: Optional[Path] = None) -> Dict[str, Any]:
    """The new status endpoint's payload: the engine's real vocabulary only.

    ``workspace`` is the product root; ``qa_root`` is the QA root that sits
    OUTSIDE it (the Blind Rule), where the boot/Tester/Grader receipts live.
    ``project_id`` and ``artifact_links`` are session/app facts, so the router
    adds them; this function returns the flow-record truth.
    """
    workspace = Path(workspace)
    record = read_flow_run(workspace)
    steps = record["steps"]
    current_step = steps[-1]["step"] if steps else None

    # level / blocked reason / restart suggestion come from the plan review.
    review = _read_json(workspace / "docs" / "PLAN_REVIEW.json")
    level = review.get("level") if isinstance(review, dict) else None
    blocked_reason = review.get("blocked_reason") if isinstance(review, dict) else None
    restart_suggestion = review.get("restart_suggestion") if isinstance(review, dict) else None
    # A run whose step-7 round spent its passes without closing (not_built):
    # the restart offer. That round's facts (``build_reasons``) come with the
    # screen's facts (flow_status_facts.not_built_reasons), from the receipt.
    if record["outcome"] == flow_status_facts.NOT_BUILT_OUTCOME:
        restart_suggestion = build_round.not_built_restart()

    # QA receipts live in qa_root, outside the Writer's product root.
    qa_round: Optional[Dict[str, Any]] = None
    # Receipt names relative to their own root (product root / QA root): the
    # payload goes to the browser, so no server path is sent.
    receipts: Dict[str, str] = {
        "build": "docs/BUILD_RECEIPT.json",
        "store_gate": "docs/STORE_GATE.json",
    }
    if qa_root is not None:
        qa_root = Path(qa_root)
        tester = _read_json(qa_root / "TESTER_RECEIPT.json")
        grader = _read_json(qa_root / "GRADER_RECEIPT.json")
        receipts["boot"] = "BOOT_RECEIPT.json"
        receipts["tester"] = "TESTER_RECEIPT.json"
        receipts["grader"] = "GRADER_RECEIPT.json"
        if isinstance(tester, dict) or isinstance(grader, dict):
            eights = [s for s in steps if s.get("step") == 8]
            qa_round = {
                "round": len(eights),
                "tester": tester.get("status") if isinstance(tester, dict) else None,
                "grader": grader.get("status") if isinstance(grader, dict) else None,
            }

    # The QA round's own status, derived from the run record's outcome:
    # running with the last step a 7 means a RETRY round is re-building;
    # running with the last step an 8 means a round is in flight.
    if record["outcome"] == "held_qa":
        qa_status = "HOLD"
    elif record["outcome"] in ("store_green", "not_ready"):
        qa_status = "PASS"
    elif record["outcome"] == "running" and current_step == 7:
        qa_status = "RETRY"
    elif record["outcome"] == "running" and current_step == 8:
        qa_status = "RUNNING"
    else:
        qa_status = None
    if qa_round is not None:
        qa_round["status"] = qa_status

    gate = None
    gate_json = _read_json(workspace / "docs" / "STORE_GATE.json")
    if isinstance(gate_json, dict):
        gate = {"status": gate_json.get("status"), "checks": gate_json.get("checks", [])}

    status = {
        "build_id": record["build_id"],
        "outcome": record["outcome"],
        "level": level,
        "current_step": current_step,
        "steps": steps,
        "blocked_reason": blocked_reason,
        "restart_suggestion": restart_suggestion,
        "qa_round": qa_round,
        "gate": gate,
        "receipts": receipts,
    }
    # The build screen's facts (running step, times, stop record, findings,
    # order, actions), read off the same engine files; ``level`` falls back to
    # the order's and the chat brief's before step 5 writes the plan review.
    status.update(
        flow_status_facts.status_facts(
            workspace, qa_root, record, level=level, step_timeout_s=flow_config_defaults()["timeout_s"]
        )
    )
    return status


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
    env: Optional[Mapping[str, str]] = None,
    run_started: bool = False,
    tenant_store: Any = None,
    product_id: str = "",
    session_id: str = "",
    built: Optional[Callable[[], Any]] = None,
    inspection: bool = False,
    audit_s: float = 0.0,
    plan_faults: bool = False,
) -> Dict[str, Any]:
    """Run the build's steps 2-9 through one driver (``run_flow.drive``),
    from the step its run record takes next.

    Fails loudly before any step runs when a required role has no model
    (``MissingFlowRole``). Returns the last ``flow_run.v1`` record written.

    ``run_started`` is True when the caller already minted the run record via
    ``flow_run.start_run`` (so ``build_id`` is known before the slow steps 2-4);
    the default mints it here, before step 2, so the record spine always exists
    once the run is underway.

    ``tenant_store`` (the build owner's bound store handle) and ``product_id``
    go to step 7's Writer worker; the worker refuses to run without the
    handle. ``session_id`` names the run in the server log. ``built`` is called
    after each step 7.
    """
    merged = flow_role_env(env)
    missing = missing_flow_roles(merged)
    if missing:
        raise MissingFlowRole(
            f"the flow build cannot start: no model configured for role(s) {', '.join(missing)}"
        )
    workspace = Path(workspace)
    if not run_started:
        flow_run.start_run(workspace)
    # One driver for steps 2-9, for a fresh run and a run picked up again.
    return run_flow.drive(
        chat_brief,
        workspace,
        Path(qa_root),
        Path(store_root),
        session_id=session_id,
        timeout_s=timeout_s,
        evidence_max_bytes=evidence_max_bytes,
        boot_timeout_s=boot_timeout_s,
        env=merged,
        tenant_store=tenant_store,
        product_id=product_id,
        built=built,
        inspection=inspection,
        audit_s=audit_s,
        plan_faults=plan_faults,
    )


# ---- the live runs of this server, Try again and the restart sweep --------

_LIVE_LOCK = threading.Lock()
_LIVE_RUNS: Dict[str, threading.Thread] = {}


def _key(workspace: Path) -> str:
    return str(Path(workspace).resolve())


@contextmanager
def live_run(workspace: Path) -> Iterator[None]:
    """Mark the calling thread as the worker of the run in ``workspace`` for
    as long as the block runs."""
    key = _key(workspace)
    with _LIVE_LOCK:
        _LIVE_RUNS[key] = threading.current_thread()
    try:
        yield
    finally:
        with _LIVE_LOCK:
            if _LIVE_RUNS.get(key) is threading.current_thread():
                del _LIVE_RUNS[key]


def run_is_live(workspace: Path) -> bool:
    """True while a thread of this server runs the build in ``workspace``."""
    with _LIVE_LOCK:
        thread = _LIVE_RUNS.get(_key(workspace))
    return thread is not None and thread.is_alive()


def _keep_stop_files(workspace: Path) -> None:
    """Move the error and stop files a Try again answers into
    ``docs/flow_stops/<n>.json`` (one per Try again), so the run reads as
    running again and nothing it said is lost."""
    kept: Dict[str, Any] = {}
    for name, rel in (("error", FLOW_ERROR_RELPATH), ("stop", flow_run.FLOW_STOP_RELPATH)):
        path = workspace / rel
        if path.is_file():
            kept[name] = _read_json(path)
            path.unlink()
    if kept:
        folder = workspace / FLOW_STOPS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        number = len(list(folder.glob("*.json"))) + 1
        (folder / f"{number}.json").write_text(json.dumps(kept, indent=2, sort_keys=True), encoding="utf-8")


def try_again_flow(workspace: Path) -> Dict[str, Any]:
    """Pick a stopped, interrupted or failed build up again at the step it
    stopped on: the run record is set running again with its steps and build
    id kept (``flow_run.reopen``), the Stop is cleared and the stop and error
    files are kept aside. Returns ``{build_id, step}``; the caller runs the
    build (``run_new_engine`` with ``run_started=True``). Refused while this
    server still runs the build (``FlowRunLive``) or when the run did not stop
    (``flow_run.RunNotStopped``)."""
    ws = Path(workspace)
    if run_is_live(ws):
        raise FlowRunLive("the build is still running on this server: stop it first")
    record = flow_run.reopen(ws, failed=(ws / FLOW_ERROR_RELPATH).is_file())
    build_receipt.clear_stop(ws)
    _keep_stop_files(ws)
    return {"build_id": record["build_id"], "step": flow_run.next_step(record)}


def sweep_interrupted_runs(outputs_root: Path) -> List[Dict[str, Any]]:
    """On server start: every flow run record left ``running`` with no worker
    of this server and no error file is ended as ``interrupted`` and its stop
    written (the step it would have run next), so the page can offer Try
    again, and what step 7 installed beside it is taken away. Nothing is
    picked up by itself. Returns ``{workspace, step}`` per
    run ended. A record that cannot be read is logged (its error's class
    name) and left as it is; the runs after it are still swept."""
    ended: List[Dict[str, Any]] = []
    root = Path(outputs_root)
    for path in sorted(root.glob(f"sessions/*/*/{flow_run.FLOW_RUN_RELPATH.as_posix()}")):
        workspace = path.parent.parent
        if run_is_live(workspace) or (workspace / FLOW_ERROR_RELPATH).is_file():
            continue
        try:
            record = flow_run.load_flow_run(workspace)
        except (ValueError, OSError) as exc:
            logger.warning("flow sweep unreadable_record session=%s error=%s", workspace.parent.name, type(exc).__name__)
            continue
        step = flow_run.next_step(record)
        if step is None:
            continue
        flow_run.end_run(workspace, "interrupted")
        flow_run.write_flow_stop(workspace, kind="interrupted", step=step, by=None, at=time.time())
        build_receipt.set_model_call(workspace, open=False)
        # a dead server ran no finally: what step 7 installed is taken away here
        build_selftest.remove_packages(workspace)
        StepEvents(workspace, workspace.parent.name, record["build_id"]).stopped(step, "interrupted")
        ended.append({"workspace": str(workspace), "step": step})
    return ended


#: The old engine's per-product ledger. A workspace holding one was started by
#: the old engine and must finish there.
LEGACY_LEDGER_NAME = "build_ledger.jsonl"
#: Legacy states that mean "a build is still in flight" (do not flip the door).
INFLIGHT_LEGACY_STATES = frozenset({"building", "waiting"})


def flow_build_in_flight(workspace: Path) -> bool:
    """True when the workspace's flow run is still running and did not fail early.

    The build-start door refuses a second start while this is true (single
    flight per session, like the old generation door). A step 2-4 failure writes
    ``docs/FLOW_ERROR.json`` and leaves the record ``running``; that is a failed
    start, not a run in flight, so a retry is allowed.
    """
    ws = Path(workspace)
    if not ws.is_dir() or (ws / "docs" / "FLOW_ERROR.json").is_file():
        return False
    return flow_build_status(ws, qa_root_for(ws)).get("outcome") == "running"


def inflight_legacy_builds(outputs_root: Path) -> List[Dict[str, str]]:
    """Legacy (old-engine) workspaces whose build is still mid-build.

    Cutover preflight: the default is not flipped while an old build is in
    flight — build-started-under-old must finish under old. Returns
    ``[{output_dir, state}]``; empty means it is safe to flip.
    """
    from app.factory.build_jobs import build_status

    root = Path(outputs_root)
    if root.is_dir():
        ledgers = sorted(root.rglob(LEGACY_LEDGER_NAME))
    else:
        ledgers = []
    blocking: List[Dict[str, str]] = []
    for ledger in ledgers:
        product_root = ledger.parent
        try:
            state = str(build_status(product_root).get("state") or "")
        except Exception:  # noqa: BLE001 — an unreadable status is not "done"
            state = "unreadable"
        if state in INFLIGHT_LEGACY_STATES or state == "unreadable":
            blocking.append({"output_dir": str(product_root), "state": state})
    return blocking

"""Session-scoped product architecture API (Design Product mode).

POST /v1/sessions/{id}/product/draft
POST /v1/sessions/{id}/product/plan
POST /v1/sessions/{id}/product/approve
POST /v1/sessions/{id}/product/generate
POST /v1/sessions/{id}/product/n3-reseed
POST /v1/sessions/{id}/product/coder-control
POST /v1/sessions/{id}/product/pilot
GET  /v1/sessions/{id}/product
GET  /v1/sessions/{id}/product/package   (export the generated platform zip)
POST /v1/sessions/{id}/product/mode
"""

from __future__ import annotations

import logging
import stat
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Literal, Optional, Sequence

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from app.core.auth import DEV_LOCAL_TENANT, Principal, require_api_key
from app.core.billing import require_entitled
from app.core.llm_throttle import require_llm_rate
from app.core.session_guard import owned_session_or_404
from app.core.session_store import update_session
from app.core.trial_limits import require_remaining, require_within_limit

logger = logging.getLogger(__name__)
from app.cerebrum_product_kernel.ingestion.router import AnswerRequest
from app.factory.build.builds_push import (
    EXPORT_SKIP_DIR_NAMES,
    EXPORT_SKIP_SUFFIXES,
    is_exported,
)
from app.factory.blocks_source import resolve_blocks_root
from app.factory.blueprint import BlueprintError, ProductBlueprint, customer_settable
from app.factory.dual_registry import DualRegistryError
from app.factory.floor_actions import require_build_level
from app.factory.paths import UnsafeOutputDir, factory_outputs_root, safe_output_dir
from app.factory.product_architect import (
    _golden_for_draft,
    blueprint_to_yaml,
    draft_blueprint_from_brief,
    generate_product,
    plan_blueprint,
    session_domain_from_blueprint,
)

router = APIRouter()


def _session_product_inputs(state: Any) -> tuple[Any, Any]:
    """Blueprint / plan parked on the session — used to resolve n_required."""
    pd = getattr(state, "product_design", None)
    raw_bp = getattr(pd, "blueprint", None) if pd is not None else None
    plan = getattr(pd, "plan", None) if pd is not None else None
    blueprint: Any = None
    if isinstance(raw_bp, dict) and raw_bp:
        try:
            blueprint = ProductBlueprint.model_validate(raw_bp)
        except Exception:  # noqa: BLE001 — dict still has capabilities
            blueprint = raw_bp
    return blueprint, plan


def generation_with_live_build(
    generation: Optional[Dict[str, Any]],
    *,
    blueprint: Any = None,
    plan: Any = None,
) -> Optional[Dict[str, Any]]:
    """Re-read the workspace ledger onto ``generation.build``.

    ``_record_generation`` snapshots ``build`` at session start
    (state=building, current_phase=COLLECTOR, last_event_age_s≈0.7).
    Floor / Platforms poll ``/product/build-status`` (live ledger) and
    correctly show CODING AGENT STOPPED after RUN_FAILED. GET /product
    used to return that frozen snapshot — live sess_14e690829d1f4282.
    """
    if not generation:
        return generation
    out = generation.get("output_dir")
    if not out:
        return generation
    if generation.get("engine") == "flow":
        from app.factory.flow_adapter import flow_build_status, qa_root_for

        attached = dict(generation)
        # A flow build's state is the flow run record + receipts, never the old
        # runner ledger (which would answer "unknown" for this workspace).
        attached["build"] = flow_build_status(Path(out), qa_root_for(Path(out)))
        return attached
    from app.factory.build_jobs import build_status

    live = build_status(Path(out), blueprint=blueprint, plan=plan)
    attached = dict(generation)
    attached["build"] = live
    if isinstance(live, dict) and "phases_done" in live:
        attached["phases_done"] = live.get("phases_done")
    return attached


def _clear_sticky_thin_authorship_error(
    session_id: str,
    state: Any,
    live_generation: Optional[Dict[str, Any]],
) -> Optional[str]:
    """Drop a pre-#392 THIN_AUTHORSHIP last_error once live status is SUCCESS.

    Platforms must not keep painting the baked ``need ≥5`` string after
    package / build-status already re-evaluated n_required.
    """
    pd = getattr(state, "product_design", None)
    if pd is None:
        return None
    last_error = getattr(pd, "last_error", None)
    live_build = (live_generation or {}).get("build") if isinstance(live_generation, dict) else None
    live_ok = isinstance(live_build, dict) and live_build.get("state") == "succeeded"
    # The refusal's typed blocker field -- the ``<BLOCKER>:`` token every named
    # refusal leads with, read by position -- not a search of its sentence.
    from app.factory.build_jobs import _thin_authorship_detail

    sticky = _thin_authorship_detail(last_error)
    persisted = (getattr(pd, "generation", None) or {}).get("build")
    persisted_failed = (
        isinstance(persisted, dict)
        and persisted.get("state") == "failed"
        and _thin_authorship_detail(persisted.get("detail"))
    )
    if not live_ok or not (sticky or persisted_failed):
        return last_error
    if sticky:
        pd.last_error = None
    if persisted_failed and isinstance(live_generation, dict):
        gen = dict(pd.generation or {})
        gen["build"] = live_generation.get("build")
        if "phases_done" in live_generation:
            gen["phases_done"] = live_generation.get("phases_done")
        pd.generation = gen
    try:
        update_session(session_id, state)
    except Exception:  # noqa: BLE001 — serving honesty must not 500
        logger.exception("could not persist live SUCCESS over sticky thin-authorship")
    return pd.last_error


class DraftBody(BaseModel):
    brief: str = Field(..., min_length=1)
    vertical_hint: Optional[str] = None
    #: Country (ISO 3166 alpha-2) and currency (ISO 4217) the user typed --
    #: typed fields, shape-validated, persisted on the session.
    country: Optional[str] = None
    currency: Optional[str] = None
    #: Client's delivery choice at request time: zip | github_repo.
    delivery_format: Optional[str] = None


class ApproveBody(BaseModel):
    approve: bool = True
    blueprint: Optional[Dict[str, Any]] = None


class GenerateBody(BaseModel):
    output_dir: Optional[str] = None
    #: ``pilot`` reopens TESTER/STORE on the existing workspace (same hash).
    cycle: Optional[Literal["code", "pilot"]] = None
    #: One-time HANDOFF_TO_N3 reseed + store-gate ingest. Never launches WRITER/BA.
    n3_reseed: bool = False
    builds_sha: Optional[str] = None
    builds_branch: Optional[str] = None
    builds_owner: Optional[str] = None
    builds_repo: Optional[str] = None
    cli_authored_ids: Optional[list[str]] = None


class N3ReseedBody(BaseModel):
    """Dedicated body for ``POST .../product/n3-reseed`` (same as generate flag)."""

    builds_sha: str = Field(..., min_length=7)
    builds_branch: str = Field(..., min_length=1)
    cli_authored_ids: list[str] = Field(..., min_length=1)
    builds_owner: Optional[str] = None
    builds_repo: Optional[str] = None
    output_dir: Optional[str] = None


class ModeBody(BaseModel):
    mode: Literal["kit", "product"]


class CoderControlBody(BaseModel):
    action: Literal["pause", "stop", "resume"]


def _refuse_without_build_level(state: Any) -> None:
    """A build starts only once the user has chosen its level (409, typed
    reason). There is no default level and none is inferred."""
    refused = require_build_level(state.product_design)
    if refused is not None:
        raise HTTPException(
            status_code=409,
            detail={"error": refused["refused"], "message": refused["summary"]},
        )


def _require_session(session_id: str, principal: Principal):
    """Same ownership rule as every other session-scoped router."""
    return owned_session_or_404(session_id, principal)


def _require_build_tenant(state, principal: Principal) -> str:
    """Fail closed AT THE ROUTE before a build job or workspace is created.

    A build binds a per-tenant isolated store (app.factory.build.tenant_bind)
    from the authenticated *account*; a principal with no account — the
    master/admin key or an open-dev principal — owns no tenant store. The
    old behaviour let such a caller 200 here and then fail deep in the worker
    with ``no_authenticated_tenant``. Instead refuse now, with a typed reason,
    before any job starts. The session's own recorded owner (``state.user_id``)
    is the tenant; a user whose account is not that owner never reaches a build
    route (``owned_session_or_404`` already returns a non-leaking 404), and the
    explicit check here closes the gap for a principal that passed the owner
    guard without an account. Returns the bound tenant account id.
    """
    if principal.kind == "user" and principal.account_id:
        owner = getattr(state, "user_id", None)
        if owner and principal.account_id != owner:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "tenant_mismatch",
                    "message": "the credential's tenant does not own this session",
                },
            )
        return principal.account_id
    if principal.kind == "dev":
        # Open-dev (ALLOW_ANONYMOUS_DEV) binds an EXPLICIT dev tenant — the
        # same ``dev-local`` owner routers/sessions.py assigns a credential-free
        # caller — never "". The SAME cross-tenant check as a real user runs
        # here, so dev is not a hole in the guard: a dev principal may build
        # only a session owned by the dev tenant, and is refused (tenant_mismatch)
        # for any real account's session. The process refuses to boot in
        # production with ALLOW_ANONYMOUS_DEV (app/core/auth.verify_production_auth),
        # so this tenant can never arise in production; the dev build still
        # isolates on the dev tenant's own store.
        owner = getattr(state, "user_id", None)
        if owner and owner != DEV_LOCAL_TENANT:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "tenant_mismatch",
                    "message": "the dev principal does not own this session",
                },
            )
        return DEV_LOCAL_TENANT
    # A master/admin principal (or a user credential with no account) owns no
    # tenant store and cannot run an isolated build — refused at the route,
    # before any job or workspace is created, instead of 200-ing and failing
    # deep in the worker with no_authenticated_tenant.
    raise HTTPException(
        status_code=403,
        detail={
            "error": "no_tenant",
            "message": (
                "a build requires a tenant-scoped account credential; a "
                "master/admin key owns no tenant store and cannot run an "
                "isolated build"
            ),
        },
    )


def _session_output(session_id: str, product_id: str) -> Path:
    return factory_outputs_root() / "sessions" / session_id / product_id


def _enforce_export_quota(account_id: Optional[str]) -> None:
    """Server-side trial boundary: exports are metered per account."""
    require_within_limit(account_id, "export")


def _enforce_generation_quota(account_id: Optional[str]) -> None:
    """Server-side trial boundary: generations are metered per account."""
    require_within_limit(account_id, "generation")


def _raise_product_error(session_id: str, state, exc: BaseException) -> None:
    """400 for blueprint/registry mistakes; 500 (and Sentry) for the rest."""
    state.product_design.last_error = str(exc)
    update_session(session_id, state)
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(
        exc, (BlueprintError, DualRegistryError, UnsafeOutputDir, ValidationError)
    ):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.exception("session product handler failed")
    raise HTTPException(status_code=500, detail="internal_error") from exc


def _consume_generation_on_start(account_id: Optional[str]) -> None:
    """Charge one generation after a build actually started."""
    require_within_limit(account_id, "generation")


# One rule set for the zip and the cerebrum-builds push (builds_push.is_exported).
_EXPORT_SKIP_DIR_NAMES = EXPORT_SKIP_DIR_NAMES
_EXPORT_SKIP_SUFFIXES = EXPORT_SKIP_SUFFIXES
# ZIP spec rejects DOS timestamps before 1980. Copied kit/kernel files in
# this environment (and some git checkouts) have mtime 0.
_ZIP_MIN_EPOCH = 315532800  # 1980-01-01 UTC


_PROTOTYPE_MARKER = "CODE_CYCLE_PROTOTYPE.txt"
_PROTOTYPE_MARKER_BODY = (
    "This export is a CODE-CYCLE PROTOTYPE, not a pilot-ready product.\n"
    "\n"
    "The factory recorded RUN_SUCCEEDED with cycle=code and pilot_ready=false.\n"
    "PRODUCT (pytest -m pilot) and STORE ops have not passed. Dual certification\n"
    "is pending. Frontend modules and some handlers may be Factory templates.\n"
    "\n"
    "%s Do not treat this zip as a finished production\n"
    "platform.\n"
)
#: The next-step sentence of the note, by whether the server offers the
#: ``run_pilot`` action for this build (floor_actions.allowed_build_actions).
_PILOT_NEXT_STEP = {
    True: "Press Run pilot checks on the Factory Floor to run the pilot\ntests on the same workspace.",
    False: "The build level this platform was built to stops at code, so\nthe Factory Floor offers no pilot checks for it.",
}


def _prototype_marker_body(actions: Sequence[str]) -> str:
    """The note's text, naming Run pilot checks only when it is offered."""
    return _PROTOTYPE_MARKER_BODY % _PILOT_NEXT_STEP["run_pilot" in actions]


def _maybe_write_prototype_marker(zf: zipfile.ZipFile, out: Path) -> None:
    """Stamp a code-cycle zip so the export cannot be mistaken for finished."""
    try:
        from app.factory.build.ledger import BuildLedger
        from app.factory.build_jobs import _ledger_path

        ledger = BuildLedger(_ledger_path(out))
        if not ledger.exists() or ledger.pilot_ready():
            return
        if not ledger.succeeded():
            return
        actions = _succeeded_build_actions(ledger)
    except Exception:  # noqa: BLE001
        return
    if _PROTOTYPE_MARKER in zf.namelist():
        return
    import time as _time

    info = zipfile.ZipInfo(_PROTOTYPE_MARKER, date_time=_time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, _prototype_marker_body(actions))


def _succeeded_build_actions(ledger: Any) -> list:
    """The actions the server offers this succeeded, not pilot-ready run, at
    the build level the run recorded (its BUILD_LEVEL note)."""
    from app.factory.build.build_level import ledger_bar
    from app.factory.floor_actions import allowed_build_actions

    level = ledger_bar(ledger.events())
    reaches_pilot = None if level is None else level.get("stop_gate") not in ("", "CODE")
    return allowed_build_actions(
        {"state": "succeeded", "pilot_ready": False}, reaches_pilot=reaches_pilot
    )


def zip_generated_product(
    out: Path,
    archive_base: Path,
    *,
    extra: Optional[Dict[str, bytes]] = None,
    ships: Optional[Callable[[Path], bool]] = None,
) -> Path:
    """Zip ``out`` to ``{archive_base}.zip``, omitting TESTER caches.

    ``shutil.make_archive`` copies the whole tree, including ``__pycache__``
    and ``.pytest_cache`` left by the factory's own pytest run. Those are
    not the product; the live winery-hospitality export shipped 146 files
    of which a large slice was bytecode.

    ``extra`` is paperwork that belongs to THIS zip and not to the tree
    (``{name in the zip: bytes}``): it is written into the zip only, and a
    file of the same name in the tree is left out. The tree is not touched.

    ``ships`` says which workspace-relative paths go in, for a build of the
    new engine (``flow_package.ships``); the old engine's marker, which reads
    its ledger, is not written then.

    Only the product's own files go in, whichever engine built it and whichever
    route asks: a link left in the tree would be packed as what it points at, a
    file of the server or of another customer.
    """
    import time as _time

    from app.factory.flow.own_files import is_its_own

    root = Path(out).resolve()
    extra = dict(extra or {})
    zip_path = Path(str(archive_base) + ".zip")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if ships is None:
            _maybe_write_prototype_marker(zf, out)
        for name in sorted(extra):
            zf.writestr(name, extra[name])
        for path in sorted(out.rglob("*")):
            rel = path.relative_to(out)
            if not (ships or is_exported)(rel) or rel.as_posix() in extra:
                continue
            if not path.is_file():
                continue
            if not is_its_own(root, rel):
                logger.warning("left out of a download, it is not the product's own file: %s", rel.as_posix())
                continue
            mtime = max(path.stat().st_mtime, _ZIP_MIN_EPOCH)
            info = zipfile.ZipInfo(rel.as_posix(), date_time=_time.localtime(mtime)[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            can_run = path.stat().st_mode & stat.S_IXUSR  # a script that can be run stays one
            info.external_attr = (stat.S_IFREG | (0o755 if can_run else 0o644)) << 16
            zf.writestr(info, path.read_bytes())
    return zip_path


def _enforce_draft_quota(account_id: Optional[str]) -> None:
    """Server-side trial boundary: blueprint drafts are metered per account.

    Drafting is a paid LLM call that retries once against a fallback model, so
    an unmetered draft endpoint is an unbounded spend path for a free account.
    """
    require_within_limit(account_id, "draft")


@router.get("/{session_id}/product")
def get_product_design(
    session_id: str,
    response: Response,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    state = _require_session(session_id, principal)
    pd = state.product_design
    yaml_text = None
    if pd.blueprint:
        try:
            yaml_text = blueprint_to_yaml(ProductBlueprint.model_validate(pd.blueprint))
        except Exception:  # noqa: BLE001
            yaml_text = None
    blueprint, plan = _session_product_inputs(state)
    live_generation = generation_with_live_build(
        pd.generation, blueprint=blueprint, plan=plan
    )
    last_error = _clear_sticky_thin_authorship_error(
        session_id, state, live_generation
    )
    # The selected build engine and its level list tell the Floor which intake
    # UI applies before any build exists: flow mode has three levels and the
    # chat is the intake (no separate brief Save).
    from app.factory.flow import levels as flow_levels
    from app.factory.flow_adapter import flow_engine_selected

    flow_selected = flow_engine_selected()
    return {
        "session_id": session_id,
        "mode": pd.mode,
        "brief": pd.brief,
        "blueprint": pd.blueprint,
        "blueprint_yaml": yaml_text,
        "plan": pd.plan,
        "intake_blueprint": pd.intake_blueprint,
        "blueprint_approved": pd.blueprint_approved,
        "brief_lint": pd.brief_lint,
        "generation": live_generation,
        "last_error": last_error,
        "brief_diag": pd.brief_diag,
        "build_engine": "flow" if flow_selected else "runner",
        "build_levels": flow_levels.level_ids() if flow_selected else None,
    }


def _provenance_from_tree(out) -> dict:
    """factory_commit / blocks_commit / writer_receipt, as the build wrote them.

    Every export shipped these as "unknown" because nothing resolved them;
    they are resolved at converge time now and land in
    docs/provenance/provenance.json. Reading them back keeps the MANIFEST and
    the provenance document from disagreeing.
    """
    import json as _json

    path = Path(out) / "docs" / "provenance" / "provenance.json"
    try:
        doc = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keys = ("factory_commit", "blocks_commit", "writer_receipt")
    return {k: str(doc.get(k) or "") for k in keys if doc.get(k)}


def _tag_certified_release(state: Any, status: Dict[str, Any]) -> Optional[tuple]:
    """``(tag, sha)`` for a certified export's release tag, or None when the
    platform has no branch of record (cerebrum-builds not armed)."""
    import os

    from app.factory.build.builds_push import builds_token
    from app.factory.build.platform_identity import platform_id_of

    pid = platform_id_of(state.product_design)
    if not pid or not builds_token(os.environ) or status.get("certified") is False:
        return None
    from app.factory.build.platform_branch import builds_remote, release_certified

    try:
        return release_certified(builds_remote(), pid)
    except Exception:  # noqa: BLE001 -- the zip still ships; the tag is retried next export
        logger.exception("release tag for %s failed", pid)
        return None


def _flow_package(generation: Dict[str, Any], principal: Principal, as_is: bool = False) -> FileResponse:
    """The finished platform of the new engine as a zip: a store-green run, or, on
    the explicit ask (``as_is``), a copy of one that ended without passing, with a note
    in the zip that says so. The export is counted once there is something to hand over."""
    from app.factory import flow_package

    out = Path(str(generation.get("output_dir") or ""))
    if not generation.get("output_dir") or not out.is_dir():
        raise HTTPException(status_code=404, detail="generated product not found on disk — build again")
    extra = {}
    try:
        try:
            name = flow_package.require_store_green(out)
        except flow_package.NotItsOwnFile:
            raise
        except flow_package.NotStoreGreen:
            if not as_is:
                raise
            name, extra["NOT-PASSED.md"] = flow_package.require_ended(out)
    except flow_package.NotStoreGreen as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except flow_package.SecretInProduct as exc:
        raise HTTPException(status_code=409, detail=f"{exc} holds a secret of the server, so no copy is given") from exc
    _enforce_export_quota(principal.account_id)
    archive = zip_generated_product(out, out.parent / f"{out.name}-{'copy' if extra else 'export'}", extra=extra, ships=flow_package.ships(out))
    return FileResponse(archive, filename=f"{name}.zip", media_type="application/zip")


@router.get("/{session_id}/product/package")
def download_product_package(
    session_id: str,
    as_is: bool = False,
    principal: Principal = Depends(require_api_key),
) -> FileResponse:
    """Export the generated platform as a zip — the factory's deliverable."""
    state = _require_session(session_id, principal)
    if (state.product_design.generation or {}).get("engine") == "flow":
        return _flow_package(state.product_design.generation, principal, as_is)
    _enforce_export_quota(principal.account_id)
    gen = state.product_design.generation
    if not gen or not gen.get("output_dir"):
        raise HTTPException(
            status_code=404,
            detail="no generated product — draft and approve a blueprint first",
        )
    out = Path(gen["output_dir"])
    if not out.is_dir():
        raise HTTPException(
            status_code=404,
            detail="generated product not found on disk — generate again",
        )

    # A runner build is a background job. Zipping mid-build would hand the
    # customer a splice of two writer passes, and zipping a FAILED build
    # would ship an artifact its own gates rejected. Only a succeeded build
    # is downloadable; the template engine has no build ledger and is
    # unaffected.
    from app.factory.build_jobs import build_status

    blueprint, plan = _session_product_inputs(state)
    status = build_status(out, blueprint=blueprint, plan=plan)
    # "Still being built" is also a stalled build the stopped-build rule
    # refuses (floor_actions.as_is_copy_offered: its runner is alive, so the
    # tree is being written whatever the ledger's silence says). The action
    # list and take_copy read the same rule, so this route serves every copy
    # they offer.
    from app.factory.floor_actions import as_is_copy_offered

    if status["state"] == "building" or (status["state"] == "stalled" and not as_is_copy_offered(status)):
        raise HTTPException(
            status_code=409,
            detail=(
                "the platform is still being built "
                f"({status.get('phases_done', 0)}/{status.get('phases_total', 5)} "
                "phases complete) — poll /product/build-status"
            ),
        )
    if as_is:
        # Any terminal state ships as-is on the explicit ask -- including a
        # "succeeded" whose certification blockers (thin authorship, red
        # acceptance, CLI-failed claims) would 409 the normal path below:
        # those ARE gate failures under the owner's rule. Only mid-build
        # stays refused in every mode.
        # Owner's order (2026-09-28): a gate-failed build IS downloadable --
        # on the explicit ask, loudly labeled, never certified. The zip goes
        # through the same is_exported() filter as every export, so the
        # in-house and client-data exclusions hold unchanged. What changes is
        # the paperwork: no MANIFEST.json and no store/acceptance claims; an
        # EXPORTED-AS-IS.md naming the gate that rejected the build instead.
        # "building" stays refused above in every mode -- a splice of two
        # writer passes has no honest as-is to ship.
        from datetime import datetime, timezone

        product_id = gen.get("product_id") or out.name
        # A stalled build was not rejected by a gate: it stopped before it
        # finished. Its paperwork says that, in the note and in the file's
        # name; every other state keeps the gate-failed wording.
        stalled = status["state"] == "stalled"
        exported = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if stalled:
            note = (
                "# EXPORTED AS-IS — THIS BUILD STOPPED BEFORE IT FINISHED\n\n"
                f"Product: {product_id}\n"
                f"Build state: {status['state']}\n"
                f"Why it stopped: {status.get('detail')}\n"
                f"Exported: {exported}\n\n"
                "This zip was exported on the owner's explicit request from a\n"
                "build that stopped before it finished, so it was not checked to\n"
                "the end. It carries NO certification and makes no store-green,\n"
                "acceptance or pilot claims. Use it as source material, not as\n"
                "a product.\n"
            )
        else:
            note = (
                "# EXPORTED AS-IS — THIS BUILD FAILED ITS GATES\n\n"
                f"Product: {product_id}\n"
                f"Build state: {status['state']}\n"
                f"Gate verdict: {status.get('detail')}\n"
                f"Exported: {exported}\n\n"
                "This zip was exported on the owner's explicit request AFTER the\n"
                "factory's gates rejected the build. It carries NO certification\n"
                "manifest and makes no store-green, acceptance or pilot claims.\n"
                "Nothing here has been verified beyond what the gate verdict above\n"
                "says. Use it as source material, not as a product.\n"
            )
        # Rule 1: a failed build is still a product. Its MANIFEST names the
        # failing gate/check/finding, k/N, the build level and certified:false.
        # A stalled build's names where and why it stopped, under "stopped",
        # and records no failed gate: none failed it.
        from app.factory.build.export_manifest import (
            MANIFEST_FILENAME,
            failed_export_manifest,
            manifest_text,
            stopped_export_manifest,
        )

        manifest = (stopped_export_manifest if stalled else failed_export_manifest)(
            status,
            product_id=str(product_id),
            platform_id=getattr(state.product_design, "platform_id", None),
        )
        # The note and the manifest are THIS zip's paperwork: they go into
        # the zip and nowhere else. The build's own tree is not written to,
        # so a build that is continued and then finishes never ships them
        # (and a certified manifest in the tree is never replaced).
        archive = zip_generated_product(
            out,
            out.parent / f"{out.name}-as-is-export",
            extra={
                "EXPORTED-AS-IS.md": note.encode("utf-8"),
                MANIFEST_FILENAME: manifest_text(manifest).encode("utf-8"),
            },
        )
        return FileResponse(
            archive,
            filename=f"cerebrumdev-{product_id}-{'STOPPED' if stalled else 'FAILED-GATES'}-as-is.zip",
            media_type="application/zip",
        )
    if status["state"] == "failed":
        raise HTTPException(
            status_code=409,
            detail=(
                "the build did not pass its gates and will not be shipped: "
                + str(status.get("detail"))
            ),
        )
    if status["state"] == "stalled":
        raise HTTPException(
            status_code=409,
            detail=(
                "the build stalled and will not be shipped as a full-pilot zip: "
                + str(status.get("detail"))
            ),
        )

    from app.factory.build.authorship import thin_store_green_export_blocker
    from app.factory.build.export_manifest import (
        ENGINE_FILE,
        ExportManifestError,
        assert_zip_eligibility,
        build_manifest,
        ci_evidence,
        verify_manifest,
        write_export_manifest,
    )
    from app.factory.build.store_acceptance import acceptance_export_blocker
    from app.factory.build.writer_prompt import PROMPT_VERSION

    # 6.3: a zip exists only after CI is green AND the artifact gate passed.
    # The template engine has no ledger (state "unknown") and its zip carries
    # the prototype marker declaring it unfinished — the gate applies to
    # runner builds, which are the ones claiming a governed product.
    # A refusal here is an answer, not a crash: it used to escape as a bare
    # HTTP 500, so the Floor's Export button failed with nothing to read.
    ci_run = ci_evidence(status)
    if status.get("state") != "unknown":
        try:
            assert_zip_eligibility(status, ci_run)
        except ExportManifestError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    engine_present = (out / ENGINE_FILE).is_file()
    # Tenancy is what the delivered platform DOES, not which kit it came from.
    # The old test looked only for the estate kit's app/steward/tenant_store.py,
    # so every other platform was labelled single_tenant_only -- including ones
    # that had just passed the gate's cross_tenant_404 check. A platform that
    # ships app/tenancy.py and passed that check partitions by tenant.
    acceptance_lines = (status.get("acceptance") or {}).get("lines") or []
    cross_tenant_passed = any(
        isinstance(line, dict)
        and line.get("name") == "cross_tenant_404"
        and line.get("status") == "PASS"
        for line in acceptance_lines
    )
    seam_present = (out / "app" / "steward" / "tenant_store.py").is_file() or (
        (out / "app" / "tenancy.py").is_file() and cross_tenant_passed
    )
    # The prompt version that BUILT this platform, read from the prompt the
    # worker persisted -- not whatever version the server runs at download time.
    built_prompt_version = PROMPT_VERSION
    try:
        import re as _re

        head = (out / "docs" / "writer_prompt.txt").read_text(encoding="utf-8")[:200]
        found = _re.match(r"<!-- ([A-Za-z0-9_.]+) -->", head)
        if found:
            built_prompt_version = found.group(1)
    except OSError:
        pass
    manifest = build_manifest(
        product_id=gen.get("product_id") or out.name,
        tenant_id=status.get("tenant_id"),
        ci_run=ci_run,
        retrieval_mode="vector_rag" if engine_present else "keyword_lexical",
        tenancy_mode=(
            "multi_tenant_partition" if seam_present else "single_tenant_only"
        ),
        embedder=("provider-configured" if engine_present else "none"),
        vector_store=("chroma_tenant_collection" if engine_present else "none"),
        engine_version="retrieval_engine.v1" if engine_present else "none",
        prompt_version=built_prompt_version,
        # A fresh build ships layer 1 (certified kernel definitions);
        # client layers 2-4 are zero until client content lands — honest
        # zeros, never invented counts.
        layer_counts={1: 1} if (out / "app" / "cerebrum_product_kernel" / "formulas").is_dir() else {},
        engine_included=engine_present,
        # Read back out of the tree the build already wrote, rather than
        # recomputed here: docs/provenance/provenance.json is what the gate
        # grades and what the buyer opens, so the MANIFEST must agree with
        # it by construction rather than by coincidence.
        provenance=_provenance_from_tree(out),
        # The level this platform was BUILT to, read from its run's ledger.
        build_level=status.get("build_level"),
        # Gates this build moved to advisory (its brief never defined them),
        # read from the build status -- shipped, never silenced.
        advisory_checks=list(status.get("advisory_checks") or []),
    )
    write_export_manifest(out, manifest)
    tree_contents = {
        p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()
    }
    problems = verify_manifest(manifest, tree_contents)
    if problems:
        raise HTTPException(status_code=500, detail="; ".join(problems))

    thin = thin_store_green_export_blocker(
        status, out, plan=plan, blueprint=blueprint
    )
    if thin:
        raise HTTPException(status_code=409, detail=thin)
    accept = acceptance_export_blocker(status, out)
    if accept:
        raise HTTPException(status_code=409, detail=accept)

    # A certification the gate later withdrew (revoked_certifications.json in
    # cerebrum-builds) is not presented as certified.
    from app.factory.build.n3_store_gate import certification_withdrawn

    withdrawn = certification_withdrawn(out)
    if withdrawn:
        # The gate's verdict now: the run is a failed platform Continue can
        # resume at the Store gate (n3_store_gate.record_certification_withdrawn).
        from app.factory.build.n3_store_gate import record_certification_withdrawn

        record_certification_withdrawn(out, withdrawn)
        raise HTTPException(status_code=409, detail=withdrawn)

    # Every gate held: this export is CERTIFIED. Tag the platform's head
    # release/<platform_id>/<n>; the manifest (and the Store registry entry)
    # point at the tag. A failed build never reaches this line.
    manifest["certified"] = True
    release = _tag_certified_release(state, status)
    if release:
        manifest["release_tag"], manifest["release_sha"] = release
    write_export_manifest(out, manifest)

    archive_base = out.parent / f"{out.name}-export"
    archive = zip_generated_product(out, archive_base)
    product_id = gen.get("product_id") or out.name
    filename = (
        f"cerebrumdev-{product_id}-code-cycle-prototype.zip"
        if status.get("state") == "succeeded" and status.get("pilot_ready") is False
        else f"cerebrumdev-{product_id}.zip"
    )
    return FileResponse(
        archive,
        filename=filename,
        media_type="application/zip",
    )


@router.get("/{session_id}/product/build-status")
def get_build_status(
    session_id: str,
    response: Response,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """Progress of the background build. Read off the build ledger.

    Cheap and quota-free on purpose: the client polls this while the agent
    writes the platform, and metering a progress read would charge the
    customer for waiting.
    """
    response.headers["Cache-Control"] = "no-store"
    from app.factory.build_jobs import build_status
    from app.factory.floor_actions import allowed_build_actions

    state = _require_session(session_id, principal)
    gen = state.product_design.generation
    if not gen or not gen.get("output_dir"):
        return {"ok": True, "build": {"state": "not_started"}, "actions": []}
    out = Path(gen["output_dir"])
    if not out.is_dir():
        build = not_found_build_status()
    else:
        blueprint, plan = _session_product_inputs(state)
        build = build_status(out, blueprint=blueprint, plan=plan)
    return {
        "ok": True,
        "product_id": gen.get("product_id"),
        "build": build,
        "actions": allowed_build_actions(
            build, reaches_pilot=_level_reaches_pilot(state.product_design)
        ),
    }


def not_found_build_status() -> Dict[str, Any]:
    """The build state for a session whose workspace is not on the server: a
    state of its own with its stop record, never "unknown" (which reads as a
    template build) and never "building"."""
    from app.factory.build import failure_record as fr
    from app.factory.floor_actions import BUILD_NOT_FOUND

    return {
        "state": BUILD_NOT_FOUND,
        "stop": {
            "kind": fr.STOP_NOT_FOUND,
            "plain": fr.NOT_FOUND_PLAIN,
            "check_plain": None,
            "restarted": False,
            "step": "",
            "step_index": None,
            "steps_total": None,
            "steps_done": 0,
            "fix_rounds": 0,
            "elapsed_s": None,
            "technical": {"code": "", "reason_chain": [], "message": "", "reference": ""},
        },
    }


def _level_reaches_pilot(product_design: Any) -> Optional[bool]:
    """Whether the session's build level runs past code; None when unset."""
    from app.factory.build.build_level import BARS, BuildLevelError, parse_build_level

    try:
        level = parse_build_level(getattr(product_design, "build_level", None))
    except BuildLevelError:
        return None
    return BARS[level].reaches_pilot


@router.get("/{session_id}/product/ledger")
def get_build_ledger(
    session_id: str,
    response: Response,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """The build's whole ledger, event by event, for its owner.

    build-status summarises the ledger; a failure is classified from the
    events themselves (ops.yml ledger-dump). Owner-scoped like every session
    read, and every string is sanitized as build-status sanitizes it: keys
    and auth headers never leave.
    """
    response.headers["Cache-Control"] = "no-store"
    from app.factory.build.ledger import BuildLedger
    from app.factory.flow.sanitize import sanitize_for_status

    state = _require_session(session_id, principal)
    gen = state.product_design.generation
    path = Path(gen["output_dir"]) / "build_ledger.jsonl" if gen and gen.get("output_dir") else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="no build ledger for this session")

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return sanitize_for_status(value)
        if isinstance(value, dict):
            return {str(k): clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        return value

    try:
        events = [clean(e.to_json()) for e in BuildLedger(path).events()]
    except Exception as exc:  # noqa: BLE001 -- a torn ledger is reported, not a 500
        raise HTTPException(status_code=409, detail=f"ledger unreadable: {type(exc).__name__}") from exc
    return {"ok": True, "session_id": session_id, "events": events}


@router.post("/{session_id}/product/coder-control")
def set_coder_control(
    session_id: str,
    body: CoderControlBody,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """Owner Pause / Stop / Resume for the live coder session.

    Writes ``docs/coder_control.json`` in the product workspace, with who
    pressed it. The running build reads it before every phase and model
    call, and the writer CLI's wait reads it every tick: Stop kills the CLI
    tree and ends the build as STOPPED_BY_OWNER. This is not a role write.
    """
    from app.factory.build.coder_session_status import write_control

    state = _require_session(session_id, principal)
    gen = state.product_design.generation
    if not gen or not gen.get("output_dir"):
        raise HTTPException(status_code=409, detail="no build workspace — start a generate first")
    out = Path(gen["output_dir"])
    if not out.is_dir():
        raise HTTPException(status_code=404, detail="generated product not found on disk")
    by = principal.account_id or principal.kind
    control = write_control(out, body.action, by=by)
    if gen.get("engine") == "flow" and body.action == "stop":
        # The flow reads its own copy of the Stop, beside the product root:
        # docs/ is the Writer's workspace, so the flow never reads a file the
        # Writer can edit. Every flow model call, and step 7's CLI wait,
        # reads it (build_receipt.stop_requested / check_stop).
        from app.factory.flow.build_receipt import request_stop

        request_stop(out, by=by, at=time.time())
    return {"ok": True, "control": control}


@router.post("/{session_id}/product/mode")
def set_product_mode(
    session_id: str, body: ModeBody, principal: Principal = Depends(require_api_key)
) -> Dict[str, Any]:
    state = _require_session(session_id, principal)
    state.product_design.mode = body.mode
    update_session(session_id, state)
    return {"ok": True, "mode": body.mode}


@router.get("/{session_id}/product/verticals")
def product_verticals(
    session_id: str, principal: Principal = Depends(require_api_key)
) -> Dict[str, Any]:
    """The Floor's vertical picker: what the Store's kits DECLARE they serve,
    and the user's current choice. The user picks one or types their own;
    the Factory never infers it."""
    from app.factory import platform_chat_flow
    from app.factory.store_kits import NO_VERTICAL, declared_verticals

    state = _require_session(session_id, principal)
    try:
        options = declared_verticals(resolve_blocks_root())
    except Exception:  # noqa: BLE001 -- no Store: the user can still type one
        options = []
    return {
        "verticals": options,
        "chosen": state.product_design.vertical,
        "default": NO_VERTICAL,
        # The country/currency the user declared (typed, never inferred).
        "country": state.product_design.country,
        "currency": state.product_design.currency,
        # The build level the user chose; None = not chosen (no default).
        "build_level": state.product_design.build_level,
        # The Floor's intake line: declared fields + any pending proposal.
        "intake": platform_chat_flow.intake_view(state),
    }


def _refuse_on_frozen_intake(state: Any, rule: Any = None) -> None:
    """409 with the typed INTAKE_FROZEN whenever the chat would refuse the
    same request: by default the Save rule (a build is running, or the
    blueprint is approved and the intake is not reopened,
    platform_chat_flow.intake_frozen); a draft passes the chat Draft's own
    rule (platform_chat_flow.draft_refused)."""
    from app.factory import platform_chat_flow

    rule = rule or platform_chat_flow.intake_frozen
    if rule(state):
        raise HTTPException(
            status_code=409,
            detail={
                "refused": platform_chat_flow.INTAKE_FROZEN,
                "message": (
                    "The blueprint is approved and its answers are frozen "
                    "with it; nothing was changed."
                ),
            },
        )


@router.post("/{session_id}/product/draft")
def draft_product(
    session_id: str, body: DraftBody, principal: Principal = Depends(require_entitled)
) -> Dict[str, Any]:
    state = _require_session(session_id, principal)
    # A draft replaces the blueprint and writes the request's industry,
    # country and currency: refused whenever the chat's Draft would be.
    from app.factory import platform_chat_flow

    _refuse_on_frozen_intake(state, platform_chat_flow.draft_refused)
    # Outside the try/except below on purpose: that handler catches bare
    # Exception and re-raises as 400, which would mask the 429.
    _enforce_draft_quota(principal.account_id)
    require_llm_rate(principal, "draft")
    try:
        # The user's vertical: this request's field, else the choice already
        # on the session. Never read out of the brief.
        if body.vertical_hint is not None:
            from app.factory.store_kits import NO_VERTICAL, chosen_vertical

            choice = chosen_vertical(body.vertical_hint)
            state.product_design.vertical = None if choice == NO_VERTICAL else choice
        # Item 2 (stage resume): reuse a cached blueprint for an unchanged
        # brief so the architect does not draft a different one each run (the
        # draft is non-deterministic) -- a stable blueprint is what makes the
        # downstream stages resumable. Gated by FACTORY_STAGE_RESUME; off by
        # default, so this path is inert until enabled after a validating
        # build. A bad or absent cache entry simply falls through to a fresh
        # draft -- the cache is an optimisation, never a hard dependency.
        from app.factory.build.blueprint_cache import (
            brief_blueprint_key,
            factory_code_version,
            load_blueprint,
            stage_resume_on,
            store_blueprint,
        )

        _resume = stage_resume_on()
        _bp_key = ""
        _bp_resumed = False
        bp = None
        if _resume:
            _bp_key = brief_blueprint_key(
                body.brief,
                vertical=state.product_design.vertical or "",
                factory_sha=factory_code_version(),
            )
            _cached = load_blueprint(_bp_key)
            if _cached is not None:
                try:
                    # The cache is shared by every session: an entry lands on
                    # this one as the part a session may carry, no more.
                    bp = ProductBlueprint.model_validate(customer_settable(_cached))
                    _bp_resumed = True
                except Exception:  # noqa: BLE001 -- a bad cache entry: re-draft
                    bp = None
        if bp is None:
            bp = draft_blueprint_from_brief(
                body.brief, vertical_hint=state.product_design.vertical
            )
            if _resume and _bp_key:
                store_blueprint(_bp_key, bp.model_dump(mode="json"))
        if body.delivery_format in ("zip", "github_repo"):
            bp.delivery_format = body.delivery_format
        from app.factory.build.customer_brief import emit_brief

        # body.brief stays the customer's words. What the runner receives is
        # customer_brief.v1: that ask, plus documents from this session's uploads.
        state.product_design.brief = emit_brief(
            body.brief, getattr(state, "source_files", None)
        )
        state.product_design.blueprint = bp.model_dump(mode="json")
        from app.factory.locale_choice import apply_locale_choice

        # The declared country/currency rides on the blueprint (never read
        # out of the brief); unset fields keep the session's earlier answer.
        apply_locale_choice(state.product_design, body.country, body.currency)
        state.product_design.plan = None
        state.product_design.blueprint_approved = False
        state.product_design.generation = None
        state.product_design.last_error = None
        state.product_design.mode = "product"
        state.config.domain = session_domain_from_blueprint(bp)
        update_session(session_id, state)
        return {
            "ok": True,
            "blueprint": state.product_design.blueprint,
            "yaml": blueprint_to_yaml(bp),
            "source": (
                "resumed" if _bp_resumed
                else ("golden" if bp.drafting_mode == "golden" else "drafted")
            ),
            # Surface the golden OFFER to the user on the response (the only
            # path they see it on), mirroring draft_from_chat. None below the
            # threshold / on no match; the base above stays the user's draft.
            "golden_suggestion": bp.golden_suggestion,
        }
    except Exception as exc:  # noqa: BLE001
        _raise_product_error(session_id, state, exc)


@router.post("/{session_id}/product/draft/accept-golden")
def accept_golden(
    session_id: str, principal: Principal = Depends(require_entitled)
) -> Dict[str, Any]:
    """Resolve the golden OFFERED on the current draft into the product.

    The draft (POST /product/draft) leaves the user's own blueprint as the base
    and only OFFERS a matching golden on ``blueprint.golden_suggestion`` (H1,
    F-4). This route resolves that PENDING offer — it is never a fresh re-match
    that could accept a golden the user was never shown:

    1. Read the stored offer off ``state.product_design.blueprint``'s
       ``golden_suggestion``. Absent/None -> 409 (nothing to accept).
    2. Resolve the golden via ``_golden_for_draft`` (the same structural match,
       keyed on the user's chosen vertical, that produced the offer). If it
       resolves to nothing, or to a golden whose ``product_id`` is not the
       pending offer's ``golden_id``, -> 409: the accept must match the offer
       that was shown, never an unoffered or different golden.
    3. Otherwise write the accepted golden as the session blueprint, reset the
       downstream stages, and set the session domain, so plan/approve/generate
       run on it.

    409 if there is no draft, or no golden was offered for it.
    """
    state = _require_session(session_id, principal)
    _refuse_on_frozen_intake(state)
    bp_dict = state.product_design.blueprint
    if not bp_dict:
        raise HTTPException(
            status_code=409, detail="no draft to accept a golden for"
        )
    try:
        # The PENDING offer, read off the stored draft — not a fresh re-match.
        offer = bp_dict.get("golden_suggestion") if isinstance(bp_dict, dict) else None
        if not offer:
            raise HTTPException(
                status_code=409,
                detail="no golden was offered for this draft (none cleared the "
                "overlap threshold)",
            )
        offered_id = offer.get("golden_id")
        draft_bp = ProductBlueprint.model_validate(bp_dict)
        accepted = _golden_for_draft(draft_bp, state.product_design.vertical)
        if accepted is None or accepted.product_id != offered_id:
            # The accept must resolve the golden that was OFFERED. A resolver
            # that now yields nothing, or a different golden than the pending
            # offer named, is not an accept of this offer — refuse rather than
            # silently swap in a golden the user never saw.
            raise HTTPException(
                status_code=409,
                detail="the golden offered on this draft is no longer the one "
                "that resolves for it — re-draft before accepting",
            )
        # A golden is a shared blueprint an operator wrote. What lands on the
        # customer's session is the part a session may carry; the golden's
        # operator-only fields stay with the golden (blueprint.SetBy).
        accepted = ProductBlueprint.model_validate(customer_settable(accepted))
        state.product_design.blueprint = accepted.model_dump(mode="json")
        state.product_design.blueprint_approved = False
        state.product_design.plan = None
        state.product_design.generation = None
        state.product_design.last_error = None
        state.config.domain = session_domain_from_blueprint(accepted)
        update_session(session_id, state)
        return {
            "ok": True,
            "blueprint": state.product_design.blueprint,
            "yaml": blueprint_to_yaml(accepted),
            "source": "golden",
        }
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        _raise_product_error(session_id, state, exc)


@router.post("/{session_id}/product/draft/decline-golden")
def decline_golden(
    session_id: str, principal: Principal = Depends(require_entitled)
) -> Dict[str, Any]:
    """Decline the golden OFFERED on the current draft.

    The user keeps their OWN draft (H1, F-4): this route returns that draft
    UNCHANGED and only CLEARS the pending offer, by setting the stored
    blueprint's ``golden_suggestion`` to None so the Floor stops showing the
    accept/decline card. plan/approve/generate then run on the user's draft.
    409 if there is no draft.
    """
    state = _require_session(session_id, principal)
    _refuse_on_frozen_intake(state)
    bp_dict = state.product_design.blueprint
    if not bp_dict:
        raise HTTPException(
            status_code=409, detail="no draft to decline a golden for"
        )
    # The user's draft stays the base; only the offer is cleared.
    if isinstance(bp_dict, dict):
        bp_dict["golden_suggestion"] = None
        state.product_design.blueprint = bp_dict
    update_session(session_id, state)
    return {
        "ok": True,
        "blueprint": state.product_design.blueprint,
        "source": "drafted",
    }


@router.post("/{session_id}/product/plan")
def plan_product(
    session_id: str, principal: Principal = Depends(require_entitled)
) -> Dict[str, Any]:
    state = _require_session(session_id, principal)
    # Planning re-syncs the intake onto the blueprint and replaces the plan
    # an approval was given on: refused on a frozen intake.
    _refuse_on_frozen_intake(state)
    if not state.product_design.blueprint:
        raise HTTPException(status_code=400, detail="draft a blueprint first")
    require_llm_rate(principal, "plan")
    # Same resolver as the chat flow (env path, then Store clone).
    blocks_root = resolve_blocks_root()
    try:
        from app.factory.locale_choice import sync_blueprint_intake

        sync_blueprint_intake(state.product_design)
        bp = ProductBlueprint.model_validate(state.product_design.blueprint)
        plan = plan_blueprint(bp, blocks_root=blocks_root)
        state.product_design.plan = plan.to_dict()
        state.product_design.last_error = None
        update_session(session_id, state)
        return {"ok": True, "plan": state.product_design.plan}
    except Exception as exc:  # noqa: BLE001
        _raise_product_error(session_id, state, exc)


@router.post("/{session_id}/product/approve")
def approve_blueprint(
    session_id: str, body: ApproveBody, principal: Principal = Depends(require_entitled)
) -> Dict[str, Any]:
    state = _require_session(session_id, principal)
    if body.blueprint is not None or not body.approve:
        # Replacing or un-approving the blueprint is a change to its frozen
        # inputs; approving an approved blueprint again changes nothing.
        _refuse_on_frozen_intake(state)
    ignored_fields: list[str] = []
    if body.blueprint is not None:
        try:
            # A blueprint in the request body comes from outside the session.
            # Only the part a customer session may carry is validated and
            # stored; a field only an operator may set is dropped here and the
            # response says which (blueprint.SetBy).
            settable = customer_settable(body.blueprint)
            bp = ProductBlueprint.model_validate(settable)
            state.product_design.blueprint = bp.model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ignored_fields = sorted(set(body.blueprint) - set(settable))
    if not state.product_design.blueprint:
        raise HTTPException(status_code=400, detail="no blueprint to approve")
    from app.factory.locale_choice import sync_blueprint_intake

    # The confirmed intake (locale, build level) is ON the blueprint before
    # it is frozen by approval -- never added afterwards.
    sync_blueprint_intake(state.product_design)
    state.product_design.blueprint_approved = bool(body.approve)
    state.config.domain = session_domain_from_blueprint(state.product_design.blueprint)
    update_session(session_id, state)
    return {
        "ok": True,
        "blueprint_approved": state.product_design.blueprint_approved,
        "ignored_fields": ignored_fields,
    }


@router.post("/{session_id}/product/ingestion/upload")
async def pilot_ingestion_upload(
    session_id: str,
    files: Optional[list[UploadFile]] = File(None),
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """The pilot user's ``+`` attach on the Factory Floor.

    Resolves the bound tenant, then reuses the SAME kernel helpers as the
    generated-product route (validate 415/413/400, store in the tenant-bound
    object store, create a genuinely-queued parse job). Returns the same shape.
    """
    state = _require_session(session_id, principal)
    tenant_id = _require_build_tenant(state, principal)
    from app.cerebrum_product_kernel.ingestion.router import ingest_uploads

    return await ingest_uploads(tenant_id, files)


@router.get("/{session_id}/product/ingestion/upload/{job_id}")
def pilot_ingestion_status(
    session_id: str,
    job_id: str,
    response: Response,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """Real parse-job status for a pilot upload (no-store, like build-status)."""
    response.headers["Cache-Control"] = "no-store"
    state = _require_session(session_id, principal)
    tenant_id = _require_build_tenant(state, principal)
    from app.cerebrum_product_kernel.ingestion.router import job_status_payload

    return job_status_payload(tenant_id, job_id)


@router.post("/{session_id}/product/ingestion/answer")
def pilot_ingestion_answer(
    session_id: str,
    body: AnswerRequest,
    principal: Principal = Depends(require_api_key),
) -> Dict[str, Any]:
    """The pilot user's product question on the Factory Floor.

    Resolves the bound tenant, then reuses the SAME kernel helper as the
    generated-product route (``answer_question`` -> ``answer_query``): a
    kernel-covered question returns the kernel's COMPUTED number, an
    out-of-kernel one a labelled, cited improvisation, and no retrieval backend
    a surfaced 503. This is the Floor caller for ``answer_query``.
    """
    state = _require_session(session_id, principal)
    tenant_id = _require_build_tenant(state, principal)
    from app.cerebrum_product_kernel.ingestion.router import answer_question

    return answer_question(tenant_id, body)


@router.post("/{session_id}/product/pilot")
def run_pilot_cycle(
    session_id: str,
    principal: Principal = Depends(require_entitled),
) -> Dict[str, Any]:
    """Reopen TESTER/STORE on the existing workspace for Store-green.

    Same session, hash, and output dir. Does not approve a new blueprint.
    """
    from app.factory.platform_chat_flow import resume_pilot_cycle

    state = _require_session(session_id, principal)
    _require_build_tenant(state, principal)
    _refuse_without_build_level(state)
    require_remaining(principal.account_id, "generation")
    require_llm_rate(principal, "generate")
    if not state.product_design.blueprint:
        raise HTTPException(status_code=400, detail="no blueprint")
    try:
        result = resume_pilot_cycle(state, triggered_by="product_pilot")
        if not result.get("already_running") and not result.get("already_complete"):
            _consume_generation_on_start(principal.account_id)
        update_session(session_id, state)
        return {
            "ok": True,
            "cycle": "pilot",
            "generation": state.product_design.generation,
            "summary": result.get("summary"),
            "already_complete": result.get("already_complete"),
            "already_running": result.get("already_running"),
            "pilot_ready": result.get("pilot_ready"),
            "resumed": result.get("resumed"),
        }
    except Exception as exc:  # noqa: BLE001
        _raise_product_error(session_id, state, exc)



def _run_n3_reseed(
    session_id: str,
    state,
    *,
    builds_sha: str,
    builds_branch: str,
    cli_authored_ids: list[str],
    builds_owner: Optional[str] = None,
    builds_repo: Optional[str] = None,
    output_dir: Optional[str] = None,
    principal: Principal,
    tenant_identity: Optional[str] = None,
) -> Dict[str, Any]:
    """Stamp HANDOFF then ingest store-gate. Never calls generate_product.

    ``tenant_identity`` is the bound tenant the route guard resolved (the
    session owner). It is forwarded into the HANDOFF ledger stamp so the n3
    ingest records whose tenant this reseed isolates under — the same identity
    a generate/pilot build binds, even though n3-reseed binds no per-tenant
    store of its own.
    """
    from app.factory.build.n3_store_gate import HandoffReseedError
    from app.factory.platform_chat_flow import has_running_build, reseed_and_ingest_n3

    if has_running_build(state):
        raise HTTPException(
            status_code=409,
            detail="a build is already in progress — poll /product/build-status",
        )
    if not state.product_design.blueprint:
        raise HTTPException(status_code=400, detail="no blueprint")
    if not state.product_design.blueprint_approved:
        raise HTTPException(
            status_code=400, detail="approve blueprint before n3_reseed"
        )
    if output_dir:
        from app.factory.locale_choice import sync_blueprint_intake

        sync_blueprint_intake(state.product_design)
        bp = ProductBlueprint.model_validate(state.product_design.blueprint)
        out = safe_output_dir(output_dir, bp.product_id)
        gen = dict(state.product_design.generation or {})
        gen["output_dir"] = str(out)
        gen.setdefault("product_id", bp.product_id)
        gen.setdefault("engine", "runner")
        state.product_design.generation = gen
    try:
        from app.factory import repo_coords

        result = reseed_and_ingest_n3(
            state,
            builds_sha=builds_sha,
            builds_branch=builds_branch,
            cli_authored_ids=cli_authored_ids,
            builds_owner=builds_owner or repo_coords.builds_owner(),
            builds_repo=builds_repo or repo_coords.builds_name(),
            triggered_by="product_n3_reseed",
            tenant_identity=tenant_identity,
        )
    except HandoffReseedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.product_design.last_error = None
    if not result.get("ok"):
        state.product_design.last_error = result.get("summary")
    update_session(session_id, state)
    return {
        "ok": bool(result.get("ok")),
        "n3_reseed": True,
        "n3_ingest": True,
        "summary": result.get("summary"),
        "reseed": result.get("reseed"),
        "n3": result.get("n3"),
        "generation": state.product_design.generation,
        "build": result.get("build"),
    }



@router.post("/{session_id}/product/n3-reseed")
def n3_reseed_product(
    session_id: str,
    body: N3ReseedBody,
    principal: Principal = Depends(require_entitled),
) -> Dict[str, Any]:
    """Safe HANDOFF reseed + store-gate ingest. Does not launch WRITER/BA."""
    state = _require_session(session_id, principal)
    # Capture the guard's bound tenant (the session owner) and thread it into
    # the HANDOFF ledger stamp, the same as the /generate n3_reseed caller.
    bound_tenant = _require_build_tenant(state, principal)
    try:
        return _run_n3_reseed(
            session_id,
            state,
            builds_sha=body.builds_sha,
            builds_branch=body.builds_branch,
            cli_authored_ids=list(body.cli_authored_ids),
            builds_owner=body.builds_owner,
            builds_repo=body.builds_repo,
            output_dir=body.output_dir,
            principal=principal,
            tenant_identity=bound_tenant,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_product_error(session_id, state, exc)


@router.post("/{session_id}/product/generate")
def generate_approved_product(
    session_id: str,
    background_tasks: BackgroundTasks,
    body: Optional[GenerateBody] = None,
    principal: Principal = Depends(require_entitled),
) -> Dict[str, Any]:
    state = _require_session(session_id, principal)
    # The guard returns the bound tenant: the session owner for a user, or the
    # explicit DEV_LOCAL_TENANT for a dev principal. Use it for BOTH the build's
    # tenant identity and its quota account, so quota_account_id is never None
    # at build start and the worker's owner==identity check is live for dev
    # builds too (ORDERS_0630Z #1(b)).
    bound_tenant = _require_build_tenant(state, principal)
    body = body or GenerateBody()
    if body.n3_reseed:
        if not body.builds_sha or not body.builds_branch or not body.cli_authored_ids:
            raise HTTPException(
                status_code=400,
                detail=(
                    "n3_reseed requires builds_sha, builds_branch, "
                    "and cli_authored_ids"
                ),
            )
        try:
            return _run_n3_reseed(
                session_id,
                state,
                builds_sha=body.builds_sha,
                builds_branch=body.builds_branch,
                cli_authored_ids=list(body.cli_authored_ids),
                builds_owner=body.builds_owner,
                builds_repo=body.builds_repo,
                output_dir=body.output_dir,
                principal=principal,
                tenant_identity=bound_tenant,
            )
        except Exception as exc:  # noqa: BLE001
            _raise_product_error(session_id, state, exc)
    require_remaining(principal.account_id, "generation")
    require_llm_rate(principal, "generate")
    if not state.product_design.blueprint_approved:
        raise HTTPException(status_code=400, detail="approve blueprint before generate")
    if not state.product_design.blueprint:
        raise HTTPException(status_code=400, detail="no blueprint")

    # ---- door switch: engine=flow routes this old door to the flow build ----
    from app.factory.flow_adapter import FlowBuildInFlight, chat_brief_from_blueprint, flow_engine_selected

    if flow_engine_selected():
        from .flow_build import _run_flow_build, start_flow_core

        store_root = resolve_blocks_root()
        if store_root is None:
            raise HTTPException(
                status_code=503,
                detail="the Store root is unavailable; the flow build cannot start",
            )
        bp = ProductBlueprint.model_validate(state.product_design.blueprint)
        brief_payload = chat_brief_from_blueprint(bp, str(state.product_design.brief or ""))
        try:
            brief_value, workspace, build_id, level = start_flow_core(
                session_id, state, brief_payload, store_root
            )
        except FlowBuildInFlight as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        background_tasks.add_task(
            _run_flow_build, brief_value, workspace, store_root, session_id, state
        )
        return {
            "ok": True,
            "status": "queued",
            "build_id": build_id,
            "level": level,
            "status_url": f"/v1/sessions/{session_id}/product/flow-status",
        }

    from app.factory.platform_chat_flow import has_running_build

    if has_running_build(state):
        raise HTTPException(
            status_code=409,
            detail="a build is already in progress — poll /product/build-status",
        )
    _refuse_without_build_level(state)
    # Same resolver as the chat flow (env path, then Store clone).
    blocks_root = resolve_blocks_root()
    try:
        from app.factory.locale_choice import sync_blueprint_intake

        sync_blueprint_intake(state.product_design)
        bp = ProductBlueprint.model_validate(state.product_design.blueprint)
        from app.factory.platform_chat_flow import _compile_and_lint_approved

        gated = _compile_and_lint_approved(state, bp)
        if not gated["lint"].ok:
            raise HTTPException(
                status_code=400,
                detail="BRIEF_LINT_REJECTED — session never opens: "
                + "; ".join(gated["lint"].errors),
            )
        if not state.product_design.plan:
            state.product_design.plan = plan_blueprint(bp, blocks_root=blocks_root).to_dict()
        # A caller-supplied output_dir is a recursive-delete target inside the
        # generator, so it must stay inside factory_outputs/. None keeps the
        # per-session default.
        # One platform = one workspace of record: a re-run resumes the
        # session's existing workspace, never a sibling (Start over is the
        # only fresh door, and it is a typed Floor action).
        prior = (state.product_design.generation or {}).get("output_dir")
        if body.output_dir:
            out = safe_output_dir(body.output_dir, bp.product_id)
        elif prior and Path(prior).is_dir():
            out = Path(prior)
        else:
            # Item 2 (cross-session resume): a fresh session with the SAME
            # inputs reuses the prior build's workspace so reattach_point
            # resumes from the last green stage instead of rebuilding from
            # intake. The reuse is a POINTER only -- reattach_point (workspace
            # intact, phases passed) and the ledger's assert_resumable (its
            # inputs_hash must match the re-run's) still guard it, so a stale
            # or mismatched candidate falls back to the fresh per-session
            # workspace. Gated by FACTORY_STAGE_RESUME (default on; set off to
            # disable). Start over is a separate typed Floor action and never
            # reaches here.
            out = _session_output(session_id, bp.product_id)
            from app.factory.build.blueprint_cache import (
                factory_code_version,
                stage_resume_on,
            )

            if stage_resume_on():
                try:
                    from app.factory.blocks_lock import resolve_lock
                    from app.factory.build.resume_index import (
                        lookup_resume,
                        record_resume,
                    )
                    from app.factory.build.runner import full_input_hash
                    from app.factory.build_jobs import reattach_point

                    _fih = full_input_hash(
                        bp,
                        brief=str(state.product_design.brief or ""),
                        factory_git_sha=factory_code_version(),
                        blocks_lock=resolve_lock(blocks_root=blocks_root),
                    )
                    _cand = lookup_resume(_fih)
                    if _cand is not None and reattach_point(_cand)[0] is not None:
                        out = _cand
                    record_resume(_fih, out)
                except Exception:  # noqa: BLE001 -- resume is best-effort
                    out = _session_output(session_id, bp.product_id)
        from app.factory.build.platform_identity import ensure_platform_id

        result = generate_product(
            bp,
            out,
            blocks_root=blocks_root,
            cycle=body.cycle,
            quota_account_id=bound_tenant,
            # Bind the per-tenant store from the guard's resolved tenant
            # (server-controlled), never a caller-supplied value. It is the
            # session owner for a user and DEV_LOCAL_TENANT for a dev principal,
            # so the worker's owner==identity check is live for every build.
            tenant_identity=bound_tenant,
            brief=str(state.product_design.brief or "").strip(),
            platform_id=ensure_platform_id(state.product_design),
        )
        if result.get("already_running"):
            raise HTTPException(
                status_code=409,
                detail="a build is already in progress — poll /product/build-status",
            )
        _consume_generation_on_start(principal.account_id)
        state.product_design.generation = {
            "output_dir": result["output_dir"],
            "inputs_hash": result["inputs_hash"],
            "product_id": result["product_id"],
            "canonical_output": result.get("canonical_output"),
            # Without these the client cannot tell a finished template
            # product from a runner build that has only just started, and
            # would go straight to a 409 on download.
            "engine": result.get("engine"),
            "build": result.get("build"),
        }
        state.product_design.last_error = None
        update_session(session_id, state)
        return {
            "ok": True,
            "blueprint": state.product_design.blueprint,
            "plan": state.product_design.plan,
            "generation": state.product_design.generation,
        }
    except Exception as exc:  # noqa: BLE001
        _raise_product_error(session_id, state, exc)

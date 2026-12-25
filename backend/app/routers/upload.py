"""Session file upload.

Every file used to be read whole into memory (``await file.read()``) from an
unbounded ``List[UploadFile]``, with no size cap, no count cap and no type
check. One request could therefore pin an arbitrary amount of RAM and fill the
disk with arbitrary content.

Three caps now apply, all env-overridable:

* ``MAX_UPLOAD_FILES``       how many files one request may carry (default 20)
* ``MAX_UPLOAD_FILE_BYTES``  per-file ceiling                     (default 20 MiB)
* ``ALLOWED_UPLOAD_EXTENSIONS`` extension allowlist, cross-checked against the
  declared content type

Honest scope note: Starlette parses and spools the whole multipart body before
this handler runs, so reading in chunks bounds *memory*, not receipt. The only
control that rejects before receipt is ``core.request_limits`` at the ASGI
layer. Both are needed.
"""

import os
import uuid
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, Depends, UploadFile, File, HTTPException

from ..models.session import SessionState
from ..core.session_guard import require_owned_session
from ..core.session_store import update_session
from ..core.upload_processor import process_upload
from ..core.background import start_task, get_task_status
from ..core.billing import assert_upload_entitled, is_principal_entitled
from ..core.auth import Principal, require_api_key

router = APIRouter()

STORAGE_PATH = os.getenv("STORAGE_PATH", "./storage")

MAX_UPLOAD_FILES_ENV = "MAX_UPLOAD_FILES"
MAX_UPLOAD_FILES_DEFAULT = 20
MAX_UPLOAD_FILE_BYTES_ENV = "MAX_UPLOAD_FILE_BYTES"
MAX_UPLOAD_FILE_BYTES_DEFAULT = 20 * 1024 * 1024  # 20 MiB
ALLOWED_EXTENSIONS_ENV = "ALLOWED_UPLOAD_EXTENSIONS"

# PDF / DOCX / XLSX (owner Oct 4 / Oct 28) and Markdown (owner Dec 26): every
# listed format is consumable by core.upload_processor; photos,
# .doc/.txt/.csv/.json and everything else are refused 415 (a format on the
# allowlist must be ingestible, and only these are).
DEFAULT_ALLOWED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".xlsx",
    ".md",
}

# Declared content types that may legitimately accompany each extension.
# OOXML (.docx/.xlsx) arrives as a zip, so the mapping is deliberately loose;
# the extension allowlist is the primary control and this only catches an
# obvious mismatch (an .exe renamed and declared as such).
_EXT_CONTENT_TYPES = {
    ".md": ("text/",),
    ".pdf": ("application/pdf", "application/octet-stream"),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/zip",
        "application/octet-stream",
    ),
    ".xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/zip",
        "application/vnd.ms-excel",
        "application/octet-stream",
    ),
}

_CHUNK_BYTES = 1024 * 1024


def _positive_int_env(name: str, default: int) -> int:
    """Read caps per request, never at import (tests and late .env loads)."""
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def max_upload_files() -> int:
    return _positive_int_env(MAX_UPLOAD_FILES_ENV, MAX_UPLOAD_FILES_DEFAULT)


def max_upload_file_bytes() -> int:
    return _positive_int_env(MAX_UPLOAD_FILE_BYTES_ENV, MAX_UPLOAD_FILE_BYTES_DEFAULT)


def allowed_extensions() -> set:
    raw = os.getenv(ALLOWED_EXTENSIONS_ENV, "").strip()
    if not raw:
        return set(DEFAULT_ALLOWED_EXTENSIONS)
    parsed = {
        ("." + item.strip().lstrip(".").lower())
        for item in raw.split(",")
        if item.strip().strip(".")
    }
    return parsed or set(DEFAULT_ALLOWED_EXTENSIONS)


def _session_files_dir(session_id: str) -> Path:
    path = Path(STORAGE_PATH) / "sessions" / session_id / "files"
    path.mkdir(parents=True, exist_ok=True)
    return path


_UNINFORMATIVE_CONTENT_TYPES = {"application/octet-stream", "binary/octet-stream"}


def _content_type_matches(declared: Optional[str], ext: str) -> bool:
    if not declared:
        return True  # nothing declared: the extension allowlist stands alone
    value = declared.split(";", 1)[0].strip().lower()
    if value in _UNINFORMATIVE_CONTENT_TYPES:
        # curl -F and browsers on hosts with no MIME mapping send this for
        # .md/.csv/.json and plenty of images. It carries no information, so
        # treat it as absent rather than as a mismatch; the extension
        # allowlist (checked first) is the real control.
        return True
    permitted = _EXT_CONTENT_TYPES.get(ext)
    if not permitted:
        return True
    return any(value.startswith(prefix) for prefix in permitted)


def _discard(paths: List[str]) -> None:
    """Remove everything written for a request that is being rejected.

    ``start_task`` never fires on the rejection path, so anything already
    written would otherwise sit in session storage forever.
    """
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


def _fail(
    session_id: str,
    state: SessionState,
    saved_paths: List[str],
    status_code: int,
    detail: str,
) -> HTTPException:
    _discard(saved_paths)
    state.upload.status = "failed"
    state.upload.message = detail
    update_session(session_id, state)
    return HTTPException(status_code=status_code, detail=detail)


@router.post("/{session_id}/upload")
async def upload_files(
    files: List[UploadFile] = File(...),
    state: SessionState = Depends(require_owned_session),
    _principal: Principal = Depends(assert_upload_entitled),
):
    session_id = state.session_id

    if state.upload.status == "processing":
        # "processing" in the persisted state is only a real conflict while a
        # live background task is actually running it. If the worker died
        # mid-parse (crash, OOM, deploy rollout killing in-flight tasks) the
        # terminal write never happened and the marker is an ORPHAN -- and the
        # task registry (in-memory, reset with the process) no longer shows a
        # running task. A stale marker must never wedge the session behind a
        # permanent 409: record the interruption and let this request proceed
        # as a fresh upload.
        if get_task_status(session_id).get("status") == "running":
            raise HTTPException(status_code=409, detail="Upload already in progress")
        state.upload.status = "failed"
        state.upload.message = (
            "A previous upload was interrupted before it finished; starting over."
        )
        update_session(session_id, state)

    file_cap = max_upload_files()
    size_cap = max_upload_file_bytes()
    allowed = allowed_extensions()

    if not files:
        raise HTTPException(status_code=400, detail="No files provided")
    if len(files) > file_cap:
        raise HTTPException(
            status_code=400,
            detail=f"Too many files: {len(files)} (max {file_cap} per request)",
        )

    target_dir = _session_files_dir(session_id)
    saved_paths: List[str] = []
    original_names: List[str] = []

    state.upload.status = "pending"
    state.upload.progress = 0.0
    state.upload.failed_files = []
    state.upload.message = "Uploading files..."
    update_session(session_id, state)

    for file in files:
        safe_name = Path(file.filename or "unknown").name
        ext = Path(safe_name).suffix.lower()
        if ext not in allowed:
            raise _fail(
                session_id,
                state,
                saved_paths,
                415,
                f"File type '{ext or safe_name}' is not accepted",
            )
        if not _content_type_matches(file.content_type, ext):
            raise _fail(
                session_id,
                state,
                saved_paths,
                415,
                f"Content type '{file.content_type}' does not match '{ext}'",
            )

        dest = target_dir / f"{uuid.uuid4().hex}_{safe_name}"
        written = 0
        oversized = False
        # Incremental copy: one chunk in memory at a time, and the write stops
        # the moment the cap is crossed rather than after buffering the file.
        with open(dest, "wb") as out:
            while True:
                chunk = await file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > size_cap:
                    oversized = True
                    break
                out.write(chunk)
        if oversized:
            try:
                os.remove(dest)
            except OSError:
                pass
            raise _fail(
                session_id,
                state,
                saved_paths,
                413,
                f"File '{safe_name}' exceeds the {size_cap} byte per-file limit",
            )
        saved_paths.append(str(dest))
        original_names.append(safe_name)

    # session_id doubles as job_id for simplicity
    start_task(session_id, process_upload(session_id, saved_paths, original_names))

    return {"job_id": session_id, "files_received": len(saved_paths)}


@router.get("/{session_id}/upload/status")
async def upload_status(state: SessionState = Depends(require_owned_session)):
    return state.upload


@router.get("/{session_id}/upload/result")
async def upload_result(state: SessionState = Depends(require_owned_session)):
    if state.upload.status not in ("completed", "completed_with_warnings", "failed"):
        raise HTTPException(status_code=400, detail="Upload not finished")
    return {
        "status": state.upload.status,
        "indexed_collection": state.upload.indexed_collection,
        "total_chunks": state.upload.total_chunks,
        "failed_files": state.upload.failed_files,
        "message": state.upload.message,
    }


@router.get("/{session_id}/upload/allowed")
async def upload_allowed(
    state: SessionState = Depends(require_owned_session),
    principal: Principal = Depends(require_api_key),
):
    """The accept-set + caps the Floor "+" derives its file picker from, so the
    frontend never hardwires the format list (F-10b): it mirrors the same
    ``allowed_extensions()`` the POST route enforces, so the picker and the 415
    can never drift apart.

    Upload is a PAID action: a free/expired principal gets ``entitled: false``
    with empty caps (so the UI hides the "+" and shows the upgrade message),
    and the POST route independently refuses the same account with 402.
    """
    entitled = is_principal_entitled(principal)
    if not entitled:
        return {
            "extensions": [],
            "accept": "",
            "max_files": 0,
            "max_file_bytes": 0,
            "entitled": False,
        }
    exts = sorted(allowed_extensions())
    return {
        "extensions": exts,
        "accept": ",".join(exts),
        "max_files": max_upload_files(),
        "max_file_bytes": max_upload_file_bytes(),
        "entitled": True,
    }

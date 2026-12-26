"""Resolve Factory repo root across local and Docker layouts.

Local checkout::
  <repo>/backend/app/factory/*.py  → root = <repo>

Docker image (Dockerfile copies ``backend/app`` → ``/app/app``)::
  /app/app/factory/*.py            → root = /app
  with ``blueprints/`` copied to ``/app/blueprints``.
  S0 inventory also plants ``/app/backend/app`` → ``/app/app`` and
  ``/app/.github/workflows/ci.yml`` so repo-relative FACTORY_SOURCE_PATHS exist.
"""

from __future__ import annotations

import os
import re
from pathlib import Path


def factory_repo_root(anchor: Path | None = None) -> Path:
    """Return the directory that contains ``blueprints/`` (and factory_outputs)."""
    here = (anchor or Path(__file__)).resolve()
    for root in (here.parents[3], here.parents[2], Path("/app"), Path.cwd()):
        if (root / "blueprints").is_dir():
            return root
    # Prefer local-dev layout when blueprints are absent (tests may monkeypatch)
    return here.parents[3]


class UnsafeOutputDir(ValueError):
    """A requested generation target resolves outside the outputs root."""


def factory_outputs_root() -> Path:
    """The only directory tree generation is allowed to create or destroy.

    Resolution order:

    1. ``FACTORY_OUTPUTS_ROOT`` — explicit operator override.
    2. ``$STORAGE_PATH/factory_outputs`` — production. The repo root lives on
       the ephemeral container filesystem; only ``STORAGE_PATH`` is a mounted
       persistent disk. Generated platforms are the product's deliverable, so
       they must survive a deploy — before this, every generation was wiped by
       the next release and the download endpoint answered 404
       ("generate again"), burning the customer's metered quota.
    3. ``<repo>/factory_outputs`` — local checkouts and tests, unchanged.

    Production entrypoint also symlinks ``/app/factory_outputs`` →
    ``$STORAGE_PATH/factory_outputs`` so session-baked absolute paths under
    the legacy location remain on the Render disk across deploys.
    """
    explicit = os.getenv("FACTORY_OUTPUTS_ROOT", "").strip()
    if explicit:
        return Path(explicit)
    storage = os.getenv("STORAGE_PATH", "").strip()
    if storage:
        return Path(storage) / "factory_outputs"
    # Docker layout without env (should not happen on Render): prefer the
    # conventional mount so a missing STORAGE_PATH cannot silently write to
    # ephemeral /app/factory_outputs.
    if Path("/app/storage").is_dir() and (Path("/app/blueprints").is_dir() or Path("/app/app").is_dir()):
        return Path("/app/storage/factory_outputs")
    return factory_repo_root() / "factory_outputs"


def is_within_outputs_root(candidate: Path | str) -> bool:
    """Whether ``candidate`` resolves inside :func:`factory_outputs_root`."""
    root = factory_outputs_root().resolve()
    try:
        resolved = Path(candidate).resolve()
    except (OSError, RuntimeError):
        return False
    return resolved == root or root in resolved.parents


def is_safe_to_clean(candidate: Path | str) -> bool:
    """Whether ``candidate`` may be recursively deleted by the generator.

    Deliberately wider than :func:`is_within_outputs_root`. ``ProductGenerator``
    is a library: the CLI and the test suite legitimately generate into
    temporary directories, and confining it to ``factory_outputs/`` would break
    them. What it must never do is delete somewhere real -- ``/app``,
    ``/app/storage``, a home directory, ``/``.

    No request names a folder (:func:`session_output_dir`). This is the second
    line, sized so that it refuses catastrophe without dictating where trusted
    callers may work.
    """
    import tempfile

    if is_within_outputs_root(candidate):
        return True
    try:
        resolved = Path(candidate).resolve()
    except (OSError, RuntimeError):
        return False
    if resolved == Path(resolved.anchor):  # a filesystem root
        return False
    tmp_root = Path(tempfile.gettempdir()).resolve()
    return tmp_root in resolved.parents


#: One plain directory name: letters, digits, ``.``, ``_`` and ``-``, starting
#: and ending with a letter or digit. No separator, no leading dot, no ``..``.
_ONE_PLAIN_SEGMENT = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


#: A folder under a session: one segment, any blueprint product_id (which may end in - or _).
_ONE_FOLDER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def session_outputs_dir(session_id: str) -> Path:
    """The one folder everything built for this session lives in."""
    if not _ONE_FOLDER_NAME.fullmatch(str(session_id or "")):
        raise UnsafeOutputDir(f"a session's folder needs one plain name; refusing {session_id!r}")
    return factory_outputs_root() / "sessions" / session_id


def session_output_dir(session_id: str, product_id: str) -> Path:
    """Where this session's build of ``product_id`` is written. The server decides it:
    no request names a folder, because the outputs root is shared by every customer
    and the generator empties its target before it writes."""
    if not _ONE_FOLDER_NAME.fullmatch(str(product_id or "")):
        raise UnsafeOutputDir(f"a build's folder needs one plain name; refusing {product_id!r}")
    return session_outputs_dir(session_id) / product_id


def is_sessions_own_output(candidate: Path | str, session_id: str) -> bool:
    """Whether ``candidate``, with every link followed, lies inside this session's folder."""
    try:
        return session_outputs_dir(session_id).resolve() in Path(candidate).resolve().parents
    except (OSError, RuntimeError, UnsafeOutputDir):
        return False


def canonical_copy_dir(name: str) -> Path:
    """Where the canonical copy called ``name`` lives, or a refusal.

    A canonical copy is ONE directory directly under the outputs root, and the
    writer deletes and replaces it (``build_jobs.clone_canonical``). So the
    name is checked twice before anything is created or removed: it must be a
    single plain segment, and the path it RESOLVES to must still be a direct
    child of the root -- which is what stops a link standing in for a
    directory somewhere else. Whether the directory is the caller's to replace
    is the writer's own check, not this one.
    """
    if not _ONE_PLAIN_SEGMENT.fullmatch(str(name or "")):
        raise UnsafeOutputDir(
            f"a canonical copy needs one plain directory name; refusing {name!r}"
        )
    root = factory_outputs_root().resolve()
    resolved = (root / name).resolve()
    if resolved.parent != root:
        raise UnsafeOutputDir(
            f"a canonical copy must sit directly under {root}; {name!r} resolves to {resolved}"
        )
    return resolved


class UnsafeProductRoot(ValueError):
    """A workbench product_root resolved outside factory_outputs/."""


def safe_workbench_product_root(candidate: Path | str) -> Path:
    """Resolve a workbench workspace, refusing anything outside factory_outputs/.

    Workbench is default-off;
    when the flag is on, a caller-supplied path must still stay inside the
    outputs tree.
    """
    if candidate is None or str(candidate).strip() == "":
        raise UnsafeProductRoot("product_root is required")
    resolved = Path(candidate).resolve()
    if not is_within_outputs_root(resolved):
        raise UnsafeProductRoot(
            f"product_root must resolve inside {factory_outputs_root()}; "
            f"refusing {candidate!r}"
        )
    return resolved


def cleanup_stale_session_outputs(*, max_age_days: int | None = None) -> dict:
    """Delete old ``factory_outputs/sessions/*`` trees.

    Hook for the in-process backup scheduler. Does not resize disks.
    ``FACTORY_OUTPUTS_MAX_AGE_DAYS`` (default 14) is the retention.
    """
    import shutil
    import time

    if max_age_days is None:
        raw = os.getenv("FACTORY_OUTPUTS_MAX_AGE_DAYS", "14").strip()
        try:
            max_age_days = max(1, int(raw))
        except ValueError:
            max_age_days = 14
    root = factory_outputs_root() / "sessions"
    removed = 0
    bytes_freed = 0
    cutoff = time.time() - (max_age_days * 86400)
    if not root.is_dir():
        return {
            "ok": True,
            "removed": 0,
            "bytes_freed": 0,
            "max_age_days": max_age_days,
        }
    for session_dir in list(root.iterdir()):
        if not session_dir.is_dir():
            continue
        try:
            mtime = session_dir.stat().st_mtime
        except OSError:
            continue
        if mtime > cutoff:
            continue
        if not is_safe_to_clean(session_dir):
            continue
        try:
            size = sum(p.stat().st_size for p in session_dir.rglob("*") if p.is_file())
            shutil.rmtree(session_dir)
            removed += 1
            bytes_freed += size
        except OSError:
            continue
    return {
        "ok": True,
        "removed": removed,
        "bytes_freed": bytes_freed,
        "max_age_days": max_age_days,
    }

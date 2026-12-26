"""Shared pytest fixtures for CerebrumDev.ai backend tests."""

from __future__ import annotations

import contextlib
import os
import sys
from unittest import mock

from tests.factory.coder_stub_bodies import invoking_handler_body

# The suite runs without credentials, so it needs the anonymous dev principal.
# That is no longer the default -- it must be asked for -- and app.main runs
# verify_production_auth() at import, so this has to be set BEFORE the import
# below or collection fails.
os.environ.setdefault("ALLOW_ANONYMOUS_DEV", "1")

# Repo coordinates have no defaults in product code (they fail closed); the
# suite supplies fixture values so build/store code paths resolve.
os.environ.setdefault("FACTORY_STORE_REPO", "example-org/blocks")
os.environ.setdefault("FACTORY_BUILDS_REPO", "example-org/builds")
os.environ.setdefault("FACTORY_SELF_REPO", "example-org/factory")

# TestClient fires startup events; without this every test app would arm the
# nightly backup scheduler and take a bootstrap snapshot into ./storage.
# Scheduler tests opt back in explicitly with monkeypatch.
os.environ.setdefault("BACKUP_SCHEDULE_ENABLED", "0")
os.environ.pop("SMOKE_GATE_TOKEN", None)


def _pinned_store_beside_the_repo():
    """A Store checkout next to this repo at exactly the ``store.pin`` commit.

    CI checks the pinned Store out and sets CEREBRUM_BLOCKS_ROOT; a developer
    runner usually has it cloned alongside instead. Only a checkout whose HEAD
    is the pin counts -- a Store at another commit would test something else.
    """
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    try:
        pin = (repo / "store.pin").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    for sibling in sorted(repo.parent.iterdir()):
        if sibling == repo or not (sibling / "block_registry").is_dir():
            continue
        try:
            head = subprocess.run(
                ["git", "-C", str(sibling), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=10, check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if pin and head == pin:
            return str(sibling)
    return None


if not os.environ.get("CEREBRUM_BLOCKS_ROOT"):
    _store = _pinned_store_beside_the_repo()
    if _store:
        os.environ["CEREBRUM_BLOCKS_ROOT"] = _store

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


#: Env vars that arm the coder's cross-provider fallback leg. OPENROUTER_API_KEY
#: is a normal thing to have exported in a dev shell, and it adds a REAL second
#: fallback leg to every coder failure path. Without this fixture, assertions
#: like "exactly two model legs were tried" pass or fail depending on whose
#: machine runs them. Tests that want the leg set these themselves.
_FALLBACK_LEG_ENV = (
    "OPENROUTER_API_KEY",
    "OPENROUTER_MODEL",
    "OPENROUTER_BASE_URL",
    "FACTORY_LLM_FALLBACK_API_KEY",
    "FACTORY_LLM_FALLBACK_MODEL",
    "FACTORY_LLM_FALLBACK_PROVIDER",
    "FACTORY_LLM_FALLBACK_ALLOW_PAID",
    # DeepSeek is the default FACTORY_CODE_CLI when DEEPSEEK_API_KEY is set.
    # Isolate so a laptop / Cloud .env cannot flip code_cli_command() to claude.
    "DEEPSEEK_API_KEY",
    "FACTORY_CODE_PROVIDER",
    "ANTHROPIC_AUTH_TOKEN",
)


@pytest.fixture(autouse=True)
def _no_ambient_fallback_leg(monkeypatch):
    """Keep the cross-provider fallback leg out of tests unless asked for."""
    for var in _FALLBACK_LEG_ENV:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _no_kept_ready_answer():
    """/ready keeps its answer for some seconds; a test sees the probes it set up itself."""
    main = sys.modules.get("app.main")
    if main is not None:
        main._ready_kept = main._ready_asked = None


@pytest.fixture(autouse=True, scope="session")
def _grader_off_by_default():
    """The in-build GRADER is env-gated (FACTORY_GRADER) and defaults ON in
    production. The suite runs with it OFF: build-driving tests exercise
    phase and rework mechanics, not the grader, whose own behaviour is
    covered in test_a_grader.py (which opts back in per test by deleting the
    env var). Session-scoped so module/session fixtures that build a
    platform are covered too -- a function-scoped gate would miss them
    (they run before function fixtures)."""
    previous = os.environ.get("FACTORY_GRADER")
    os.environ["FACTORY_GRADER"] = "0"
    yield
    if previous is None:
        os.environ.pop("FACTORY_GRADER", None)
    else:
        os.environ["FACTORY_GRADER"] = previous


@pytest.fixture(autouse=True, scope="session")
def _exam_proofs_off_the_home():
    """The build orchestrator keeps its record of the vendored blocks in the
    Factory data directory (FACTORY_EXAM_PROOFS_DIR, default under the home
    directory) on every build, with or without a proof key. The suite keeps
    it in a temp directory of its own, never the runner's real home. It is
    not under pytest's base temp: a test product at ``tmp_path`` has that
    base as its build volume, where proofs are refused."""
    import shutil
    import tempfile

    previous = os.environ.get("FACTORY_EXAM_PROOFS_DIR")
    holder = tempfile.mkdtemp(prefix="factory-exam-proofs-")
    os.environ["FACTORY_EXAM_PROOFS_DIR"] = holder
    yield
    shutil.rmtree(holder, ignore_errors=True)
    if previous is None:
        os.environ.pop("FACTORY_EXAM_PROOFS_DIR", None)
    else:
        os.environ["FACTORY_EXAM_PROOFS_DIR"] = previous


@pytest.fixture
def client() -> TestClient:
    """Shared FastAPI test client."""
    return TestClient(app)


# -- Phase 0.5 stub coder ----------------------------------------------------
#
# A WRITER pass with zero agent-authored artifacts refuses with
# writer_no_output, so any test that needs a green WRITER phase must give the
# writer a real (stubbed) coding agent. The stubs are deterministic, so
# byte-equality tests stay meaningful, and they never reach a live API.
# ``stub_coder_patches`` is the same stub for module-scoped build fixtures,
# which cannot take a function-scoped monkeypatch fixture.


def _stable_oneshot(**kwargs):
    caps = list(kwargs.get("capabilities") or [])
    body = invoking_handler_body({"run": "stable"})
    return {
        "specs": {
            cid: {
                "entity": cid.replace("-", "_"),
                "fields": [{"name": "reference", "type": "str", "required": True}],
            }
            for cid in caps
        },
        "handlers": {cid: body for cid in caps},
        "model": "stub-coder",
    }


def _stable_handler(**kwargs):
    return {"body": invoking_handler_body({"run": "stable"}), "model": "stub-coder"}


def _stable_spec(**kw):
    return {
        "entity": kw["capability_id"].replace("-", "_"),
        "fields": [{"name": "reference", "type": "str", "required": True}],
        "model": "stub-spec",
    }


def _stable_route(**kw):
    return {
        "body": '    return {"ok": True, "capability": CAPABILITY_ID}',
        "model": "stub-route",
    }


def _stable_readme(messages):
    return (
        "# Generated platform\n\n## Run it\n\n"
        "pip install -r requirements.txt\n"
        "pip install -r requirements-dev.txt\n"
        "pytest\n",
        "stub-model",
    )


_PATCH_TARGETS = {
    "app.factory.build.coder_session.cli_available": lambda command=None: False,
    "app.factory.coder.generate_from_compiled_brief": _stable_oneshot,
    "app.factory.coder.generate_platform_handler": _stable_handler,
    "app.factory.coder.generate_model_spec": _stable_spec,
    "app.factory.coder.generate_route_body": _stable_route,
    "app.factory.coder._llm_code_call": _stable_readme,
}

_ENV_OVERRIDES = {
    "FACTORY_CODER_ENABLED": "1",
    "FACTORY_BRIEF_HTTP_ONESHOT": "1",
}


@contextlib.contextmanager
def stub_coder_patches():
    """Apply the deterministic coder stubs for the duration of the block.

    For module-scoped fixtures that build a platform once per module.
    """
    patchers = [mock.patch(name, new=fn) for name, fn in _PATCH_TARGETS.items()]
    old_env = {key: os.environ.get(key) for key in _ENV_OVERRIDES}
    os.environ.update(_ENV_OVERRIDES)
    for patcher in patchers:
        patcher.start()
    try:
        yield
    finally:
        for patcher in patchers:
            patcher.stop()
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture()
def stub_coder(monkeypatch):
    """Enable a fully stubbed, deterministic coding agent.

    Same entry-point set as test_coder_nondeterminism's fixture, but stable
    output. ``FACTORY_BRIEF_HTTP_ONESHOT=1`` pins the compiled-brief path;
    the per-capability entry points are stubbed anyway so no code path can
    reach a live model.
    """
    for key, value in _ENV_OVERRIDES.items():
        monkeypatch.setenv(key, value)
    for name, fn in _PATCH_TARGETS.items():
        monkeypatch.setattr(name, fn)

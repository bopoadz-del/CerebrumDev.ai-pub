"""The download gate reads the level the run RECORDED, in the shape the build
status really carries it.

``build_jobs._cycle_fields`` puts ``ledger_bar(...)`` under ``build_level``:
a record ``{"build_level": <id>, "stop_gate": ...}``, not the bare id. The
gate used to ``str()`` that record, so the text was never the level id and a
succeeded prototype was refused "no CI run id recorded".
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.factory.build.build_level import BARS, BuildLevel, ledger_bar
from app.factory.build.export_manifest import (
    ExportManifestError,
    assert_zip_eligibility,
)


def _status_as_recorded(level: BuildLevel) -> dict:
    events = [SimpleNamespace(payload=BARS[level].to_json())]
    recorded = ledger_bar(events)
    assert isinstance(recorded, dict)  # the real shape: a record, not an id
    return {
        "state": "succeeded",
        "authorship": {"agent_written": 7},
        "build_level": recorded,
    }


def test_a_recorded_prototype_downloads_without_a_ci_run_id():
    assert_zip_eligibility(_status_as_recorded(BuildLevel.PROTOTYPE), run_id="")


@pytest.mark.parametrize("level", [BuildLevel.PILOT, BuildLevel.PRODUCTION])
def test_a_recorded_higher_level_still_needs_its_ci_run_id(level):
    status = _status_as_recorded(level)
    with pytest.raises(ExportManifestError, match="not greened by CI"):
        assert_zip_eligibility(status, run_id="")
    assert_zip_eligibility(status, run_id="run-1")


@pytest.mark.parametrize(
    "recorded",
    [{"stop_gate": "CODE"}, {"build_level": None, "stop_gate": "CODE"}, {}, ["prototype"], "  "],
)
def test_a_record_without_a_level_id_is_not_a_prototype(recorded):
    status = {"state": "succeeded", "authorship": {"agent_written": 7}, "build_level": recorded}
    with pytest.raises(ExportManifestError, match="not greened by CI"):
        assert_zip_eligibility(status, run_id="")


# -- through the download route ---------------------------------------------------


@pytest.fixture()
def route(monkeypatch, tmp_path):
    storage_path = str(tmp_path / "storage")
    monkeypatch.setenv("STORAGE_PATH", storage_path)
    import app.core.session_persistence as session_persistence

    monkeypatch.setattr(session_persistence, "STORAGE_PATH", storage_path)
    for name in (
        "CEREBRUM_DEV_API_KEY", "ALLOW_ANONYMOUS_DEV", "SMTP_HOST", "ACCOUNTS_DB_PATH",
        "ACCOUNTS_DATABASE_URL", "AUTH_RATE_LIMIT_MAX", "AUTH_RATE_LIMIT_WINDOW_S",
        "CEREBRUM_BUILDS_TOKEN", "GITHUB_TOKEN", "GITHUB_RUN_ID", "FACTORY_CI_RUN_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("ACCOUNTS_EXPOSE_DEV_TOKENS", "1")
    from app.core.rate_limit import reset_rate_limits

    reset_rate_limits()
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from app.core.auth import require_api_key
    from app.routers import accounts, session_product, sessions

    app = FastAPI()
    app.include_router(accounts.router, prefix="/v1/auth")
    guarded = [Depends(require_api_key)]
    app.include_router(sessions.router, prefix="/v1/sessions", dependencies=guarded)
    app.include_router(session_product.router, prefix="/v1/sessions", dependencies=guarded)
    client = TestClient(app)
    made = client.post("/v1/auth/register", json={"email": "u@example.test", "password": "pilot-pass-123"})
    body = made.json()
    client.post("/v1/auth/verify-email", json={"token": body["verification"]["dev_verification_token"]})
    return client, {"Authorization": f"Bearer {body['login_token']}"}, tmp_path


def _download(monkeypatch, route, level: BuildLevel):
    from app.core.session_store import get_session, update_session
    from app.factory import build_jobs
    from app.factory.build.ledger import BuildLedger

    client, headers, tmp = route
    sid = client.post("/v1/sessions/", headers=headers).json()["session_id"]
    out = tmp / "outputs" / "sessions" / sid / "product"
    (out / "app").mkdir(parents=True)
    (out / "app" / "main.py").write_text("app = None\n", encoding="utf-8")
    BuildLedger(out / "build_ledger.jsonl").start_run(product_id="product", inputs_hash="abc")
    real_status = build_jobs.build_status
    recorded = _status_as_recorded(level)

    def status_as_returned(output_dir, **kw):
        return {**real_status(output_dir, **kw), **recorded}

    monkeypatch.setattr(build_jobs, "build_status", status_as_returned)
    monkeypatch.setattr("app.factory.build.authorship.thin_store_green_export_blocker", lambda *a, **k: None)
    monkeypatch.setattr("app.factory.build.store_acceptance.acceptance_export_blocker", lambda *a, **k: None)
    state = get_session(sid)
    state.product_design.generation = {
        "output_dir": str(out), "product_id": "product", "inputs_hash": "abc", "engine": "runner",
    }
    update_session(sid, state)
    return client.get(f"/v1/sessions/{sid}/product/package", headers=headers)


@pytest.mark.parametrize(
    ("level", "status_code", "refusal"),
    [
        (BuildLevel.PROTOTYPE, 200, None),
        (BuildLevel.PILOT, 409, "no CI run id recorded"),
        (BuildLevel.PRODUCTION, 409, "no CI run id recorded"),
    ],
)
def test_the_route_answers_a_succeeded_build_with_no_ci_run_by_its_recorded_level(
    monkeypatch, route, level, status_code, refusal
):
    resp = _download(monkeypatch, route, level)
    assert resp.status_code == status_code, resp.text
    if refusal is not None:
        assert refusal in resp.json()["detail"]

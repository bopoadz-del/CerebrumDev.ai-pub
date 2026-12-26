"""Tests for the CerebrumDev.ai factory Google Drive integration.

These tests prove:
* OAuth connect/callback creates a connection and encrypts the token.
* Drive status is scoped to a session (wrong session -> 404).
* Disconnect removes the token.
* File listing, folder binding, and sync are reachable and isolated.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.core import google_drive_connector as connector
from app.core.google_drive_connector import DriveConnectionStore
from app.routers import factory_drive


@pytest.fixture
def encryption_key() -> str:
    return Fernet.generate_key().decode()


@pytest.fixture
def drive_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DriveConnectionStore:
    """Replace the module-global store with an isolated tmp store."""
    # Ensure env is configured for Drive routes.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    store = DriveConnectionStore(base_dir=tmp_path)
    factory_drive._store = store
    factory_drive._pending_states.clear()
    return store


def _create_session(client: TestClient) -> str:
    resp = client.post("/v1/sessions/")
    assert resp.status_code == 200
    return resp.json()["session_id"]


def test_drive_connect_requires_configuration(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    session_id = _create_session(client)
    resp = client.get(f"/v1/sessions/{session_id}/drive/connect")
    assert resp.status_code == 503


def test_drive_connect_returns_auth_url(client: TestClient, drive_store: DriveConnectionStore):
    session_id = _create_session(client)
    resp = client.get(f"/v1/sessions/{session_id}/drive/connect")
    assert resp.status_code == 200
    data = resp.json()
    assert "auth_url" in data
    assert "state=" in data["auth_url"]


def test_drive_callback_creates_connection(
    client: TestClient,
    drive_store: DriveConnectionStore,
):
    session_id = _create_session(client)
    connect_resp = client.get(f"/v1/sessions/{session_id}/drive/connect")
    auth_url = connect_resp.json()["auth_url"]
    state = _extract_state(auth_url)

    async def fake_exchange(_code: str) -> dict:
        return {
            "access_token": "fake-access",
            "refresh_token": "fake-refresh",
            "expires_in": 3600,
        }

    async def fake_email(_token: str) -> str:
        return "factory-user@example.com"

    with patch.object(factory_drive, "exchange_code", fake_exchange), patch.object(
        factory_drive, "fetch_email", fake_email
    ):
        resp = client.get(
            "/v1/sessions/drive/callback",
            params={"code": "abc", "state": state},
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert "drive=connected" in resp.headers.get("location", "")

    # Status shows the connection but does not leak tokens.
    status_resp = client.get(f"/v1/sessions/{session_id}/drive/status")
    assert status_resp.status_code == 200
    status = status_resp.json()
    assert status["connected"] is True
    assert status["connections"][0]["email"] == "factory-user@example.com"
    assert "access_token" not in str(status)
    assert "refresh_token" not in str(status)

    # Token file is encrypted when DATA_ENCRYPTION_KEY is set.
    token_files = list((drive_store.base_dir / session_id / "tokens").rglob("*.json"))
    assert len(token_files) == 1
    raw = token_files[0].read_bytes()
    assert connector.file_crypto.looks_encrypted(raw)


def _signed_in(email: str) -> TestClient:
    """A browser of its own: it holds this user's session cookie and nobody else's."""
    from app.main import app

    browser = TestClient(app)
    res = browser.post("/v1/auth/register", json={"email": email, "password": "pilot-pass-123"})
    assert res.status_code == 201, res.text
    return browser


@pytest.mark.parametrize("finished_by", ["nobody signed in", "another user", "another user with an access key"])
def test_only_the_user_who_started_the_drive_step_finishes_it(
    drive_store: DriveConnectionStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, finished_by: str
):
    """The audit's proof: the sender starts the step and sends the link; whoever opens it is
    not the sender, and that person's Drive must not open to the sender."""
    from app.core.rate_limit import reset_rate_limits
    from app.main import app

    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    monkeypatch.delenv("ACCOUNTS_DATABASE_URL", raising=False)
    monkeypatch.delenv("ACCOUNTS_DB_PATH", raising=False)
    monkeypatch.delenv("ACCOUNTS_REQUIRE_VERIFIED_EMAIL", raising=False)
    monkeypatch.setenv("ALLOW_ANONYMOUS_DEV", "0")
    monkeypatch.setenv("CEREBRUM_DEV_API_KEY", "an-invented-master-key")
    reset_rate_limits()
    sender = _signed_in("sender@example.com")
    session_id = _create_session(sender)
    asked = []

    async def exchange(code: str) -> dict:
        asked.append(code)
        return {"access_token": "theirs", "refresh_token": "theirs", "expires_in": 3600}

    async def email(_token: str) -> str:
        return "victim@example.com"

    monkeypatch.setattr(factory_drive, "exchange_code", exchange)
    monkeypatch.setattr(factory_drive, "fetch_email", email)

    def link() -> dict:
        res = sender.get(f"/v1/sessions/{session_id}/drive/connect")
        return {"code": "abc", "state": _extract_state(res.json()["auth_url"])}

    victim, headers = TestClient(app), {}
    if finished_by != "nobody signed in":
        victim = _signed_in("victim@example.com")
    if finished_by.endswith("key"):
        key = victim.post("/v1/auth/keys", json={}).json()["api_key"]
        victim, headers = TestClient(app), {"Authorization": f"Bearer {key}"}

    res = victim.get("/v1/sessions/drive/callback", params=link(), headers=headers, follow_redirects=False)

    assert res.status_code == (401 if finished_by == "nobody signed in" else 403), res.text
    assert asked == [], "Google was asked for the victim's permission"
    assert sender.get(f"/v1/sessions/{session_id}/drive/status").json()["connected"] is False
    # The sender finishes a step of their own.
    res = sender.get("/v1/sessions/drive/callback", params=link(), follow_redirects=False)
    assert res.status_code == 302 and "drive=connected" in res.headers["location"]
    assert sender.get(f"/v1/sessions/{session_id}/drive/status").json()["connected"] is True


@pytest.mark.parametrize("state,down,answer", [
    ("never-issued", False, (400, "Invalid or expired OAuth state.")),
    ("", False, (400, "Invalid or expired OAuth state.")),
    ("never-issued", True, (503, "oauth_state_unavailable")),
])
def test_a_return_without_a_started_step_is_refused(
    client: TestClient, drive_store: DriveConnectionStore, monkeypatch: pytest.MonkeyPatch, state: str, down: bool, answer: tuple
):
    if down:
        monkeypatch.setenv("REDIS_URL", "redis://nowhere.invalid:6379/0")
        monkeypatch.setattr(factory_drive, "_redis", lambda: None)
    res = client.get("/v1/sessions/drive/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert (res.status_code, res.json()["detail"]) == answer


@pytest.mark.parametrize("step", ["start", "return"])
def test_a_step_is_never_kept_in_memory_when_redis_is_asked_for(monkeypatch: pytest.MonkeyPatch, step: str):
    monkeypatch.setenv("REDIS_URL", "redis://nowhere.invalid:6379/0")
    monkeypatch.setattr(factory_drive, "_redis", lambda: None)
    with pytest.raises(factory_drive.OAuthStateUnavailable, match="unreachable"):
        if step == "start":
            factory_drive._state_save("st", "sess", "someone")
        else:
            factory_drive._state_pop("st")
    assert "st" not in factory_drive._pending_states


def test_drive_status_404_for_wrong_session(client: TestClient, drive_store: DriveConnectionStore):
    bad_session = f"sess_{uuid.uuid4().hex[:16]}"
    resp = client.get(f"/v1/sessions/{bad_session}/drive/status")
    assert resp.status_code == 404


def test_drive_disconnect_clears_token(
    client: TestClient,
    drive_store: DriveConnectionStore,
):
    session_id = _create_session(client)
    connect_resp = client.get(f"/v1/sessions/{session_id}/drive/connect")
    state = _extract_state(connect_resp.json()["auth_url"])

    async def fake_exchange(_code: str) -> dict:
        return {"access_token": "a", "refresh_token": "b", "expires_in": 3600}

    async def fake_email(_t: str) -> str:
        return "a@b.com"

    with patch.object(factory_drive, "exchange_code", fake_exchange), patch.object(
        factory_drive, "fetch_email", fake_email
    ):
        client.get(
            "/v1/sessions/drive/callback",
            params={"code": "x", "state": state},
            follow_redirects=False,
        )

    assert client.get(f"/v1/sessions/{session_id}/drive/status").json()["connected"] is True
    resp = client.post(f"/v1/sessions/{session_id}/drive/disconnect")
    assert resp.status_code == 200
    assert client.get(f"/v1/sessions/{session_id}/drive/status").json()["connected"] is False


def test_drive_files_requires_connection(client: TestClient, drive_store: DriveConnectionStore):
    session_id = _create_session(client)
    resp = client.get(f"/v1/sessions/{session_id}/drive/files")
    assert resp.status_code == 409


def test_drive_files_listing_is_session_scoped(
    client: TestClient,
    drive_store: DriveConnectionStore,
):
    session_id = _create_session(client)
    _connect_session(client, session_id, "lister@example.com")

    async def fake_list(*_args, **_kwargs) -> list[dict]:
        return [{"id": "file-1", "name": "recall.pdf", "mimeType": "application/pdf"}]

    with patch.object(factory_drive, "list_files", fake_list):
        resp = client.get(f"/v1/sessions/{session_id}/drive/files")

    assert resp.status_code == 200
    assert resp.json()["files"][0]["name"] == "recall.pdf"


def test_drive_folder_binding_and_sync(
    client: TestClient,
    drive_store: DriveConnectionStore,
):
    session_id = _create_session(client)
    _connect_session(client, session_id, "syncer@example.com")

    bind_resp = client.post(
        f"/v1/sessions/{session_id}/drive/bind-folder",
        json={"folder_id": "folder-123", "folder_name": "Safety Reports"},
    )
    assert bind_resp.status_code == 200
    binding_id = bind_resp.json()["binding_id"]

    bindings_resp = client.get(f"/v1/sessions/{session_id}/drive/bindings")
    assert bindings_resp.status_code == 200
    assert len(bindings_resp.json()["bindings"]) == 1

    async def fake_list(*_args, **_kwargs) -> list[dict]:
        return [
            {"id": "f1", "name": "report.pdf", "mimeType": "application/pdf"},
            {"id": "f2", "name": "subfolder", "mimeType": "application/vnd.google-apps.folder"},
        ]

    with patch.object(factory_drive, "list_files", fake_list):
        sync_resp = client.post(f"/v1/sessions/{session_id}/drive/sync/{binding_id}")
    assert sync_resp.status_code == 202
    job_id = sync_resp.json()["job_id"]

    status_resp = client.get(f"/v1/sessions/{session_id}/drive/sync/{job_id}/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["imported_count"] == 1


def test_cross_session_drive_isolation(
    client: TestClient,
    drive_store: DriveConnectionStore,
):
    session_a = _create_session(client)
    session_b = _create_session(client)
    _connect_session(client, session_a, "a@example.com")

    # Session B sees no connection.
    assert client.get(f"/v1/sessions/{session_b}/drive/status").json()["connected"] is False
    # Session B cannot list files using session A's connection.
    assert client.get(f"/v1/sessions/{session_b}/drive/files").status_code == 409


def _extract_state(auth_url: str) -> str:
    from urllib.parse import parse_qs, urlparse

    return parse_qs(urlparse(auth_url).query)["state"][0]


def _connect_session(client: TestClient, session_id: str, email: str) -> str:
    connect_resp = client.get(f"/v1/sessions/{session_id}/drive/connect")
    state = _extract_state(connect_resp.json()["auth_url"])


    async def fake_exchange(_code: str) -> dict:
        return {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600}

    async def fake_email(_token: str) -> str:
        return email

    with patch.object(factory_drive, "exchange_code", fake_exchange), patch.object(
        factory_drive, "fetch_email", fake_email
    ):
        client.get(
            "/v1/sessions/drive/callback",
            params={"code": "x", "state": state},
            follow_redirects=False,
        )

    connections = factory_drive._store.list_connections(session_id)
    assert connections
    return connections[0].connection_id

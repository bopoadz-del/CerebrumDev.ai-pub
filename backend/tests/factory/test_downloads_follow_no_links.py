"""A download holds the product's own files and nothing a link in it points at.

What a build leaves in its folder is written by the coder and by the product's own tests, so
a link named like a source file may stand there. The audit's proof: a link to the server's
accounts database came out of the zip as the database itself. The proof is run again here
over HTTP with an invented canary, on both download routes and on two products.
"""

from __future__ import annotations

import io
import os
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

CANARY = b"canary-of-the-server-51c9"
PRODUCTS = {
    "bakery": {"app/ovens.py": b"HEAT = 220\n", "README.md": b"bakery\n"},
    "library": {"app/loans.py": b"DAYS = 21\n", "docs/rules.md": b"library\n"},
}


def _leave(way, path, secret):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if way == "second_name":
            os.link(secret, path)
        elif way == "folder_link":
            path.symlink_to(secret.parent, target_is_directory=True)
        else:
            path.symlink_to(secret)
    except OSError:
        pytest.skip(reason="this machine makes no links")


@pytest.fixture()
def download(monkeypatch):
    """GET the package of a build that stands in ``out``."""
    import app.routers.session_product as sp
    from app.core.auth import Principal, require_api_key

    def get(out, as_is):
        state = SimpleNamespace(
            user_id="acct_invented",
            product_design=SimpleNamespace(
                generation={"output_dir": str(out), "product_id": out.name, "engine": "runner"},
                blueprint=None, plan=None, platform_id=None, build_level=None,
            ),
        )
        monkeypatch.setattr(sp, "_require_session", lambda *a, **k: state)
        monkeypatch.setattr(sp, "_enforce_export_quota", lambda *a, **k: None)
        monkeypatch.setattr(
            "app.factory.build.authorship.thin_store_green_export_blocker", lambda *a, **k: None)
        monkeypatch.setattr(
            "app.factory.build.store_acceptance.acceptance_export_blocker", lambda *a, **k: None)
        app = FastAPI()
        app.include_router(sp.router, prefix="/v1/sessions")
        app.dependency_overrides[require_api_key] = lambda: Principal(kind="user", account_id="acct_invented")
        return TestClient(app).get(
            "/v1/sessions/s1/product/package", params={"as_is": "true"} if as_is else {})

    return get


def _build(tmp_path, product, failed):
    out = tmp_path / "sessions" / "s1" / product
    for rel, body in PRODUCTS[product].items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(body)
    if failed:
        from app.factory.build.authority import BuildRole
        from app.factory.build.ledger import BuildLedger, EventKind

        ledger = BuildLedger(out / "build_ledger.jsonl")
        ledger.start_run(product_id=product, inputs_hash="h")
        ledger.append(EventKind.RUN_FAILED, role=BuildRole.TESTER, detail="a test failed")
    secret = tmp_path / "server" / "accounts.db"
    secret.parent.mkdir()
    secret.write_bytes(CANARY)
    return out, secret


@pytest.mark.parametrize("product", sorted(PRODUCTS))
@pytest.mark.parametrize("as_is", [False, True])
@pytest.mark.parametrize("way", ["link", "folder_link", "second_name"])
def test_what_a_link_points_at_is_not_in_the_download(tmp_path, download, product, as_is, way):
    out, secret = _build(tmp_path, product, failed=as_is)
    _leave(way, out / "app" / "notes.txt", secret)

    reply = download(out, as_is)

    assert reply.status_code == 200, reply.text
    with zipfile.ZipFile(io.BytesIO(reply.content)) as z:
        held = {name: z.read(name) for name in z.namelist()}
    assert not any(CANARY in body for body in held.values())
    assert not any(name.startswith("app/notes.txt") for name in held)
    for rel, body in PRODUCTS[product].items():
        assert held[rel] == body


@pytest.mark.parametrize("product", sorted(PRODUCTS))
def test_the_manifest_is_never_written_through_a_link(tmp_path, download, product):
    out, secret = _build(tmp_path, product, failed=False)
    _leave("link", out / "MANIFEST.json", secret)

    reply = download(out, as_is=False)

    assert reply.status_code == 200, reply.text
    assert secret.read_bytes() == CANARY
    with zipfile.ZipFile(io.BytesIO(reply.content)) as z:
        assert CANARY not in z.read("MANIFEST.json")

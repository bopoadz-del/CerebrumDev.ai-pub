"""A page seen in a real browser at the size of a phone and of a computer (live_page),
and the owner's check that the running server can do it (``GET /v1/admin/live-page``)."""

from __future__ import annotations

import http.server
import json
import logging
import threading
import urllib.request
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.factory.flow import live_page
from app.routers import admin_ops

ROUTE = "/v1/admin/live-page"


def _client():
    app = FastAPI()
    app.include_router(admin_ops.router, prefix="/v1/admin")
    return TestClient(app)


@contextmanager
def _serving(body: str, status: int = 200):
    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *args):
            """Quiet."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("key, header", [("the-owners", "X-API-Key"), ("another-owners", "Authorization")])
def test_the_server_says_that_its_browser_opened_a_page_at_both_sizes(monkeypatch, key, header):
    monkeypatch.setenv("CEREBRUM_DEV_API_KEY", key)
    client = _client()
    assert client.get(ROUTE).status_code == 401
    said = client.get(ROUTE, headers={header: key if header == "X-API-Key" else f"Bearer {key}"}).json()
    assert said["ok"] is True and said["why"] == ""
    assert [(row["name"], row["width"]) for row in said["seen"]] == [("phone", 390), ("computer", 1280)]


@pytest.mark.parametrize("body, status, words, tall", [
    ("<style>p{height:3000px}</style><p>Loaves for today</p>", 200, "Loaves for today", True),
    ("<table style='width:900px'><tr><td>Books on loan</td></tr></table>", 404, "Books on loan", False),
])
def test_what_the_page_is_at_each_size_is_measured(body, status, words, tall):
    with _serving(f"<!doctype html><meta name=viewport content='width=device-width'>{body}", status) as address:
        phone, computer = live_page.see_page(address)
    assert phone["status"] == computer["status"] == status and words in phone["text"] and words in computer["text"]
    assert (phone["page_height"] > 3000) is tall and phone["sideways"] is (not tall) and computer["sideways"] is False


@pytest.mark.parametrize("fault", ["no_node", "no_page"])
def test_a_browser_that_cannot_open_the_page_is_said_with_its_reason(monkeypatch, fault):
    if fault == "no_node":
        monkeypatch.setattr(live_page.shutil, "which", lambda name: None)
        said = live_page.prove_browser()
        assert said["ok"] is False and "node is not on this server" in said["why"]
        return
    with _serving("gone") as address:
        pass
    with pytest.raises(live_page.BrowserFailed, match="ERR_CONNECTION"):
        live_page.see_page(address, sizes=("phone",))


@pytest.mark.parametrize("name", ["SOME_LLM_API_KEY", "DATABASE_URL"])
def test_no_setting_of_the_server_reaches_the_browser(monkeypatch, name):
    monkeypatch.setenv(name, "not for a page")
    handed = {}

    def run(argv, **kwargs):
        handed.update(kwargs["env"])
        return live_page.subprocess.CompletedProcess(argv, 0, json.dumps([]), "")

    monkeypatch.setattr(live_page.subprocess, "run", run)
    assert live_page.see_page("http://127.0.0.1:1/") == [] and name not in handed and "PATH" in handed


@pytest.mark.parametrize("path", ["", "again?x=1"])
def test_the_page_the_server_looks_at_is_its_own_and_its_visits_go_to_the_detail_log(caplog, path):
    """Read without a browser: the words the proof looks for are on it, and the browser fills in the width."""
    caplog.set_level(logging.DEBUG, logger=live_page.__name__)
    with live_page._own_page() as address, urllib.request.urlopen(address + path, timeout=10) as reply:
        page = reply.read().decode("utf-8")
    assert reply.status == 200 and live_page._WORDS in page and "window.innerWidth" in page
    assert any(f"GET /{path}" in record.getMessage() for record in caplog.records)

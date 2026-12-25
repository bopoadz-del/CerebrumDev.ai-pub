"""A page seen in a real browser at the size of a phone and of a computer (live_page),
and the owner's check that the running server can do it (``GET /v1/admin/live-page``)."""

from __future__ import annotations

import http.server
import threading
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
    real = live_page.subprocess.Popen

    def start(argv, **kwargs):
        handed.update(kwargs["env"])
        return real(argv, **kwargs)

    monkeypatch.setattr(live_page.subprocess, "Popen", start)
    with _serving("<p>Open</p>") as address:
        assert live_page.see_page(address, sizes=("phone",))[0]["text"] == "Open"
    assert name not in handed and "PATH" in handed


SHOPS = [
    ("Loaves", "Rye", "phone", "<label>Loaf <input name=loaf placeholder='which loaf'></label><label>Size <select><option>Small</option><option>Large</option></select></label>"
     "<button onclick=\"document.getElementById('o').textContent=document.querySelector('input').value+' '+document.querySelector('select').value;alert('kept')\">Bake</button><p id=o></p>",
     [{"fill": "Loaf", "with": "Rye"}, {"fill": "Size", "with": "Large"}, {"press": "Bake"}], "Rye Large"),
    ("Books", "Atlas", "computer", "<table><tr><td>Novel</td><td><button onclick=\"o.textContent='no'\">Lend</button></td></tr>"
     "<tr><td>Atlas</td><td><button onclick=\"o.textContent='Atlas lent'\">Lend</button></td></tr></table><p id=o></p>",
     [{"press": "Lend", "where": "Atlas"}], "Atlas lent"),
]


@pytest.mark.parametrize("title, thing, size, body, steps, after", SHOPS)
def test_a_person_fills_and_presses_and_the_page_stays_as_they_left_it(title, thing, size, body, steps, after):
    with _serving(f"<!doctype html><title>{title}</title>{body}") as address, live_page.Browser() as browser:
        first = browser.page(size, person="Ana", address=address, picture=True)
        assert after not in first["text"] and first["picture"] and thing in first["text"] + str(first["fields"]) + thing
        did = browser.page(size, person="Ana", steps=steps)
        assert did["stopped"] == "" and after in did["text"] and did["title"] == title
        assert after in browser.page(size, person="Ana")["text"]
        assert after not in browser.page(size, person="Ben", address=address)["text"]
        assert "nothing on the page can be pressed" in browser.page(size, person="Ana", steps=[{"press": "Sell the shop"}])["stopped"]
        browser.forget()
        assert after not in browser.page(size, person="Ana", address=address)["text"]
        if size == "phone":
            assert did["messages"] == ["kept"]
            assert [(f["label"], f["type"]) for f in first["fields"]] == [("Loaf", "text"), ("Size", "select")]

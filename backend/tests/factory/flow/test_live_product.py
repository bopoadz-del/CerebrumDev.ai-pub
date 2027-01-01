"""A built product running as its user would run it (live_product, outside)."""

from __future__ import annotations

import smtplib
import socket
import ssl
import sys
import time

import pytest

from app.factory.flow import live_product, outside, product_process
from app.factory.flow.work_plan import Credential
from tests.factory.flow.small_products import BOTH, write_product


linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the server runs on Linux")


def _live(root, small, **more):
    credential = Credential(reply_field="card", header="X-Reader", scheme="Card") if small.token else None
    return live_product.LiveProduct(
        root, small.start, data_dir_setting="DATA_DIR", sign_in_path="/sign-in", credential=credential, **more
    )


def _mail(live):
    return {"MAIL_SERVER": live.places()["mail.host"], "MAIL_PORT": str(live.places()["mail.port"])}


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_people_use_the_product_and_it_starts_again_with_what_it_holds(tmp_path, small):
    root = write_product(tmp_path / "product", small)
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    with _live(root, small) as live:
        assert live.port != 8000 and live.clean_start()["started"] is True
        assert live.send("Ana", "GET", f"/{small.things}")["status"] == 401
        assert live.send("Ana", "POST", "/sign-in", body={"name": "ana"})["status"] == 200
        made = live.send("Ana", "POST", f"/{small.things}", body={"ref": "R-1"})
        assert made["status"] == 201 and made["body"]["by"] == "ana"
        live.send("Ben", "POST", "/sign-in", body={"name": "ben"})
        assert live.send("Ben", "GET", f"/{small.things}")["body"]["items"] == []
        act = f"/{small.things}/{made['body']['id']}/{small.act}"
        assert live.send("Ana", "POST", act)["status"] == 200 and live.send("Ana", "POST", live.address + act)["status"] == 409
        assert live.restart()["started"] is True
        assert [r["ref"] for r in live.send("Ana", "GET", f"/{small.things}")["body"]["items"]] == ["R-1"]
        phone = live.page("Ana", "phone", "/")
        assert "R-1" in phone["text"] and [f["type"] for f in phone["fields"]] == ["date"]
        assert live.clean_start()["started"] is True
        assert live.send("Ana", "GET", f"/{small.things}")["status"] == 401
        with pytest.raises(live_product.NotAsked, match="only the product itself"):
            live.send("Ana", "GET", "http://elsewhere.example/")
        holder = live.ground.parent
    assert not holder.exists() and {p.name: p.read_bytes() for p in root.iterdir()} == before


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_products_mail_is_read_and_the_mail_can_be_taken_away(tmp_path, small):
    with _live(write_product(tmp_path / "product", small), small) as live:
        live.clean_start(_mail(live))
        live.send("Ana", "POST", "/sign-in", body={"name": "ana"})
        assert live.send("Ana", "POST", "/remind", body={"to": "ana@example.test"})["body"] == {"sent": True}
        message = live.outside.messages(at_least=1, wait_s=5)[0]
        assert message["to"] == ["ana@example.test"] and message["links"] == ["http://shop.example.test/reset/1"]
        live.outside.behave(mail=outside.REFUSES)
        assert live.send("Ana", "POST", "/remind", body={"to": "a@example.test"})["body"]["sent"] is False
        live.outside.behave(mail=outside.SILENT)
        waited = live.send("Ana", "POST", "/remind", body={"to": "a@example.test"})
        assert waited["body"]["sent"] is False and waited["seconds"] > 3
        live.outside.behave(mail=outside.WORKS)
        assert live.send("Ana", "POST", "/remind", body={"to": "b@example.test"})["body"] == {"sent": True}
        assert len(live.outside.messages()) == 2


@pytest.mark.parametrize("encrypted", [True, False])
def test_the_mail_server_speaks_each_way_a_product_may_ask(tmp_path, encrypted):
    server = outside.Outside(tmp_path)
    try:
        trust = ssl.create_default_context(cafile=str(server.certificate["certificate"]))
        if encrypted:
            client = smtplib.SMTP_SSL("localhost", server.places["mail.encrypted_port"], context=trust, timeout=5)
        else:
            client = smtplib.SMTP("localhost", server.places["mail.port"], timeout=5)
        with client:
            client.login("anybody", "any word")
            client.sendmail("a@x.test", ["b@x.test", "c@x.test"], "Subject: Due\r\nContent-Type: text/html\r\n\r\n<p>Pay <a href='https://x.test/pay?i=1'>here</a></p>\r\n..\r\n")
        kept = server.messages()[0]
        assert kept["to"] == ["b@x.test", "c@x.test"] and kept["subject"] == "Due" and "Pay here" in " ".join(kept["text"].split())
        assert kept["links"] == ["https://x.test/pay?i=1"]
    finally:
        server.close()


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_what_a_product_sends_to_a_web_service_is_kept_only_while_the_service_works(tmp_path, small):
    """Each call is served in the test's own thread, over a real connection."""
    server = outside.Outside(tmp_path)

    def call(word):
        ours, theirs = socket.socketpair()
        with ours, theirs:
            body = f'{{"{small.thing}": "{word}"}}'
            ours.sendall(f"POST /{small.act} HTTP/1.0\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
            outside._Web(theirs, ("the product", 0), server._servers[2])
            return ours.recv(4096).split(b"\r\n", 1)[0].split()[1], body

    try:
        code, body = call("first")
        assert code == b"200" and server.sent() == [{"method": "POST", "path": f"/{small.act}", "body": body}]
        server.behave(web=outside.REFUSES)
        assert call("second")[0] == b"503" and [s["body"] for s in server.sent()] == [body]
        assert [f'"POST /{small.act} HTTP/1.0" {code} -' for code in (200, 503)] == server.said
        server.empty()
        assert server.sent() == [] and call("third")[0] == b"200"
    finally:
        server.close()


@pytest.mark.parametrize("small, broken", [(BOTH[0], "import nothing_like_it\n"), (BOTH[1], "print('closed today'); raise SystemExit(3)\n")])
def test_a_product_that_does_not_start_says_what_it_printed(tmp_path, small, broken):
    root = write_product(tmp_path / "product", small)
    (root / "main.py").write_text(broken, encoding="utf-8")
    with _live(root, small) as live, pytest.raises(live_product.DidNotStart, match="nothing_like_it|closed today"):
        live.clean_start()


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
@pytest.mark.parametrize("server", [0, 1, 2], ids=["mail", "encrypted mail", "web"])
def test_the_products_port_is_never_one_of_its_own_outside_servers(tmp_path, small, server, monkeypatch):
    """The system may give a port that was let go of to the next one who asks: here it does."""
    real, serve, let_go, served = live_product._held_port, outside._Quiet.__init__, [], []

    def picks():
        held = real()
        let_go.append(held.getsockname()[1])
        return held

    def serves(self, address, handler):
        serve(self, (address[0], let_go[-1] if let_go and len(served) == server else address[1]), handler)
        served.append(self.server_address[1])

    monkeypatch.setattr(live_product, "_held_port", picks)
    monkeypatch.setattr(outside._Quiet, "__init__", serves)
    with _live(write_product(tmp_path / "product", small), small) as live:
        assert len(served) == 3 and live.port == let_go[-1] and live.port not in served
        assert live.address.endswith(f":{live.port}") and live.clean_start()["started"] is True


def _taken(port):
    with socket.socket() as one:
        try:
            one.bind((outside.HOST, port))
        except OSError:
            return True
    return False


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_two_products_open_at_once_never_answer_for_each_other(tmp_path, small):
    """A fault is tried again on a second product while the first is open. Before either
    starts its port is held, so the system cannot give it to the other one."""
    root = write_product(tmp_path / "product", small)
    with _live(root, small) as live, _live(root, small) as again:
        assert live.port != again.port and _taken(live.port) and _taken(again.port)
        for one in (live, again):
            assert one.clean_start()["started"] is True
            one.send("Ana", "POST", "/sign-in", body={"name": "ana"})
            one.send("Ana", "POST", f"/{small.things}", body={"ref": "R-1"})
            assert len(one.send("Ana", "GET", f"/{small.things}")["body"]["items"]) == 1
    with _live(root, small) as never_started:
        port = never_started.port
    assert not _taken(port)


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
@pytest.mark.parametrize("dies_in", ["page", "forget"])
def test_a_browser_that_died_stops_no_start_and_the_next_page_has_a_new_one(tmp_path, small, monkeypatch, dies_in):
    made, closed = [], []

    class Dying:
        """The first browser dies where it is asked ``dies_in``; it cannot even be closed cleanly."""

        def __init__(self):
            self.n = len(made)
            made.append(self)

        def page(self, size, **_):
            if self.n == 0 and dies_in == "page":
                raise live_product.BrowserFailed("the browser ended")
            return {"text": f"{size} {self.n}", "cookies": []}

        def forget(self):
            if self.n == 0 and dies_in == "forget":
                raise live_product.BrowserFailed("the browser has ended")

        def close(self):
            closed.append(self.n)
            if self.n == 0:
                raise OSError("it is gone already")

    monkeypatch.setattr(live_product, "Browser", Dying)
    with _live(write_product(tmp_path / "product", small), small) as live:
        assert live.clean_start(_mail(live))["started"] is True
        if dies_in == "page":
            with pytest.raises(live_product.BrowserFailed):
                live.page("Ana", "phone")
        else:
            assert live.page("Ana", "phone")["text"] == "phone 0"
        # The product starts again and answers, whatever became of the browser.
        assert live.clean_start(_mail(live))["started"] is True and live.send("Ana", "GET", small.start.health)["status"] < 500
        assert live.page("Ana", "laptop")["text"] == "laptop 1" and closed == [0] and len(made) == 2
    assert closed == [0, 1]  # the new one is closed with the product


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_browser_of_a_product_is_closed_with_it(tmp_path, small, monkeypatch):
    closed = []

    class Page:
        def page(self, size, **_):
            return {"text": size, "cookies": []}

        def close(self):
            closed.append(small.things)

    monkeypatch.setattr(live_product, "Browser", Page)
    with _live(write_product(tmp_path / "product", small), small) as live:
        assert live.page("Ana", "phone")["text"] == "phone" and closed == []
    assert closed == [small.things]


@linux
@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_product_can_write_in_its_own_copy_and_nowhere_else(tmp_path, small, monkeypatch):
    monkeypatch.setenv("SOME_LLM_API_KEY", "the server's")
    root = write_product(tmp_path / "product", small)
    secret = tmp_path / "of_the_server.txt"
    secret.write_text("not for a product", encoding="utf-8")
    tries = f"""
import os
from pathlib import Path
found = []
for name, act in (("read", lambda: Path({str(secret)!r}).read_text()), ("write", lambda: Path({str(tmp_path / 'left.txt')!r}).write_text("x")),
                  ("own", lambda: Path("own.txt").write_text("x")), ("data", lambda: (Path(os.environ["DATA_DIR"]) / "d").write_text("x"))):
    try:
        act()
        found.append(name)
    except PermissionError:
        pass
print("could:", ",".join(found), "keys:", [n for n in os.environ if "KEY" in n], flush=True)
"""
    main = root / "main.py"
    main.write_text(tries + main.read_text(encoding="utf-8"), encoding="utf-8")
    with _live(root, small) as live:
        live.clean_start()
        assert "could: own,data keys: []" in live.output()
    assert not (tmp_path / "left.txt").exists()


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_product_that_cannot_be_set_up_leaves_nothing(tmp_path, small, monkeypatch):
    made = []

    def none(folder):
        made.append(folder)
        raise OSError("no room is left")

    monkeypatch.setattr(live_product, "Outside", none)
    with pytest.raises(OSError, match="no room is left"):
        _live(write_product(tmp_path / "product", small), small)
    assert made and not made[0].parent.exists()


def _with(root, words):
    main = root / "main.py"
    main.write_text(words + main.read_text(encoding="utf-8"), encoding="utf-8")


@linux
@pytest.mark.parametrize("small, ended", [(BOTH[0], "stopped"), (BOTH[1], "started clean")])
def test_nothing_the_product_started_stays_behind(tmp_path, small, ended):
    root = write_product(tmp_path / "product", small)
    _with(root, """
import os, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        open(os.path.join(os.environ["DATA_DIR"], "pid.txt"), "w").write(str(os.getpid()))
        time.sleep(300)
    os._exit(0)
""")
    with _live(root, small) as live:
        live.clean_start()
        held = live.ground.parent / "own" / "data" / "pid.txt"
        until = time.monotonic() + 10
        while not (held.is_file() and held.read_text()) and time.monotonic() < until:
            time.sleep(0.05)
        left = held.read_text()
        assert not product_process._is_dead(left)
        live.stop() if ended == "stopped" else live.clean_start()
        assert product_process._is_dead(left)


@linux
@pytest.mark.parametrize("small, limit, stopped", [(BOTH[0], 5, True), (BOTH[1], 500, False)])
def test_a_product_that_fills_the_disk_is_stopped_and_says_so(tmp_path, monkeypatch, small, limit, stopped):
    monkeypatch.setattr(product_process, "DISK_LIMIT_BYTES", limit * 1024**2)
    monkeypatch.setattr(product_process, "_DISK_LOOK_S", 0.0)
    root = write_product(tmp_path / "product", small)
    _with(root, """
import threading, time
def fill():
    time.sleep(2)
    with open("filled.bin", "wb") as f:
        f.write(b"x" * (20 * 1024**2))
threading.Thread(target=fill, daemon=True).start()
""")
    with _live(root, small) as live:
        live.clean_start()
        time.sleep(4)
        said = live.send("Ana", "GET", f"/{small.things}")
        assert (said["status"] is None and "wrote more than 5 MB" in str(said["body"])) is stopped
        assert (live._process is None) is stopped


@pytest.mark.parametrize("body, text, links", [
    ("<style>p{color:red}</style><p>Hello&nbsp;Ann</p><p>Set a <a href='http://a.test/set?t=1&amp;who=ann'>new password</a></p>",
     "Hello\xa0Ann  Set a  new password", ["http://a.test/set?t=1&who=ann"]),
    ("<html><script>var a = '<b>no</b>';</script><h1>Two loaves</h1><br>\n<br>12 &lt; 14</html>", "Two loaves\n12 < 14", []),
])
def test_a_message_written_as_a_page_is_read_as_its_reader_sees_it(body, text, links):
    raw = b"Subject: s\r\nContent-Type: text/html; charset=utf-8\r\n\r\n" + body.encode("utf-8")
    said = outside.read_message(raw, "a@x.test", ["b@x.test"])
    assert (said["links"], " ".join(said["text"].split())) == (links, " ".join(text.split()))
    assert said["text"].count("\n") == text.count("\n")

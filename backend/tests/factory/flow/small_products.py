"""Two small products that really run, for the tests that use a product as its user
would: a bakery that takes orders and a library that lends books. They are one program
with two sets of words, in plain Python with nothing to install. ``wrong`` names what is
wrong in this copy of it, if anything:

``twice``: what may happen once (an order is paid, a book is returned) is done again.
``forgets``: what was entered is gone after a restart.
``link``: the link in its mail follows whoever asked, not the product's own address.
``code``: a day is typed as text on its page.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.factory.flow.build_receipt import StartSpec


@dataclass(frozen=True)
class Small:
    name: str
    things: str
    thing: str
    act: str
    token: bool

    @property
    def start(self) -> StartSpec:
        return StartSpec(argv=["python", "main.py", "--port", "8000"], port=8000, health="/health")


BAKERY = Small("Rye and Sons", "orders", "order", "pay", False)
LIBRARY = Small("Hill Library", "loans", "loan", "return", True)
BOTH = [BAKERY, LIBRARY]

_PROGRAM = '''
import json, os, smtplib, ssl, sys
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAME, THINGS, THING, ACT, TOKEN, WRONG = __WORDS__
STORE = Path(os.environ["DATA_DIR"]) / "store.json"
HELD = {"rows": [], "log": 0}
if STORE.is_file() and "forgets" not in WRONG:
    HELD = json.loads(STORE.read_text())


def keep():
    STORE.write_text(json.dumps(HELD))


def mail(to, link):
    message = EmailMessage()
    message["To"], message["From"], message["Subject"] = to, os.environ.get("MAIL_FROM", "shop@example.test"), NAME
    message.set_content("Open " + link)
    with smtplib.SMTP(os.environ["MAIL_SERVER"], int(os.environ["MAIL_PORT"]), timeout=4) as server:
        server.starttls(context=ssl.create_default_context())
        server.login("shop", os.environ.get("MAIL_WORD", "x"))
        server.send_message(message)


class Product(BaseHTTPRequestHandler):
    def log_message(self, *args):
        print("asked", self.path, flush=True)

    def say(self, status, said, **headers):
        page = isinstance(said, str)
        body = said.encode() if page else json.dumps(said).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8" if page else "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def who(self):
        if TOKEN:
            return self.headers.get("X-Reader", "").removeprefix("Card ")
        return dict(p.strip().split("=", 1) for p in self.headers.get("Cookie", "").split(";") if "=" in p).get("sid", "")

    def do_GET(self):
        if self.path == "/health":
            return self.say(200, {"ok": True})
        if self.path == "/":
            kind = "text" if "code" in WRONG else "date"
            rows = "".join("<li style='height:60px'>%s %s</li>" % (r["ref"], r["state"]) for r in HELD["rows"])
            return self.say(200, "<!doctype html><title>%s</title><h1>%s</h1><form><label>Day <input name=day type=%s></label></form><ul>%s</ul>" % (NAME, THINGS, kind, rows))
        if not self.who():
            return self.say(401, {"why": "sign in first"})
        if self.path == "/" + THINGS:
            mine = [r for r in HELD["rows"] if r["by"] == self.who()]
            return self.say(200, {"items": mine, "count": sum(r["done"] for r in mine)})
        self.say(404, {"why": "not here"})

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/sign-in":
            return self.say(200, {"card": sent["name"]}, **({} if TOKEN else {"Set_Cookie": "sid=%s; HttpOnly; Secure; Path=/" % sent["name"]}))
        if not self.who():
            return self.say(401, {"why": "sign in first"})
        if self.path == "/" + THINGS:
            HELD["rows"].append({"id": len(HELD["rows"]) + 1, "ref": sent["ref"], "by": self.who(), "state": "open", "done": 0})
            keep()
            return self.say(201, HELD["rows"][-1])
        if self.path == "/remind":
            home = "http://" + self.headers["Host"] if "link" in WRONG else os.environ.get("HOME_ADDRESS", "http://shop.example.test")
            try:
                mail(sent["to"], home + "/reset/1")
            except Exception as error:
                return self.say(202, {"sent": False, "why": type(error).__name__})
            return self.say(202, {"sent": True})
        parts = self.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == THINGS and parts[2] == ACT:
            row = next((r for r in HELD["rows"] if str(r["id"]) == parts[1] and r["by"] == self.who()), None)
            if row is None:
                return self.say(404, {"why": "no such " + THING})
            if row["done"] and "twice" not in WRONG:
                return self.say(409, {"why": "this %s is closed already" % THING})
            row["done"] += 1
            row["state"] = "closed"
            keep()
            return self.say(200, row)
        self.say(404, {"why": "not here"})


print("open on", sys.argv[2], flush=True)
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Product).serve_forever()
'''


def write_product(root: Path, small: Small, *wrong: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    words = [small.name, small.things, small.thing, small.act, small.token, list(wrong)]
    # JSON's true and false are not Python's
    (root / "main.py").write_text(_PROGRAM.replace("__WORDS__", f"json.loads({json.dumps(json.dumps(words))})"), encoding="utf-8")
    (root / "README.md").write_text(f"# {small.name}\nMail: MAIL_SERVER, MAIL_PORT (STARTTLS), HOME_ADDRESS.\n", encoding="utf-8")
    return root

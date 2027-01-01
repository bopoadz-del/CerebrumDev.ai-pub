"""The QA Tester generator (step 6) writes the Testing List as chained pytest
tests from the approved plan and the level data, for any product at any level,
and step 8's Tester runs them.

Three invented, unlike products, each a real small web app run through the real
Tester (``run_generated_round``):

- ``sites``: a user signs up, then signs in for a token carried in a header;
  records under a parent; a fixed set; data kept in files in the data folder,
  read through a settings module loaded once per process.
- ``tides``: a plain WSGI app with no framework; no sign-in at all; a route
  that takes query values; a field the product only accepts inside a range.
- ``shelf``: the sign-in is a cookie, sent as a form; a file upload; a delete.

A correct product passes every generated test. The same product with one
planted fault fails the test of the route the fault is in and no other.
"""

from __future__ import annotations

import compileall
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pytest

from app.factory.flow import qa_brief, qa_gen, work_plan
from app.factory.flow.architect_order import ArchitectOrder, OrderCapability
from app.factory.flow.qa_gen import (
    QA_TESTING_MODULE_NAME,
    QaGenError,
    QaGenRefused,
    generate_testing,
    generated_fingerprint,
)
from app.factory.flow.qa_tester import run_generated_round
from app.factory.flow.work_plan import CapabilityPlan, Credential, PlannedFile, PlannedRoute, ReplyId, WorkPlan

LEVELS = ["prototype", "pilot", "production"]
SEED = "7" * 64


def _order(product: str, caps: List[str]) -> ArchitectOrder:
    return ArchitectOrder(
        level="prototype",
        product_name=product,
        capabilities=[
            OrderCapability(id=c, description=f"{c} does its thing", requirements=["the user asked"], origin="user", blocks=[])
            for c in caps
        ],
    )


def _route(method: str, path: str, file: str = "main.py", **facts) -> PlannedRoute:
    return PlannedRoute(method=method, path=path, file=file, purpose=f"{method} {path}", **facts)


# ---- product 1: sites (sign-up, token in a header, records under a parent) --


def _sites_plan() -> WorkPlan:
    site = ReplyId(from_route="POST /sites", field="site_id")
    visit = ReplyId(from_route="POST /sites/{site_id}/visits", field="visit_id")
    who = {"email": "qa@example.org", "password": "long-enough-pass"}
    return WorkPlan(
        files=[PlannedFile(path=p, purpose=p) for p in ("main.py", "store.py", "settings.py")],
        routes=[
            _route("GET", "/health", reply=["ok"], reply_types={"ok": "boolean"}),
            _route("POST", "/users", request=["email", "password"], required=["email", "password"],
                   request_types={"email": "text", "password": "text"}, sample=dict(who),
                   reply=["email"], reply_types={"email": "text"}),
            _route("POST", "/login", request=["email", "password"], required=["email", "password"],
                   request_types={"email": "text", "password": "text"}, sample=dict(who),
                   reply=["token"], reply_types={"token": "text"}, needs_first=["POST /users"]),
            _route("POST", "/forgot", request=["email"], required=["email"], request_types={"email": "text"},
                   sample={"email": who["email"]}, reply=["sent"], reply_types={"sent": "boolean"}, needs_first=["POST /users"]),
            _route("POST", "/reset/{link}", request=["code", "password"], required=["code", "password"],
                   request_types={"code": "text", "password": "text"}, sample={"code": "000000", "password": "another-long-one"},
                   reply=["email"], reply_types={"email": "text"}, needs_first=["POST /forgot"], sent_to_person=["link", "code"]),
            _route("POST", "/sites", request=["name", "floors"], required=["name", "floors"],
                   request_types={"name": "text", "floors": "whole_number"}, sample={"name": "North yard", "floors": 3},
                   reply=["site_id", "name", "floors"],
                   reply_types={"site_id": "id_ref", "name": "text", "floors": "whole_number"}),
            _route("GET", "/sites", reply=["site_id", "name", "floors"],
                   reply_types={"site_id": "id_ref", "name": "text", "floors": "whole_number"},
                   needs_first=["POST /sites"]),
            _route("GET", "/sites/{site_id}", request=["site_id"], required=["site_id"],
                   request_types={"site_id": "id_ref"}, sample={"site_id": "a-site"},
                   reply=["site_id", "name", "floors"],
                   reply_types={"site_id": "id_ref", "name": "text", "floors": "whole_number"},
                   id_sources={"site_id": site}),
            _route("POST", "/sites/{site_id}/visits", request=["kind", "note"], required=["kind"],
                   fixed_set={"kind": ["safety", "progress"]},
                   request_types={"kind": "text", "note": "text"}, sample={"kind": "safety", "note": "gate checked"},
                   reply=["visit_id", "kind", "note"],
                   reply_types={"visit_id": "id_ref", "kind": "text", "note": "text"},
                   id_sources={"site_id": site}),
            _route("GET", "/sites/{site_id}/visits/{visit_id}", reply=["visit_id", "kind", "note"],
                   reply_types={"visit_id": "id_ref", "kind": "text", "note": "text"},
                   id_sources={"site_id": site, "visit_id": visit}),
            _route("POST", "/sites/{site_id}/seal", reply=["site_id", "sealed"],
                   reply_types={"site_id": "id_ref", "sealed": "boolean"},
                   id_sources={"site_id": site}, refuses_sample_person=True),
        ],
        capabilities=[
            CapabilityPlan(capability_id="people", approach="x",
                           routes=["POST /users", "POST /login", "POST /forgot", "POST /reset/{link}"]),
            CapabilityPlan(capability_id="sealing", routes=["POST /sites/{site_id}/seal"], approach="x"),
            CapabilityPlan(capability_id="sites", routes=["POST /sites", "GET /sites", "GET /sites/{site_id}"], approach="x"),
            CapabilityPlan(capability_id="visits", approach="x",
                           routes=["POST /sites/{site_id}/visits", "GET /sites/{site_id}/visits/{visit_id}"]),
        ],
        readiness={"sign_in_route": "POST /login", "health_route": "GET /health",
                   "open_routes": ["GET /health", "POST /users", "POST /login", "POST /forgot", "POST /reset/{link}"]},
        data_dir_setting="SITES_HOME", app_entry="main:app",
        credential=Credential(reply_field="token", header="X-Key", scheme="key"),
    )


_SITES = {
    "settings.py": 'import os\nHOME = os.environ["SITES_HOME"]\n',
    "store.py": '''
import json, os
from settings import HOME
def load(name):
    path = os.path.join(HOME, name + ".json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)
def save(name, data):
    with open(os.path.join(HOME, name + ".json"), "w", encoding="utf-8") as handle:
        json.dump(data, handle)
''',
    "main.py": '''
import re
from threading import Lock
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel
import store
app = FastAPI()
ONE = Lock()
def alone():
    with ONE:  # its files are read and written whole, so one call at a time changes them
        yield
def _user(x_key):
    token = (x_key or "")[len("key "):] if (x_key or "").startswith("key ") else ""
    for user in store.load("users").values():
        if token and user["token"] == token:
            return user
    raise HTTPException(status_code=401, detail="sign in")
@app.get("/health")
def health():
    return {"ok": True}
class Who(BaseModel):
    email: str
    password: str
@app.post("/users", status_code=201, dependencies=[Depends(alone)])
def make_user(b: Who):
    if not re.fullmatch(r"[^@ ]+@[^@ ]+[.][a-z]+", b.email) or len(b.password) < 10:
        raise HTTPException(status_code=422, detail="bad email or password")
    users = store.load("users")
    if b.email in users:
        raise HTTPException(status_code=409, detail="already registered")
    users[b.email] = {"email": b.email, "password": b.password, "token": "tok-%d" % (len(users) + 1)}
    store.save("users", users)
    return {"email": b.email}
@app.post("/login")
def login(b: Who):
    user = store.load("users").get(b.email)
    if not user or user["password"] != b.password:
        raise HTTPException(status_code=401, detail="wrong")
    return {"token": user["token"]}
class Mail(BaseModel):
    email: str
@app.post("/forgot")
def forgot(b: Mail):
    store.save("mailed", {"link-9f": {"email": b.email, "code": "481516"}})
    return {"sent": True}
class New(BaseModel):
    code: str
    password: str
@app.post("/reset/{link}")
def reset(link: str, b: New):
    held = store.load("mailed").get(link)
    if not held or held["code"] != b.code:
        raise HTTPException(status_code=410, detail="this link is not good")
    return {"email": held["email"]}
class Site(BaseModel):
    name: str
    floors: int
@app.post("/sites", status_code=201, dependencies=[Depends(alone)])
def make_site(b: Site, x_key: str | None = Header(default=None)):
    _user(x_key)
    sites = store.load("sites")
    sid = "s%d" % (len(sites) + 1)
    sites[sid] = {"site_id": sid, "name": b.name, "floors": b.floors}
    store.save("sites", sites)
    return sites[sid]
@app.get("/sites")
def list_sites(x_key: str | None = Header(default=None)):
    _user(x_key)
    return list(store.load("sites").values())
@app.get("/sites/{site_id}")
def read_site(site_id: str, x_key: str | None = Header(default=None)):
    _user(x_key)
    sites = store.load("sites")
    if site_id not in sites:
        raise HTTPException(status_code=404, detail="no site")
    return sites[site_id]
class Visit(BaseModel):
    kind: str
    note: str = ""
@app.post("/sites/{site_id}/visits", status_code=201, dependencies=[Depends(alone)])
def make_visit(site_id: str, b: Visit, x_key: str | None = Header(default=None)):
    _user(x_key)
    if site_id not in store.load("sites"):
        raise HTTPException(status_code=404, detail="no site")
    if b.kind not in ("safety", "progress"):
        raise HTTPException(status_code=422, detail="kind")
    visits = store.load("visits")
    vid = "v%d" % (len(visits) + 1)
    visits[vid] = {"visit_id": vid, "site": site_id, "kind": b.kind, "note": b.note}
    store.save("visits", visits)
    return visits[vid]
@app.post("/sites/{site_id}/seal")
def seal_site(site_id: str, x_key: str | None = Header(default=None)):
    if _user(x_key)["email"] != "chief@example.org":
        raise HTTPException(status_code=403, detail="the chief only")
    return {"site_id": site_id, "sealed": True}
@app.get("/sites/{site_id}/visits/{visit_id}")
def read_visit(site_id: str, visit_id: str, x_key: str | None = Header(default=None)):
    _user(x_key)
    visit = store.load("visits").get(visit_id)
    if not visit or visit["site"] != site_id:
        raise HTTPException(status_code=404, detail="no visit")
    return visit
''',
}


# ---- product 2: tides (no sign-in, query values, a range the product holds) -


def _tides_plan() -> WorkPlan:
    reading = ReplyId(from_route="POST /readings", field="reading_id")
    return WorkPlan(
        files=[PlannedFile(path="app.py", purpose="app")],
        routes=[
            _route("GET", "/", file="app.py"),
            _route("POST", "/readings", file="app.py", request=["station", "metres", "taken_on"],
                   required=["station", "metres"],
                   request_types={"station": "text", "metres": "number", "taken_on": "date"},
                   sample={"station": "pier-2", "metres": 1.25, "taken_on": "2024-03-09"},
                   reply=["reading_id", "station", "metres"],
                   reply_types={"reading_id": "id_ref", "station": "text", "metres": "number"}),
            _route("GET", "/readings/{reading_id}", file="app.py", request=["reading_id"], required=["reading_id"],
                   request_types={"reading_id": "id_ref"}, sample={"reading_id": 1},
                   reply=["reading_id", "station", "metres"],
                   reply_types={"reading_id": "id_ref", "station": "text", "metres": "number"},
                   id_sources={"reading_id": reading}),
            _route("GET", "/search", file="app.py", request=["station"], required=["station"],
                   request_types={"station": "text"}, sample={"station": "pier-2"},
                   reply=["matches"], reply_types={"matches": "list"}, needs_first=["POST /readings"]),
        ],
        capabilities=[CapabilityPlan(capability_id="log", approach="x",
                                     routes=["POST /readings", "GET /readings/{reading_id}", "GET /search"])],
        readiness={"page_route": "GET /",
                   "open_routes": ["GET /", "POST /readings", "GET /readings/{reading_id}", "GET /search"]},
        data_dir_setting="TIDES_DIR", app_entry="app:app",
    )


# A plain WSGI app, with no framework: the Tester must run a product whatever
# way its web app is called.
_TIDES = {
    "app.py": '''
import datetime, json
import threading
from urllib.parse import parse_qs
R = {}
ONE = threading.Lock()
def _answer(start_response, status, body, kind="application/json"):
    data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
    start_response(status, [("Content-Type", kind), ("Content-Length", str(len(data)))])
    return [data]
def app(environ, start_response):
    method, path = environ["REQUEST_METHOD"], environ.get("PATH_INFO", "")
    if (method, path) == ("GET", "/"):
        return _answer(start_response, "200 OK", "<h1>Tides</h1>", "text/html")
    if (method, path) == ("POST", "/readings"):
        try:
            sent = json.loads(environ["wsgi.input"].read(int(environ.get("CONTENT_LENGTH") or 0)) or b"{}")
            station, metres = sent["station"], float(sent["metres"])
            datetime.date.fromisoformat(sent.get("taken_on", "2024-01-01"))
        except (KeyError, ValueError, TypeError):
            return _answer(start_response, "422 Unprocessable Entity", {"detail": "bad reading"})
        if not 0 <= metres <= 15:
            return _answer(start_response, "422 Unprocessable Entity", {"detail": "metres out of range"})
        rid = len(R) + 1
        R[rid] = {"reading_id": rid, "station": station, "metres": metres}
        return _answer(start_response, "201 Created", R[rid])
    if method == "GET" and path.startswith("/readings/"):
        key = path.rsplit("/", 1)[1]
        if not key.isdigit() or int(key) not in R:
            return _answer(start_response, "404 Not Found", {"detail": "no reading"})
        return _answer(start_response, "200 OK", R[int(key)])
    if (method, path) == ("GET", "/search"):
        station = parse_qs(environ.get("QUERY_STRING", "")).get("station")
        if not station:
            return _answer(start_response, "422 Unprocessable Entity", {"detail": "station"})
        return _answer(start_response, "200 OK", {"matches": [r for r in R.values() if r["station"] == station[0]]})
    return _answer(start_response, "404 Not Found", {"detail": "no route"})
def _in_turn(whole):
    def one_at_a_time(environ, start_response):
        with ONE:  # a number taken from a count is right only when nobody counts meanwhile
            return whole(environ, start_response)
    return one_at_a_time
app = _in_turn(app)
''',
}


# ---- product 3: shelf (cookie sign-in sent as a form, an upload, a delete) --


def _shelf_plan() -> WorkPlan:
    paper = ReplyId(from_route="POST /papers", field="paper_id")
    return WorkPlan(
        files=[PlannedFile(path="shelf.py", purpose="app")],
        routes=[
            _route("POST", "/session", file="shelf.py", request=["name"], required=["name"],
                   request_types={"name": "text"}, sample={"name": "Rana"}, sent_as="form",
                   reply=["name"], reply_types={"name": "text"}),
            _route("POST", "/papers", file="shelf.py", request=["title", "scan"], required=["title", "scan"],
                   request_types={"title": "text", "scan": "file"}, sent_as="multipart",
                   sample={"title": "Deed", "scan": {"filename": "deed.csv", "content": "a,b\n1,2\n"}},
                   reply=["paper_id", "title", "size"],
                   reply_types={"paper_id": "id_ref", "title": "text", "size": "whole_number"}),
            _route("GET", "/papers/{paper_id}", file="shelf.py", reply=["paper_id", "title", "size"],
                   reply_types={"paper_id": "id_ref", "title": "text", "size": "whole_number"},
                   id_sources={"paper_id": paper}),
            _route("DELETE", "/papers/{paper_id}", file="shelf.py", reply=["removed"],
                   reply_types={"removed": "boolean"}, id_sources={"paper_id": paper}),
            _route("POST", "/papers/{paper_id}/shred", file="shelf.py", reply=["shredded"],
                   reply_types={"shredded": "boolean"}, id_sources={"paper_id": paper}, refuses_sample_person=True),
        ],
        capabilities=[
            CapabilityPlan(capability_id="shredding", approach="x", routes=["POST /papers/{paper_id}/shred"]),
            CapabilityPlan(capability_id="papers", approach="x",
                           routes=["POST /papers", "GET /papers/{paper_id}", "DELETE /papers/{paper_id}"]),
        ],
        readiness={"sign_in_route": "POST /session", "open_routes": ["POST /session"]},
        data_dir_setting="SHELF_ROOT", app_entry="shelf:app",
    )


_SHELF = {
    "shelf.py": '''
from urllib.parse import quote
from fastapi import Cookie, FastAPI, File, Form, HTTPException, Response, UploadFile
app = FastAPI()
PAPERS = {}
def _reader(seat):
    if not seat:
        raise HTTPException(status_code=403, detail="no session")
@app.post("/session")
def session(response: Response, name: str = Form(...)):
    response.set_cookie("seat", "seat-of-" + quote(name))
    return {"name": name}
@app.post("/papers", status_code=201)
async def add(title: str = Form(...), scan: UploadFile = File(...), seat: str | None = Cookie(default=None)):
    _reader(seat)
    if not (scan.filename or "").endswith(".csv"):
        raise HTTPException(status_code=422, detail="csv only")
    pid = "paper-%d" % (len(PAPERS) + 1)
    PAPERS[pid] = {"paper_id": pid, "title": title, "size": len(await scan.read())}
    return PAPERS[pid]
@app.get("/papers/{paper_id}")
def read(paper_id: str, seat: str | None = Cookie(default=None)):
    _reader(seat)
    if paper_id not in PAPERS:
        raise HTTPException(status_code=404, detail="no paper")
    return PAPERS[paper_id]
@app.delete("/papers/{paper_id}")
def remove(paper_id: str, seat: str | None = Cookie(default=None)):
    _reader(seat)
    if PAPERS.pop(paper_id, None) is None:
        raise HTTPException(status_code=404, detail="no paper")
    return {"removed": True}
@app.post("/papers/{paper_id}/shred")
def shred(paper_id: str, seat: str | None = Cookie(default=None)):
    _reader(seat)
    if seat != "seat-of-Keeper":
        raise HTTPException(status_code=403, detail="the keeper only")
    return {"shredded": PAPERS.pop(paper_id, None) is not None}
''',
}


@dataclass(frozen=True)
class _Product:
    name: str
    plan: Callable[[], WorkPlan]
    files: Dict[str, str]
    caps: List[str]
    level: str


PRODUCTS = {
    "sites": _Product("sites", _sites_plan, _SITES, ["people", "sealing", "sites", "visits"], "pilot"),
    "tides": _Product("tides", _tides_plan, _TIDES, ["log"], "prototype"),
    "shelf": _Product("shelf", _shelf_plan, _SHELF, ["shredding", "papers"], "production"),
}


# ---- running a product through the real Tester ------------------------------


@dataclass
class _Start:
    argv: list
    port: int
    health: str


@dataclass
class _Build:
    build_id: str
    round: int
    status: str
    start: Optional[_Start]


def _run(tmp_path: Path, product: _Product, files: Optional[Dict[str, str]] = None, plan: Optional[WorkPlan] = None,
         stories=(), clock_start: Optional[str] = None):
    root = tmp_path / "product"
    root.mkdir()
    for name, text in (files or product.files).items():
        (root / name).write_text(text, encoding="utf-8")
    # The product's own test settings and fixtures must never reach the Tester.
    (root / "conftest.py").write_text("raise RuntimeError('the product conftest was loaded')\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\naddopts = --no-such-option\n", encoding="utf-8")
    qa = tmp_path / "qa"
    qa.mkdir()
    gen = generate_testing(plan or product.plan(), _order(product.name, product.caps), product.level, SEED, stories, clock_start)
    build = _Build(build_id="b" * 32, round=1, status="BUILT", start=_Start(argv=["x"], port=8000, health="/health"))
    outcome = run_generated_round(build, 1, root, qa, gen.module_text, [e["id"] for e in gen.manifest], fingerprint="f" * 64, tests_timeout_s=300)
    assert outcome.could_not_run is False, outcome.receipt.reason
    return outcome.receipt


def _name(result) -> str:
    return result.item_id.rsplit("::", 1)[-1]


def _failed(receipt) -> set:
    return {_name(r) for r in receipt.results if r.ran and r.unmet}


def _not_run(receipt) -> set:
    return {_name(r) for r in receipt.results if not r.ran}


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_correct_product_passes_every_generated_test(tmp_path, name):
    product = PRODUCTS[name]
    receipt = _run(tmp_path, product)
    said = [(r.item_id, r.unmet) for r in receipt.results if r.unmet]
    assert receipt.status == "PASS", f"the correct {name} product did not pass: {said}"
    assert len(receipt.results) == len(product.plan().routes) + 3
    assert not _not_run(receipt)


@pytest.mark.parametrize("status,held", [(409, "PASS"), (401, "PASS"), (422, "FAIL")])
def test_a_rule_that_keeps_a_person_from_their_own_record_is_a_refusal(tmp_path, status, held):
    """The maintenance pilot of 25 December was held for a right answer: 409, a budget is locked by somebody else."""
    product = PRODUCTS["sites"]
    said = 'raise HTTPException(status_code=403, detail="the chief only")'
    assert said in product.files["main.py"]
    receipt = _run(tmp_path, product, files={**product.files, "main.py": product.files["main.py"].replace(said, said.replace("403", str(status)))})
    assert receipt.status == held and _failed(receipt) == (set() if held == "PASS" else {"test_route_post_sites_site_id_seal"})


# Each fault sits in one route. (product, file, old, new, the one test that fails)
_FAULTS = {
    "a reply field of the wrong type": (
        "sites", "main.py", 'return {"ok": True}', 'return {"ok": "yes"}', "test_route_get_health"),
    "a required field that is not held": (
        "sites", "main.py", "class Visit(BaseModel):\n    kind: str\n", 'class Visit(BaseModel):\n    kind: str = "safety"\n',
        "test_route_post_sites_site_id_visits"),
    "a fixed set that is not held": (
        "sites", "main.py", 'if b.kind not in ("safety", "progress"):', "if False:",
        "test_route_post_sites_site_id_visits"),
    "a record stored with another value than was sent": (
        "sites", "main.py", '"name": b.name, "floors": b.floors}', '"name": b.name, "floors": b.floors + 1}',
        "test_route_post_sites"),
    "a protected route left open": (
        "sites", "main.py", "def list_sites(x_key: str | None = Header(default=None)):\n    _user(x_key)\n",
        "def list_sites(x_key: str | None = Header(default=None)):\n", "test_route_get_sites"),
    "a reply that leaves a declared field out": (
        "sites", "main.py", "        raise HTTPException(status_code=404, detail=\"no visit\")\n    return visit\n",
        "        raise HTTPException(status_code=404, detail=\"no visit\")\n    return {\"visit_id\": visit_id, \"kind\": visit[\"kind\"]}\n",
        "test_route_get_sites_site_id_visits_visit_id"),
    "a route that breaks on its own sample": (
        "tides", "app.py", '{"matches": [r for r in R.values() if r["station"] == station[0]]})',
        '{"matches": [r for r in R.values() if r["no_such_key"] == station[0]]})', "test_route_get_search"),
    "a record that cannot be read back": (
        "tides", "app.py", "        if not key.isdigit() or int(key) not in R:\n", "        if True:\n",
        "test_route_get_readings_reading_id"),
    "a delete that removes nothing and says so": (
        "shelf", "shelf.py", '    return {"removed": True}', '    return {"removed": "done"}',
        "test_route_delete_papers_paper_id"),
    "a route for another person that lets the signed-in person in": (
        "sites", "main.py", '    if _user(x_key)["email"] != "chief@example.org":\n', "    if not _user(x_key):\n",
        "test_route_post_sites_site_id_seal"),
    "a route for another person, behind a cookie, that lets the signed-in person in": (
        "shelf", "shelf.py", '    if seat != "seat-of-Keeper":\n', "    if False:\n", "test_route_post_papers_paper_id_shred"),
    "a route for another person that anyone can call with no sign-in": (
        "shelf", "shelf.py", '    _reader(seat)\n    if seat != "seat-of-Keeper":\n', '    if seat == "seat-of-Rana":\n',
        "test_route_post_papers_paper_id_shred"),
    "a way back in that takes any link and code": (
        "sites", "main.py", '    if not held or held["code"] != b.code:\n        raise HTTPException(status_code=410, detail="this link is not good")\n    return {"email": held["email"]}',
        '    return {"email": "anyone"}', "test_route_post_reset_link"),
    "a way back in that breaks on a link it does not know": (
        "sites", "main.py", '    if not held or held["code"] != b.code:', '    if held["code"] != b.code:', "test_route_post_reset_link"),
    "an upload whose size is not counted": (
        "shelf", "shelf.py", "    return PAPERS[pid]\n@app.get", '    return {**PAPERS[pid], "size": "big"}\n@app.get',
        "test_route_post_papers"),
}


@pytest.mark.parametrize("fault", list(_FAULTS))
def test_one_planted_fault_fails_the_test_of_its_route(tmp_path, fault):
    name, file, old, new, expected = _FAULTS[fault]
    product = PRODUCTS[name]
    assert old in product.files[file], f"the anchor of {fault!r} is not in the product"
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert receipt.status == "FAIL"
    failed = _failed(receipt)
    assert expected in failed, f"{fault}: {expected} did not fail; failed: {failed}"
    # A read route's own fault is also seen by the read-back of the route that
    # makes the record; no other route's test fails.
    # Two of the faults make a route answer 500, which the one test of odd values sees as well.
    makers = {"test_route_get_readings_reading_id": {"test_route_post_readings"}, "test_route_get_search": {qa_gen.ODD_TEST_ID},
              "test_route_post_reset_link": {qa_gen.ODD_TEST_ID}}
    assert failed - {expected} <= makers.get(expected, set()), f"{fault}: also failed {failed - {expected}}"


@pytest.mark.parametrize(
    "name, file, old, new, broken",
    [
        ("sites", "main.py", 'return {"token": user["token"]}', 'raise HTTPException(status_code=500, detail="x")',
         "test_route_post_login"),
        ("shelf", "shelf.py", '    response.set_cookie("seat", "seat-of-" + quote(name))\n    return {"name": name}',
         '    raise HTTPException(status_code=500, detail="x")', "test_route_post_session"),
    ],
)
def test_a_broken_sign_in_fails_once_and_the_routes_behind_it_are_not_run(tmp_path, name, file, old, new, broken):
    product = PRODUCTS[name]
    assert old in product.files[file]
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert receipt.status == "FAIL"
    assert _failed(receipt) - {qa_gen.ODD_TEST_ID} == {broken}
    not_run = [r for r in receipt.results if not r.ran]
    assert not_run, "no route behind the sign-in was recorded as not run"
    assert all(u.startswith("not run:") for r in not_run for u in r.unmet)
    assert all(broken.replace("test_route_", "").split("_", 1)[0].upper() in u for r in not_run for u in r.unmet)


@pytest.mark.parametrize(
    "name, file, old, new, broken",
    [
        ("sites", "main.py", '    return list(store.load("sites").values())', "    return None", "test_route_get_sites"),
        ("tides", "app.py", '{"matches": [r for r in R.values() if r["station"] == station[0]]})', "None)",
         "test_route_get_search"),
        ("sites", "main.py", 'return {"ok": True}', 'return "ok"', "test_route_get_health"),
        ("shelf", "shelf.py", '    return {"removed": True}', '    return "removed"', "test_route_delete_papers_paper_id"),
    ],
)
def test_a_reply_that_is_nothing_or_a_bare_word_fails_the_test_of_its_route(tmp_path, name, file, old, new, broken):
    """Where the plan declares what a reply carries, a reply of null or of a bare word carries
    none of it: the route's test fails, and says what came."""
    product = PRODUCTS[name]
    assert old in product.files[file]
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert receipt.status == "FAIL"
    assert _failed(receipt) == {broken}
    said = next(r for r in receipt.results if _name(r) == broken).unmet
    assert any("come in an object or a list of objects" in u for u in said), said


@pytest.mark.parametrize(
    "name, file, old, new, unseen",
    [
        ("sites", "main.py", 'return {"ok": True}', 'return {"ok": None}', "test_route_get_health"),
        ("shelf", "shelf.py", '    return {"removed": True}', '    return {"removed": None}', "test_route_delete_papers_paper_id"),
        ("sites", "main.py", '    return list(store.load("sites").values())', "    return []", "test_route_get_sites"),
    ],
)
def test_a_declared_field_that_is_null_or_an_empty_list_shows_nothing_and_is_not_run(tmp_path, name, file, old, new, unseen):
    """A reply that carries a declared field as null, or a list with no record in it, is no fault of
    the product's, and it shows none of what the route should show: the test is not run, not held."""
    product = PRODUCTS[name]
    assert old in product.files[file]
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert not _failed(receipt)
    assert _not_run(receipt) == {unseen}
    said = next(r for r in receipt.results if _name(r) == unseen).unmet
    assert all(u.startswith("not run:") and "shows" in u for u in said), said


# ---- generality: any product at any level ------------------------------------


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("level", LEVELS)
def test_generator_writes_a_valid_module_and_manifest_for_any_product_and_level(tmp_path, name, level):
    product = PRODUCTS[name]
    plan = product.plan()
    gen = generate_testing(plan, _order(name, product.caps), level, seed=SEED)
    module_path = tmp_path / QA_TESTING_MODULE_NAME
    module_path.write_text(gen.module_text, encoding="utf-8")
    assert compileall.compile_file(str(module_path), quiet=1)
    covered = {c["capability_id"] for e in gen.manifest for c in e["covers"] if c.get("capability_id")}
    # The test of a route that refuses the sample person shows the refusal only:
    # it covers no target, and a capability with no other route has none covered.
    refusing = {r.key() for r in plan.routes if r.refuses_sample_person}
    assert covered == {c.capability_id for c in plan.capabilities if set(c.routes) - refusing}
    assert all(e["covers"] == [] for e in gen.manifest if e["id"] in qa_gen._test_names(refusing).values())
    route_tests = [e["id"] for e in gen.manifest if e["id"].startswith("test_route_")]
    assert len(route_tests) == len(set(route_tests)) == len(plan.routes)
    for entry in gen.manifest:
        assert f"\ndef {entry['id']}(" in gen.module_text, f"the manifest names {entry['id']}, which the module lacks"
    for token in ('"kind": "http"', '"kind": "command"', "body_contains", "json_path_equals", "CLOSE_DECLARATION"):
        assert token not in gen.module_text


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_plan_of_each_product_meets_the_plan_rules_and_the_fingerprint_is_stable(name):
    product = PRODUCTS[name]
    assert list(work_plan._check_field_facts(product.plan())) == []
    a = generate_testing(product.plan(), _order(name, product.caps), product.level, seed=SEED)
    b = generate_testing(product.plan(), _order(name, product.caps), product.level, seed=SEED)
    assert generated_fingerprint(a.module_text, a.manifest) == generated_fingerprint(b.module_text, b.manifest)
    other = generate_testing(product.plan(), _order(name, product.caps), product.level, seed="8" * 64)
    assert generated_fingerprint(a.module_text, a.manifest) != generated_fingerprint(other.module_text, other.manifest)


# ---- the plan rules name what a plan lacks (step 4 sends it to the Writer) ---


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("level", LEVELS)
def test_every_cover_of_a_generated_test_is_a_target_of_the_order(name, level):
    """A route test covers each requirement the order gives its capabilities and
    nothing the order does not have: a capability the Architect added with no
    requirement of the user's gives its routes one, its description; one with two
    gives two."""
    product = PRODUCTS[name]
    order = _order(name, product.caps)
    none, two = product.caps[0], product.caps[-1]
    caps = [
        cap.model_copy(update={"requirements": ["first ask", "second ask"] if cap.id == two else [] if cap.id == none
                               else cap.requirements})
        for cap in order.capabilities
    ]
    order = order.model_copy(update={"capabilities": caps})
    gen = generate_testing(product.plan(), order, level, seed=SEED)
    targets = {t.key for t in qa_brief.coverage_targets(order, level)}
    covers = [c for entry in gen.manifest for c in entry["covers"]]
    assert covers and all(qa_brief.cover_key(qa_brief.Cover(**c)) in targets for c in covers)
    by_cap = {cap_id: {c["requirement"] for c in covers if c["capability_id"] == cap_id} for cap_id in product.caps}
    if none != two:
        reached = any(c.capability_id == none and not _by_key(product.plan(), key).refuses_sample_person
                      for c in product.plan().capabilities for key in c.routes)
        assert by_cap[none] == ({0} if reached else set()) and by_cap[two] == {0, 1}
    else:
        assert by_cap[two] == {0, 1}


def _by_key(plan: WorkPlan, key: str) -> PlannedRoute:
    return next(r for r in plan.routes if r.key() == key)


_PLAN_FAULTS = [
    ("sites", lambda p: _by_key(p, "POST /sites").sample.clear(), "gives no sample request"),
    ("tides", lambda p: _by_key(p, "GET /search").sample.clear(), "gives no sample request"),
    ("sites", lambda p: _by_key(p, "POST /sites").sample.update(floors="three"), "is not of its declared type whole_number"),
    ("tides", lambda p: _by_key(p, "POST /readings").sample.update(metres="deep"), "is not of its declared type number"),
    ("sites", lambda p: _by_key(p, "POST /sites/{site_id}/visits").sample.update(kind="social"), "is not one of its fixed set"),
    ("shelf", lambda p: _by_key(p, "POST /papers").sample.pop("scan"), "sample leaves out required field(s): scan"),
    ("sites", lambda p: _by_key(p, "POST /users").sample.pop("password"), "sample leaves out required field(s): password"),
    ("sites", lambda p: _by_key(p, "POST /sites").sample.update(colour="red"), "which the route does not take"),
    ("shelf", lambda p: setattr(_by_key(p, "POST /papers"), "sent_as", "json"), "is not sent as multipart"),
    ("shelf", lambda p: _by_key(p, "POST /papers").sample.update(scan="deed.csv"), "is not of its declared type file"),
    ("sites", lambda p: _by_key(p, "POST /login").needs_first.append("POST /nobody"), "which is not a route"),
    ("tides", lambda p: _by_key(p, "GET /search").needs_first.append("GET /nowhere"), "which is not a route"),
    ("sites", lambda p: _by_key(p, "POST /users").needs_first.append("POST /login"), "must come before itself"),
    ("tides", lambda p: _by_key(p, "POST /readings").needs_first.append("GET /search"), "must come before itself"),
    ("sites", lambda p: setattr(p.credential, "reply_field", "ticket"), "is not a reply field of the sign-in route"),
    ("sites", lambda p: p.readiness.pop("sign_in_route"), "declares a credential but no sign_in_route"),
    ("sites", lambda p: setattr(p.credential, "scheme", "key "), "is not one word"),
    ("sites", lambda p: setattr(p.credential, "scheme", "my key"), "is not one word"),
    ("sites", lambda p: setattr(_by_key(p, "GET /health"), "refuses_sample_person", True), "nobody is signed in"),
    ("tides", lambda p: setattr(_by_key(p, "GET /search"), "refuses_sample_person", True), "nobody is signed in"),
    ("shelf", lambda p: setattr(_by_key(p, "POST /session"), "refuses_sample_person", True), "nobody is signed in"),
    ("sites", lambda p: setattr(_by_key(p, "POST /sites"), "refuses_sample_person", True),
     "another route needs it first or takes an id"),
    ("shelf", lambda p: setattr(_by_key(p, "POST /papers"), "refuses_sample_person", True),
     "another route needs it first or takes an id"),
    ("sites", lambda p: setattr(_by_key(p, "POST /reset/{link}"), "sent_to_person", ["code"]), "goes in sent_to_person"),
    ("sites", lambda p: _by_key(p, "POST /reset/{link}").sent_to_person.append("colour"), "neither a path parameter nor a request field"),
    ("sites", lambda p: _by_key(p, "GET /sites/{site_id}").sent_to_person.append("site_id"), "both an id source and sent_to_person"),
    ("sites", lambda p: _by_key(p, "POST /reset/{link}").id_sources.update(link=ReplyId(from_route="POST /forgot", field="sent")),
     "name it in sent_to_person instead"),
    ("sites", lambda p: _by_key(p, "POST /sites").needs_first.append("POST /reset/{link}"), "which no test holds"),
    ("sites", lambda p: setattr(p, "data_dir_setting", None), "names no data-folder setting"),
    ("shelf", lambda p: setattr(p, "app_entry", "shelf"), "is not of the form 'module:attr'"),
    ("tides", lambda p: _by_key(p, "GET /readings/{reading_id}").id_sources.clear(), "names no id source for it"),
    ("sites", lambda p: _by_key(p, "GET /sites/{site_id}").reply_types.pop("name"), "declares no type for reply field(s): name"),
]


@pytest.mark.parametrize("name, mutate, needle", _PLAN_FAULTS)
def test_a_plan_that_leaves_a_fact_out_is_named_by_the_plan_rules(name, mutate, needle):
    plan = PRODUCTS[name].plan()
    mutate(plan)
    faults = list(work_plan._check_field_facts(plan))
    assert any(needle in fault for fault in faults), faults


# ---- refusals at step 6: a QA fault, never a Writer product fault ------------


@pytest.mark.parametrize(
    "name, mutate, needle",
    [
        ("sites", lambda p: setattr(p, "routes", []), "no route to test"),
        ("tides", lambda p: setattr(p, "data_dir_setting", None), "no data-folder setting"),
        ("shelf", lambda p: setattr(p, "app_entry", None), "no app entry"),
        ("sites", lambda p: setattr(p, "capabilities", []), "maps no capability"),
        ("tides", lambda p: _by_key(p, "POST /readings").request_types.pop("station"), "declares no type"),
        ("shelf", lambda p: _by_key(p, "GET /papers/{paper_id}").id_sources.clear(), "with no id source"),
    ],
)
def test_a_plan_that_lacks_a_needed_fact_is_refused_and_held(name, mutate, needle):
    product = PRODUCTS[name]
    plan = product.plan()
    mutate(plan)
    with pytest.raises(QaGenRefused) as err:
        generate_testing(plan, _order(name, product.caps), product.level, seed=SEED)
    assert needle in str(err.value)


@pytest.mark.parametrize("name, level", [("sites", "beta"), ("tides", "")])
def test_an_unknown_level_is_refused_before_anything_is_generated(name, level):
    product = PRODUCTS[name]
    with pytest.raises(QaGenError) as err:
        generate_testing(product.plan(), _order(name, product.caps), level, seed=SEED)
    assert not isinstance(err.value, QaGenRefused) and "unknown build level" in str(err.value)


@pytest.mark.parametrize(
    "name, maker, reader",
    [
        ("shelf", "POST /papers", "GET /papers/{paper_id}"),
        ("sites", "POST /sites", "GET /sites/{site_id}"),
        ("sites", "POST /sites/{site_id}/visits", "GET /sites/{site_id}/visits/{visit_id}"),
    ],
)
def test_a_record_is_read_back_by_the_get_route_that_ends_in_its_own_id(name, maker, reader):
    """Whatever order the plan lists its routes in: never a route that writes,
    never a route that only passes through the record to reach another."""
    plan = PRODUCTS[name].plan()
    assert qa_gen._read_of(plan)[maker] == {"route": reader, "param": _by_key(plan, reader).path.rsplit("{", 1)[1][:-1]}
    plan.routes.reverse()
    assert qa_gen._read_of(plan)[maker]["route"] == reader


# ---- the plan's text says what a test does before each call -----------------


def _calls_made(plan: WorkPlan, product: _Product, key: str) -> List[str]:
    """What the generated test of ``key`` really sends, up to ``key`` itself."""
    made = generate_testing(plan, _order(product.name, product.caps), product.level, SEED)
    module: Dict[str, object] = {"__name__": "generated"}
    exec(compile(made.module_text, "generated", "exec"), module)
    sent: List[str] = []

    class _Reply:
        status_code = 200

        def __init__(self, route):
            self.route = route

        def json(self):
            return {field: "x" for field in self.route["reply_types"]}

    def send(client, route, ids, body, headers, as_planned=True):
        sent.append(next(k for k, r in module["ROUTES"].items() if r is route))
        return _Reply(route)

    module["_send"] = send
    try:
        module["_exercise"](None, key)
    except (AssertionError, AttributeError):
        pass  # this product answers anything with "x": only the order of the calls is looked at
    return sent[: sent.index(key)]


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_plan_line_of_a_route_names_the_calls_its_test_really_makes(name):
    product = PRODUCTS[name]
    plan = product.plan()
    text = work_plan.render_plan(plan, _order(product.name, product.caps))
    for route in plan.routes:
        key = route.key()
        calls = _calls_made(plan, product, key)
        assert work_plan.called_before(plan, key) == calls
        line = next(row for row in text.splitlines() if row.startswith(f"- `{key}` ->"))
        said = f"Its test calls only this before it: {', '.join(calls)}."
        assert (said in line) if calls else ("Its test calls" not in line)


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_plan_line_of_a_route_gives_every_field_its_type(name):
    """The Writer builds from this text and the tests check the types."""
    product = PRODUCTS[name]
    plan = product.plan()
    text = work_plan.render_plan(plan, _order(product.name, product.caps))
    for route in plan.routes:
        line = next(row for row in text.splitlines() if row.startswith(f"- `{route.key()}` ->"))
        for field, kind in {**route.request_types, **route.reply_types}.items():
            assert f"{field} ({kind})" in line
        assert (f" Required: {', '.join(route.required)}." in line) if route.required else ("Required:" not in line)


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_plan_whose_routes_wait_on_each_other_still_has_a_text(name):
    plan = PRODUCTS[name].plan()
    plan.readiness["open_routes"] = [route.key() for route in plan.routes]
    for route in plan.routes:
        route.needs_first, route.id_sources = [], {}
    first, second = plan.routes[0], plan.routes[-1]
    first.needs_first, second.needs_first = [second.key()], [first.key()]
    assert work_plan.called_before(plan, first.key()) == [second.key()]
    assert work_plan.called_before(plan, second.key()) == [first.key()]


@pytest.mark.parametrize("one,other,name", [
    ("/stock-count", "/stock/count", "test_route_get_stock_count"),
    ("/visits/{day}", "/visits/day", "test_route_get_visits_day"),
])
def test_two_routes_whose_names_read_alike_are_each_tried(one, other, name):
    """The two tests had one name, so the second stood in the place of the first."""
    keys = [f"GET {one}", f"GET {other}", "GET /health"]
    names = qa_gen._test_names(keys)
    assert names == {keys[0]: name, keys[1]: f"{name}__2", keys[2]: "test_route_get_health"}
    plan = WorkPlan(files=[PlannedFile(path="main.py", purpose="app")], routes=[
        PlannedRoute(method="GET", path=path, file="main.py", purpose="shows", reply=["ok"], reply_types={"ok": "boolean"})
        for path in (one, other)
    ], capabilities=[], data_dir_setting="DATA_DIR", app_entry="main:app")
    ids = [entry["id"] for entry in qa_gen._manifest(plan, _order("a shop", []), "prototype", [])]
    text = qa_gen._module_text(qa_gen._spec(plan, _order("a shop", []), "prototype", "7" * 64, []))
    assert ids[:2] == [name, f"{name}__2"] and all(text.count(f"def {test}(client)") == 1 for test in ids[:2])

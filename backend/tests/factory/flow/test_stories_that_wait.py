"""Stories that wait, that send a call at once to one record, and that send somebody away: each on
two right products that really run, a kiln (ASGI, a week's wait) and casks (WSGI, a month's).

Written by a grader who had only the order and the code; each of them failed a right product, or
let a fault pass, before it was mended.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.factory.flow import fault_sorting, qa_story
from app.factory.flow.qa_story import Story
from app.factory.flow.work_plan import CapabilityPlan, Credential, PlannedFile, ReplyId, WorkPlan

from .test_qa_gen import _Product, _route, _run, _name

KILN = '''
import threading, time as clock
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, HTTPException, Header
from pydantic import BaseModel
app, F, P, L = FastAPI(), {}, {}, threading.Lock()
WAIT, SLOW = timedelta(days=7), __SLOW__
class Who(BaseModel):
    name: str
class New(BaseModel):
    label: str
    lit_at: datetime
@app.get("/up")


def up(): return {"ok": True}
@app.post("/potters", status_code=201)


def person(b: Who):
    i = "p%d" % (len(P) + 1); P[i] = {"potter_id": i, "name": b.name, "closed": False}; return P[i]
@app.post("/enter")


def enter(b: Who):
    for p in P.values():
        if p["name"] == b.name and not p["closed"]: return {"token": "t-" + p["potter_id"]}
    raise HTTPException(401, "no")
@app.post("/potters/{potter_id}/close")


def close(potter_id: str):
    P[potter_id]["closed"] = True; return P[potter_id]
@app.get("/mine")


def mine(x_key: str | None = Header(default=None)):
    p = P.get((x_key or "")[2:])
    if not p or p["closed"]: raise HTTPException(401, "no")
    return {"name": p["name"]}
@app.post("/firings", status_code=201)


def make(b: New):
    i = "f%d" % (len(F) + 1)
    F[i] = {"firing_id": i, "label": b.label, "lit_at": b.lit_at.isoformat(), "left": 10, "made": datetime.now(timezone.utc)}
    clock.sleep(SLOW)
    return show(i)


def show(i): return {k: F[i][k] for k in ("firing_id", "label", "lit_at", "left")}
@app.get("/firings/{firing_id}")


def read(firing_id: str): return show(firing_id)
@app.post("/firings/{firing_id}/open")


def open_(firing_id: str):
    if datetime.now(timezone.utc) - F[firing_id]["made"] < WAIT: raise HTTPException(409, "too hot")
    return show(firing_id)
@app.post("/firings/{firing_id}/take")


def take(firing_id: str):
    with L:
        clock.sleep(0.05); F[firing_id]["left"] -= 1
        return show(firing_id)
'''
CASKS = '''
import json, threading, time as clock
from datetime import datetime, timedelta, timezone
F, P, L = {}, {}, threading.Lock()
WAIT, SLOW = timedelta(days=30), __SLOW__


def say(start, status, body):
    d = json.dumps(body).encode(); start(status, [("Content-Type", "application/json"), ("Content-Length", str(len(d)))]); return [d]


def show(i): return {k: F[i][k] for k in ("cask_id", "wood", "filled_at", "litres")}


def app(env, start):
    m, parts = env["REQUEST_METHOD"], env["PATH_INFO"].strip("/").split("/")
    try: b = json.loads(env["wsgi.input"].read(int(env.get("CONTENT_LENGTH") or 0)) or b"{}")
    except ValueError: b = {}
    try:
        if parts == ["alive"]: return say(start, "200 OK", {"ok": True})
        if (m, parts) == ("POST", ["hands"]):
            i = len(P) + 1; P[i] = {"hand_id": i, "alias": b["alias"], "closed": False}; return say(start, "201 Created", P[i])
        if (m, parts) == ("POST", ["badge"]):
            for p in P.values():
                if p["alias"] == b["alias"] and not p["closed"]: return say(start, "200 OK", {"token": "h-%d" % p["hand_id"]})
            return say(start, "401 Unauthorized", {"d": "no"})
        if parts[0] == "hands": P[int(parts[1])]["closed"] = True; return say(start, "200 OK", P[int(parts[1])])
        if parts == ["self"]:
            p = P.get(int((env.get("HTTP_X_KEY") or "h-0")[2:]))
            return say(start, "200 OK", {"alias": p["alias"]}) if p and not p["closed"] else say(start, "401 Unauthorized", {})
        if (m, parts) == ("POST", ["casks"]):
            i = len(F) + 1; datetime.fromisoformat(b["filled_at"])
            F[i] = {"cask_id": i, "wood": b["wood"], "filled_at": b["filled_at"], "litres": 200, "made": datetime.now(timezone.utc)}
            clock.sleep(SLOW); return say(start, "201 Created", show(i))
        i = int(parts[1])
        if len(parts) == 2: return say(start, "200 OK", show(i))
        if parts[2] == "tap":
            if datetime.now(timezone.utc) - F[i]["made"] < WAIT: return say(start, "409 Conflict", {"d": "wait"})
            return say(start, "200 OK", show(i))
        with L:
            clock.sleep(0.05); F[i]["litres"] -= 5
            return say(start, "200 OK", show(i))
    except (KeyError, ValueError): return say(start, "422 Unprocessable Entity", {})
'''
W = {"kiln": dict(file="kiln.py", up="/up", people="potter", who="name", enter="/enter", me="/mine", thing="firing", text="label", at="lit_at", left="left", go="open", take="take", each=-1, start=10, days=7),
     "casks": dict(file="casks.py", up="/alive", people="hand", who="alias", enter="/badge", me="/self", thing="cask", text="wood", at="filled_at", left="litres", go="tap", take="draw", each=-5, start=200, days=30)}
SRC = {"kiln": KILN, "casks": CASKS}


def _plan(n):
    w = W[n]; f = w["file"]; t, p = w["thing"], w["people"]; tid, pid = t + "_id", p + "_id"
    mk, mp = f"POST /{t}s", f"POST /{p}s"
    whole = dict(reply=[tid, w["text"], w["at"], w["left"]], reply_types={tid: "id_ref", w["text"]: "text", w["at"]: "datetime", w["left"]: "whole_number"})
    ids = {tid: ReplyId(from_route=mk, field=tid)}
    who = dict(request=[w["who"]], required=[w["who"]], request_types={w["who"]: "text"}, sample={w["who"]: "Ada"})
    rs = [_route("GET", w["up"], file=f, reply=["ok"], reply_types={"ok": "boolean"}),
          _route("POST", f"/{p}s", file=f, reply=[pid, w["who"]], reply_types={pid: "id_ref", w["who"]: "text"}, **who),
          _route("POST", w["enter"], file=f, reply=["token"], reply_types={"token": "text"}, needs_first=[mp], **who),
          _route("POST", f"/{p}s/{{{pid}}}/close", file=f, reply=[pid], reply_types={pid: "id_ref"}, id_sources={pid: ReplyId(from_route=mp, field=pid)}),
          _route("GET", w["me"], file=f, reply=[w["who"]], reply_types={w["who"]: "text"}),
          _route("POST", f"/{t}s", file=f, request=[w["text"], w["at"]], required=[w["text"], w["at"]], request_types={w["text"]: "text", w["at"]: "datetime"},
                 sample={w["text"]: "one", w["at"]: {"day": -3}}, **whole),
          _route("GET", f"/{t}s/{{{tid}}}", file=f, id_sources=ids, **whole),
          _route("POST", f"/{t}s/{{{tid}}}/{w['go']}", file=f, id_sources=ids, **whole),
          _route("POST", f"/{t}s/{{{tid}}}/{w['take']}", file=f, id_sources=ids, **whole)]
    ks = [r.key() for r in rs]
    return WorkPlan(files=[PlannedFile(path=f, purpose="app")], routes=rs, capabilities=[CapabilityPlan(capability_id="c", approach="x", routes=ks)],
        readiness={"health_route": ks[0], "open_routes": [k for k in ks if k != f"GET {w['me']}"], "sign_in_route": f"POST {w['enter']}"},
        credential=Credential(reply_field="token", header="X-Key"), data_dir_setting="KEPT", app_entry=f[:-3] + ":app")


def _told(tmp_path, n, steps, slow="0"):
    s = Story.model_validate({"id": "s", "covers": [{"capability_id": "c", "requirement": 0}], "steps": steps})
    pr = _Product(n, lambda: _plan(n), {W[n]["file"]: SRC[n].replace("__SLOW__", slow)}, ["c"], "prototype")
    assert qa_story.story_faults([s], _plan(n)) == []
    r = _run(tmp_path, pr, stories=[s])
    notes = [x for x in r.notes if _name(x) == "test_story_s"]
    return notes
N = list(W)


@pytest.mark.parametrize("n", N)
@pytest.mark.parametrize("extra", [0, 1])
def test_right_product_waits_exactly_n_days(tmp_path, n, extra):
    w = W[n]; go = f"POST /{w['thing']}s/{{{w['thing']}_id}}/{w['go']}"
    assert not _told(tmp_path, n, [{"name": "m", "call": f"POST /{w['thing']}s"}, {"name": "e", "call": go, "outcome": "refused"},
        {"name": "l", "call": go, "days_later": w["days"] + extra, "expect": [{"field": w["text"], "equals": "one"}]}])


@pytest.mark.parametrize("n", N)
@pytest.mark.parametrize("slow", ["0", "0.3", "1.1"])
def test_equals_a_day_told_without_an_hour(tmp_path, n, slow):
    w = W[n]
    assert not _told(tmp_path, n, [{"name": "m", "call": f"POST /{w['thing']}s", "send": {w["at"]: {"day": -8}}, "expect": [{"field": w["at"], "equals": {"day": -8}}]},
        {"name": "r", "call": f"GET /{w['thing']}s/{{{w['thing']}_id}}"}], slow)


@pytest.mark.parametrize("n", N)
def test_an_action_on_one_record_sent_at_once_with_per_taken(tmp_path, n):
    w = W[n]; one = f"/{w['thing']}s/{{{w['thing']}_id}}"
    assert not _told(tmp_path, n, [{"name": "m", "call": f"POST /{w['thing']}s"}, {"name": "b", "call": f"POST {one}/{w['take']}", "outcome": "either", "at_once": 4},
        {"name": "r", "call": f"GET {one}", "expect": [{"field": w["left"], "per_taken": {"step": "b", "each": w["each"], "start": w["start"]}}]}])


@pytest.mark.parametrize("n", N)
@pytest.mark.parametrize("keeps, held", [(False, False), (True, True)])
def test_a_closed_person_is_still_out_days_later(tmp_path, n, keeps, held):
    """Who kept their sign-in is refused the step. Who must sign in again and cannot never calls it:
    the story is not run and says why, never held on a step nobody called."""
    w = W[n]; p = w["people"]
    notes = _told(tmp_path, n, [{"name": "m", "call": f"POST /{p}s", "send": {w["who"]: "Bo"}}, {"name": "i", "call": f"POST {w['enter']}", "send": {w["who"]: "Bo"}, "signs_in": "bo"},
        {"name": "c", "call": f"POST /{p}s/{{{p}_id}}/close", "ids": {p + "_id": {"step": "m", "field": p + "_id"}}},
        {"name": "l", "call": f"GET {w['me']}", "person": "bo", "days_later": 8, "outcome": "refused", "keeps_sign_in": keeps}])
    assert (not notes) is held
    assert held or (not notes[0].ran and f"GET {w['me']} was not called: bo came back and could not sign in again" in notes[0].unmet[0])


@pytest.mark.parametrize("n", N)
def test_a_day_form_sent_in_a_text_field_is_refused_by_the_check(n):
    w = W[n]
    s = Story.model_validate({"id": "s", "covers": [{"capability_id": "c", "requirement": 0}], "steps": [
        {"name": "m", "call": f"POST /{w['thing']}s", "send": {w["text"]: {"day": -8}}}, {"name": "r", "call": f"GET /{w['thing']}s/{{{w['thing']}_id}}", "expect": [{"field": w["left"], "equals": w["start"]}]}]})
    assert qa_story.story_faults([s], _plan(n)) != []

FAULT = {"kiln": ('raise HTTPException(409, "too hot")\n    return show(firing_id)', 'raise HTTPException(409, "too hot")\n    F[firing_id]["left"] = 3\n    return show(firing_id)'),
         "casks": ('{"d": "wait"})\n            return', '{"d": "wait"})\n            F[i]["litres"] = 3\n            return')}


@pytest.mark.parametrize("n", list(W))
def test_a_product_fault_after_a_wait_reaches_the_judge(tmp_path, monkeypatch, n):
    """The product takes every time from its own code; its fault after the wait has nothing to do with a clock."""
    old, new = FAULT[n]; assert SRC[n].count(old) == 1
    monkeypatch.setitem(SRC, n, SRC[n].replace(old, new))
    w = W[n]; go = f"POST /{w['thing']}s/{{{w['thing']}_id}}/{w['go']}"
    (note,) = _told(tmp_path, n, [{"name": "m", "call": f"POST /{w['thing']}s"},
        {"name": "l", "call": go, "days_later": w["days"] + 1, "expect": [{"field": w["left"], "equals": w["start"]}]}])
    receipt = SimpleNamespace(notes=[note])
    assert note.ran and len(fault_sorting.seen(receipt, None)) == 1


@pytest.mark.parametrize("n", N)
def test_what_is_sent_after_a_wait_is_dated_from_the_new_day(tmp_path, n):
    w = W[n]
    make = f"POST /{w['thing']}s"
    assert not _told(tmp_path, n, [
        {"name": "m", "call": make, "expect": [{"field": w["at"], "equals": {"day": -3}}]},
        {"name": "by_the_sample", "call": make, "days_later": 9, "expect": [{"field": w["at"], "equals": {"day": -3}}]},
        {"name": "by_the_story", "call": make, "days_later": 9, "send": {w["at"]: {"day": -1, "time": "06:15"}}, "expect": [{"field": w["at"], "equals": {"day": -1, "time": "06:15"}}]}])

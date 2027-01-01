"""A story's step may be the same call sent several times at the same moment (``StoryStep.at_once``).

Two products that really run, called in the two ways there are: building sites (ASGI), where a
site has one visit of a kind, and a tide log (WSGI), where a station has one reading.
"""

from __future__ import annotations

import copy
import re

import pytest
from pydantic import ValidationError

from app.factory.flow import qa_brief, qa_story
from app.factory.flow.qa_story import Story

from .test_qa_gen import PRODUCTS, _by_key, _run

VISITS = "POST /sites/{site_id}/visits"

#: Between looking and storing a call waits for a second one to have looked too, for a second at
#: most. A short pause alone would leave it to the machine whether the two meet there.
MET = '''TWO = threading.Barrier(2)
def met():
    try:
        TWO.wait(1)
    except threading.BrokenBarrierError:
        TWO.reset()
'''

SITES_ONE = '''    with LOCK:
        visits = store.load("visits")
        if any(v["site"] == site_id and v["kind"] == b.kind for v in visits.values()):
            raise HTTPException(status_code=409, detail="there is one")
        met()
        vid = "v%d" % (len(visits) + 1) + uuid.uuid4().hex
        with KEEP:  # without it one of two visits is lost again, and the list shows the one that is right
            visits = {**store.load("visits"), vid: {"visit_id": vid, "site": site_id, "kind": b.kind, "note": b.note}}
            store.save("visits", visits)
        return visits[vid]
'''
TIDES_ONE = '''        with LOCK:
            if any(r["station"] == station for r in list(R.values())):
                return _answer(start_response, "409 Conflict", {"detail": "there is one"})
            met()
            with KEEP:
                rid = len(R) + 1
                R[rid] = {"reading_id": rid, "station": station, "metres": metres}
            return _answer(start_response, "201 Created", R[rid])
'''


def _put(text, *changes):
    for old, new in changes:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def _sites(lock):
    plan = PRODUCTS["sites"].plan()
    read = _by_key(plan, "GET /sites/{site_id}")
    read.reply.append("visits")
    read.reply_types["visits"] = "whole_number"
    main = PRODUCTS["sites"].files["main.py"]
    old = main[main.index('    visits = store.load("visits")\n    vid ='):main.index('@app.post("/sites/{site_id}/seal")')]
    main = _put(main, (old, SITES_ONE), (", dependencies=[Depends(alone)])\ndef make_visit(", ")\ndef make_visit("), ("import re\n", f"import re, contextlib, threading, uuid\nLOCK, KEEP = {lock}, threading.Lock()\n{MET}"),
                ("    return sites[site_id]\nclass Visit", '    return {**sites[site_id], "visits": sum(v["site"] == site_id for v in store.load("visits").values())}\nclass Visit'))
    # Its little store is written by one call at a time; the rule is the product's own affair.
    store = _put(PRODUCTS["sites"].files["store.py"], ("import json, os\n", "import json, os, threading\nONE = threading.RLock()\n"),
                 ("    path = os.path.join(HOME, name", "  with ONE:\n    path = os.path.join(HOME, name"), ("    with open(os.path.join", "  with ONE:\n    with open(os.path.join"))
    return plan, {**PRODUCTS["sites"].files, "main.py": main, "store.py": store}, "main.py"


def _tides(lock):
    app = PRODUCTS["tides"].files["app.py"]
    start = app.index("        rid = len(R) + 1")
    old = app[start:app.index('    if method == "GET" and path.startswith')]
    app = _put(app, (old, TIDES_ONE), ("app = _in_turn(app)", ""), ("import datetime, json\n", f"import contextlib, datetime, json, threading\nLOCK, KEEP = {lock}, threading.Lock()\n{MET}"))
    return PRODUCTS["tides"].plan(), {"app.py": app}, "app.py"


#: Holds the server's one loop until a call has its answer, whatever the web framework does inside it.
ONE_AFTER_THE_OTHER = '''
import asyncio
routes = app
async def app(scope, receive, send):
    if scope["type"] != "http":
        return await routes(scope, receive, send)
    asked, said = await receive(), []
    async def hear():
        return asked
    async def say(message):
        said.append(message)
    call = threading.Thread(target=lambda: asyncio.run(routes(scope, hear, say)))
    call.start(), call.join()
    for message in said:
        await send(message)
'''

MADE = {"sites": _sites, "tides": _tides}
SAFE, OPEN = "threading.Lock()", "contextlib.nullcontext()"


def _story(name, times=8):
    burst = {"name": "pressed", "call": VISITS if name == "sites" else "POST /readings", "outcome": "either", "at_once": times}
    looked = ({"name": "read", "call": "GET /sites/{site_id}", "expect": [{"field": "visits", "equals": 1}]} if name == "sites"
              else {"name": "read", "call": "GET /search", "expect": [{"field": "matches", "count": 1}]})
    return Story.model_validate({"id": "pressed_at_once", "covers": [{"level_item": 0}], "steps": [burst, looked]})


def _told(tmp_path, name, files, plan, story):
    receipt = _run(tmp_path, PRODUCTS[name], files=files, plan=plan, stories=[story])
    assert receipt.status == "PASS", [(r.item_id, r.unmet) for r in receipt.results if r.unmet]  # a story holds no build
    return [note for note in receipt.notes if "::test_story_" in note.item_id]  # what sending each call at once shows is another test's


@pytest.mark.parametrize("name,times", [("sites", 8), ("sites", 2), ("tides", 8), ("tides", 3)])
def test_a_rule_kept_at_the_same_moment_passes_and_one_that_is_not_is_told(tmp_path, name, times):
    story = _story(name, times)
    plan, files, _file = MADE[name](SAFE)
    assert qa_story.story_faults([story], plan) == []
    (tmp_path / "safe").mkdir(), (tmp_path / "open").mkdir()
    assert _told(tmp_path / "safe", name, files, plan, story) == []
    plan, files, _file = MADE[name](OPEN)
    (note,) = _told(tmp_path / "open", name, files, plan, story)
    assert note.ran and re.search(rf"{times} times at once, (\d) of them inside the product together, answered 201", note.unmet[0])
    together = int(re.search(r"(\d) of them inside", note.unmet[0]).group(1))
    assert 2 <= together <= times
    # the same rule holds when the calls come one after the other, so nothing but the moment shows it
    one_by_one = copy.deepcopy(story.model_dump(exclude_none=True))
    one_by_one["steps"] = [{**one_by_one["steps"][0], "at_once": 1, "name": "first"}, {**one_by_one["steps"][0], "at_once": 1}, one_by_one["steps"][1]]
    (tmp_path / "turns").mkdir()
    assert _told(tmp_path / "turns", name, files, plan, Story.model_validate(one_by_one)) == []


@pytest.mark.parametrize("name", list(MADE))
def test_a_call_that_breaks_when_another_is_inside_is_told(tmp_path, name):
    plan, files, file = MADE[name](OPEN)
    broken = files[file].replace("        TWO.reset()\n", "        TWO.reset()\n        return\n    1 / 0\n")
    (note,) = _told(tmp_path, name, {**files, file: broken}, plan, _story(name))
    said = {"sites": "8 times at once, answered 500", "tides": "division by zero"}[name]  # a WSGI app's error comes through as itself
    assert said in note.unmet[0]


@pytest.mark.parametrize("times", [2, 8])
def test_calls_that_never_met_inside_are_told_as_not_run(tmp_path, times):
    """A product that takes one call after the other to its end: the story passed, and shows nothing."""
    plan, files, file = _sites(SAFE)
    files[file] += ONE_AFTER_THE_OTHER
    (tmp_path / "right").mkdir(), (tmp_path / "wrong").mkdir()
    (note,) = _told(tmp_path / "right", "sites", files, plan, _story("sites", times))
    assert note.ran is False and note.unmet[0].startswith(qa_story.IN_TURN)
    assert f"of {times} calls sent at once no two were inside the product together" in note.unmet[0]
    # What went wrong all the same is told, whether they met or not.
    files[file] = _put(files[file], ("if any(v[\"site\"] == site_id and v[\"kind\"] == b.kind for v in visits.values()):", "if False:"))
    (note,) = _told(tmp_path / "wrong", "sites", files, plan, _story("sites", times))
    assert note.ran is True and f"'visits' is {times}, not 1" in note.unmet[0]


@pytest.mark.parametrize("name", list(MADE))
def test_the_form_of_such_a_step(name):
    plan = PRODUCTS[name].plan()
    raw = _story(name).model_dump(exclude_none=True)
    for outcome in ("works", "refused"):
        raw["steps"][0]["outcome"] = outcome
        assert any("step pressed: is sent 8 times at once" in fault for fault in qa_story.story_faults([Story.model_validate(raw)], plan))
        raw["steps"][0]["at_once"] = 1
        assert not any("at once" in fault for fault in qa_story.story_faults([Story.model_validate(raw)], plan))
        raw["steps"][0]["at_once"] = 8
    for times in (0, 9):
        raw["steps"][0]["at_once"] = times
        with pytest.raises(ValidationError):
            Story.model_validate(raw)


def test_who_writes_the_stories_is_told_how():
    told = " ".join(qa_brief._TEACHING.split())
    assert '"at_once" sends the same call that many times, 2 to 8, at the same moment' in told

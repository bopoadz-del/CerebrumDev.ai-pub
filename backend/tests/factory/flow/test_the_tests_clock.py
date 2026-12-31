"""The clock of the sealed tests, on products that are called two ways (ASGI and WSGI).

A rule that waits for time to pass was never tried: every test ran on one day. A story can now
be done days later. ``sites``: a site takes a progress visit a week after it was made.
``tides``: a station is read once a week. Both are wrong here in ways that only waiting shows.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone

import pytest

from app.factory.flow import qa_story
from app.factory.flow.qa_story import Story

from .test_qa_gen import PRODUCTS, _by_key, _failed, _name, _run

UTC = timezone.utc
VISIT, READING = "POST /sites/{site_id}/visits", "POST /readings"


def _changed(name, file, *changes):
    text = PRODUCTS[name].files[file]
    for old, new in changes:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return {**PRODUCTS[name].files, file: text}


def _sites(since="(datetime.now(timezone.utc) - datetime.fromisoformat(made)).days", stamp="datetime.now(timezone.utc).isoformat()"):
    plan = PRODUCTS["sites"].plan()
    for key in ("POST /sites", "GET /sites/{site_id}"):
        _by_key(plan, key).reply.append("made_at")
        _by_key(plan, key).reply_types["made_at"] = "datetime"
    return plan, _changed(
        "sites", "main.py",
        ("import re\n", "import re, sqlite3\nfrom datetime import date, datetime, timezone\n"
         "def _days(made):\n    return " + since + "\n"),
        ('"floors": b.floors}', '"floors": b.floors, "made_at": ' + stamp + "}"),
        ('    visits = store.load("visits")\n', '    if b.kind == "progress" and _days(store.load("sites")[site_id]["made_at"]) < 7:\n'
         '        raise HTTPException(status_code=409, detail="a week after the site was made")\n    visits = store.load("visits")\n'),
    )


def _tides(since="(datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(made)).days",
           stamp="datetime.datetime.now(datetime.timezone.utc).isoformat()"):
    plan = PRODUCTS["tides"].plan()
    for key in (READING, "GET /readings/{reading_id}"):
        _by_key(plan, key).reply.append("made_at")
        _by_key(plan, key).reply_types["made_at"] = "datetime"
    return plan, _changed(
        "tides", "app.py",
        ("import datetime, json\n", "import datetime, json, sqlite3\ndef _days(made):\n    return " + since + "\n"),
        ("        rid = len(R) + 1\n", '        if any(r["station"] == station and _days(r["made_at"]) < 7 for r in R.values()):\n'
         '            return _answer(start_response, "409 Conflict", {"detail": "read this week"})\n        rid = len(R) + 1\n'),
        ('"metres": metres}', '"metres": metres, "made_at": ' + stamp + "}"),
    )


MADE = {"sites": _sites, "tides": _tides}
STORIES = {
    "sites": {"id": "a_week", "covers": [{"capability_id": "visits", "requirement": 0}], "steps": [
        {"name": "made", "call": "POST /sites"},
        {"name": "early", "call": VISIT, "send": {"kind": "progress"}, "outcome": "refused"},
        {"name": "late", "call": VISIT, "send": {"kind": "progress"}, "days_later": 8, "expect": [{"field": "kind", "equals": "progress"}]}]},
    "tides": {"id": "a_week", "covers": [{"capability_id": "log", "requirement": 0}], "steps": [
        {"name": "made", "call": READING},
        {"name": "early", "call": READING, "outcome": "refused"},
        {"name": "late", "call": READING, "days_later": 8},
        {"name": "both", "call": "GET /search", "expect": [{"field": "matches", "count": 2}]}]},
}
NEVER, ALWAYS = "0", "99"
YEAR_DAY = {"sites": "datetime.now(timezone.utc).timetuple().tm_yday - datetime.fromisoformat(made).timetuple().tm_yday",
            "tides": "datetime.datetime.now(datetime.timezone.utc).timetuple().tm_yday - datetime.datetime.fromisoformat(made).timetuple().tm_yday"}


def _told(tmp_path, name, plan, files, story=None, **kw):
    story = Story.model_validate(copy.deepcopy(story or STORIES[name]))
    assert qa_story.story_faults([story], plan) == []
    receipt = _run(tmp_path, PRODUCTS[name], files=files, plan=plan, stories=[story], **kw)
    assert _failed(receipt) == set(), "each route by itself is right"
    return next((note for note in receipt.notes if _name(note) == f"test_story_{story.id}"), None)


@pytest.mark.parametrize("name", list(MADE))
@pytest.mark.parametrize("since,said", [(None, None), (ALWAYS, "it must be refused"), (NEVER, "answered 409")])
def test_a_wait_is_refused_before_its_time_and_allowed_after_it(tmp_path, name, since, said):
    plan, files = MADE[name](*([since] if since else []))
    note = _told(tmp_path, name, plan, files)
    assert (note is None) if said is None else (said in note.unmet[0])
    if since == NEVER:
        assert "8 days after the start" in note.unmet[0]


@pytest.mark.parametrize("name", list(MADE))
@pytest.mark.parametrize("wrong,start,holds", [
    (False, "2030-12-28", True), (False, "2030-06-03", True), (True, "2030-06-03", True), (True, "2030-12-28", False),
])
def test_days_counted_inside_one_year_are_caught_over_the_new_year(tmp_path, name, wrong, start, holds):
    plan, files = MADE[name](*([YEAR_DAY[name]] if wrong else []))
    note = _told(tmp_path, name, plan, files, clock_start=start)
    assert (note is None) is holds


SQLITE = 'sqlite3.connect(":memory:").execute("select current_timestamp").fetchone()[0] + "+00:00"'


@pytest.mark.parametrize("name", list(MADE))
@pytest.mark.parametrize("stamp,nearer", [(None, []), (SQLITE, ["made_at"])])
def test_a_story_that_did_not_hold_after_a_wait_carries_the_two_times(tmp_path, name, stamp, nearer):
    """Code says which time a reply lies nearer to; it does not say whose fault the story is."""
    plan, files = MADE[name](**({"stamp": stamp} if stamp else {}))
    make = "POST /sites" if name == "sites" else READING
    story = {**STORIES[name], "steps": [STORIES[name]["steps"][0], {
        "name": "again", "call": make, "days_later": 40, "send": {"name": "South"} if name == "sites" else {"station": "pier-9"},
        "expect": [{"field": "made_at", "equals": {"day": 0, "time": "03:00"}}]}]}
    note = _told(tmp_path, name, plan, files, story, clock_start="2041-03-05")
    first, last = [call for call in note.calls if call["call"] == make]
    assert "real_time" not in first and last["nearer_to_real"] == nearer
    assert last["test_time"].startswith("2041-04-14T10:0") and abs(datetime.fromisoformat(last["real_time"]) - datetime.now(UTC)).days == 0


# ---- a sign-in and time ------------------------------------------------------

#: A sign-in that lasts two days: the token's age is looked at, or the browser drops the cookie.
LASTS = {
    "sites": ("main.py", [
        ("import re\n", "import re, time\n"),
        ('"token": "tok-%d" % (len(users) + 1)}', '"token": ""}'),
        ('        if token and user["token"] == token:\n', '        if token and user["token"] == token and time.time() - float(token.split("-")[1]) < 2 * 86400:\n'),
        ('    user = store.load("users").get(b.email)\n', '    users = store.load("users"); user = users.get(b.email)\n'),
        ('    return {"token": user["token"]}', '    user["token"] = "%s-%f" % (b.email[:3].replace("-", ""), time.time()); store.save("users", users)\n    return {"token": user["token"]}'),
    ]),
    "shelf": ("shelf.py", [('response.set_cookie("seat", "seat-of-" + quote(name))', 'response.set_cookie("seat", "seat-of-" + quote(name), max_age=2 * 86400)')]),
}
CHIEF = {"email": "chief@example.org", "password": "chief-long-pass"}
PEOPLE = {
    "sites": ([{"name": "chief_made", "call": "POST /users", "send": CHIEF},
               {"name": "chief_in", "call": "POST /login", "send": CHIEF, "signs_in": "other"}, {"name": "made", "call": "POST /sites"}],
              {None: "GET /sites", "other": "POST /sites/{site_id}/seal"}, "sites"),
    "shelf": ([{"name": "keeper_in", "call": "POST /session", "send": {"name": "Keeper"}, "signs_in": "other"}, {"name": "made", "call": "POST /papers"}],
              {None: "GET /papers/{paper_id}", "other": "POST /papers/{paper_id}/shred"}, "papers"),
}


@pytest.mark.parametrize("name", list(LASTS))
@pytest.mark.parametrize("person", [None, "other"])
@pytest.mark.parametrize("days,keeps,outcome,holds", [
    (1, True, "works", True), (3, True, "refused", True), (3, True, "works", False), (3, False, "works", True),
])
def test_who_comes_back_after_days_signs_in_again_unless_the_step_keeps_the_sign_in(tmp_path, name, person, days, keeps, outcome, holds):
    file, changes = LASTS[name]
    before, calls, capability = PEOPLE[name]
    done = {"name": "done", "call": calls[person], "days_later": days, "keeps_sign_in": keeps, "outcome": outcome, **({"person": person} if person else {})}
    # The step after it says no day and keeps nothing: it is done on the day reached, by who signs in again.
    after = {"name": "after", "call": calls[None] if name == "sites" else "POST /papers", **({"expect": [{"field": "name", "equals": "North yard"}]} if name == "sites" else {"expect": [{"field": "title", "equals": "Deed"}]})}
    story = {"id": "back", "covers": [{"capability_id": capability, "requirement": 0}], "steps": [*before, done, after]}
    note = _told(tmp_path, name, PRODUCTS[name].plan(), _changed(name, file, *changes), story)
    assert (note is None) is holds, note and note.unmet

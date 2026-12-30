"""The page findings (``page_findings``): what the Writer's walk shows beside what he asked of it.

Two unlike products: a desk for purchase orders and a ward's doses. What the browser gives back
is tried with a real page of each.
"""

from __future__ import annotations

import http.server
import json
import threading
from contextlib import contextmanager

import pytest

from app.factory.flow import live_page, page_findings, page_walk, work_plan
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.inspection_steps import check_step
from app.factory.flow.page_findings import AGAIN, IDS, QUESTION, RELOAD, Watch

from .test_page_walk import Page, _root
from .small_products import BOTH
from .test_inspection_round import _receipt_of
from .test_stories_of_the_second_time import DESKS, WORDS

#: product: its records as a person knows them, an id of each, and one of nothing.
ROWS = {"orders": [("PO-71", "o-10441"), ("PO-72", "o-10442"), ("PO-73", "o-10443")],
        "doses": [("Bed 4B", "88031"), ("Bed 5A", "88032"), ("Bed 6C", "88033")]}


def _records(name, *which):
    thing, value, *_ = WORDS[name]
    called = {"orders": "ref", "doses": "bed"}[name]
    return [{f"{thing}_id": rid, called: said, value: 5, "made": f"2030-01-0{n + 1}T10:00:00Z"} for n, (said, rid) in enumerate(ROWS[name]) if n in which]


def _reply(method, path, body):
    return {"method": method, "path": path, "status": 200, "body": body}


def _listed(name, *which):
    thing = WORDS[name][0]
    return _reply("GET", f"/{thing}s", {f"{thing}s": _records(name, *which)})


def _text(name, *which):
    return "Yours\n" + "\n".join(f"{ROWS[name][n][0]} open" for n in which)


def _seen(watch, step=None, text="", fields=(), before=(), stopped="", replies=(), saved=(), where="Step 1"):
    watch.page(where, {"do": "page", "name": "it", **(step or {})}, {"text": text, "fields": list(fields), "before": list(before), "stopped": stopped},
               {"replies": list(replies), "saved": list(saved)})


def _of(watch, check):
    return [one for one in watch.report()["found"] if one["check"] == check]


@pytest.mark.parametrize("name", list(DESKS))
def test_a_decision_that_is_asked_again_and_has_no_control(name):
    watch = Watch(DESKS[name].plan())
    asked = work_plan.corrected_answers(DESKS[name].plan())
    assert list(asked) == ["a4", "a5"] and all(line in work_plan.second_time_answers(DESKS[name].plan()).values() for line in asked.values())
    _seen(watch, {"tries": ["a4", "a4", "a1", "a77"]}, stopped="step 2: nothing on the page can be pressed that says Approve", where="Step 5 (again)")
    (one,) = _of(watch, AGAIN)
    assert one["where"] == "Step 5 (again)" and one["says"].startswith(asked["a4"]) and "says Approve" in one["says"]
    report = watch.report()
    assert report["tried"][AGAIN] == 1 and f"{asked['a5']} No step of the walk takes it on a page" in report["not_tried"]
    assert not any(line.startswith(asked["a4"]) for line in report["not_tried"])
    taken = Watch(DESKS[name].plan())
    _seen(taken, {"tries": ["a4", "a5"]})
    assert taken.report()["found"] == [] and taken.report()["tried"][AGAIN] == 2


@pytest.mark.parametrize("name", list(DESKS))
def test_an_internal_id_a_person_reads(name):
    thing = WORDS[name][0]
    said, rid = ROWS[name][0]
    watch, one = Watch(DESKS[name].plan()), _records(name, 0)[0]
    _seen(watch, text=f"{said} was kept", replies=[_reply("POST", f"/{thing}s", one)])
    assert _of(watch, IDS) == [] and watch.report()["tried"][IDS] == 1
    _seen(watch, text=f"see x{rid} and {rid}-9", saved=[{"name": "all.csv", "text": f"{said},{rid}\n"}, {"name": "all.pdf", "text": None}], where="Step 2")
    (found,) = _of(watch, IDS)
    assert found["where"] == "Step 2, in the file 'all.csv'" and found["times"] == 1 and found["may_be_chance"] is False
    assert f"{rid!r}, the {thing}_id of POST /{thing}s" in found["says"]
    assert "Step 2: the file 'all.pdf' holds no words that could be read" in watch.report()["not_tried"]


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("short", [7, "12"])
def test_a_short_number_is_counted_as_one_that_may_stand_there_by_chance(name, short):
    thing = WORDS[name][0]
    watch = Watch(DESKS[name].plan())
    _seen(watch, text=f"{short} days left", replies=[_reply("GET", f"/{thing}s/{short}", {f"{thing}_id": short}), _reply("GET", "/nowhere", {f"{thing}_id": "left"})])
    report = watch.report()
    assert report["ids_that_may_be_chance"] == 1 == report["counts"][IDS] and report["found"][0]["may_be_chance"] is True


@pytest.mark.parametrize("name", list(DESKS))
def test_what_a_page_forgets_when_it_is_loaded_again(name):
    value = WORDS[name][1]
    before = [{"label": "Show", "value": "open"}, {"label": value, "value": "5"}, {"label": "Note", "value": ""}, {"label": "Mine", "value": "false"}]
    watch = Watch(DESKS[name].plan())
    _seen(watch, {"reload": True}, before=before, fields=[{"label": "Show", "value": "all"}, {"label": value, "value": "5"}])
    (found,) = _of(watch, RELOAD)
    assert found["says"] == "the field 'Show' held 'open'; after the page was loaded again it holds 'all'" and watch.report()["tried"][RELOAD] == 2
    _seen(watch, {"reload": True}, before=before[1:], fields=[])
    assert _of(watch, RELOAD)[1]["says"].endswith("it holds no such field")
    _seen(watch, before=before, fields=[])  # nothing was loaded again
    assert len(_of(watch, RELOAD)) == 2


@pytest.mark.parametrize("name", list(DESKS))
def test_an_answer_that_names_other_records_than_the_list(name):
    called = [said for said, _ in ROWS[name]]

    def asked(answer, *listed, first=(0, 1, 2)):
        watch = Watch(DESKS[name].plan())
        _seen(watch, {"name": "all"}, _text(name, *first), replies=[_listed(name, *first)])
        _seen(watch, {"name": "open ones"}, _text(name, *listed), replies=[_listed(name, *listed)])
        _seen(watch, {"name": "asked", "same_records_as": "open ones"}, "", replies=[_listed(name, *first), *([_reply("POST", "/ask", {"answer": answer})] if answer else [])], where="Step 3")
        return watch

    watch = asked(f"There are two: {called[0]} and {called[1]}.", 0, 1)
    assert _of(watch, QUESTION) == [] and watch.report()["tried"][QUESTION] == 1
    (found,) = _of(asked(f"There are two: {called[0]} and {called[2]}.", 0, 1), QUESTION)
    assert found["says"] == f"the answer names {called[2]}, which the list of 'open ones' does not show; the list of 'open ones' shows {called[1]}, which the answer does not name"
    assert _of(asked(f"Only {called[2]}.", 2), QUESTION) == []  # a list of one, told apart by the longer one before it
    for watch in (asked("", 0, 1), asked(f"{called[0]}", 0, first=(0,))):
        assert watch.report()["tried"][QUESTION] == 0 and any("could not be set beside the list of 'open ones'" in line for line in watch.report()["not_tried"])


@pytest.mark.parametrize("name", list(DESKS))
def test_a_state_and_a_record_of_another_kind_tell_no_record_apart(name):
    """Seen on real products: a status was taken for a record's name, and one call listed two kinds."""
    called = [said for said, _ in ROWS[name]]
    states = sorted(s.name for r in DESKS[name].plan().records for s in r.states)

    def listed(*which, more):
        reply = _listed(name, *which)
        for row, word in zip(reply["body"][f"{WORDS[name][0]}s"], more):
            row["how_it_is"] = word
        return reply

    watch = Watch(DESKS[name].plan())
    _seen(watch, text=_text(name, 0, 1), replies=[_reply("POST", f"/{WORDS[name][0]}s", one) for one in _records(name, 0, 1)])
    _seen(watch, {"name": "before"}, _text(name, 0, 1), replies=[listed(0, 1, more=["early", states[0]])])
    other = {**_listed(name, 0, 1), "body": {"things": [{"label": "one thing"}, {"label": "two thing"}]}}
    _seen(watch, {"name": "other"}, "one thing two thing", replies=[other])
    _seen(watch, {"name": "now"}, _text(name, 0, 1) + " early later", replies=[listed(0, 1, more=["later", "early"])])
    _seen(watch, {"name": "asked", "same_records_as": "now"}, "", replies=[_reply("POST", "/ask", {"answer": f"{called[0]} and {called[1]}"})])
    assert _of(watch, QUESTION) == [] and watch.report()["tried"][QUESTION] == 1


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("status,said", [(422, True), (200, False)])
def test_a_control_that_is_missing_after_a_refused_correction_is_told_with_it(name, status, said):
    thing = WORDS[name][0]
    watch = Watch(DESKS[name].plan(), [{"do": "page", "tries": ["a5"]}])
    _seen(watch, replies=[{**_reply("POST", f"/{thing}s/7/correct", {}), "status": status}, _listed(name, 0)])
    _seen(watch, {"tries": ["a4"]}, stopped="nothing can be pressed that says Approve")
    (one,) = _of(watch, AGAIN)
    assert (f"refused (POST /{thing}s/7/correct answered 422)" in one["says"]) is said
    assert any(line.endswith("The walk ended before the step that takes it") for line in watch.report()["not_tried"])


@pytest.mark.parametrize("name", list(DESKS))
def test_nothing_that_was_not_tried_is_told_as_good(name):
    report = Watch(DESKS[name].plan()).report()
    assert report["found"] == [] and set(report["counts"].values()) == {0} == set(report["tried"].values())
    assert len(report["not_tried"]) == 5 and [line.split(":")[0] for line in report["not_tried"][2:]] == [IDS, RELOAD, QUESTION]


# ---- the walk -----------------------------------------------------------------


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_findings_are_written_beside_the_lists_and_told_to_nobody(tmp_path, small):
    look = {"do": "page", "name": "list", "as": "Ana", "size": "phone", "path": "/"}
    walk = [look, {**look, "name": "asked", "tries": ["a1"], "same_records_as": "list", "reload": True}]
    root, report = _root(tmp_path, small, walk=walk), tmp_path / "found.json"
    page = Page({"fields": []}, {"before": [{"label": "Show", "value": "open"}], "fields": []})
    asked, real = [], page.page
    page.page = lambda *a, reload=False, **k: (asked.append(reload), real(*a, **k))[1]
    assert page_walk.seen(root, _receipt_of(small, 1), lambda: page, report) == []
    assert asked == [False, True]
    found = json.loads(report.read_text(encoding="utf-8"))
    assert found["counts"][RELOAD] == 1 and found["found"][0]["where"] == "Step 2 (asked)"
    # A walk that was not done says nothing, and leaves nothing of an earlier one.
    assert page_walk.seen(root, _receipt_of(small, 1), lambda: Page(fails=live_page.BrowserFailed("gone")), report) == [] and not report.exists()
    assert page_findings.load(tmp_path) is None


@pytest.mark.parametrize("tries,looked", [(["a1"], 3), (None, 1)])
@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_decision_that_is_missing_hides_no_later_step(tmp_path, small, tries, looked):
    look = {"do": "page", "name": "one", "as": "Ana", "size": "phone", "path": "/", **({"tries": tries} if tries else {})}
    root = _root(tmp_path, small, walk=[look, {**look, "name": "two"}, {**look, "name": "three"}])
    page = Page({"stopped": "no such button"}, {"stopped": "no such button"}, {})
    asked, real = [], page.page
    page.page = lambda *a, **k: (asked.append(1), real(*a, **k))[1]
    facts = page_walk.seen(root, _receipt_of(small, 1), lambda: page)
    assert len(asked) == looked and len(facts) == (2 if tries else 1)
    assert (page_walk.LEFT_OUT in facts[-1]) is (tries is None)


@pytest.mark.parametrize("more,why", [
    ({"tries": "a4"}, '"tries" is a list of ids'), ({"tries": [4]}, '"tries" is a list of ids'),
    ({"same_records_as": "never"}, "same_records_as names the step 'never', which was not done"), ({"reload": "yes"}, '"reload" is true or false'),
])
@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_word_of_the_walk_that_is_not_in_its_form_is_told(small, more, why):
    (fault,) = page_walk.faults([{"do": "page", "name": small.thing, "as": "Ana", "size": "phone", "path": "/", **more}])
    assert why in fault
    assert check_step({"do": "page", "name": "x", "size": "phone", "tries": ["a1"]}) == "a page step does not take tries"  # the inspector has no such word


@pytest.mark.parametrize("name", list(DESKS))
def test_the_writer_is_told_what_the_pages_must_show_again(tmp_path, name):
    (tmp_path / "docs").mkdir()
    plan = DESKS[name].plan()
    plan.readiness["page_route"] = plan.routes[0].key()
    (tmp_path / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(), encoding="utf-8")
    told = "\n".join(page_walk.instructions(tmp_path))
    assert all(f"- [{key}] {line}" in told for key, line in work_plan.corrected_answers(plan).items()) and "[a1]" not in told
    assert '"same_records_as"' in told and '"reload": true' in told
    plan.records = []
    (tmp_path / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(), encoding="utf-8")
    told = "\n".join(page_walk.instructions(tmp_path))
    assert '"tries"' not in told and '"same_records_as"' in told


# ---- a real browser -------------------------------------------------------------


@contextmanager
def _serving(name):
    """One page that lists its records by a call, holds a field and gives a file to keep."""
    thing = WORDS[name][0]
    keeps = name == "orders"
    script = (
        f"fetch('/{thing}s').then(r => r.json()).then(d => o.textContent = JSON.stringify(d).length + ' long');"
        + ("q.value = localStorage.q || ''; q.onchange = () => localStorage.q = q.value;" if keeps else "")
    )
    page = f"<!doctype html><title>{name}</title><label>Show <input id=q></label><a href='/file' download='all.csv'>Keep</a><p id=o></p><script>{script}</script>"
    given = {"/": ("text/html", page), "/file": ("text/csv", f"{ROWS[name][0][0]},{ROWS[name][0][1]}\n"),
             f"/{thing}s": ("application/json", json.dumps({f"{thing}s": _records(name, 0, 1)}))}

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            kind, body = given.get(self.path, ("text/plain", ""))
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *args):
            """Quiet."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("name", list(DESKS))
def test_the_browser_gives_what_the_page_was_answered_and_what_it_kept(name):
    thing = WORDS[name][0]
    with _serving(name) as address, live_page.Browser() as browser:
        first = browser.page("computer", person="Ana", address=address, steps=[{"fill": "Show", "with": "open"}, {"press": "Keep"}])
        assert first["stopped"] == "" and "before" not in first
        assert first["replies"] == [{"method": "GET", "path": f"/{thing}s", "status": 200, "body": {f"{thing}s": _records(name, 0, 1)}}]
        assert first["saved"] == [{"name": "all.csv", "text": f"{ROWS[name][0][0]},{ROWS[name][0][1]}\n"}]
        again = browser.page("computer", person="Ana", reload=True)
        assert [f["value"] for f in again["before"]] == ["open"] and again["status"] == 200
        assert [f["value"] for f in again["fields"]] == (["open"] if name == "orders" else [""])
        assert again["saved"] == [] and len(again["replies"]) == 1

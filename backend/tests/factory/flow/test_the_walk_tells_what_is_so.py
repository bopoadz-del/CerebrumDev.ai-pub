"""The walk tells the Writer what is so on his pages, and nothing that is not.

In two real runs the page was read before the answer to a press had come, so a right product
was told that its people could not get in; walks ended on a missing size and on a comma in a
name; and a form that carries a field's label was taken for the field. Two unlike shops in a
real browser, and the walk's form without one.
"""

from __future__ import annotations

import http.server
import json
import threading
import time
from contextlib import contextmanager

import pytest

from app.factory.flow import live_page, page_walk
from app.factory.flow.inspection_steps import Hand, check_step
from tests.factory.flow.small_products import BOTH
from tests.factory.flow.test_inspection_round import _receipt_of
from tests.factory.flow.test_page_walk import Page, _look, _met, _root

SLOW_S = 0.7


@contextmanager
def _shop(body):
    """A shop whose page is *body*. ``/slow/<words>`` answers with the words after a while,
    ``/never`` gives no answer while the shop is open, ``/stream`` is a stream with no end."""
    closed = threading.Event()

    class Shop(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/never"):
                closed.wait(30)
                return
            if self.path.startswith("/slow"):
                time.sleep(SLOW_S)
            stream = self.path == "/stream"
            text = "data: open\n\n" if stream else self.path.rsplit("/", 1)[-1] if "slow" in self.path else "<!doctype html>" + body
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream else "text/html")
            self.end_headers()
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
            if stream:
                closed.wait(30)

        def log_message(self, *args):
            """Quiet."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    server.daemon_threads = True
    server.block_on_close = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        closed.set()
        server.shutdown()
        server.server_close()


#: A press whose answer brings a second call: a bakery that writes it on the page, and a library that goes to another page first.
SLOW = [
    ("Bake", "<button onclick=\"fetch('/slow/kept').then(r=>r.text()).then(()=>fetch('/slow/rye-is-in-the-oven')).then(r=>r.text()).then(t=>o.textContent=t)\">Bake</button><p id=o></p>", "rye-is-in-the-oven"),
    ("Lend", "<a href='/?lent'>Lend</a><p id=o></p><script>if(location.search)fetch('/slow/atlas-is-lent').then(r=>r.text()).then(t=>o.textContent=t)</script>", "atlas-is-lent"),
]


@pytest.mark.parametrize("press, body, after", SLOW)
def test_the_page_is_read_when_its_answers_have_come(press, body, after):
    with _shop(body) as address, live_page.Browser() as browser:
        browser.page("phone", person="Ana", address=address)
        seen = browser.page("phone", person="Ana", steps=[{"press": press}])
        assert after in seen["text"] and seen["stopped"] == "" and seen["several"] == []


@pytest.mark.parametrize("call, longest, least", [("new EventSource('/stream')", 4.5, 0.0), ("fetch('/never')", 9.0, 5.0)])
def test_a_call_with_no_end_is_waited_for_once_and_five_seconds_at_most(call, longest, least):
    with _shop("<button onclick=\"o.textContent='sold'\">Sell</button><p id=o></p><script>%s</script>" % call) as address, live_page.Browser() as browser:
        browser.page("computer", person="nobody", address=address + "slow/first")  # a browser's first page takes longest
        begun = time.monotonic()
        browser.page("computer", person="Ben", address=address)
        took = time.monotonic() - begun
        begun = time.monotonic()
        assert "sold" in browser.page("computer", person="Ben", steps=[{"press": "Sell"}])["text"]
        assert least <= took < longest and time.monotonic() - begun < 4.5


ROWS = "<table><tr><td>Rye</td><td><button onclick=\"o.textContent='rye %s'\">%s</button></td></tr><tr><td>Oat</td><td><button onclick=\"o.textContent='oat %s'\">%s</button></td></tr></table>%s<p id=o></p>"


@pytest.mark.parametrize("says, extra, many", [("Sell", "", 2), ("Lend", "<a href='#'>Lend</a><button style='display:none'>Lend</button><button>Lend all</button>", 3)])
def test_a_press_that_had_a_choice_says_how_many_there_were(says, extra, many):
    with _shop(ROWS % (says, says, says, says, extra)) as address, live_page.Browser() as browser:
        browser.page("computer", person="Ana", address=address)
        first = browser.page("computer", person="Ana", steps=[{"press": says}])
        assert first["several"] == [{"says": says, "many": many}] and f"rye {says}" in first["text"]
        meant = browser.page("computer", person="Ana", steps=[{"press": says, "where": "Oat"}])
        assert meant["several"] == [] and f"oat {says}" in meant["text"]


@pytest.mark.parametrize("body, label, value", [
    ("<form aria-label='New loaf'><label>New loaf <input name=l oninput='o.textContent=this.value'></label></form><p id=o></p>", "New loaf", "Rye"),
    ("<section aria-label='Note'><div contenteditable=false aria-label='Note'>old</div><div contenteditable aria-label='Note' oninput='o.textContent=this.innerText'></div></section><p id=o></p>", "Note", "torn page"),
])
def test_only_what_can_be_filled_is_filled(body, label, value):
    with _shop(body) as address, live_page.Browser() as browser:
        browser.page("phone", person="Ana", address=address)
        seen = browser.page("phone", person="Ana", steps=[{"fill": label, "with": value}])
        assert seen["stopped"] == "" and value in seen["text"]


# ---- the form of the walk, with no browser ----


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_persons_size_goes_on_from_their_step_before(small):
    page = Page(*({"text": "x"} for _ in range(4)))
    bare = {k: v for k, v in _look(small).items() if k != "size"}
    walk = [_look(small, "one"), _look(small, "two", **{"as": "Ben", "size": "computer"}), {**bare, "name": "three"}, {**bare, "name": "four", "as": "Ben"}]
    assert page_walk.faults(walk) == [] and _met(page, walk) == []
    assert [asked[1:3] for asked in page.asked[1:]] == [("Ana", "phone"), ("Ben", "computer"), ("Ana", "phone"), ("Ben", "computer")]


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_all_that_is_wrong_in_the_form_is_said_at_once_and_nothing_is_started(tmp_path, small):
    bare = {k: v for k, v in _look(small).items() if k != "size"}
    walk = [
        {"do": "start", "name": "open"}, bare, "press Save", _look(small, "a", steps=[{"push": small.act}]), _look(small, "b", steps=[{"fill": "Ref"}]),
        _look(small, "c", steps=["Save"]), {"do": "restart", "name": "night"}, {"do": "start", "name": "again"}, {"do": "shows", "step": "a", "field": "text", "contains": "R1"},
        {"do": "send", "name": "many", "method": "GET", "path": "/", "times": page_walk.MOST_TIMES + 1}, {"do": "together", "name": "both", "steps": [1, 2]},
    ]
    root = _root(tmp_path, small, walk=walk)
    said = page_walk.seen(root, _receipt_of(small, 1), opener=lambda: pytest.fail("nothing is started for a walk nobody can do"))
    assert said[-1] == "The walk was not begun." and said[:-1] == page_walk.form_faults(root)
    for (step, why), line in zip([
        ("Step 2 (counter)", 'a page step needs a "size"'), ("Step 3", '"do" is one of'), ("Step 4 (a)", '{"push": "%s"}' % small.act), ("Step 5 (b)", '"fill": "Ref" has no "with"'),
        ("Step 6 (c)", '"press" or "fill"'), ("Step 9", "shows names the step 'a', which was not done since the last start"), ("Step 10 (many)", f"at most {page_walk.MOST_TIMES} times"),
        ("Step 11 (both)", '"do" is one of'),
    ], said[:-1], strict=True):
        assert line.startswith(f"{step} cannot be done as it is written: ") and why in line


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_what_was_done_together_can_be_shown_and_a_build_with_no_walk_has_no_faults(tmp_path, small):
    one, two = ({"do": "send", "name": name, "method": "GET", "path": "/"} for name in ("left", "right"))
    walk = [{"do": "together", "name": "both", "steps": [one, two]}, *({"do": "shows", "step": name, "field": "status", "equals": 200} for name in ("left", "right", "both", "begin"))]
    assert page_walk.faults(walk) == [] and page_walk.form_faults(_root(tmp_path, small)) == []


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
@pytest.mark.parametrize("name", ["owner approves, sends and accepts", "Mr. Lee's look (2nd)", "نظرة أولى"])
def test_a_name_takes_any_text_and_a_later_step_finds_it(small, name):
    page = Page({"text": f"R7 {small.thing}", "at": "/one"}, {"text": "x"})
    hand = Hand(page, {}, ".")
    walk = [_look(small, name), {"do": "shows", "step": name, "field": "text", "contains": "R7"}, _look(small, "next", path="{{%s.at}}" % name)]
    assert page_walk.faults(walk) == [] and page_walk.met(hand, walk) == [] and page.asked[2][3] == "/one"
    assert check_step({**_look(small), "name": " "}) == 'a page step needs a "name"'


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_longest_name_that_was_done_is_the_one_meant(small):
    page = Page({"at": "/short"}, {"at": "/long"}, {"text": "x"})
    page_walk.met(Hand(page, {}, "."), [_look(small, "a"), _look(small, "a.b"), _look(small, "c", path="{{a.b.at}}")])
    assert page.asked[3][3] == "/long"


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
@pytest.mark.parametrize("length, cut", [(page_walk.SHOWN_CHARS, False), (page_walk.SHOWN_CHARS + 1, True)])
def test_what_the_page_answered_is_shown_and_a_cut_is_said(small, length, cut):
    text = (small.thing * length)[:length]
    whole = {"text": text, "at": "/", "fields": [{"label": "Ref", "value": "R9"}]}
    facts = _met(Page(whole), [_look(small), {"do": "shows", "step": "counter", "field": "text", "contains": "paid"}, {"do": "shows", "step": "counter", "field": "fields.Ref.value", "equals": "R1"}])
    said = f'"{text[:page_walk.SHOWN_CHARS]}"' + (f" (cut: the first {page_walk.SHOWN_CHARS} of {length} characters)" if cut else "")
    assert facts[0].endswith(f"counter: text is {said}.") and facts[1].endswith(f'counter: fields.Ref.value is "R9". The page showed: {said}.')
    (stuck,) = _met(Page({**whole, "stopped": "step 1: no"}), [_look(small)])
    assert f"The page showed: {said}. Its buttons" in stuck and page_walk.SHOWN_CHARS == 1500


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_a_choice_is_told_with_the_next_thing_that_is_not_so_and_once(small):
    many = {"several": [{"says": small.act, "many": 3}], "text": "x"}
    note = f'Step 1 (counter) pressed the first of 3 things that say "{small.act}"; "where" names the row or card meant.'
    wrong = {"do": "shows", "step": "counter", "field": "text", "contains": "paid"}
    first, second = _met(Page(many), [_look(small), wrong, wrong])
    assert first.endswith(note) and note not in second
    (stuck,) = _met(Page({**many, "stopped": "step 2: no"}), [_look(small)])
    assert stuck.endswith(note)
    assert _met(Page(many), [_look(small)]) == []


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_writer_is_told_when_a_size_is_needed(tmp_path, small):
    assert '"size" is at the size that person had in their step before; their first one names it.' in page_walk.instructions(_root(tmp_path, small))[0]
    assert json.dumps(page_walk.in_form([])) == json.dumps([page_walk.START])

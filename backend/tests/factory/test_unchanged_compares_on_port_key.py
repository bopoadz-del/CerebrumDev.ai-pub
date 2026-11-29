"""A failure that repeats on a fresh grading port is marked unchanged.

The grading boot takes a fresh port every round, so a failure text that
quotes the product's address never matched the round before. Nothing shown
to the writer or stored as its finding is rewritten: "the same finding" is
decided on a comparison key, the finding with the one thing the grader
itself changed between rounds -- its own port number -- masked wherever that
number stands whole. The port is a fact the grader holds; nothing is read
from the failure's wording.

Every host, port, path, step and message below is invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.build.grader as grader
import app.factory.build.product_grader.ui_grader as ug
from app.factory.build import runner as runner_mod
from tests.factory.test_a_grader import (  # noqa: F401
    IDS,
    READS_INPUT,
    WRITER_RUN,
    _bp,
    _fake_pass,
    _fake_pass_harness,
    _workspace,
    independent_grader,
    smoke_blueprint,
)

BPS = [
    {"product_id": "quillon-desk", "product_name": "Quillon Desk", "summary": "parcel files",
     "ui_modules": ["dock_board"], "capabilities": [{"id": "parcel_tally", "description": "Tally parcels."}]},
    {"product_id": "verrin_ops", "product_name": "Verrin Ops", "summary": "kiln logs",
     "ui_modules": ["kiln_wall", "map"], "capabilities": [{"id": "kiln_cycle", "description": "Log kiln cycles."}]},
]
NO_DOCS = {"ask": "Run the floor.", "documents": {"file_types": [], "uploads": False}}
MARK = runner_mod.PORT_MARK


def _report(results_by_title):
    return {"suites": [{"specs": [
        {"title": title, "tests": [{"results": results}]} for title, results in results_by_title.items()
    ]}]}


def _failed(message):
    return [{"status": "failed", "error": {"message": message}}]


# --- failure_key: the port masked in every form, nothing else ---------------

@pytest.mark.parametrize("text, port, want", [
    # with a scheme
    ('navigating to "http://127.0.0.1:51734/", waiting', 51734, f'navigating to "http://127.0.0.1:{MARK}/", waiting'),
    # bare, as a refused connection names it
    ("connect ECONNREFUSED 127.0.0.1:6021", 6021, f"connect ECONNREFUSED 127.0.0.1:{MARK}"),
    # another scheme
    ("WebSocket ws://127.0.0.1:51734/live failed", 51734, f"WebSocket ws://127.0.0.1:{MARK}/live failed"),
    # percent-encoded, as a redirect carries it
    ("next=http%3A%2F%2F127.0.0.1%3A6021%2Fdash", 6021, f"next=http%3A%2F%2F127.0.0.1%3A{MARK}%2Fdash"),
    # twice in one text, and at the very start and end
    ("6021 then 127.0.0.1:6021", 6021, f"{MARK} then 127.0.0.1:{MARK}"),
])
def test_the_rounds_own_port_is_masked_wherever_it_stands_whole(text, port, want):
    assert runner_mod.failure_key(text, port) == want


@pytest.mark.parametrize("text, port", [
    # a longer number holding the port's digits is not the port
    ("connect ECONNREFUSED 127.0.0.1:517349", 51734),
    ("ws://127.0.0.1:60211/live", 6021),
    ("waited 16021 ms", 6021),
    # no port in the text, or no port known
    ("Expected: 200 Received: 404", 6021),
    ("navigating to http://127.0.0.1:51734/", None),
    # port 0 is no port: a whole 0 in the text is data
    ("Expected: 200 Received: 0", 0),
    ("retries left: 0 of 3", 0),
])
def test_text_without_the_port_standing_whole_keeps_its_key(text, port):
    assert runner_mod.failure_key(text, port) == text


@pytest.mark.parametrize("say", [
    lambda p: f'page.goto: net::ERR_ABORTED; navigating to "http://127.0.0.1:{p}/", waiting until "load"',
    lambda p: f"apiRequestContext.fetch: connect ECONNREFUSED 127.0.0.1:{p} Call log: GET /api/x",
    lambda p: f"redirected to /login?next=http%3A%2F%2F127.0.0.1%3A{p}%2Fdash",
    lambda p: f"WebSocket wss://127.0.0.1:{p}/live closed",
])
@pytest.mark.parametrize("ports", [(51734, 51802), (6021, 60211)])
def test_the_same_failure_on_two_ports_has_one_key(say, ports):
    a, b = ports
    assert say(a) != say(b)
    assert runner_mod.failure_key(say(a), a) == runner_mod.failure_key(say(b), b)


@pytest.mark.parametrize("ports", [(51734, 51802), (6021, 7044)])
def test_the_other_rounds_port_held_as_data_is_not_masked(ports):
    # Round 2's text quotes round 1's port as data: it is not round 2's own
    # port, so the keys differ and nothing is marked unchanged.
    a, b = ports
    first = f"GET http://127.0.0.1:{a}/x -> 500"
    second = f"GET http://127.0.0.1:{b}/x -> 500 (stale link to :{a})"
    assert runner_mod.failure_key(first, a) != runner_mod.failure_key(second, b)


# --- mark_unchanged on keys: the handed text is the text as written ---------

@pytest.mark.parametrize("ports", [(51734, 51802), (6021, 60211)])
def test_mark_unchanged_compares_keys_and_hands_the_text_as_written(ports):
    a, b = ports
    first = [f"UI step FAIL: load:/ -- saw: goto http://127.0.0.1:{a}/ refused", "UI step FAIL: bind:name -- saw: x"]
    second = [f"UI step FAIL: load:/ -- saw: goto http://127.0.0.1:{b}/ refused", "UI step FAIL: bind:name -- saw: y"]
    last = [runner_mod.failure_key(i, a) for i in first]
    handed, unchanged = runner_mod.mark_unchanged(second, last, [runner_mod.failure_key(i, b) for i in second])
    assert unchanged == [second[0]]
    assert handed == [second[0] + runner_mod.UNCHANGED_NOTE, second[1]]
    assert str(b) in handed[0]


@pytest.mark.parametrize("items, last", [(["A", "B"], ["A"]), (["C"], ["C"])])
def test_mark_unchanged_without_keys_compares_the_items(items, last):
    _, unchanged = runner_mod.mark_unchanged(items, last)
    assert unchanged == [i for i in items if i in last]


@pytest.mark.parametrize("payload, want", [
    ({"failure_keys": ["k1"], "failure_names": ["n1"]}, ["k1"]),
    ({"failure_keys": [], "failure_names": ["n2"]}, []),
    ({"failure_names": ["n3", "n4"]}, ["n3", "n4"]),
    ({}, []),
])
def test_a_round_compares_on_its_stored_keys_or_its_names_before_keys(payload, want):
    assert runner_mod.round_keys(payload) == want


# --- the grade carries the port it graded on ---------------------------------

@pytest.mark.parametrize("url, want", [
    ("http://127.0.0.1:51734", 51734), ("http://127.0.0.1:6021/", 6021),
    ("http://x", None), ("http://127.0.0.1:notaport", None), ("", None),
])
def test_port_of_reads_the_port_written_in_the_address(url, want):
    assert ug.port_of(url) == want


def _ui_round(bp, tmp_path, base_url, message_for):
    """grade_ui against ``base_url`` with a run that fails the first planned
    step with ``message_for(base_url)``: the grade and its writer items."""
    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]

    def fake(cmd, **kw):
        env = kw["env"]
        results = {n: [{"status": "passed"}] for n in names}
        results[names[0]] = _failed(message_for(env["BASE_URL"]))
        Path(env["PLAYWRIGHT_JSON_OUTPUT_NAME"]).write_text(json.dumps(_report(results)), encoding="utf-8")

    g = ug.grade_ui(bp, tmp_path, base_url=base_url, run=fake, brief=NO_DOCS)
    rows = {r["name"]: r for r in g.steps}
    items = [grader._with_evidence(f"UI step FAIL: {n}", ug.step_evidence(rows[n]))
             for n in names if not rows[n]["passed"]]
    return g, items


@pytest.mark.parametrize("bp, ports", [(BPS[0], (51734, 51802)), (BPS[1], (6021, 60211))])
def test_two_grade_ui_rounds_on_fresh_ports_are_marked_unchanged(tmp_path, bp, ports):
    def say(url):
        hostport = url.split("://", 1)[1]
        return f'connect ECONNREFUSED {hostport}; navigating to "{url}/"'

    g1, first = _ui_round(bp, tmp_path / "r1", f"http://127.0.0.1:{ports[0]}", say)
    g2, second = _ui_round(bp, tmp_path / "r2", f"http://127.0.0.1:{ports[1]}", say)
    assert (g1.port, g2.port) == ports
    # the findings are the run's own words, address and all
    assert str(ports[0]) in first[0] and str(ports[1]) in second[0]
    last = [runner_mod.failure_key(i, g1.port) for i in first]
    handed, unchanged = runner_mod.mark_unchanged(second, last, [runner_mod.failure_key(i, g2.port) for i in second])
    assert unchanged == second
    assert handed[0] == second[0] + runner_mod.UNCHANGED_NOTE


@pytest.mark.parametrize("bp, paths", [(BPS[0], ("/", "/dock")), (BPS[1], ("/v1/kiln", "/v1/kilns"))])
def test_a_different_failure_on_a_fresh_port_is_not_marked(tmp_path, bp, paths):
    g1, first = _ui_round(bp, tmp_path / "r1", "http://127.0.0.1:6100", lambda url: f"navigating to {url}{paths[0]}")
    g2, second = _ui_round(bp, tmp_path / "r2", "http://127.0.0.1:6200", lambda url: f"navigating to {url}{paths[1]}")
    last = [runner_mod.failure_key(i, g1.port) for i in first]
    handed, unchanged = runner_mod.mark_unchanged(second, last, [runner_mod.failure_key(i, g2.port) for i in second])
    assert unchanged == []
    assert handed == second


@pytest.mark.parametrize("port", [51734, None])
def test_run_grader_puts_the_ui_port_on_its_verdict(tmp_path, independent_grader, monkeypatch, port):  # noqa: F811
    step = "load:/"
    row = {"name": step, "status": "failed", "expected": "the page loads", "saw": f"goto :{port} refused"}

    class _Ui:
        ran = True
        errors: list = []
        ok = False
        failing = [step]
        not_run: list = []
        steps = [row]

        def to_dict(self):
            return {"ok": False, "ran": True, "failing": [step], "steps": self.steps}

    ui = _Ui()
    ui.port = port
    monkeypatch.setattr(grader, "_grade_ui", lambda blueprint, root, gradroot, base_url, brief=None: (ui, True, ""))
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.NOT_CERTIFIED and verdict.writer_items
    assert verdict.port == port


# --- the runner: rounds on fresh ports, end to end ---------------------------

def _run_rounds(monkeypatch, tmp_path, blueprint, verdicts):
    from app.factory.build.authority import BuildRole
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader.DISABLE_ENV, raising=False)
    seq = iter(verdicts)
    monkeypatch.setattr(grader, "run_grader", lambda **kw: next(seq))
    roles = _fake_pass_harness(monkeypatch)
    handed: list = []

    def writer(ctx):
        handed.append(tuple(str(i) for i in ctx.work_list))
        return _fake_pass(ctx)

    roles[BuildRole.WRITER] = writer
    r = RoleRunner(blueprint, tmp_path / "build", roles=roles,
                   brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = r.run()
    return r, handed, outcome


def _nc(item, port):
    return grader.GraderVerdict(tier=grader.NOT_CERTIFIED, items=(item,), writer_items=(item,), port=port)


def _grader_reworks(r):
    from app.factory.build.ledger import EventKind

    return [e for e in r.ledger.events() if e.kind is EventKind.REWORK
            and (e.payload or {}).get("gate") == grader.GRADER_GATE]


@pytest.mark.parametrize("say, ports", [
    (lambda p: f"UI step FAIL: load:/ -- saw: navigating to \"http://127.0.0.1:{p}/\"", [51734, 51802, 52011, 52300]),
    (lambda p: f"UI step FAIL: route:/v1/x -- saw: connect ECONNREFUSED 127.0.0.1:{p}", [6021, 60211, 7100, 7200]),
])
def test_a_repeat_on_fresh_ports_is_handed_back_marked_and_stored_with_its_key(
    smoke_blueprint, tmp_path, monkeypatch, say, ports  # noqa: F811
):
    verdicts = [_nc(say(p), p) for p in ports] + [_nc(say(ports[-1]), ports[-1])] * 3
    r, handed, outcome = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2
    assert reworks[0] == (say(ports[0]),)
    # handed as the run wrote it, with that round's own port, marked unchanged
    for n, h in enumerate(reworks[1:], start=1):
        assert h == (say(ports[n]) + runner_mod.UNCHANGED_NOTE,)
    events = _grader_reworks(r)
    for n, e in enumerate(events):
        assert e.payload["failure_names"] == [say(ports[n])]
        assert e.payload["failure_keys"] == [say(MARK)]
    # the stop names the repeat as the same failing item again
    assert "same failing items again" in outcome.detail


@pytest.mark.parametrize("stem", ["UI step FAIL: load:/ -- saw: goto :{p} code ", "UI step FAIL: bind:name -- saw: {p}/"])
def test_a_changed_failure_on_fresh_ports_is_never_marked(smoke_blueprint, tmp_path, monkeypatch, stem):  # noqa: F811
    verdicts = [_nc(stem.format(p=6000 + n) + str(n), 6000 + n) for n in range(6)]
    r, handed, outcome = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2
    assert not any(runner_mod.UNCHANGED_NOTE in i for h in reworks for i in h)
    assert "same failing items again" not in outcome.detail


@pytest.mark.parametrize("item", ["UI step FAIL: load:/ -- saw: refused", "function grade FAIL: cap_q -- why: rc=1"])
def test_a_round_recorded_before_keys_still_compares_on_its_names(smoke_blueprint, tmp_path, monkeypatch, item):  # noqa: F811
    # A verdict with no port: its key is its text, as before.
    r, handed, _ = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, [_nc(item, None)] * 6)
    reworks = [h for h in handed if h]
    assert reworks[0] == (item,)
    assert all(h == (item + runner_mod.UNCHANGED_NOTE,) for h in reworks[1:]) and len(reworks) >= 2
    assert all(e.payload["failure_keys"] == [item] for e in _grader_reworks(r))

# --- a failure text longer than the grader keeps: it is cut where the port cannot move the cut

from app.factory.build import port_mask  # noqa: E402
from app.factory.build.port_mask import PORT_WIDTH, cut_for_port, mask_port  # noqa: E402


def _long_say(pad, path="/dock_board"):
    """A Playwright call log long enough that a cut at FAILURE_CHARS lands in
    or around the address, moved one character at a time by ``pad``."""
    def say(url):
        head = ("Error: page.goto: Timeout 30000ms exceeded. Call log: "
                + "- waiting for navigation to finish " * 9)[:-16] + "x" * pad
        return head + f' - navigating to "{url}{path}", waiting until "load"'
    return say


def _four_quotes_say(found):
    """A call log that quotes the address four times and whose only varying
    part (``found`` elements) is near character 390: the 0eb5347 grade's case."""
    def say(url):
        # The same words whatever the port: nothing here is cut by length.
        return ("Error: locator.click: Timeout 30000ms exceeded. Call log: "
                + "".join(f'- GET {url}/v1/parcels/{n} ' for n in range(4))
                + "- waiting for locator('table#parcels tr') to be visible " * 2
                + f"- locator resolved to {found} elements; retrying click action on the first row of the table")
    return say


def _graded_round(tmp_path, monkeypatch, base_url, message_for, bp=BPS[0]):
    """One grader round whose UI layer is the real ``grade_ui`` (its run
    stood in): the verdict ``run_grader`` gives the runner."""
    ui, _items = _ui_round(bp, tmp_path / "ui", base_url, message_for)
    monkeypatch.setattr(grader, "_grade_ui", lambda blueprint, root, gradroot, base_url, brief=None: (ui, True, ""))
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    ws = _workspace(tmp_path / "ws", {i: READS_INPUT for i in IDS})
    return grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )


def _two_rounds(tmp_path, monkeypatch, ports, say1, say2=None):
    v1 = _graded_round(tmp_path / "r1", monkeypatch, f"http://127.0.0.1:{ports[0]}", say1)
    v2 = _graded_round(tmp_path / "r2", monkeypatch, f"http://127.0.0.1:{ports[1]}", say2 or say1)
    last = [runner_mod.failure_key(i, v1.port) for i in v1.writer_items]
    keys = [runner_mod.failure_key(i, v2.port) for i in v2.writer_items]
    handed, unchanged = runner_mod.mark_unchanged(v2.writer_items, last, keys)
    ui1 = [i for i in v1.writer_items if i.startswith("UI step FAIL")]
    ui2 = [i for i in v2.writer_items if i.startswith("UI step FAIL")]
    assert len(ui1) == 1 and len(ui2) == 1
    return ui1[0], ui2[0], handed, unchanged


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007)])
@pytest.mark.parametrize("pad", list(range(12)))
def test_a_long_failure_cut_anywhere_near_the_address_is_marked_unchanged(
    tmp_path, independent_grader, monkeypatch, pad, ports  # noqa: F811
):
    """The 502b89c grade: a cut at 400 characters landed inside the port for
    pads 8, 9, 10 and the repeat was not marked. On two ports of one length
    and of two lengths, every pad is the same finding."""
    say = _long_say(pad)
    _first, second, handed, unchanged = _two_rounds(tmp_path, monkeypatch, ports, say)
    assert second in unchanged and second + runner_mod.UNCHANGED_NOTE in handed
    # The finding is the run's own text from its first character, nothing
    # masked in it, and the port is in it whole or not at all.
    saw = second.split("saw: ", 1)[1]
    full = say(f"http://127.0.0.1:{ports[1]}")
    assert full.startswith(saw) and MARK not in second
    assert saw == cut_for_port(full, ports[1], ug.FAILURE_CHARS)
    rest = full[len(saw):]
    assert not (saw[-1:].isdigit() and rest[:1].isdigit())      # never cut inside a number of the address


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007)])
@pytest.mark.parametrize("found", [(3, 7), (12, 40)])
def test_two_failures_that_differ_near_the_end_of_what_is_shown_are_not_the_same(
    tmp_path, independent_grader, monkeypatch, found, ports  # noqa: F811
):
    """The 0eb5347 grade: a call log quoting the address four times, differing
    only near character 390 ("resolved to 3 elements" / "7 elements"). The
    writer sees two different findings, so they are not marked unchanged."""
    first, second, handed, unchanged = _two_rounds(
        tmp_path, monkeypatch, ports, _four_quotes_say(found[0]), _four_quotes_say(found[1]))
    assert f"resolved to {found[0]} e" in first and f"resolved to {found[1]} e" in second   # the difference is shown
    assert second not in unchanged and second in handed


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007)])
@pytest.mark.parametrize("found", [3, 40])
def test_the_same_failure_quoting_the_address_four_times_is_marked(
    tmp_path, independent_grader, monkeypatch, found, ports  # noqa: F811
):
    """The other side of the test above: the same four-quote failure on two
    fresh ports is one finding, whatever the ports' lengths."""
    first, second, handed, unchanged = _two_rounds(tmp_path, monkeypatch, ports, _four_quotes_say(found))
    assert first != second and second in unchanged
    assert second + runner_mod.UNCHANGED_NOTE in handed


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007)])
@pytest.mark.parametrize("pad", [0, 9])
def test_a_different_long_failure_on_a_fresh_port_is_not_marked(
    tmp_path, independent_grader, monkeypatch, pad, ports  # noqa: F811
):
    def other(url):
        return _long_say(pad)(url).replace("Timeout 30000ms", "Timeout 45000ms")
    _first, second, handed, unchanged = _two_rounds(tmp_path, monkeypatch, ports, _long_say(pad), other)
    assert second not in unchanged and second in handed


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007), (80, 65535)])
def test_the_cut_is_the_same_place_in_the_text_whatever_the_port(ports):
    """For every limit around the address: what is kept is the start of the
    text; a whole quote of the port is never split; and the two rounds' kept
    texts are the same once their ports are masked."""
    def text(port):
        return "x" * 60 + f' GET http://127.0.0.1:{port}/a then http://127.0.0.1:{port}/b and :{port} end ' + "y" * 60
    for chars in range(40, 200):
        kept = [cut_for_port(text(p), p, chars) for p in ports]
        for p, k in zip(ports, kept):
            assert text(p).startswith(k)
            # no whole quote of the port is split by the cut
            assert not any(q < len(k) < q + len(str(p)) for q in port_mask._whole_quotes(text(p), str(p))), (p, chars)
        assert mask_port(kept[0], ports[0]) == mask_port(kept[1], ports[1]), chars
    # with room for everything, nothing is cut
    assert cut_for_port(text(ports[0]), ports[0], 10_000) == text(ports[0])


@pytest.mark.parametrize("text, port, chars, want", [
    ("abcdef", None, 4, "abcd"),                       # no port known: a plain cut
    ("abcdef", 0, 4, "abcd"),
    ("", 51734, 400, ""),
    ("at :51734/x", 51734, 4, "at :"),                 # the limit falls before the quote
    ("at :51734/x", 51734, 5, "at :51734"),            # ... inside it: kept whole
    ("at :51734/x", 51734, 8, "at :51734"),
    ("at :51734/x", 51734, 9, "at :51734"),            # the quote counts as PORT_WIDTH
    ("at :51734/x", 51734, 10, "at :51734/"),
    ("at :9998/xy", 9998, 5, "at :9998"),              # a shorter port: same words kept
    ("at :9998/xy", 9998, 10, "at :9998/"),
    # a second quote AFTER the one that used the room: nothing more is kept
    ("a :51734/b :51734/c", 51734, 5, "a :51734"),
    ("a :9998/bb :9998/c", 9998, 5, "a :9998"),
    ("a :51734/b :51734/c", 51734, 9, "a :51734/"),
])
def test_cut_for_port_counts_a_quote_of_the_port_as_one_width_and_never_splits_it(text, port, chars, want):
    assert PORT_WIDTH == 5
    assert cut_for_port(text, port, chars) == want


@pytest.mark.parametrize("text, port, chars, want", [
    # The 1d45936 grade: a number that is not a quote of the port and that the
    # limit falls inside is left out whole. Cut after its first digits it would
    # end the kept text in "51734", which read alone IS the port.
    ("order 517349981 x", 51734, 11, "order "),
    ("order 517349981 x", 55239, 11, "order "),         # the same words whatever the port
    ("order 517349981 x", 51734, 7, "order "),
    ("order 517349981 x", 51734, 14, "order "),
    ("order 517349981 x", 51734, 15, "order 517349981"),   # the limit at the number's end: kept
    ("order 517349981 x", 51734, 16, "order 517349981 "),
    ("order 517349981 x", 51734, 6, "order "),             # the limit before it
    ("id 517340 here", 51734, 6, "id "),
    ("id 517340 here", 51734, 9, "id 517340"),
    ("517349981", 51734, 5, ""),                           # a text that is one long number keeps none of it
    ("a :51734/b 5173499 c", 51734, 12, "a :51734/b "),    # after a quote of the port as well
    ("a :51734/b 5173499 c", 51734, 18, "a :51734/b 5173499"),
    ("order 517349981 x", None, 11, "order 51734"),        # no port known: the plain cut, as before
    ("abc 12", 51734, 0, ""), ("abc 12", 51734, -1, ""), ("at :51734/x", 51734, -3, ""),   # no room: nothing kept
])
def test_a_number_the_limit_falls_inside_is_left_out_whole(text, port, chars, want):
    assert cut_for_port(text, port, chars) == want


@pytest.mark.parametrize("ports, data", [
    ((51734, 55239), "517349981"), ((52011, 9998), "520117"), ((9998, 10007), "99981"), ((80, 65535), "8080"),
])
def test_a_number_that_starts_with_the_ports_digits_never_changes_the_key(ports, data):
    """For every limit: the two rounds' kept texts are the same once each
    round's port is masked, the kept text is the start of the run's text,
    and it never ends inside a number. ``data`` is the product's own number
    (the same in both rounds) and begins with the first round's port."""
    def text(port):
        return (f"GET http://127.0.0.1:{port}/orders gave order {data} then {data}7 and x{data} "
                f"at :{port} end " + "y" * 30)
    for chars in range(0, len(text(ports[0])) + 8):
        kept = [cut_for_port(text(p), p, chars) for p in ports]
        assert mask_port(kept[0], ports[0]) == mask_port(kept[1], ports[1]), (chars, kept)
        for p, k in zip(ports, kept):
            rest = text(p)[len(k):]
            assert text(p).startswith(k) and not (k[-1:].isdigit() and rest[:1].isdigit()), (p, chars, k)


def _number_at_the_cut_say(data, into):
    """A call log in which the product's own number ``data`` stands where the
    cut at FAILURE_CHARS falls, ``into`` digits into it. The address is quoted
    once before it, so the cut is counted through a quote of the port."""
    def say(url):
        head, lead = f"Error: expect.toHaveText: GET {url}/orders ", " order "
        counted = len(head) - len(url.rsplit(":", 1)[1]) + PORT_WIDTH
        fill = "w" * (ug.FAILURE_CHARS - into - counted - len(lead))
        return head + fill + lead + data + " is not the order that was asked for, and the row stays unpaid"
    return say


@pytest.mark.parametrize("ports, data", [((51734, 55239), "517349981"), ((52011, 9998), "520117")])
@pytest.mark.parametrize("into", [0, 3, 5, 6])
def test_the_same_failure_is_marked_when_the_cut_falls_inside_a_number_starting_with_the_port(
    tmp_path, independent_grader, monkeypatch, into, ports, data  # noqa: F811
):
    """The 1d45936 grade, through grade_ui, run_grader and mark_unchanged:
    with the cut 5 digits into ``data`` both rounds' findings ended
    "... order 51734" and round 2 was NOT marked, because the first round's
    key masked that tail as its port."""
    say = _number_at_the_cut_say(data, into)
    first, second, handed, unchanged = _two_rounds(tmp_path, monkeypatch, ports, say)
    assert second in unchanged and second + runner_mod.UNCHANGED_NOTE in handed, (first, second)
    for finding in (first, second):
        saw = finding.split("saw: ", 1)[1]
        # The number is in the finding whole or not at all.
        assert saw.endswith(" order ") or data in saw, saw


@pytest.mark.parametrize("message, port", [
    ('navigating to "http://127.0.0.1:51734/"', 51734),
    ("the heading was not found", 6021),
    ('navigating to "http://127.0.0.1:51734/"', None),
])
def test_a_short_failure_is_handed_on_whole_and_the_row_carries_nothing_else(message, port):
    bp = BPS[0]
    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]
    results = {n: [{"status": "passed"}] for n in names}
    results[names[0]] = _failed(message)
    g = ug.parse_report(_report(results), bp, NO_DOCS, port=port)
    row = next(r for r in g.steps if r["name"] == names[0])
    assert row["saw"] == message
    assert set(row) == {"name", "kind", "target", "passed", "expected", "saw"}


@pytest.mark.parametrize("message", ["x" * 900, "y" * 401])
def test_the_cut_text_and_the_whole_text_are_the_same_reading(message):
    """``report_failures`` is ``failure_texts`` cut: one reading, two lengths."""
    bp = BPS[1]
    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]
    report = _report({names[0]: _failed("\x1b[31m" + message + "\x1b[0m   tail")})
    assert ug.failure_texts(report) == {names[0]: message + " tail"}
    assert ug.report_failures(report) == {names[0]: message[:ug.FAILURE_CHARS]}


def _cut_item(say, port):
    return "UI step FAIL: load:/ -- saw: " + cut_for_port(say(f"http://127.0.0.1:{port}"), port, ug.FAILURE_CHARS)


@pytest.mark.parametrize("ports", [[51734, 55239, 52011, 52300], [9998, 10007, 9123, 10450]])
def test_the_runner_marks_and_stops_on_a_long_repeat_on_fresh_ports(
    smoke_blueprint, tmp_path, monkeypatch, ports  # noqa: F811
):
    items = [_cut_item(_long_say(9), p) for p in ports]
    assert len(set(items)) == len(items)
    key = runner_mod.failure_key(items[0], ports[0])
    assert all(runner_mod.failure_key(i, p) == key for i, p in zip(items, ports))
    verdicts = [_nc(i, p) for i, p in zip(items, ports)] + [_nc(items[-1], ports[-1])] * 3
    r, handed, outcome = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2 and reworks[0] == (items[0],)
    for n, h in enumerate(reworks[1:], start=1):
        assert h == (items[n] + runner_mod.UNCHANGED_NOTE,)
    for n, e in enumerate(_grader_reworks(r)):
        assert e.payload["failure_names"] == [items[n]]
        assert e.payload["failure_keys"] == [key]
    assert "same failing items again" in outcome.detail


@pytest.mark.parametrize("ports", [[51734, 55239, 52011, 52300, 53400, 54500], [9998, 10007, 9123, 10450, 9777, 10990]])
def test_the_runner_never_marks_a_long_failure_that_keeps_changing(
    smoke_blueprint, tmp_path, monkeypatch, ports  # noqa: F811
):
    """The other side: each round's failure differs near the end of what is shown."""
    items = [_cut_item(_four_quotes_say(n + 2), p) for n, p in enumerate(ports)]
    verdicts = [_nc(i, p) for i, p in zip(items, ports)]
    _r, handed, outcome = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2
    assert not any(runner_mod.UNCHANGED_NOTE in i for h in reworks for i in h)
    assert "same failing items again" not in outcome.detail


@pytest.mark.parametrize("port", [51734, None])
def test_a_refused_grade_still_carries_the_ui_port(tmp_path, independent_grader, monkeypatch, port):  # noqa: F811
    """The 502b89c grade's test debt: the refusal return of ``run_grader``."""
    monkeypatch.setattr(grader, "graded_writer_refusal", lambda *a, **k: "independence refused: same writer")
    base = f"http://127.0.0.1:{port}" if port else "http://127.0.0.1"
    v = _graded_round(tmp_path, monkeypatch, base, _long_say(9))
    assert v.tier == grader.NOT_CERTIFIED and v.items[0].startswith("independence refused")
    assert v.port == port

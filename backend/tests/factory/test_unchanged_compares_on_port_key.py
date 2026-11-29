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


# --- a failure text longer than the grader keeps: the key is made before the cut

def _long_say(pad, path="/dock_board"):
    """A Playwright call log long enough that the grader's cut lands in or
    around the address, moved one character at a time by ``pad``."""
    def say(url):
        head = ("Error: page.goto: Timeout 30000ms exceeded. Call log: "
                + "- waiting for navigation to finish " * 9)[:-16] + "x" * pad
        return head + f' - navigating to "{url}{path}", waiting until "load"'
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
    handed, unchanged = runner_mod.mark_unchanged(v2.writer_items, runner_mod.item_keys(v1), runner_mod.item_keys(v2))
    return v1, v2, handed, unchanged


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007)])
@pytest.mark.parametrize("pad", list(range(12)))
def test_a_long_failure_cut_anywhere_in_the_address_is_marked_unchanged(
    tmp_path, independent_grader, monkeypatch, pad, ports  # noqa: F811
):
    """The 502b89c grade: the grader cuts a failure text to FAILURE_CHARS, and
    for pads 8, 9, 10 the cut lands inside the port. The repeat is still the
    same finding, on two ports of one length and of two lengths."""
    v1, v2, handed, unchanged = _two_rounds(tmp_path, monkeypatch, ports, _long_say(pad))
    ui_items = [i for i in v2.writer_items if i.startswith("UI step FAIL")]
    assert len(ui_items) == 1 and (v1.port, v2.port) == ports
    assert ui_items[0] in unchanged
    assert ui_items[0] + runner_mod.UNCHANGED_NOTE in handed
    # the finding is the run's own words, cut as before: nothing is masked in it
    saw = ui_items[0].split("saw: ", 1)[1]
    assert len(saw) == ug.FAILURE_CHARS and MARK not in ui_items[0]
    assert saw == _long_say(pad)(f"http://127.0.0.1:{ports[1]}")[:ug.FAILURE_CHARS]


@pytest.mark.parametrize("ports", [(51734, 55239), (9998, 10007)])
@pytest.mark.parametrize("pad", [0, 9])
def test_a_different_long_failure_on_a_fresh_port_is_not_marked(
    tmp_path, independent_grader, monkeypatch, pad, ports  # noqa: F811
):
    """The other side: the two rounds failed differently before the cut."""
    def other(url):
        return _long_say(pad)(url).replace("Timeout 30000ms", "Timeout 45000ms")
    _v1, v2, handed, unchanged = _two_rounds(tmp_path, monkeypatch, ports, _long_say(pad), other)
    ui_items = [i for i in v2.writer_items if i.startswith("UI step FAIL")]
    assert len(ui_items) == 1 and ui_items[0] not in unchanged
    assert ui_items[0] in handed


@pytest.mark.parametrize("pad, port", [(9, 51734), (10, 55239)])
def test_a_cut_inside_the_port_is_what_the_key_text_is_for(tmp_path, independent_grader, monkeypatch, pad, port):  # noqa: F811
    """What the verdict hands the runner for such a finding: the item as
    written (its tail is part of the port), and beside it the same item made
    from the text masked before the cut. Without the second the item's own
    key keeps the port's digits."""
    v = _graded_round(tmp_path, monkeypatch, f"http://127.0.0.1:{port}", _long_say(pad))
    item = next(i for i in v.writer_items if i.startswith("UI step FAIL"))
    part = item.rsplit(":", 1)[1]
    assert part and part != str(port) and str(port).startswith(part)   # the cut left part of the port
    assert runner_mod.failure_key(item, port) == item                  # nothing stands whole to mask
    keyed = v.key_texts[item]
    key_part = keyed.rsplit(":", 1)[1]
    assert key_part and MARK.startswith(key_part)                      # the mark stood there before the cut
    assert keyed.rsplit(":", 1)[0] == item.rsplit(":", 1)[0]           # the same finding up to the port
    assert runner_mod.item_keys(v)[list(v.writer_items).index(item)] == keyed


@pytest.mark.parametrize("message, port, keyed", [
    ('navigating to "http://127.0.0.1:51734/"', 51734, True),
    ('navigating to "http://127.0.0.1:6021/"', 6021, True),
    ('navigating to "http://127.0.0.1:51734/"', None, False),     # no port known
    ("the heading was not found", 51734, False),                  # the address is not quoted
    ("row 60211 was not found", 6021, False),                     # the port does not stand whole
])
def test_a_step_row_carries_a_key_text_only_when_masking_changes_it(message, port, keyed):
    bp = BPS[0]
    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]
    results = {n: [{"status": "passed"}] for n in names}
    results[names[0]] = _failed(message)
    g = ug.parse_report(_report(results), bp, NO_DOCS, port=port)
    row = next(r for r in g.steps if r["name"] == names[0])
    assert row["saw"] == message
    assert ("saw_key" in row) is keyed
    if keyed:
        assert row["saw_key"] == message.replace(str(port), MARK)
        assert ug.step_key_evidence(row) == ug.step_evidence(row).replace(str(port), MARK)
    else:
        assert ug.step_key_evidence(row) == ug.step_evidence(row)


@pytest.mark.parametrize("message", ["x" * 900, "y" * 401])
def test_the_cut_text_and_the_whole_text_are_the_same_reading(message):
    """``report_failures`` is ``failure_texts`` cut: one reading, two lengths."""
    bp = BPS[1]
    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]
    report = _report({names[0]: _failed("\x1b[31m" + message + "\x1b[0m   tail")})
    whole = ug.failure_texts(report)
    assert whole == {names[0]: message + " tail"}
    assert ug.report_failures(report) == {names[0]: message[:ug.FAILURE_CHARS]}


def _cut_items(ports, pad=9):
    """The findings two rounds hand on for one long failure, and their one key."""
    items, keys = [], []
    for port in ports:
        text = _long_say(pad)(f"http://127.0.0.1:{port}")
        items.append("UI step FAIL: load:/ -- saw: " + text[:ug.FAILURE_CHARS])
        keys.append("UI step FAIL: load:/ -- saw: " + runner_mod.failure_key(text, port)[:ug.FAILURE_CHARS])
    return items, keys


@pytest.mark.parametrize("ports", [[51734, 55239, 52011, 52300], [51802, 55901, 57100, 57200]])
def test_the_runner_marks_and_stops_on_a_repeat_whose_cut_is_inside_the_port(
    smoke_blueprint, tmp_path, monkeypatch, ports  # noqa: F811
):
    items, keys = _cut_items(ports)
    assert len(set(items)) == len(items) and len(set(keys)) == 1   # four findings, one key
    verdicts = [
        grader.GraderVerdict(tier=grader.NOT_CERTIFIED, items=(i,), writer_items=(i,), port=p, key_texts={i: k})
        for i, k, p in zip(items, keys, ports)
    ]
    verdicts += [verdicts[-1]] * 3
    r, handed, outcome = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2 and reworks[0] == (items[0],)
    for n, h in enumerate(reworks[1:], start=1):
        assert h == (items[n] + runner_mod.UNCHANGED_NOTE,)
    for n, e in enumerate(_grader_reworks(r)):
        assert e.payload["failure_names"] == [items[n]]
        assert e.payload["failure_keys"] == [keys[0]]
    assert "same failing items again" in outcome.detail


@pytest.mark.parametrize("ports", [[51734, 55239, 52011, 52300, 53400, 54500], [51802, 55901, 57100, 57200, 58300, 59400]])
def test_without_the_key_text_the_same_cut_findings_are_not_the_same(
    smoke_blueprint, tmp_path, monkeypatch, ports  # noqa: F811
):
    """The other side, and why the key text is carried: the cut findings
    alone differ in the port's own digits, so they compare as different."""
    items, _keys = _cut_items(ports)
    verdicts = [_nc(i, p) for i, p in zip(items, ports)]
    _r, handed, outcome = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2
    assert not any(runner_mod.UNCHANGED_NOTE in i for h in reworks for i in h)
    assert "same failing items again" not in outcome.detail


@pytest.mark.parametrize("port", [51734, None])
def test_a_refused_grade_still_carries_the_ui_port_and_key_texts(tmp_path, independent_grader, monkeypatch, port):  # noqa: F811
    """The 502b89c grade's test debt: the refusal return of ``run_grader``."""
    monkeypatch.setattr(grader, "graded_writer_refusal", lambda *a, **k: "independence refused: same writer")
    base = f"http://127.0.0.1:{port}" if port else "http://127.0.0.1"
    v = _graded_round(tmp_path, monkeypatch, base, _long_say(9))
    assert v.tier == grader.NOT_CERTIFIED and v.items[0].startswith("independence refused")
    assert v.port == port
    item = next(i for i in v.writer_items if i.startswith("UI step FAIL"))
    assert (item in v.key_texts) is bool(port)

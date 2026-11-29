"""A failure that repeats reads the same in both rounds.

The grading boot takes a fresh port every round, so a failure text that
quotes the product's address never matched the round before, and the writer
never saw the UNCHANGED mark for exactly the failures that repeat. The
address is the grader's own fact: it is reduced to the path where the grader
wrote it in. Nothing is read from the failure's wording.

Every host, port, path, step and message below is invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.build.grader as grader
import app.factory.build.product_grader.ui_grader as ug
from app.factory.build import runner as runner_mod

BPS = [
    {"product_id": "quillon-desk", "product_name": "Quillon Desk", "summary": "parcel files",
     "ui_modules": ["dock_board"], "capabilities": [{"id": "parcel_tally", "description": "Tally parcels."}]},
    {"product_id": "verrin_ops", "product_name": "Verrin Ops", "summary": "kiln logs",
     "ui_modules": ["kiln_wall", "map"], "capabilities": [{"id": "kiln_cycle", "description": "Log kiln cycles."}]},
]
NO_DOCS = {"ask": "Run the floor.", "documents": {"file_types": [], "uploads": False}}


def _report(results_by_title):
    return {"suites": [{"specs": [
        {"title": title, "tests": [{"results": results}]} for title, results in results_by_title.items()
    ]}]}


def _failed(message):
    return [{"status": "failed", "error": {"message": message}}]


# --- drop_origin -------------------------------------------------------------

@pytest.mark.parametrize("text, base, want", [
    ('navigating to "http://127.0.0.1:51734/", waiting', "http://127.0.0.1:51734", 'navigating to "/", waiting'),
    ("GET http://127.0.0.1:6021/v1/kiln?x=1 -> 500", "http://127.0.0.1:6021", "GET /v1/kiln?x=1 -> 500"),
    ("goto http://127.0.0.1:6021 failed", "http://127.0.0.1:6021/", "goto / failed"),
    ('at "http://127.0.0.1:6021", then', "http://127.0.0.1:6021", 'at "/", then'),
    ("a http://127.0.0.1:44/p and http://127.0.0.1:44/q", "http://127.0.0.1:44", "a /p and /q"),
])
def test_the_graders_own_address_becomes_its_path(text, base, want):
    assert ug.drop_origin(text, base) == want


@pytest.mark.parametrize("text, base", [
    # a longer port that starts with the grader's is a different address
    ("call http://127.0.0.1:60211/v1/x", "http://127.0.0.1:6021"),
    ("call http://127.0.0.1:44 9/y", "http://127.0.0.1:4"),
    # another host is not the grader's
    ("fetch https://cdn.invented.test/app.js failed", "http://127.0.0.1:6021"),
    ("Expected: 200 Received: 404", "http://127.0.0.1:6021"),
    # no address held: nothing changes
    ("navigating to http://127.0.0.1:51734/", ""),
    ("navigating to http://127.0.0.1:51734/", "/"),
])
def test_text_that_is_not_the_graders_address_is_kept_as_written(text, base):
    assert ug.drop_origin(text, base) == text


@pytest.mark.parametrize("base", ["http://127.0.0.1:6021", "http://127.0.0.1:51734"])
def test_report_failures_reduces_the_address_before_the_cut(base):
    # The cut is applied after the address is reduced: a long address no
    # longer pushes the end of the message past FAILURE_CHARS.
    tail = "z" * (ug.FAILURE_CHARS - len("load / "))
    got = ug.report_failures(_report({"load:/": _failed(f"load {base}/ {tail}")}), base_url=base)
    assert got == {"load:/": f"load / {tail}"}


@pytest.mark.parametrize("base, secret", [("http://127.0.0.1:6021", "tok-aa"), ("http://127.0.0.1:777", "tok-bb")])
def test_report_failures_reduces_the_address_and_still_redacts(base, secret):
    msg = f"\x1b[31mGET {base}/v1/q\x1b[39m sent Bearer {secret}"
    got = ug.report_failures(_report({"route:/v1/q": _failed(msg)}), secret, base)
    assert got == {"route:/v1/q": f"GET /v1/q sent Bearer {ug.REDACTED}"}


@pytest.mark.parametrize("base", ["http://127.0.0.1:6021", "http://127.0.0.1:51734"])
def test_report_failures_without_an_address_keeps_it(base):
    got = ug.report_failures(_report({"load:/": _failed(f"goto {base}/ failed")}))
    assert got == {"load:/": f"goto {base}/ failed"}


# --- the public path: two rounds, two ports, one failure ---------------------

def _round(bp, tmp_path, base_url, message_for):
    """grade_ui against ``base_url`` with a run that fails the first planned
    step with ``message_for(base_url)``; the writer items it yields."""
    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]

    def fake(cmd, **kw):
        env = kw["env"]
        results = {n: [{"status": "passed"}] for n in names}
        results[names[0]] = _failed(message_for(env["BASE_URL"]))
        Path(env["PLAYWRIGHT_JSON_OUTPUT_NAME"]).write_text(json.dumps(_report(results)), encoding="utf-8")

    g = ug.grade_ui(bp, tmp_path, base_url=base_url, run=fake, brief=NO_DOCS)
    rows = {r["name"]: r for r in g.steps}
    return [grader._with_evidence(f"UI step FAIL: {n}", ug.step_evidence(rows[n]))
            for n in names if not rows[n]["passed"]]


@pytest.mark.parametrize("bp, ports", [(BPS[0], (51734, 51802)), (BPS[1], (6021, 60211))])
def test_the_same_failure_on_a_new_port_is_marked_unchanged(tmp_path, bp, ports):
    def say(url):
        return f'page.goto: net::ERR_ABORTED; navigating to "{url}/", waiting until "load"'

    first = _round(bp, tmp_path / "r1", f"http://127.0.0.1:{ports[0]}", say)
    second = _round(bp, tmp_path / "r2", f"http://127.0.0.1:{ports[1]}", say)
    assert first and first == second
    assert all(str(p) not in first[0] for p in ports)
    handed, unchanged = runner_mod.mark_unchanged(second, first)
    assert unchanged == second
    assert handed[0].endswith(runner_mod.UNCHANGED_NOTE)


@pytest.mark.parametrize("bp, paths", [(BPS[0], ("/", "/dock")), (BPS[1], ("/v1/kiln", "/v1/kilns"))])
def test_a_different_failure_on_a_new_port_is_not_marked_unchanged(tmp_path, bp, paths):
    # The address is reduced to its path, and the path is part of the
    # failure: two different paths stay two different failures.
    first = _round(bp, tmp_path / "r1", "http://127.0.0.1:6100",
                   lambda url: f"navigating to {url}{paths[0]}")
    second = _round(bp, tmp_path / "r2", "http://127.0.0.1:6200",
                    lambda url: f"navigating to {url}{paths[1]}")
    assert first != second
    handed, unchanged = runner_mod.mark_unchanged(second, first)
    assert unchanged == []
    assert handed == second


# --- the address in its other forms -------------------------------------------

@pytest.mark.parametrize("text, base, want", [
    # a refused API request names the host:port bare, with no scheme
    ("apiRequestContext.fetch: connect ECONNREFUSED 127.0.0.1:51734 Call log: GET /api/x",
     "http://127.0.0.1:51734", "apiRequestContext.fetch: connect ECONNREFUSED  Call log: GET /api/x"),
    ("connect ECONNREFUSED 127.0.0.1:6021", "http://127.0.0.1:6021/", "connect ECONNREFUSED "),
    # another scheme leads the same host:port
    ("WebSocket ws://127.0.0.1:51734/live failed", "http://127.0.0.1:51734", "WebSocket ws:///live failed"),
    ("wss://127.0.0.1:6021 closed", "http://127.0.0.1:6021", "wss:// closed"),
    # a redirect carries the whole address percent-encoded
    ("at /login?next=http%3A%2F%2F127.0.0.1%3A51734%2Fdash", "http://127.0.0.1:51734", "at /login?next=%2Fdash"),
    ("back=http%3A%2F%2F127.0.0.1%3A6021 end", "http://127.0.0.1:6021", "back=%2F end"),
    # and the host:port alone percent-encoded
    ("host=127.0.0.1%3A6021&x=1", "http://127.0.0.1:6021", "host=&x=1"),
])
def test_every_form_of_the_graders_address_is_taken_out(text, base, want):
    assert ug.drop_origin(text, base) == want


@pytest.mark.parametrize("text, base", [
    # a longer port in each form is a different address
    ("connect ECONNREFUSED 127.0.0.1:517349", "http://127.0.0.1:51734"),
    ("ws://127.0.0.1:60211/live", "http://127.0.0.1:6021"),
    ("next=http%3A%2F%2F127.0.0.1%3A60211%2Fdash", "http://127.0.0.1:6021"),
    ("host=127.0.0.1%3A60211", "http://127.0.0.1:6021"),
    # the same port on another host is not the grader's
    ("connect ECONNREFUSED 10.0.0.9:6021", "http://127.0.0.1:6021"),
])
def test_another_address_in_any_form_is_kept(text, base):
    assert ug.drop_origin(text, base) == text


@pytest.mark.parametrize("bp, ports", [(BPS[0], (51734, 51802)), (BPS[1], (6021, 60211))])
def test_a_refused_request_on_a_new_port_is_marked_unchanged(tmp_path, bp, ports):
    def say(url):
        hostport = url.split("://", 1)[1]
        return f"apiRequestContext.fetch: connect ECONNREFUSED {hostport}\nCall log:\n  - GET {url}/api/x"

    first = _round(bp, tmp_path / "r1", f"http://127.0.0.1:{ports[0]}", say)
    second = _round(bp, tmp_path / "r2", f"http://127.0.0.1:{ports[1]}", say)
    assert first and first == second
    assert all(str(p) not in first[0] for p in ports)
    handed, unchanged = runner_mod.mark_unchanged(second, first)
    assert unchanged == second
    assert handed[0].endswith(runner_mod.UNCHANGED_NOTE)


# --- the bearer is redacted before the address is taken out --------------------

@pytest.mark.parametrize("secret, port", [("abcdh", 51734), ("q9-zh", 6021)])
def test_a_bearer_against_the_address_is_redacted_whole(secret, port):
    # The bearer's tail runs into the address with no separator: taking the
    # address out first would cut the bearer and leave its head unredacted.
    base = f"http://127.0.0.1:{port}"
    got = ug.report_failures(_report({"load:/": _failed(f"tok={secret}ttp://127.0.0.1:{port}/x")}), secret, base)
    assert secret[:-1] not in got["load:/"]
    assert got["load:/"].startswith(f"tok={ug.REDACTED}")


@pytest.mark.parametrize("secret, port", [("ab", 51734), ("kz", 6021)])
def test_a_bearer_joined_by_taking_the_address_out_is_redacted(secret, port):
    # The two halves of the bearer sit either side of the address; taking
    # the address out joins them, and the joined bearer is redacted too.
    base = f"http://127.0.0.1:{port}"
    text = f"x {secret[0]}127.0.0.1:{port}{secret[1]} y"
    got = ug.report_failures(_report({"load:/": _failed(text)}), secret, base)
    assert got == {"load:/": f"x {ug.REDACTED} y"}

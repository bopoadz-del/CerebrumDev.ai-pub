"""Chain tests for step 8's Tester half: a real product is booted from its
declared start command, typed probes are made against it, and the receipts
are read back from disk. No model, no mock of the product."""

from __future__ import annotations

import email
import email.policy
import json
import socket
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.factory.flow.probe_run as probe_run
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.qa_receipts as qa_receipts
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.probe_run import Observation
from app.factory.flow.qa_brief import CommandProbe, GradingItem, HttpProbe, JsonPathEquals, TestingItem
from pydantic import ValidationError


def as_item(flat, item_id="p1"):
    """A flat probe literal as NQA's real ``TestingItem``: probe and expect apart."""
    flat = dict(flat)
    expect = flat.pop("expect", None)
    return TestingItem.model_validate(
        {"id": item_id, "covers": [{"unassigned": 0}], "probe": flat, "expect": expect or {}}
    )


SERVER = textwrap.dedent(
    """
    import json, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    store = []
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, doc):
            raw = json.dumps(doc).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/health": return self._send(200, {"ok": True})
            if self.path == "/items": return self._send(200, {"items": store})
            self._send(404, {"error": "no"})
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            store.append(json.loads(self.rfile.read(n)))
            self._send(201, {"count": len(store)})
    print("serving", flush=True)
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _product(tmp_path: Path, dockerfile: bool = True) -> tuple[Path, Path, dict]:
    product = tmp_path / "product"
    product.mkdir()
    (product / "server.py").write_text(SERVER, encoding="utf-8")
    if dockerfile:
        (product / "Dockerfile").write_text(
            'FROM python:3\nCMD ["python", "server.py"]\n', encoding="utf-8"
        )
    port = _free_port()
    start = {"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"}
    return product, tmp_path / "qa", start


def _boot(product, qa, start, build_id="b1"):
    return probe_run.start_product(
        product, qa, start, build_id, boot_timeout_s=20, http_timeout_s=5
    )


@pytest.mark.parametrize(
    "probes, met",
    [
        (
            [
                {
                    "kind": "http",
                    "method": "POST",
                    "path": "/items",
                    "body": {"name": "a"},
                    "expect": {"status": 201, "json_path_equals": {"path": ["count"], "value": 1}},
                },
                {
                    "kind": "http",
                    "method": "GET",
                    "path": "/items",
                    "expect": {
                        "status": 200,
                        "json_path_equals": {"path": ["items", 0, "name"], "value": "a"},
                        "body_contains": "items",
                    },
                },
            ],
            [True, True],
        ),
        (
            [
                {"kind": "http", "method": "GET", "path": "/items", "expect": {"status": 404}},
                {
                    "kind": "http",
                    "method": "GET",
                    "path": "/missing",
                    "expect": {"status": 404, "json_path_equals": {"path": ["error"], "value": "no"}},
                },
                {
                    "kind": "http",
                    "method": "POST",
                    "path": "/items",
                    "body": {"name": "b"},
                    "expect": {"json_path_equals": {"path": ["count"], "value": 5}},
                },
                {
                    "kind": "command",
                    "argv": [sys.executable, "-c", "print('hi')"],
                    "timeout_s": 10,
                    "expect": {"exit_code": 0},
                },
                {
                    "kind": "command",
                    "argv": [sys.executable, "-c", "import sys; sys.exit(3)"],
                    "timeout_s": 10,
                    "expect": {"exit_code": 0},
                },
            ],
            [False, True, False, True, False],
        ),
    ],
)
def test_booted_product_probed_and_receipt_read_back(tmp_path, probes, met):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        items = [as_item(p) for p in probes]
        unmet = [
            probe_run.check_expectations(i, probe_run.run_probe(i, running)) for i in items
        ]
    finally:
        probe_run.stop_product(running)
    assert [not u for u in unmet] == met
    boot = qa_receipts.load_boot_receipt(qa)
    assert (boot.booted, boot.host) == (True, qa_receipts.PLAIN_PROCESS)
    assert boot.start_argv == start["argv"]
    assert boot.health == "/health"
    assert "serving" in boot.output_tail
    assert boot.dockerfile_sha256 == probe_run.dockerfile_sha256(product)
    assert running.process.poll() is not None  # stopped, not left running
    assert not running.log_path.exists()


@pytest.mark.parametrize(
    "start_edit, reason",
    [
        (
            {"argv": [sys.executable, "-c", "print('boom'); raise SystemExit(4)"]},
            "exited with code 4",
        ),
        ({"argv": [sys.executable, "-c", "import time; time.sleep(60)"]}, "no 2xx answer"),
        ({"argv": []}, "not a non-empty list"),
        ({"port": "80"}, "start.port"),
        ({"health": "health"}, "start.health"),
        ({"argv": ["definitely-not-a-program-xyz"]}, "start.argv could not be launched"),
    ],
)
def test_product_that_does_not_boot_leaves_a_failed_boot_receipt(tmp_path, start_edit, reason):
    product, qa, start = _product(tmp_path)
    start = {**start, **start_edit}
    with pytest.raises(probe_run.ProductDidNotStart, match=reason):
        probe_run.start_product(product, qa, start, "b9", boot_timeout_s=1.5, http_timeout_s=0.5)
    boot = qa_receipts.load_boot_receipt(qa)
    assert (boot.booted, boot.host) == (False, qa_receipts.PLAIN_PROCESS)
    assert boot.build_id == "b9"
    assert reason in boot.output_tail


@pytest.mark.parametrize("dockerfile", [True, False])
def test_boot_receipt_states_the_dockerfile_hash_or_none(tmp_path, dockerfile):
    product, qa, start = _product(tmp_path, dockerfile=dockerfile)
    running = _boot(product, qa, start)
    probe_run.stop_product(running)
    got = qa_receipts.load_boot_receipt(qa).dockerfile_sha256
    assert (got is not None) == dockerfile


@pytest.mark.parametrize(
    "probe, obs_kind",
    [
        (
            {
                "kind": "command",
                "argv": [sys.executable, "-c", "import time; time.sleep(30)"],
                "timeout_s": 1,
                "expect": {"exit_code": 0},
            },
            "did not finish",
        ),
        (
            {
                "kind": "command",
                "argv": ["no-such-program-xyz"],
                "timeout_s": 5,
                "expect": {"exit_code": 0},
            },
            "could not be launched",
        ),
    ],
)
def test_a_probe_that_cannot_run_is_never_met(tmp_path, probe, obs_kind):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        obs = probe_run.run_probe(as_item(probe), running)
    finally:
        probe_run.stop_product(running)
    assert obs.ran is False
    assert obs_kind in obs.error
    unmet = probe_run.check_expectations(as_item(probe), obs)
    assert unmet and "did not run" in unmet[0]


def test_http_probe_with_dead_product_does_not_run(tmp_path):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    probe_run.stop_product(running)
    obs = probe_run.run_probe(
        as_item({"kind": "http", "method": "GET", "path": "/health", "expect": {"status": 200}}),
        running,
    )
    assert obs.ran is False and "could not be made" in obs.error


@pytest.mark.parametrize(
    "probe, obs, expected",
    [
        ({"kind": "http", "method": "GET", "path": "/x", "expect": {"status": 200}}, Observation(True, status=200), []),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"status": 200}},
            Observation(True, status=500),
            ["status was 500, expected 200"],
        ),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"body_contains": "x"}},
            Observation(True, status=200, body="abc"),
            ["the output does not contain 'x'"],
        ),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"json_path_equals": {"path": ["a"], "value": 1}}},
            Observation(True, status=200, body="nope"),
            ["the body is not JSON"],
        ),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"json_path_equals": {"path": ["a", 9], "value": 1}}},
            Observation(True, status=200, body='{"a": [1]}'),
            ["['a', 9] is not in the body"],
        ),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"json_path_equals": {"path": ["a", 0], "value": 2}}},
            Observation(True, status=200, body='{"a": [1]}'),
            ["['a', 0] was 1, expected 2"],
        ),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"json_path_equals": {"path": ["a"], "value": None}}},
            Observation(True, status=200, body='{"a": null}'),
            [],
        ),
        (
            {"kind": "http", "method": "GET", "path": "/x", "expect": {"json_path_equals": {"path": ["a"], "value": None}}},
            Observation(True, status=200, body='{"a": 1}'),
            ["['a'] was 1, expected None"],
        ),
        (
            {"kind": "command", "argv": ["x"], "timeout_s": 1, "expect": {"exit_code": 0}},
            Observation(True, exit_code=2),
            ["exit code was 2, expected 0"],
        ),
        ({"kind": "command", "argv": ["x"], "timeout_s": 1, "expect": {"exit_code": 0}}, Observation(True, exit_code=0), []),
    ],
)
def test_check_expectations_names_each_unmet_expectation(probe, obs, expected):
    assert probe_run.check_expectations(as_item(probe), obs) == expected


@pytest.mark.parametrize(
    "probe",
    [
        {"kind": "grpc", "expect": {"status": 1}},
        {"kind": "http", "method": "GET", "path": "/x", "expect": {}},
        {"kind": "http", "method": "GET", "path": "/x", "expect": {"exit_code": 0}},
        {"kind": "http", "method": "GET", "path": "/x", "expect": {"colour": "red"}},
        {"kind": "http", "method": "GET", "path": "/x", "expect": {"json_path_equals": ["a"]}},
        {"kind": "command", "argv": "echo", "timeout_s": 5, "expect": {"exit_code": 0}},
        {"kind": "command", "argv": ["x"], "expect": {"exit_code": 0}},
    ],
)
def test_check_expectations_never_sees_an_item_step_6_refuses(probe):
    """The checks step 8 dropped are step 6's: NQA's TestingItem refuses these forms."""
    with pytest.raises(ValidationError):
        as_item(probe)


@pytest.mark.parametrize("level, item", [("prototype", "g1"), ("production", "g2")])
def test_start_receipt_and_tester_receipt_pair_round_trip(tmp_path, level, item):
    results = [qa_receipts.ProbeResult(item_id="t1", ran=True, observation="status 201")]
    qa = tmp_path / "qa"
    qa_receipts.write_tester_receipt(
        qa, qa_receipts.TesterReceipt(build_id="b", fingerprint="f", status="PASS", results=results)
    )
    qa_receipts.write_grader_receipt(
        qa,
        qa_receipts.GraderReceipt(
            build_id="b",
            fingerprint="f",
            level=level,
            status="PASS",
            verdicts=[
                qa_receipts.ItemVerdict(item_id=item, verdict="met", evidence="seen at routes.py:3")
            ],
        ),
    )
    tester, grader = qa_receipts.load_receipts(qa)
    assert (tester.status, grader.status, grader.level, grader.verdicts[0].item_id) == (
        "PASS",
        "PASS",
        level,
        item,
    )
    on_disk = json.loads((qa / qa_receipts.TESTER_FILE).read_text(encoding="utf-8"))
    assert on_disk["schema"] == "qa_receipt.v1" and "code_version" not in on_disk


def _tester(status, results, reason=""):
    return qa_receipts.TesterReceipt(
        build_id="b", fingerprint="f", status=status, results=results, reason=reason
    )


@pytest.mark.parametrize(
    "build",
    [
        lambda: _tester("PASS", []),
        lambda: _tester(
            "PASS", [qa_receipts.ProbeResult(item_id="t", ran=True, observation="", unmet=["x"])]
        ),
        lambda: _tester(
            "FAIL", [qa_receipts.ProbeResult(item_id="t", ran=True, observation="")], "reason"
        ),
        lambda: _tester("FAIL", []),
        lambda: qa_receipts.ProbeResult(item_id="t", ran=False, observation=""),
        lambda: qa_receipts.ItemVerdict(item_id="g", verdict="met"),
        lambda: qa_receipts.GraderReceipt(
            build_id="b",
            fingerprint="f",
            level="l",
            status="PASS",
            verdicts=[qa_receipts.ItemVerdict(item_id="g", verdict="met", evidence="e")],
            level_breaches=["higher level item"],
        ),
        lambda: qa_receipts.GraderReceipt(
            build_id="b",
            fingerprint="f",
            level="l",
            status="FAIL",
            verdicts=[qa_receipts.ItemVerdict(item_id="g", verdict="met", evidence="e")],
        ),
        lambda: qa_receipts.GraderReceipt(
            build_id="b",
            fingerprint="f",
            level="l",
            status="PASS",
            verdicts=[qa_receipts.ItemVerdict(item_id="g", verdict="not_met", why="w")],
        ),
    ],
)
def test_a_receipt_that_contradicts_itself_is_refused(build):
    with pytest.raises(Exception, match="(?s)PASS|FAIL|did not run|cited evidence"):
        build()


def test_load_receipts_refuses_missing_malformed_and_unpaired(tmp_path):
    qa = tmp_path / "qa"
    with pytest.raises(qa_receipts.ReceiptMissing):
        qa_receipts.load_receipts(qa)
    qa.mkdir()
    (qa / qa_receipts.TESTER_FILE).write_text("not json", encoding="utf-8")
    (qa / qa_receipts.GRADER_FILE).write_text("{}", encoding="utf-8")
    with pytest.raises(qa_receipts.ReceiptMalformed):
        qa_receipts.load_receipts(qa)
    good = [qa_receipts.ProbeResult(item_id="t", ran=True, observation="")]
    qa_receipts.write_tester_receipt(
        qa, qa_receipts.TesterReceipt(build_id="b1", fingerprint="f", status="PASS", results=good)
    )
    qa_receipts.write_grader_receipt(
        qa,
        qa_receipts.GraderReceipt(
            build_id="b2",
            fingerprint="f",
            level="l",
            status="PASS",
            verdicts=[qa_receipts.ItemVerdict(item_id="g", verdict="met", evidence="e")],
        ),
    )
    with pytest.raises(qa_receipts.ReceiptMalformed, match="not for the same build"):
        qa_receipts.load_receipts(qa)
    # a hand-edited PASS over a failed probe is refused on read
    raw = json.loads((qa / qa_receipts.TESTER_FILE).read_text(encoding="utf-8"))
    raw["results"][0]["unmet"] = ["status was 500, expected 200"]
    (qa / qa_receipts.TESTER_FILE).write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(qa_receipts.ReceiptMalformed):
        qa_receipts.load_receipts(qa)


@pytest.mark.parametrize("text, chars, want", [("abcdef", 3, "def"), ("ab", 10, "ab")])
def test_tail_keeps_the_last_characters(tmp_path, text, chars, want):
    path = tmp_path / "log.txt"
    path.write_text(text, encoding="utf-8")
    assert probe_run._tail(path, chars) == want


@pytest.mark.parametrize("path, want", [("/health", 200), ("/nope", 404)])
def test_get_status_reads_live_and_dead_products(tmp_path, path, want):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        live = probe_run.get_status(running.base_url + path, 5)
    finally:
        probe_run.stop_product(running)
    assert live == want
    assert probe_run.get_status(running.base_url + path, 1) is None


@pytest.mark.parametrize(
    "document, path, want",
    [({"a": [{"b": 7}]}, ["a", 0, "b"], 7), ({"a": {"x": "y"}}, ["a", "x"], "y")],
)
def test_json_path_walks_maps_and_lists(document, path, want):
    assert probe_run._json_path(document, path) == want
    with pytest.raises((KeyError, IndexError, TypeError)):
        probe_run._json_path(document, path + ["zz"])


@pytest.mark.parametrize(
    "wanted, body, expected",
    [
        ({"path": ["a"], "value": 1}, '{"a": 1}', []),
        ({"path": ["a"], "value": 2}, '{"a": 1}', ["['a'] was 1, expected 2"]),
        ({"path": ["a", 3], "value": 2}, '{"a": [1]}', ["['a', 3] is not in the body"]),
        ({"path": ["a"], "value": 1}, "x", ["the body is not JSON"]),
    ],
)
def test_json_unmet_names_the_unmet_path(wanted, body, expected):
    assert probe_run._json_unmet(JsonPathEquals.model_validate(wanted), body) == expected


@pytest.mark.parametrize(
    "probe, status, text",
    [
        ({"kind": "http", "method": "POST", "path": "/items", "body": {"n": 1}}, 201, "count"),
        ({"kind": "http", "method": "GET", "path": "/missing"}, 404, "error"),
    ],
)
def test_http_makes_the_request_as_written(tmp_path, probe, status, text):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        obs = probe_run.http_probe(HttpProbe.model_validate(probe), running)
    finally:
        probe_run.stop_product(running)
    assert (obs.ran, obs.status) == (True, status) and text in obs.body


@pytest.mark.parametrize(
    "code, exit_code",
    [("print('x')", 0), ("raise SystemExit(5)", 5)],
)
def test_command_reports_exit_code_and_output(tmp_path, code, exit_code):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        obs = probe_run._command(
            CommandProbe(kind="command", argv=[sys.executable, "-c", code], timeout_s=10), running
        )
    finally:
        probe_run.stop_product(running)
    assert (obs.ran, obs.exit_code) == (True, exit_code)


@pytest.mark.parametrize(
    "start, reason, tail, argv, host",
    [
        ({"argv": ["a", "b"], "health": "/h"}, "r1", "t1", ["a", "b"], "DockerHost"),
        ({"argv": "nope"}, "r2", "", [], qa_receipts.PLAIN_PROCESS),
    ],
)
def test_failed_boot_writes_the_receipt_and_returns_the_error(tmp_path, start, reason, tail, argv, host):
    err = probe_run.failed_boot(tmp_path / "qa", "bid", start, "abc", reason, tail, host=host)
    assert isinstance(err, probe_run.ProductDidNotStart) and str(err) == reason
    boot = qa_receipts.load_boot_receipt(tmp_path / "qa")
    assert (boot.booted, boot.build_id, boot.start_argv, boot.dockerfile_sha256, boot.host) == (
        False,
        "bid",
        argv,
        "abc",
        host,
    )
    assert boot.output_tail == (tail + "\n" + reason).strip()


SICK = (
    "import sys\n"
    "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
    "class H(BaseHTTPRequestHandler):\n"
    "    def log_message(self, *a): pass\n"
    "    def do_GET(self):\n"
    "        self.send_response(int(sys.argv[2])); self.send_header('Content-Length', '0'); self.end_headers()\n"
    "HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n"
)


@pytest.mark.parametrize("code, boots", [(200, True), (204, True), (500, False), (404, False)])
def test_only_a_2xx_health_answer_counts_as_booted(tmp_path, code, boots):
    product, qa, start = _product(tmp_path)
    (product / "sick.py").write_text(SICK, encoding="utf-8")
    start = {**start, "argv": [sys.executable, "sick.py", str(start["port"]), str(code)]}
    if boots:
        probe_run.stop_product(_boot(product, qa, start))
    else:
        with pytest.raises(probe_run.ProductDidNotStart, match="no 2xx answer"):
            probe_run.start_product(product, qa, start, "b", boot_timeout_s=1.5, http_timeout_s=0.5)
    assert qa_receipts.load_boot_receipt(qa).booted is boots


ENV_SERVER = textwrap.dedent(
    """
    import json, os, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    NAME = sys.argv[2]
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            raw = json.dumps({"ok": True, "seen": NAME in os.environ}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)


@pytest.mark.parametrize(
    "name, value, seen",
    [
        ("FACTORY_TEST_PROVIDER_API_KEY", "sk-not-for-the-product", False),
        ("FACTORY_TEST_DB_PASSWORD", "pw-2", False),
        ("PATH", None, True),
    ],
)
def test_start_product_and_command_probe_get_only_the_minimal_env(
    tmp_path, monkeypatch, name, value, seen
):
    """probe_run.start_product and probe_run._command (module
    app.factory.flow.probe_run): a variable set in the Factory process never
    reaches the product or a command probe; a passthrough one (PATH) does."""
    if value is not None:
        monkeypatch.setenv(name, value)
    product = tmp_path / "product"
    product.mkdir()
    (product / "server.py").write_text(ENV_SERVER, encoding="utf-8")
    port = _free_port()
    start = {
        "argv": [sys.executable, "server.py", str(port), name],
        "port": port,
        "health": "/health",
    }
    running = _boot(product, tmp_path / "qa", start)
    try:
        http = probe_run.run_probe(
            as_item(
                {"kind": "http", "method": "GET", "path": "/health", "expect": {"status": 200}}
            ),
            running,
        )
        cmd = probe_run.run_probe(
            as_item(
                {
                    "kind": "command",
                    "argv": [sys.executable, "-c", f"import os; print({name!r} in os.environ)"],
                    "timeout_s": 20,
                    "expect": {"exit_code": 0},
                }
            ),
            running,
        )
    finally:
        probe_run.stop_product(running)
    assert json.loads(http.body) == {"ok": True, "seen": seen}
    assert cmd.ran and cmd.exit_code == 0
    assert cmd.body.strip() == str(seen)
    if value is not None:
        assert value not in http.body + cmd.body


# ---- the http probe's upload: a multipart/form-data request the Tester sends ----


def _strict_multipart(raw: bytes, boundary: str) -> bool:
    """What a strict form parser asks of a multipart body (the standard library's
    MIME parser forgives it): every delimiter line and every part-header line ends
    with CRLF, and each part's headers end with an empty CRLF line."""
    mark = b"--" + boundary.encode()
    pieces = raw.split(mark)
    if pieces[0] != b"" or not pieces[-1].startswith(b"--") or len(pieces) < 3:
        return False
    for piece in pieces[1:-1]:
        headers, gap, _content = piece.partition(b"\r\n\r\n")
        if not (piece.startswith(b"\r\n") and gap and piece.endswith(b"\r\n")):
            return False
        if b"\n" in headers.replace(b"\r\n", b""):
            return False
    return True


class _UploadReader(BaseHTTPRequestHandler):
    """A product route that reads a multipart upload as a strict form parser does
    (``_strict_multipart``) and answers with what arrived; ``/signin`` answers with a
    token and a cookie."""

    def log_message(self, *args):
        pass

    def _answer(self, code, doc, cookie=None):
        raw = json.dumps(doc).encode()
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", f"session={cookie}; Path=/; HttpOnly")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/signin"):
            word = self.path.split("=", 1)[1]
            return self._answer(200, {"token": f"t-{word}"}, cookie=f"c-{word}")
        head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
        message = email.message_from_bytes(head + raw, policy=email.policy.HTTP)
        if not message.is_multipart() or message.defects or not _strict_multipart(raw, message.get_boundary()):
            return self._answer(400, {"error": "Invalid multipart data"})
        parts = [
            {
                "name": part.get_param("name", header="content-disposition"),
                "filename": part.get_filename(),
                "type": part.get_content_type(),
                "charset": part.get_content_charset(),
                "content": part.get_payload(decode=True).decode("utf-8"),
            }
            for part in message.iter_parts()
        ]
        seen = {"Cookie": self.headers.get("Cookie"), "Authorization": self.headers.get("Authorization")}
        self._answer(201, {"parts": parts, "seen": seen})


@pytest.fixture
def upload_product():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _UploadReader)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(base_url=f"http://127.0.0.1:{server.server_address[1]}", http_timeout_s=5.0)
    finally:
        server.shutdown()
        server.server_close()


UPLOADS = [
    ({"field_name": "file", "file_name": "notes.txt", "content_type": "text/plain", "content": "line one\nline two"},
     "text/plain", None),
    ({"field_name": "document", "file_name": "rates.csv", "content_type": "text/csv; charset=utf-8",
      "content": "item,rate\r\n--not-the-boundary\r\nbéton,120\r\n"},
     "text/csv", "utf-8"),
]


def _upload_probe(upload, carry=()):
    return HttpProbe.model_validate(
        {"kind": "http", "method": "POST", "path": "/uploads", "upload": upload, "carry": list(carry)}
    )


def _arrived(upload, kind, charset):
    return [{"name": upload["field_name"], "filename": upload["file_name"], "type": kind, "charset": charset,
             "content": upload["content"]}]


@pytest.mark.parametrize("upload, kind, charset", UPLOADS)
def test_an_upload_arrives_as_a_well_formed_multipart_request(upload_product, upload, kind, charset):
    obs = probe_run.http_probe(_upload_probe(upload), upload_product)
    assert (obs.ran, obs.status) == (True, 201), obs.body
    assert json.loads(obs.body)["parts"] == _arrived(upload, kind, charset)


@pytest.mark.parametrize(
    "carry, seen",
    [
        ({"from_probe": "signin", "reply_header": "Set-Cookie", "into": "cookie", "name": "session"},
         {"Cookie": "session=c-{word}", "Authorization": None}),
        ({"from_probe": "signin", "reply_json_path": ["token"], "into": "header", "name": "Authorization",
          "prefix": "Bearer "},
         {"Cookie": None, "Authorization": "Bearer t-{word}"}),
    ],
)
@pytest.mark.parametrize("upload, kind, charset", UPLOADS)
def test_an_upload_carries_a_value_from_an_earlier_reply(upload_product, carry, seen, upload, kind, charset):
    word = upload["field_name"]
    signin = probe_run.http_probe(
        HttpProbe.model_validate({"kind": "http", "method": "POST", "path": f"/signin?user={word}", "body": "{}"}),
        upload_product,
    )
    obs = probe_run.http_probe(_upload_probe(upload, [carry]), upload_product, {"signin": signin})
    reply = json.loads(obs.body)
    assert obs.status == 201 and reply["parts"] == _arrived(upload, kind, charset)
    assert reply["seen"] == {name: value and value.format(word=word) for name, value in seen.items()}


@pytest.mark.parametrize("body", [{"name": "x"}, "raw text"])
def test_a_body_and_an_upload_together_are_refused_by_the_form(body):
    flat = {"kind": "http", "method": "POST", "path": "/uploads", "body": body, "upload": UPLOADS[0][0]}
    with pytest.raises(ValidationError, match="an http probe sends a body or an upload, not both"):
        as_item({**flat, "expect": {"status": 201}})


@pytest.mark.parametrize("upload", [UPLOADS[0][0], UPLOADS[1][0]])
def test_the_upload_text_is_sealed_qa_text(tmp_path, upload):
    def sealed(content, folder):
        item = as_item({"kind": "http", "method": "POST", "path": "/uploads", "upload": {**upload, "content": content},
                        "expect": {"status": 201}}, "u1")
        grading = [GradingItem(id="g1", covers=[{"unassigned": 0}], criterion="c-crit", evidence="e-evid")]
        sealed_print = qa_brief.fingerprint([item], grading)
        qa = tmp_path / folder
        qa.mkdir()
        brief = qa_brief.QaBrief(schema=qa_brief.QA_BRIEF_SCHEMA, build_id="b1", level="prototype", seed="s",
                                 approved_plan_sha256="p", fingerprint=sealed_print, testing=[item], grading=grading)
        (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")
        return qa, sealed_print

    qa, first = sealed(upload["content"], "qa")
    _, second = sealed(upload["content"] + " edited", "qa_edited")
    assert first != second
    prompt = f"{BLIND_SENTENCE}\nBuild it.\n"
    assert qa_brief.blind_leaks(prompt, qa) == []
    assert qa_brief.blind_leaks(prompt + upload["content"], qa) == ["u1: upload content appears in the Writer prompt"]
    assert qa_brief.blind_leaks(prompt + upload["content"], qa, order_text=upload["content"]) == []


@pytest.mark.parametrize(
    "probe",
    [{"kind": "http", "method": "GET", "path": "/items"}, {"kind": "http", "method": "POST", "path": "/items", "body": {"n": 1}}],
)
def test_a_probe_without_an_upload_dumps_as_before_uploads(probe):
    """A brief sealed before uploads existed keeps its fingerprint: a probe with no upload
    dumps the keys it had then, and one with an upload adds it."""
    before = {"kind", "method", "path", "body", "carry"}
    assert set(HttpProbe.model_validate(probe).model_dump(mode="json")) == before
    with_upload = {**probe, "body": None, "upload": UPLOADS[0][0]}
    assert HttpProbe.model_validate(with_upload).model_dump(mode="json")["upload"] == UPLOADS[0][0]

"""Chain tests for step 8's Tester half: a real product is booted from its
declared start command, typed probes are made against it, and the receipts
are read back from disk. No model, no mock of the product."""

from __future__ import annotations

import json
import socket
import sys
import textwrap
from pathlib import Path

import pytest

from app.factory.flow import probe_run, qa_receipts
from app.factory.flow.probe_run import Observation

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
        (product / "Dockerfile").write_text('FROM python:3\nCMD ["python", "server.py"]\n', encoding="utf-8")
    port = _free_port()
    start = {"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"}
    return product, tmp_path / "qa", start


def _boot(product, qa, start, build_id="b1"):
    return probe_run.start_product(product, qa, start, build_id, boot_timeout_s=20, http_timeout_s=5)


@pytest.mark.parametrize(
    "probes, met",
    [
        (
            [
                {"kind": "http", "method": "POST", "path": "/items", "body": {"name": "a"}, "expect": {"status": 201, "json_path_equals": {"count": 1}}},
                {"kind": "http", "method": "GET", "path": "/items", "expect": {"status": 200, "json_path_equals": {"items.0.name": "a"}, "body_contains": "items"}},
            ],
            [True, True],
        ),
        (
            [
                {"kind": "http", "method": "GET", "path": "/items", "expect": {"status": 404}},
                {"kind": "http", "method": "GET", "path": "/missing", "expect": {"status": 404, "json_path_equals": {"error": "no"}}},
                {"kind": "http", "method": "POST", "path": "/items", "body": {"name": "b"}, "expect": {"json_path_equals": {"count": 5}}},
                {"kind": "command", "argv": [sys.executable, "-c", "print('hi')"], "timeout_s": 10, "expect": {"exit_code": 0, "body_contains": "hi"}},
                {"kind": "command", "argv": [sys.executable, "-c", "import sys; sys.exit(3)"], "timeout_s": 10, "expect": {"exit_code": 0}},
            ],
            [False, True, False, True, False],
        ),
    ],
)
def test_booted_product_probed_and_receipt_read_back(tmp_path, probes, met):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        unmet = [probe_run.check_expectations(p, probe_run.run_probe(p, running)) for p in probes]
    finally:
        probe_run.stop_product(running)
    assert [not u for u in unmet] == met
    boot = qa_receipts.load_boot_receipt(qa)
    assert boot.booted is True
    assert boot.start_argv == start["argv"]
    assert boot.health == "/health"
    assert "serving" in boot.output_tail
    assert boot.dockerfile_sha256 == probe_run.dockerfile_sha256(product)
    assert running.process.poll() is not None  # stopped, not left running
    assert not running.log_path.exists()


@pytest.mark.parametrize(
    "start_edit, reason",
    [
        ({"argv": [sys.executable, "-c", "print('boom'); raise SystemExit(4)"]}, "exited with code 4"),
        ({"argv": [sys.executable, "-c", "import time; time.sleep(60)"]}, "no 2xx answer"),
        ({"argv": []}, "start.argv"),
        ({"port": "80"}, "start.port"),
        ({"health": "health"}, "start.health"),
        ({"argv": ["definitely-not-a-program-xyz"]}, "could not be launched"),
    ],
)
def test_product_that_does_not_boot_leaves_a_failed_boot_receipt(tmp_path, start_edit, reason):
    product, qa, start = _product(tmp_path)
    start = {**start, **start_edit}
    with pytest.raises(probe_run.ProductDidNotStart, match=reason):
        probe_run.start_product(product, qa, start, "b9", boot_timeout_s=1.5, http_timeout_s=0.5)
    boot = qa_receipts.load_boot_receipt(qa)
    assert boot.booted is False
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
        ({"kind": "grpc", "expect": {"status": 1}}, "unknown probe kind"),
        ({"kind": "command", "argv": [sys.executable, "-c", "pass"], "expect": {"exit_code": 0}}, "no positive timeout_s"),
        ({"kind": "command", "argv": [sys.executable, "-c", "import time; time.sleep(30)"], "timeout_s": 0.5, "expect": {"exit_code": 0}}, "did not finish"),
        ({"kind": "command", "argv": ["no-such-program-xyz"], "timeout_s": 5, "expect": {"exit_code": 0}}, "could not be launched"),
        ({"kind": "command", "argv": "echo", "timeout_s": 5, "expect": {"exit_code": 0}}, "no argv"),
    ],
)
def test_a_probe_that_cannot_run_is_never_met(tmp_path, probe, obs_kind):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    try:
        obs = probe_run.run_probe(probe, running)
    finally:
        probe_run.stop_product(running)
    assert obs.ran is False
    assert obs_kind in obs.error
    unmet = probe_run.check_expectations(probe, obs)
    assert unmet and "did not run" in unmet[0]


def test_http_probe_with_dead_product_does_not_run(tmp_path):
    product, qa, start = _product(tmp_path)
    running = _boot(product, qa, start)
    probe_run.stop_product(running)
    obs = probe_run.run_probe({"kind": "http", "method": "GET", "path": "/health", "expect": {"status": 200}}, running)
    assert obs.ran is False and "could not be made" in obs.error


@pytest.mark.parametrize(
    "probe, obs, expected",
    [
        ({"kind": "http", "expect": {"status": 200}}, Observation(True, status=200), []),
        ({"kind": "http", "expect": {"status": 200}}, Observation(True, status=500), ["status was 500, expected 200"]),
        ({"kind": "http", "expect": {}}, Observation(True, status=200), ["the probe states no expectation"]),
        ({"kind": "http"}, Observation(True, status=200), ["the probe states no expectation"]),
        ({"kind": "http", "expect": {"exit_code": 0}}, Observation(True, status=200), ["expectation 'exit_code' does not apply to a 'http' probe"]),
        ({"kind": "http", "expect": {"colour": "red"}}, Observation(True, status=200), ["expectation 'colour' does not apply to a 'http' probe"]),
        ({"kind": "http", "expect": {"body_contains": "x"}}, Observation(True, status=200, body="abc"), ["the output does not contain 'x'"]),
        ({"kind": "http", "expect": {"json_path_equals": {"a": 1}}}, Observation(True, status=200, body="nope"), ["the body is not JSON"]),
        ({"kind": "http", "expect": {"json_path_equals": {"a.9": 1}}}, Observation(True, status=200, body='{"a": [1]}'), ["a.9 is not in the body"]),
        ({"kind": "http", "expect": {"json_path_equals": {"a.0": 2}}}, Observation(True, status=200, body='{"a": [1]}'), ["a.0 was 1, expected 2"]),
        ({"kind": "http", "expect": {"json_path_equals": ["a"]}}, Observation(True, status=200, body="{}"), ["json_path_equals is not a map of path to value"]),
        ({"kind": "command", "expect": {"exit_code": 0}}, Observation(True, exit_code=2), ["exit code was 2, expected 0"]),
    ],
)
def test_check_expectations_names_each_unmet_expectation(probe, obs, expected):
    assert probe_run.check_expectations(probe, obs) == expected


def test_start_receipt_and_tester_receipt_pair_round_trip(tmp_path):
    results = [qa_receipts.ProbeResult(item_id="t1", ran=True, observation="status 201")]
    qa = tmp_path / "qa"
    qa_receipts.write_tester_receipt(qa, qa_receipts.TesterReceipt(build_id="b", fingerprint="f", status="PASS", results=results))
    qa_receipts.write_grader_receipt(
        qa,
        qa_receipts.GraderReceipt(
            build_id="b", fingerprint="f", level="prototype", status="PASS",
            verdicts=[qa_receipts.ItemVerdict(item_id="g1", verdict="met", evidence="seen at routes.py:3")],
        ),
    )
    tester, grader = qa_receipts.load_receipts(qa)
    assert (tester.status, grader.status, grader.level) == ("PASS", "PASS", "prototype")
    on_disk = json.loads((qa / qa_receipts.TESTER_FILE).read_text(encoding="utf-8"))
    assert on_disk["schema"] == "qa_receipt.v1" and "code_version" not in on_disk


def _tester(status, results, reason=""):
    return qa_receipts.TesterReceipt(build_id="b", fingerprint="f", status=status, results=results, reason=reason)


@pytest.mark.parametrize(
    "build",
    [
        lambda: _tester("PASS", []),
        lambda: _tester("PASS", [qa_receipts.ProbeResult(item_id="t", ran=True, observation="", unmet=["x"])]),
        lambda: _tester("FAIL", [qa_receipts.ProbeResult(item_id="t", ran=True, observation="")], "reason"),
        lambda: _tester("FAIL", [qa_receipts.ProbeResult(item_id="t", ran=True, observation="", unmet=["x"])]) and _tester("FAIL", []),
        lambda: qa_receipts.ProbeResult(item_id="t", ran=False, observation=""),
        lambda: qa_receipts.ItemVerdict(item_id="g", verdict="met"),
        lambda: qa_receipts.GraderReceipt(
            build_id="b", fingerprint="f", level="l", status="PASS",
            verdicts=[qa_receipts.ItemVerdict(item_id="g", verdict="met", evidence="e")], level_breaches=["higher level item"],
        ),
        lambda: qa_receipts.GraderReceipt(
            build_id="b", fingerprint="f", level="l", status="FAIL",
            verdicts=[qa_receipts.ItemVerdict(item_id="g", verdict="met", evidence="e")],
        ),
        lambda: qa_receipts.GraderReceipt(
            build_id="b", fingerprint="f", level="l", status="PASS",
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
    qa_receipts.write_tester_receipt(qa, qa_receipts.TesterReceipt(build_id="b1", fingerprint="f", status="PASS", results=good))
    qa_receipts.write_grader_receipt(
        qa,
        qa_receipts.GraderReceipt(
            build_id="b2", fingerprint="f", level="l", status="PASS",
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

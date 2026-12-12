"""Chain tests for step 8's Tester: from a build that ended and a Testing List
to ``TESTER_RECEIPT.json`` on disk, with a real product booted from its
declared start command. No model, no mock of the product."""

from __future__ import annotations

import json
import socket
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

import app.factory.flow.qa_receipts as qa_receipts
import app.factory.flow.tester as tester
from app.factory.flow.qa_brief import Cover, Expect, HttpProbe, QaReply, TestingItem
from pydantic import ValidationError

SERVER = textwrap.dedent(
    """
    import json, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            code, doc = (200, {"ok": True}) if self.path in ("/health", "/ping") else (404, {})
            raw = json.dumps(doc).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(raw)))
            self.end_headers(); self.wfile.write(raw)
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)


@dataclass
class Start:
    argv: list
    port: int
    health: str


@dataclass
class Build:
    build_id: str
    round: int
    status: str
    start: Optional[Start]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _world(tmp_path: Path, **changes):
    product = tmp_path / "product"
    product.mkdir()
    (product / "server.py").write_text(SERVER, encoding="utf-8")
    port = _free_port()
    build = Build(
        "b1",
        1,
        "BUILT",
        Start([sys.executable, "server.py", str(port)], port, "/health"),
    )
    for key, value in changes.items():
        setattr(build, key, value)
    return build, product, tmp_path / "qa", port


def _run(build, product, qa, items, round_=1):
    return tester.run_testing_list(
        build,
        round_,
        product,
        qa,
        items,
        fingerprint="fp1",
        boot_timeout_s=20,
        http_timeout_s=5,
    )


def _http(item_id, path, status):
    return TestingItem(
        id=item_id,
        covers=[Cover(unassigned=0)],
        probe=HttpProbe(kind="http", method="GET", path=path),
        expect=Expect(status=status),
    )


def _on_disk(qa: Path) -> qa_receipts.TesterReceipt:
    return qa_receipts.TesterReceipt.model_validate(
        json.loads((qa / "TESTER_RECEIPT.json").read_text(encoding="utf-8"))
    )


@pytest.mark.parametrize(
    "paths, status",
    [
        ([("p1", "/ping", 200), ("p2", "/health", 200)], "PASS"),
        ([("p1", "/ping", 200), ("p2", "/nope", 200)], "FAIL"),
        ([("p1", "/ping", 404), ("p2", "/health", 404)], "FAIL"),
    ],
)
def test_every_probe_runs_and_the_receipt_follows_the_facts(tmp_path, paths, status):
    build, product, qa, port = _world(tmp_path)
    items = [_http(*p) for p in paths]
    receipt = _run(build, product, qa, items)
    disk = _on_disk(qa)
    assert receipt.status == disk.status == status
    assert [r.item_id for r in disk.results] == [p[0] for p in paths]
    assert (disk.build_id, disk.fingerprint) == ("b1", "fp1")
    assert all(r.ran for r in disk.results)
    assert json.loads((qa / "BOOT_RECEIPT.json").read_text())["booted"] is True
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0, "the product was left running"


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"status": "NOT_BUILT"}, "NOT_BUILT"),
        ({"round": 2}, "round 2"),
        ({"start": None}, "no start"),
    ],
)
def test_the_tester_cannot_run_before_step_7_ended(tmp_path, changes, message):
    build, product, qa, _ = _world(tmp_path, **changes)
    with pytest.raises(tester.BuildNotEnded, match=message):
        _run(build, product, qa, [_http("p1", "/ping", 200)])
    assert not qa.exists(), "nothing may be written, nothing started"


@pytest.mark.parametrize("build_id", ["b1", "b2"])
def test_an_empty_list_is_refused_before_the_product_starts(tmp_path, build_id):
    build, product, qa, _ = _world(tmp_path, build_id=build_id)
    with pytest.raises(tester.TestingListMalformed, match="no probe"):
        _run(build, product, qa, [])
    assert not qa.exists()


_GET = {"kind": "http", "method": "GET", "path": "/ping"}


@pytest.mark.parametrize(
    "testing",
    [
        [{"covers": [{"unassigned": 0}], "probe": _GET, "expect": {"status": 200}}],
        [
            {"id": "p1", "covers": [{"unassigned": 0}], "probe": _GET, "expect": {"status": 200}},
            {"id": "p1", "covers": [{"unassigned": 1}], "probe": _GET, "expect": {"status": 404}},
        ],
    ],
)
def test_the_tester_never_sees_a_list_step_6_refuses(testing):
    """The id and duplicate checks step 8 dropped are step 6's: NQA's QaReply refuses these."""
    grading = [{"id": "g1", "covers": [{"unassigned": 0}], "criterion": "c", "evidence": "e"}]
    with pytest.raises(ValidationError):
        QaReply.model_validate({"testing": testing, "grading": grading})


@pytest.mark.parametrize(
    "argv",
    [
        [sys.executable, "-c", "raise SystemExit(3)"],
        [sys.executable, "-c", "print('x')"],
    ],
)
def test_a_product_that_does_not_boot_is_a_fail_naming_every_probe(tmp_path, argv):
    build, product, qa, _ = _world(tmp_path)
    build.start.argv = argv
    receipt = _run(build, product, qa, [_http("p1", "/ping", 200), _http("p2", "/health", 200)])
    disk = _on_disk(qa)
    assert receipt.status == disk.status == "FAIL"
    assert [r.item_id for r in disk.results] == ["p1", "p2"]
    assert not any(r.ran for r in disk.results)
    assert "did not boot" in disk.reason
    assert json.loads((qa / "BOOT_RECEIPT.json").read_text())["booted"] is False


@pytest.mark.parametrize(
    "form, name, bad",
    [
        (
            qa_receipts.ProbeResult,
            "_not_run_is_unmet",
            {"item_id": "p", "ran": False, "observation": ""},
        ),
        (
            qa_receipts.TesterReceipt,
            "_status_follows_results",
            {"build_id": "b", "fingerprint": "f", "status": "PASS", "results": []},
        ),
        (
            qa_receipts.ItemVerdict,
            "_met_cites_evidence",
            {"item_id": "i", "verdict": "met"},
        ),
        (
            qa_receipts.GraderReceipt,
            "_status_follows_verdicts",
            {
                "build_id": "b",
                "fingerprint": "f",
                "level": "l",
                "status": "PASS",
                "verdicts": [],
            },
        ),
    ],
)
def test_each_record_refuses_what_its_own_validator_forbids(form, name, bad):
    decorators = form.__pydantic_decorators__.model_validators
    assert name in decorators, f"{form.__name__} lost its validator {name}"
    with pytest.raises(ValueError):
        form.model_validate(bad)


@pytest.mark.parametrize("build_id, tail", [("b1", "up"), ("b2", "")])
def test_the_boot_receipt_is_written_with_write_boot_receipt_and_read_back(
    tmp_path, build_id, tail
):
    record = qa_receipts.BootReceipt(
        build_id=build_id, booted=True, start_argv=["x"], health="/h", output_tail=tail
    )
    path = qa_receipts.write_boot_receipt(tmp_path, record)
    assert path.name == qa_receipts.BOOT_FILE
    assert qa_receipts.load_boot_receipt(tmp_path) == record
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(qa_receipts.ReceiptMalformed):
        qa_receipts._read(tmp_path, qa_receipts.BOOT_FILE, qa_receipts.BootReceipt)
    with pytest.raises(qa_receipts.ReceiptMissing):
        qa_receipts._read(tmp_path, qa_receipts.TESTER_FILE, qa_receipts.TesterReceipt)


@pytest.mark.parametrize(
    ("folder", "name", "build_id"),
    [("deep", "X.json", "b"), ("other/nested", "Y.json", "c")],
)
def test_the_private_writer_returns_the_file_it_wrote(tmp_path, folder, name, build_id):
    record = qa_receipts.BootReceipt(
        build_id=build_id, booted=False, start_argv=[], health="/h", output_tail="t"
    )
    path = qa_receipts._write(tmp_path / folder, name, record)
    assert path == tmp_path / folder / name
    assert json.loads(path.read_text(encoding="utf-8"))["build_id"] == build_id

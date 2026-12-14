"""Chain tests for step 8's Tester: from a build that ended and a Testing List
to ``TESTER_RECEIPT.json`` on disk, with a real product booted from its
declared start command. No model, no mock of the product."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

import app.factory.flow.product_host as product_host
import app.factory.flow.qa_receipts as qa_receipts
import app.factory.flow.tester as tester
from app.factory.flow.qa_brief import CommandProbe, Cover, Expect, HttpProbe, QaReply, TestingItem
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


@pytest.mark.parametrize(
    "build_id, tail, host", [("b1", "up", "DockerHost"), ("b2", "", qa_receipts.PLAIN_PROCESS)]
)
def test_the_boot_receipt_is_written_with_write_boot_receipt_and_read_back(
    tmp_path, build_id, tail, host
):
    record = qa_receipts.BootReceipt(
        build_id=build_id, booted=True, host=host, start_argv=["x"], health="/h", output_tail=tail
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
        build_id=build_id,
        booted=False,
        host="DockerHost",
        start_argv=[],
        health="/h",
        output_tail="t",
    )
    path = qa_receipts._write(tmp_path / folder, name, record)
    assert path == tmp_path / folder / name
    assert json.loads(path.read_text(encoding="utf-8"))["build_id"] == build_id


@pytest.mark.parametrize("fields", [{}, {"host": ""}])
def test_a_boot_receipt_without_its_host_is_refused(fields):
    """``BootReceipt.host`` is required and never blank: a receipt always says what booted."""
    with pytest.raises(ValueError, match="host"):
        qa_receipts.BootReceipt(
            build_id="b", booted=True, start_argv=["x"], health="/h", output_tail="", **fields
        )


class ProcessHost:
    """A ``ProductHost`` whose "container" is the product's own command run as a
    local process: the real product answers real http and command probes, and
    every call the Tester makes on the host is recorded. ``stop_ran`` is what
    ``docker rm -f`` gives back."""

    def __init__(self, argv, stop_ran=product_host.Ran(0, "", False)):
        self.argv, self.stop_ran = argv, stop_ran
        self.calls, self.root, self.proc = [], None, None

    def build(self, root, tag, timeout_s):
        self.calls.append(("build", tag))
        self.root = root

    def start(self, tag, port, token, timeout_s, stop_timeout_s):
        self.calls.append(("start", tag, port))
        self.proc = subprocess.Popen(
            self.argv, cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        return product_host.Container("c0ffee0c0ffee", f"http://127.0.0.1:{port}")

    def _kill(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def discard(self, tag, token, timeout_s):
        self.calls.append(("discard", tag))
        self._kill()

    def is_running(self, container_id, timeout_s):
        return self.proc.poll() is None

    def logs(self, container_id, timeout_s):
        return "serving"

    def run_in(self, container_id, argv, timeout_s):
        self.calls.append(("run_in", container_id, list(argv)))
        done = subprocess.run(argv, cwd=self.root, capture_output=True, timeout=timeout_s)
        return product_host.Ran(done.returncode, done.stdout.decode(), False, done.stderr.decode())

    def stop(self, container_id, timeout_s):
        self.calls.append(("stop", container_id))
        self._kill()
        return self.stop_ran


def _host_boot(host):
    return product_host.HostBoot(
        host, product_host.HostLimits(30, 20, 5, 5), poll_s=0.05, tail_chars=200
    )


def _command(item_id, code, exit_code):
    return TestingItem(
        id=item_id,
        covers=[Cover(unassigned=0)],
        probe=CommandProbe(kind="command", argv=[sys.executable, "-c", code], timeout_s=20),
        expect=Expect(exit_code=exit_code),
    )


@pytest.mark.parametrize(
    "items, status",
    [
        (
            [
                _http("p1", "/ping", 200),
                _command("p2", "import pathlib; assert pathlib.Path('server.py').is_file()", 0),
            ],
            "PASS",
        ),
        ([_http("p1", "/nope", 200), _command("p2", "raise SystemExit(3)", 0)], "FAIL"),
    ],
)
def test_given_a_host_the_product_boots_on_it_and_its_container_is_removed(tmp_path, items, status):
    """The http probe reaches the container's published port, the command probe
    runs inside the container (``run_in``, never a local process), the boot
    receipt names the host, and the container is removed once after the last probe."""
    build, product, qa, port = _world(tmp_path)
    (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    host = ProcessHost(build.start.argv)
    receipt = tester.run_testing_list(
        build,
        1,
        product,
        qa,
        items,
        fingerprint="fp1",
        boot_timeout_s=20,
        http_timeout_s=5,
        host_boot=_host_boot(host),
    )
    assert receipt.status == status and _on_disk(qa) == receipt
    assert host.calls == [
        ("build", "flow-b1"),
        ("start", "flow-b1", port),
        ("run_in", "c0ffee0c0ffee", list(items[1].probe.argv)),
        ("stop", "c0ffee0c0ffee"),
    ]
    assert host.proc.poll() is not None
    boot = qa_receipts.load_boot_receipt(qa)
    assert (boot.booted, boot.host, boot.output_tail) == (True, "ProcessHost", "serving")


@pytest.mark.parametrize("dockerfile", [False, True])
def test_with_no_host_the_product_starts_as_a_plain_process(tmp_path, dockerfile):
    build, product, qa, _ = _world(tmp_path)
    if dockerfile:
        (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    assert _run(build, product, qa, [_http("p1", "/ping", 200)]).status == "PASS"
    boot = qa_receipts.load_boot_receipt(qa)
    assert (boot.booted, boot.host) == (True, qa_receipts.PLAIN_PROCESS)


@pytest.mark.parametrize(
    "ran, why",
    [
        (product_host.Ran(1, "", False, "Error: No such container"), "exit 1"),
        (product_host.Ran(None, "", True), "timed out after 5 s"),
    ],
)
def test_a_container_left_after_the_probes_is_raised_once_the_receipt_is_written(
    tmp_path, ran, why
):
    build, product, qa, _ = _world(tmp_path)
    (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    host = ProcessHost(build.start.argv, stop_ran=ran)
    with pytest.raises(product_host.HostFailed) as err:
        tester.run_testing_list(
            build,
            1,
            product,
            qa,
            [_http("p1", "/ping", 200)],
            fingerprint="fp1",
            boot_timeout_s=20,
            http_timeout_s=5,
            host_boot=_host_boot(host),
        )
    assert str(err.value).startswith(
        f"the Tester's receipt is written, but removing container c0ffee0c0ffee failed ({why})"
    )
    assert _on_disk(qa).status == "PASS"


@pytest.mark.parametrize("bad", [{"poll_s": 0}, {"tail_chars": 0}])
def test_a_host_boot_refuses_a_limit_that_is_not_one(bad):
    fields = {"poll_s": 0.05, "tail_chars": 200, **bad}
    with pytest.raises(ValueError, match=next(iter(bad))):
        product_host.HostBoot(ProcessHost(["x"]), product_host.HostLimits(1, 1, 1, 1), **fields)


@pytest.mark.parametrize("limits", [None, (1, 1, 1, 1)])
def test_a_host_boot_refuses_limits_that_are_not_host_limits(limits):
    with pytest.raises(ValueError, match="limits must be HostLimits"):
        product_host.HostBoot(ProcessHost(["x"]), limits, poll_s=0.05, tail_chars=200)


class BuildFailsHost(ProcessHost):
    """A host whose image build raises: the product never starts on it."""

    def __init__(self, exc):
        super().__init__(["x"])
        self.exc = exc

    def build(self, root, tag, timeout_s):
        self.calls.append(("build", tag))
        raise self.exc


@pytest.mark.parametrize(
    "exc, reason",
    [
        (product_host.HostFailed("docker build failed (exit 1)"), "docker build failed (exit 1)"),
        (RuntimeError("no daemon"), "RuntimeError from the host: no daemon"),
    ],
)
def test_a_host_that_cannot_boot_the_product_is_a_fail_whose_receipt_names_it(
    tmp_path, exc, reason
):
    """``boot_on_host`` -> ``_did_not_start``: the Tester's receipt is a FAIL
    naming every probe, and the ``booted: false`` receipt names the host; the Tester's reason names the cause."""
    build, product, qa, _ = _world(tmp_path)
    (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    host = BuildFailsHost(exc)
    receipt = tester.run_testing_list(
        build,
        1,
        product,
        qa,
        [_http("p1", "/ping", 200), _http("p2", "/health", 200)],
        fingerprint="fp1",
        boot_timeout_s=20,
        http_timeout_s=5,
        host_boot=_host_boot(host),
    )
    assert receipt.status == _on_disk(qa).status == "FAIL"
    assert not any(r.ran for r in receipt.results)
    assert host.calls == [("build", "flow-b1"), ("discard", "flow-b1")]
    boot = json.loads((qa / "BOOT_RECEIPT.json").read_text())
    assert (boot["booted"], boot["host"]) == (False, "BuildFailsHost")
    assert reason in receipt.reason


class TimedHost(ProcessHost):
    """A ``ProcessHost`` that also records every timeout the boot hands it."""

    def __init__(self, argv):
        super().__init__(argv)
        self.timeouts = []

    def build(self, root, tag, timeout_s):
        self.timeouts.append(("build", timeout_s))
        super().build(root, tag, timeout_s)

    def start(self, tag, port, token, timeout_s, stop_timeout_s):
        self.timeouts.append(("start", timeout_s, stop_timeout_s))
        return super().start(tag, port, token, timeout_s, stop_timeout_s)

    def logs(self, container_id, timeout_s):
        self.timeouts.append(("logs", timeout_s))
        return "serving the product"


@pytest.mark.parametrize(
    "limits, poll_s, tail_chars, tail",
    [
        ((31, 21, 4, 6), 0.05, 7, "product"),
        ((47, 13, 3, 9), 0.08, 3, "uct"),
    ],
)
def test_host_boot_boot_passes_every_one_of_its_limits_to_the_host(
    tmp_path, monkeypatch, limits, poll_s, tail_chars, tail
):
    """``HostBoot.boot`` hands ``boot_on_host`` its own ``HostLimits``, ``poll_s``
    and ``tail_chars``: the host sees each figure, the health wait sleeps
    ``poll_s`` and asks with ``http_timeout_s``, the receipt keeps ``tail_chars``."""
    build, product, qa, _ = _world(tmp_path)
    (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    host = TimedHost(build.start.argv)
    asked, slept = [], []
    real_status, real_sleep = product_host.get_status, product_host.time.sleep

    def status(url, timeout_s):
        asked.append(timeout_s)
        return None if len(asked) == 1 else real_status(url, timeout_s)

    def sleep(seconds):
        slept.append(seconds)
        real_sleep(seconds)

    monkeypatch.setattr(product_host, "get_status", status)
    monkeypatch.setattr(product_host.time, "sleep", sleep)
    build_s, boot_s, http_s, stop_s = limits
    boot = product_host.HostBoot(
        host, product_host.HostLimits(*limits), poll_s=poll_s, tail_chars=tail_chars
    )
    receipt = tester.run_testing_list(
        build,
        1,
        product,
        qa,
        [_http("p1", "/ping", 200)],
        fingerprint="fp1",
        boot_timeout_s=boot_s,
        http_timeout_s=http_s,
        host_boot=boot,
    )
    assert receipt.status == "PASS"
    assert host.timeouts[:2] == [("build", build_s), ("start", boot_s, stop_s)]
    assert ("logs", stop_s) in host.timeouts
    assert set(asked) == {http_s} and slept and set(slept) == {poll_s}
    assert qa_receipts.load_boot_receipt(qa).output_tail == tail


class RaisingHost(ProcessHost):
    """A host whose command probe raises ``exc`` from inside the container."""

    def __init__(self, argv, exc):
        super().__init__(argv)
        self.exc = exc

    def run_in(self, container_id, argv, timeout_s):
        self.calls.append(("run_in", container_id, list(argv)))
        raise self.exc


@pytest.mark.parametrize("exc", [RuntimeError("docker exec broke"), KeyboardInterrupt()])
def test_a_probe_that_raises_still_removes_the_container_and_the_error_goes_up(tmp_path, exc):
    build, product, qa, _ = _world(tmp_path)
    (product / "Dockerfile").write_text('CMD ["python", "server.py"]\n', encoding="utf-8")
    host = RaisingHost(build.start.argv, exc)
    with pytest.raises(type(exc)) as err:
        tester.run_testing_list(
            build,
            1,
            product,
            qa,
            [_http("p1", "/ping", 200), _command("p2", "pass", 0)],
            fingerprint="fp1",
            boot_timeout_s=20,
            http_timeout_s=5,
            host_boot=_host_boot(host),
        )
    assert err.value is exc
    assert [c for c in host.calls if c[0] == "stop"] == [("stop", "c0ffee0c0ffee")]
    assert host.proc.poll() is not None
    assert not (qa / qa_receipts.TESTER_FILE).exists()


@pytest.mark.parametrize(
    "boot_s, http_s, name, value, own",
    [(25, 5, "boot_timeout_s", 25, 20), (20, 9, "http_timeout_s", 9, 5)],
)
def test_run_testing_list_refuses_timeouts_that_are_not_the_hosts(
    tmp_path, boot_s, http_s, name, value, own
):
    """On a host the timeouts are ``host_boot.limits``: a different figure beside
    it is refused before anything boots, never dropped unread."""
    build, product, qa, _ = _world(tmp_path)
    host = ProcessHost(build.start.argv)
    with pytest.raises(ValueError, match=f"{name} is {value} but the host's limits say {own}"):
        tester.run_testing_list(
            build,
            1,
            product,
            qa,
            [_http("p1", "/ping", 200)],
            fingerprint="fp1",
            boot_timeout_s=boot_s,
            http_timeout_s=http_s,
            host_boot=_host_boot(host),
        )
    assert host.calls == [] and not qa.exists()

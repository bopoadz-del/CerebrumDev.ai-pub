"""Chain tests for step 8's product host on a fake Docker client.

Input: a product root on disk (its Dockerfile) and a declared ``start``.
Output: ``<qa_root>/BOOT_RECEIPT.json``, read back with ``qa_receipts``, and
the exact docker commands the host issued. The health check is a real HTTP
call against a real local server standing in for the container's port.
"""

from __future__ import annotations

import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import app.factory.flow.product_host as product_host
from app.factory.flow.probe_run import ProductDidNotStart
from app.factory.flow.qa_brief import CommandProbe
from app.factory.flow.qa_receipts import load_boot_receipt

BUILD_ID = "ab" * 16
LIMITS = product_host.HostLimits(
    build_timeout_s=30, boot_timeout_s=1.5, http_timeout_s=0.5, stop_timeout_s=5
)
DOCKERFILE = 'FROM python:3.12-slim\nCMD ["python", "-m", "app", "{port}"]\n'


class _Health(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200 if self.path == self.server.ok_path else 503)  # type: ignore[attr-defined]
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Health)
    httpd.ok_path = "/health"  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


class FakeDocker:
    """A docker client that records every command and answers from a script.

    A verb in ``raises`` makes the client itself raise that error, as a
    broken socket or an interrupt would, after the command is recorded."""

    def __init__(
        self,
        answers: dict[str, product_host.Ran],
        raises: dict[str, BaseException] | None = None,
    ) -> None:
        self.answers = answers
        self.raises = raises or {}
        self.calls: list[list[str]] = []
        self.timeouts: list[float] = []

    def __call__(self, argv, timeout_s):
        self.calls.append(list(argv))
        self.timeouts.append(timeout_s)
        if argv[1] in self.raises:
            raise self.raises[argv[1]]
        return self.answers.get(argv[1], product_host.Ran(0, "", False))

    def verbs(self) -> list[str]:
        return [c[1] for c in self.calls]


def _ok(text: str) -> product_host.Ran:
    return product_host.Ran(0, text, False)


def _product(tmp_path: Path, port: int) -> tuple[Path, Path, dict]:
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    qa.mkdir()
    (product / "Dockerfile").write_text(DOCKERFILE.format(port=port), encoding="utf-8")
    return (
        product,
        qa,
        {"argv": ["python", "-m", "app", str(port)], "port": port, "health": "/health"},
    )


def _host(fake: FakeDocker, tail_chars: int = 200) -> product_host.DockerHost:
    return product_host.DockerHost(
        "docker", memory="512m", cpus="1", runner=fake, tail_chars=tail_chars
    )


def _boot(fake, product, qa, start):
    return product_host.boot_on_host(
        _host(fake), product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
    )


@pytest.mark.parametrize("port", [8000, 3000])
def test_boot_on_host_builds_runs_and_writes_a_booted_receipt(tmp_path, server, port):
    product, qa, start = _product(tmp_path, port)
    fake = FakeDocker(
        {
            "run": _ok("Unable to find image locally\ncid-1\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n[::1]:{server.server_port}\n"),
            "inspect": _ok("true\n"),
            "logs": _ok("serving on " + str(port)),
        }
    )
    hosted = _boot(fake, product, qa, start)

    receipt = load_boot_receipt(qa)
    assert receipt.booted is True
    assert receipt.start_argv == start["argv"]
    assert receipt.dockerfile_sha256 == product_host.dockerfile_sha256(product)
    assert receipt.output_tail == f"serving on {port}"
    assert hosted.container == product_host.Container(
        "cid-1", f"http://127.0.0.1:{server.server_port}"
    )
    assert fake.calls[0] == ["docker", "build", "-t", f"flow-{BUILD_ID}", str(product)]
    assert fake.calls[1] == [
        "docker",
        "run",
        "-d",
        "--name",
        f"flow-{BUILD_ID}",
        "-p",
        f"127.0.0.1::{port}",
        "--memory",
        "512m",
        "--cpus",
        "1",
        f"flow-{BUILD_ID}",
    ]
    assert fake.calls[2] == ["docker", "port", "cid-1", f"{port}/tcp"]
    # No variable of the Factory process is handed to the container.
    assert not any(a in ("-e", "--env", "--env-file") for c in fake.calls for a in c)
    assert "rm" not in fake.verbs()


@pytest.mark.parametrize(
    "running,reason",
    [
        ("false\n", "the product's container stopped before answering /health"),
        ("true\n", "/health gave no 2xx answer within 1.5 s"),
    ],
)
def test_boot_on_host_stops_the_container_and_says_why_it_did_not_boot(
    tmp_path, server, running, reason
):
    server.ok_path = "/nowhere"  # nothing answers 2xx on /health
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("cid-2\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok(running),
            "logs": _ok("Traceback: boom"),
        }
    )
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)

    receipt = load_boot_receipt(qa)
    assert receipt.booted is False
    assert receipt.output_tail == f"Traceback: boom\n{reason}"
    assert fake.calls[-1] == ["docker", "rm", "-f", "cid-2"]


@pytest.mark.parametrize(
    "answers,reason,last_verb",
    [
        (
            {"build": product_host.Ran(1, "COPY failed: no such file", False)},
            "the image did not build (exit 1): COPY failed: no such file",
            "build",
        ),
        (
            {"build": product_host.Ran(None, "step 3/9", True)},
            "the image did not build (timed out after 30 s): step 3/9",
            "build",
        ),
        (
            {"run": product_host.Ran(125, "port is already allocated", False)},
            "the container did not start (exit 125): port is already allocated",
            "rm",
        ),
        ({"run": _ok("\n")}, "the container did not start: docker printed no container id", "rm"),
        (
            {"run": _ok("cid-3\n"), "port": _ok("garbage\n")},
            "no published port: docker printed 'garbage'",
            "rm",
        ),
        ({"run": _ok("cid-3\n"), "port": _ok("")}, "no published port: docker printed ''", "rm"),
        (
            {"run": _ok("cid-3\n"), "port": product_host.Ran(1, "No such container", False)},
            "no published port (exit 1): No such container",
            "rm",
        ),
    ],
)
def test_boot_on_host_refuses_a_host_failure_by_name(tmp_path, answers, reason, last_verb):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(answers)
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    receipt = load_boot_receipt(qa)
    assert (receipt.booted, receipt.output_tail) == (False, reason)
    assert fake.verbs()[-1] == last_verb
    # A failure from `docker run` on removes the container by its name, once.
    removed = [c for c in fake.calls if c[1] == "rm"]
    if "run" in fake.verbs():
        assert removed == [["docker", "rm", "-f", f"flow-{BUILD_ID}"]]
    else:
        assert removed == []


@pytest.mark.parametrize(
    "build_id,printed",
    [("ab" * 16, "Pulling fs layer"), ("0f" * 16, "")],
)
def test_docker_host_start_removes_a_timed_out_run_by_its_name(tmp_path, build_id, printed):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": product_host.Ran(None, printed, True)})
    reason = f"the container did not start (timed out after 1.5 s): {printed}"
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        product_host.boot_on_host(
            _host(fake), product, qa, start, build_id, LIMITS, poll_s=0.05, tail_chars=200
        )
    assert fake.calls[1][:5] == ["docker", "run", "-d", "--name", f"flow-{build_id}"]
    assert fake.calls[2:] == [["docker", "rm", "-f", f"flow-{build_id}"]]
    assert load_boot_receipt(qa).booted is False


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"argv": []}, "start.argv is not a non-empty list of strings"),
        ({"argv": ["python", ""]}, "start.argv is not a non-empty list of strings"),
        ({"port": 0}, "start.port is not a positive integer"),
        ({"port": True}, "start.port is not a positive integer"),
        ({"health": "health"}, "start.health is not a path starting with /"),
        ({"dockerfile": None}, "the product has no Dockerfile"),
    ],
)
def test_boot_on_host_refuses_a_bad_start_before_any_docker_call(tmp_path, change, reason):
    product, qa, start = _product(tmp_path, 8000)
    if "dockerfile" in change:
        (product / "Dockerfile").unlink()
    else:
        start.update(change)
    fake = FakeDocker({})
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    assert load_boot_receipt(qa).output_tail == reason
    assert fake.calls == []


@pytest.mark.parametrize(
    "ran,observed",
    [
        (product_host.Ran(0, "3 rows\n", False), (True, "3 rows\n", 0, "")),
        (product_host.Ran(2, "no such table", False), (True, "no such table", 2, "")),
        (
            product_host.Ran(None, "", True),
            (False, "", None, "the command did not finish within 7 s"),
        ),
        (
            product_host.Ran(None, "exec failed", False),
            (False, "", None, "the command could not be launched: exec failed"),
        ),
    ],
)
def test_run_command_probe_runs_inside_the_container(ran, observed):
    fake = FakeDocker({"exec": ran})
    hosted = product_host.HostedProduct(
        product_host.Container("cid-4", "http://127.0.0.1:1"),
        0.5,
        None,  # type: ignore[arg-type]
    )
    probe = CommandProbe(kind="command", argv=["python", "-m", "app.check"], timeout_s=7)
    obs = product_host.run_command_probe(_host(fake), hosted, probe)
    assert (obs.ran, obs.body, obs.exit_code, obs.error) == observed
    assert fake.calls == [["docker", "exec", "cid-4", "python", "-m", "app.check"]]


@pytest.mark.parametrize(
    "values,named",
    [
        ((0, 1, 1, 1), "build_timeout_s"),
        ((1, -1, 1, 1), "boot_timeout_s"),
        ((1, 1, True, 1), "http_timeout_s"),
        ((1, 1, 1, "5"), "stop_timeout_s"),
    ],
)
def test_host_limits_refuse_a_limit_that_is_not_positive(values, named):
    with pytest.raises(ValueError, match=f"^{named} must be a positive number"):
        product_host.HostLimits(*values)


@pytest.mark.parametrize(
    "kwargs,named",
    [
        ({"docker": "", "memory": "512m", "cpus": "1"}, "docker"),
        ({"docker": "docker", "memory": "", "cpus": "1"}, "memory"),
        ({"docker": "docker", "memory": "512m", "cpus": None}, "cpus"),
    ],
)
def test_docker_host_refuses_an_empty_setting(kwargs, named):
    with pytest.raises(ValueError, match=f"^{named} must be a non-empty string$"):
        product_host.DockerHost(runner=FakeDocker({}), tail_chars=200, **kwargs)


@pytest.mark.parametrize("tail_chars", [0, -5, True, 2.5])
def test_docker_host_refuses_a_tail_that_is_not_a_positive_integer(tail_chars):
    with pytest.raises(ValueError, match="^tail_chars must be a positive integer, got "):
        _host(FakeDocker({}), tail_chars=tail_chars)


@pytest.mark.parametrize("tail_chars,kept", [(5, "rror!"), (11, "long error!")])
def test_docker_host_cuts_a_failed_command_to_its_tail(tmp_path, tail_chars, kept):
    fake = FakeDocker({"build": product_host.Ran(1, "this is a long error!", False)})
    with pytest.raises(product_host.HostFailed) as err:
        _host(fake, tail_chars).build(tmp_path, "flow-x", 30)
    assert str(err.value) == f"the image did not build (exit 1): {kept}"


@pytest.mark.parametrize(
    "code,expected",
    [
        ("import sys; print('out'); sys.exit(3)", (3, "out", False)),
        ("import os; print(os.environ.get('NWIRE_SECRET_PROBE', 'absent'))", (0, "absent", False)),
        ("import time; time.sleep(5)", (None, "", True)),
    ],
)
def test_local_runner_reports_exit_output_and_timeout(monkeypatch, code, expected):
    monkeypatch.setenv("NWIRE_SECRET_PROBE", "present")
    ran = product_host.local_runner([sys.executable, "-c", code], 1.5)
    assert (ran.exit_code, ran.output.strip(), ran.timed_out) == expected


@pytest.mark.parametrize("program", ["no-such-program-nwire", "also-missing-nwire"])
def test_local_runner_reports_a_program_that_cannot_start(program):
    ran = product_host.local_runner([program, "--version"], 5)
    assert (ran.exit_code, ran.timed_out) == (None, False)
    assert ran.output.startswith(f"could not start {program!r}: ")


@pytest.mark.parametrize("verb", ["is_running", "logs"])
def test_docker_host_reads_state_and_logs_from_docker(verb):
    fake = FakeDocker({"inspect": _ok("true\n"), "logs": _ok("line 1\nline 2")})
    got = getattr(_host(fake), verb)("cid-5", 3)
    expected = {
        "is_running": (True, ["docker", "inspect", "-f", "{{.State.Running}}", "cid-5"]),
        "logs": ("line 1\nline 2", ["docker", "logs", "cid-5"]),
    }[verb]
    assert (got, fake.calls[0]) == expected


@pytest.fixture
def not_http(request):
    """A real local TCP port that answers with bytes that are not an HTTP status line."""
    import socket

    reply = request.param
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    stop = threading.Event()

    def answer() -> None:
        listener.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                continue
            with conn:
                conn.sendall(reply)

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    yield listener.getsockname()[1]
    stop.set()
    thread.join(timeout=2)
    listener.close()


@pytest.mark.parametrize(
    "not_http", [b"garbage not http\r\n\r\n", b"SSH-2.0-OpenSSH\r\n"], indirect=True
)
def test_boot_on_host_stops_the_container_when_the_port_does_not_answer_http(tmp_path, not_http):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("cid-6\n"),
            "port": _ok(f"127.0.0.1:{not_http}\n"),
            "inspect": _ok("true\n"),
            "logs": _ok("listening"),
        }
    )
    with pytest.raises(
        ProductDidNotStart, match=r"^BadStatusLine after the container started: "
    ) as err:
        _boot(fake, product, qa, start)

    assert type(err.value.__cause__).__name__ == "BadStatusLine"
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "cid-6"]
    receipt = load_boot_receipt(qa)
    assert receipt.booted is False
    assert receipt.output_tail == str(err.value).strip()


@pytest.mark.parametrize("cid", ["cid-7", "cid-8"])
def test_boot_on_host_stops_the_container_when_the_booted_receipt_cannot_be_written(
    tmp_path, server, monkeypatch, cid
):
    def refuse(qa_root, receipt):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(product_host, "write_boot_receipt", refuse)
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok(f"{cid}\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "logs": _ok("serving"),
        }
    )
    reason = "OSError after the container started: [Errno 28] No space left on device"
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    assert fake.calls[-1] == ["docker", "rm", "-f", cid]
    receipt = load_boot_receipt(qa)
    assert (receipt.booted, receipt.output_tail) == (False, reason)


@pytest.mark.parametrize("cid", ["cid-9", "cid-10"])
def test_boot_on_host_stops_the_container_and_reraises_when_no_receipt_can_be_written(
    tmp_path, server, monkeypatch, cid
):
    import app.factory.flow.probe_run as probe_run

    def refuse(qa_root, receipt):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(product_host, "write_boot_receipt", refuse)
    monkeypatch.setattr(probe_run, "write_boot_receipt", refuse)
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok(f"{cid}\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "logs": _ok("serving"),
        }
    )
    with pytest.raises(OSError, match="Read-only file system") as err:
        _boot(fake, product, qa, start)
    assert not isinstance(err.value, ProductDidNotStart)
    assert any("receipt could not be written" in note for note in err.value.__notes__)
    assert fake.calls[-1] == ["docker", "rm", "-f", cid]
    assert not (qa / "BOOT_RECEIPT.json").exists()


@pytest.mark.parametrize(
    "error,reason",
    [
        (
            RuntimeError("the docker socket closed"),
            "RuntimeError from the host: the docker socket closed",
        ),
        (
            ConnectionResetError(104, "reset by peer"),
            "ConnectionResetError from the host: [Errno 104] reset by peer",
        ),
    ],
)
def test_boot_on_host_removes_the_container_when_the_docker_client_raises_on_port(
    tmp_path, error, reason
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok("cid-11\n")}, raises={"port": error})
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$") as err:
        _boot(fake, product, qa, start)
    assert err.value.__cause__ is error
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", f"flow-{BUILD_ID}"]
    # The removal runs within the stop limit, not the boot limit.
    assert fake.timeouts[-1] == LIMITS.stop_timeout_s
    receipt = load_boot_receipt(qa)
    assert (receipt.booted, receipt.output_tail) == (False, reason)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(3)])
def test_docker_host_start_removes_the_container_on_an_interrupt_and_raises_it_again(
    tmp_path, interrupt
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok("cid-12\n")}, raises={"port": interrupt})
    with pytest.raises(type(interrupt)) as err:
        _boot(fake, product, qa, start)
    assert err.value is interrupt
    assert fake.calls[-1] == ["docker", "rm", "-f", f"flow-{BUILD_ID}"]
    assert not (qa / "BOOT_RECEIPT.json").exists()


@pytest.mark.parametrize("printed", ["127.0.0.1:\u00b2", "127.0.0.1:70000", "127.0.0.1:0"])
def test_boot_on_host_refuses_a_published_port_that_is_not_a_port(tmp_path, printed):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok("cid-13\n"), "port": _ok(printed + "\n")})
    reason = f"no published port: docker printed {printed!r}"
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", f"flow-{BUILD_ID}"]
    assert load_boot_receipt(qa).booted is False


@pytest.mark.parametrize("port", [1, 65535])
def test_docker_host_start_takes_a_port_at_either_end_of_the_range(port):
    fake = FakeDocker({"run": _ok("cid-14\n"), "port": _ok(f"127.0.0.1:{port}\n")})
    container = _host(fake).start("flow-x", 8000, 1.5, 5)
    assert container == product_host.Container("cid-14", f"http://127.0.0.1:{port}")
    assert "rm" not in fake.verbs()


RM_FAILS = [
    (product_host.Ran(1, "Error response from daemon: device or resource busy", False), "exit 1"),
    (product_host.Ran(None, "", True), "timed out after 5 s"),
]


def _removal(container: str, ran: product_host.Ran, why: str) -> str:
    printed = ran.output.strip()
    return f"removing container {container} failed ({why})" + (f": {printed}" if printed else "")


def _with_note(reason: str, note: str) -> str:
    """pytest matches an error's text together with its notes, one per line."""
    return f"^{re.escape(reason)}\n{re.escape(note)}$"


@pytest.mark.parametrize("rm,why", RM_FAILS)
def test_a_failed_removal_in_start_is_noted_on_the_error_and_in_the_receipt(tmp_path, rm, why):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": product_host.Ran(125, "port is already allocated", False), "rm": rm})
    reason = "the container did not start (exit 125): port is already allocated"
    note = _removal(f"flow-{BUILD_ID}", rm, why)
    with pytest.raises(ProductDidNotStart, match=_with_note(reason, note)) as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [note]
    assert err.value.__cause__.__notes__ == [note]
    assert load_boot_receipt(qa).output_tail == f"{note}\n{reason}"


@pytest.mark.parametrize("rm,why", RM_FAILS)
def test_a_failed_removal_after_no_health_is_noted_on_the_error_and_in_the_receipt(
    tmp_path, server, rm, why
):
    server.ok_path = "/nowhere"
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("cid-15\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("false\n"),
            "logs": _ok("Traceback: boom"),
            "rm": rm,
        }
    )
    reason = "the product's container stopped before answering /health"
    note = _removal("cid-15", rm, why)
    with pytest.raises(ProductDidNotStart, match=_with_note(reason, note)) as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [note]
    assert load_boot_receipt(qa).output_tail == f"Traceback: boom\n{note}\n{reason}"


@pytest.mark.parametrize("rm,why", RM_FAILS)
@pytest.mark.parametrize("not_http", [b"SSH-2.0-OpenSSH\r\n"], indirect=True)
def test_a_failed_removal_after_the_container_started_is_noted_on_the_error_and_in_the_receipt(
    tmp_path, not_http, rm, why
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok("cid-16\n"), "port": _ok(f"127.0.0.1:{not_http}\n"), "rm": rm})
    note = _removal("cid-16", rm, why)
    with pytest.raises(
        ProductDidNotStart, match=r"^BadStatusLine after the container started: "
    ) as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [note]
    assert err.value.__cause__.__notes__ == [note]
    assert load_boot_receipt(qa).output_tail == f"{note}\n{str(err.value).strip()}"


@pytest.mark.parametrize(
    "rm_error", [OSError(32, "Broken pipe"), RuntimeError("docker client crashed")]
)
@pytest.mark.parametrize("not_http", [b"garbage not http\r\n\r\n"], indirect=True)
def test_a_removal_that_raises_is_noted_and_the_first_error_is_kept(tmp_path, not_http, rm_error):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {"run": _ok("cid-17\n"), "port": _ok(f"127.0.0.1:{not_http}\n")},
        raises={"rm": rm_error},
    )
    note = f"removing container cid-17 also failed: {rm_error!r}"
    with pytest.raises(
        ProductDidNotStart, match=r"^BadStatusLine after the container started: "
    ) as err:
        _boot(fake, product, qa, start)
    assert type(err.value.__cause__).__name__ == "BadStatusLine"
    assert err.value.__notes__ == [note]
    assert note in load_boot_receipt(qa).output_tail


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(2)])
def test_an_interrupt_after_the_container_started_removes_it_and_is_raised_again(
    tmp_path, server, interrupt
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {"run": _ok("cid-18\n"), "port": _ok(f"127.0.0.1:{server.server_port}\n")},
        raises={"logs": interrupt},
    )
    with pytest.raises(type(interrupt)) as err:
        _boot(fake, product, qa, start)
    assert err.value is interrupt
    assert fake.verbs()[-2:] == ["logs", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "cid-18"]
    assert not (qa / "BOOT_RECEIPT.json").exists()

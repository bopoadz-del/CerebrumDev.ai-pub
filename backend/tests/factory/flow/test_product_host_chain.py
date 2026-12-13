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
    broken socket or an interrupt would, after the command is recorded.

    ``docker inspect`` of the boot label answers like a daemon would: the
    token that ``docker run`` put on the container, unless ``owner`` scripts
    another answer (another start's token, an exit, a timeout)."""

    def __init__(
        self,
        answers: dict[str, product_host.Ran],
        raises: dict[str, BaseException] | None = None,
        owner: product_host.Ran | None = None,
    ) -> None:
        self.answers = answers
        self.raises = raises or {}
        self.owner = owner
        self.token: str | None = None
        self.calls: list[list[str]] = []
        self.timeouts: list[float] = []

    def __call__(self, argv, timeout_s):
        self.calls.append(list(argv))
        self.timeouts.append(timeout_s)
        if argv[1] == "run":
            label = argv[argv.index("--label") + 1]
            self.token = label.partition("=")[2]
        if argv[1] in self.raises:
            raise self.raises[argv[1]]
        if argv[1] == "inspect" and any("Labels" in arg for arg in argv):
            return (
                self.owner
                if self.owner is not None
                else product_host.Ran(0, f"{self.token}\n", False)
            )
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
            "run": product_host.Ran(0, "c1d000000001\n", False, "Unable to find image locally\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n[::1]:{server.server_port}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("serving on " + str(port)),
        }
    )
    hosted = _boot(fake, product, qa, start)

    receipt = load_boot_receipt(qa)
    assert (receipt.booted, receipt.host) == (True, "DockerHost")
    assert receipt.start_argv == start["argv"]
    assert receipt.dockerfile_sha256 == product_host.dockerfile_sha256(product)
    # Each stream of the log is under its own label.
    assert receipt.output_tail == f"[stdout]\nserving on {port}"
    assert hosted.container == product_host.Container(
        "c1d000000001", f"http://127.0.0.1:{server.server_port}"
    )
    assert fake.calls[0] == ["docker", "build", "-t", f"flow-{BUILD_ID}", str(product)]
    assert fake.calls[1] == [
        "docker",
        "run",
        "-d",
        "--name",
        f"flow-{BUILD_ID}",
        "--label",
        f"flow.boot={fake.token}",
        "-p",
        f"127.0.0.1::{port}",
        "--memory",
        "512m",
        "--cpus",
        "1",
        f"flow-{BUILD_ID}",
    ]
    assert fake.calls[2] == ["docker", "port", "c1d000000001", f"{port}/tcp"]
    # Each start makes its own token: 32 hex characters.
    assert re.fullmatch(r"[0-9a-f]{32}", fake.token)
    # No variable of the Factory process is handed to the container.
    assert not any(a in ("-e", "--env", "--env-file") for c in fake.calls for a in c)
    assert "rm" not in fake.verbs()


@pytest.mark.parametrize(
    "running,reason",
    [
        ("exited\n", "the product's container stopped before answering /health"),
        ("running\n", "/health gave no 2xx answer within 1.5 s"),
    ],
)
def test_boot_on_host_stops_the_container_and_says_why_it_did_not_boot(
    tmp_path, server, running, reason
):
    server.ok_path = "/nowhere"  # nothing answers 2xx on /health
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000002\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok(running),
            "logs": _ok("Traceback: boom"),
        }
    )
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)

    receipt = load_boot_receipt(qa)
    assert receipt.booted is False
    assert receipt.output_tail == f"[stdout]\nTraceback: boom\n{reason}"
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000002"]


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
        (
            {"run": _ok("\n")},
            "the container did not start: docker printed no container id on its standard"
            " output (it printed '')",
            "rm",
        ),
        (
            {"run": _ok("c1d000000003\n"), "port": _ok("garbage\n")},
            "no published port: docker printed 'garbage'",
            "rm",
        ),
        (
            {"run": _ok("c1d000000003\n"), "port": _ok("")},
            "no published port: docker printed ''",
            "rm",
        ),
        (
            {"run": _ok("c1d000000003\n"), "port": product_host.Ran(1, "No such container", False)},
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
    # A failure from `docker run` on removes this start's container once: by
    # the id docker printed, or with no id by its name once it shows this
    # start's token.
    removed = [c for c in fake.calls if c[1] == "rm"]
    if "port" in fake.verbs():
        assert removed == [["docker", "rm", "-f", "c1d000000003"]]
    elif "run" in fake.verbs():
        assert removed == [["docker", "rm", "-f", f"flow-{BUILD_ID}"]]
        assert fake.verbs()[-2] == "inspect"
    else:
        assert removed == []


@pytest.mark.parametrize(
    "build_id,printed",
    [("ab" * 16, "Pulling fs layer"), ("0f" * 16, "")],
)
def test_docker_host_start_removes_a_timed_out_run_by_its_name(tmp_path, build_id, printed):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": product_host.Ran(None, printed, True)})
    reason = "the container did not start (timed out after 1.5 s)" + (
        f": {printed}" if printed else ""
    )
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        product_host.boot_on_host(
            _host(fake), product, qa, start, build_id, LIMITS, poll_s=0.05, tail_chars=200
        )
    assert fake.calls[1][:5] == ["docker", "run", "-d", "--name", f"flow-{build_id}"]
    label = "{{index .Config.Labels " + '"flow.boot"' + "}}"
    assert fake.calls[2:] == [
        ["docker", "inspect", "--type", "container", "-f", label, f"flow-{build_id}"],
        ["docker", "rm", "-f", f"flow-{build_id}"],
    ]
    assert (load_boot_receipt(qa).booted, load_boot_receipt(qa).host) == (False, "DockerHost")


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"argv": []}, "start.argv is not a non-empty list of strings"),
        ({"argv": ["python", ""]}, "start.argv is not a non-empty list of strings"),
        ({"port": 0}, "start.port is not an integer from 1 to 65535"),
        ({"port": True}, "start.port is not an integer from 1 to 65535"),
        ({"port": 65536}, "start.port is not an integer from 1 to 65535"),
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
    # A non-zero exit is the product's once a checked inspect shows the
    # container still running.
    fake = FakeDocker({"exec": ran, "inspect": _ok("running\n")})
    hosted = product_host.HostedProduct(
        product_host.Container("c1d000000004", "http://127.0.0.1:1"),
        0.5,
        None,  # type: ignore[arg-type]
    )
    probe = CommandProbe(kind="command", argv=["python", "-m", "app.check"], timeout_s=7)
    obs = product_host.run_command_probe(_host(fake), hosted, probe)
    assert (obs.ran, obs.body, obs.exit_code, obs.error) == observed
    assert fake.calls[0] == ["docker", "exec", "c1d000000004", "python", "-m", "app.check"]
    checked = ran.exit_code not in (0, None)
    assert fake.verbs() == (["exec", "inspect"] if checked else ["exec"])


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
    # The reason is on standard error; nothing is on standard output.
    assert ran.output == ""
    assert ran.errors.startswith(f"could not start {program!r}: ")


@pytest.mark.parametrize("verb", ["is_running", "logs"])
def test_docker_host_reads_state_and_logs_from_docker(verb):
    fake = FakeDocker({"inspect": _ok("running\n"), "logs": _ok("line 1\nline 2")})
    got = getattr(_host(fake), verb)("c1d000000005", 3)
    expected = {
        "is_running": (
            True,
            [
                "docker",
                "inspect",
                "--type",
                "container",
                "-f",
                "{{.State.Status}}",
                "c1d000000005",
            ],
        ),
        "logs": ("[stdout]\nline 1\nline 2", ["docker", "logs", "c1d000000005"]),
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
            "run": _ok("c1d000000006\n"),
            "port": _ok(f"127.0.0.1:{not_http}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("listening"),
        }
    )
    with pytest.raises(
        ProductDidNotStart, match=r"^BadStatusLine after the container started: "
    ) as err:
        _boot(fake, product, qa, start)

    assert type(err.value.__cause__).__name__ == "BadStatusLine"
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000006"]
    receipt = load_boot_receipt(qa)
    assert receipt.booted is False
    assert receipt.output_tail == str(err.value).strip()


@pytest.mark.parametrize("cid", ["c1d000000007", "c1d000000008"])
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


@pytest.mark.parametrize("cid", ["c1d000000009", "c1d000000010"])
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
    fake = FakeDocker({"run": _ok("c1d000000011\n")}, raises={"port": error})
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$") as err:
        _boot(fake, product, qa, start)
    assert err.value.__cause__ is error
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000011"]
    # The removal runs within the stop limit, not the boot limit.
    assert fake.timeouts[-1] == LIMITS.stop_timeout_s
    receipt = load_boot_receipt(qa)
    assert (receipt.booted, receipt.output_tail) == (False, reason)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(3)])
def test_docker_host_start_removes_the_container_on_an_interrupt_and_raises_it_again(
    tmp_path, interrupt
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok("c1d000000012\n")}, raises={"port": interrupt})
    with pytest.raises(type(interrupt)) as err:
        _boot(fake, product, qa, start)
    assert err.value is interrupt
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000012"]
    assert not (qa / "BOOT_RECEIPT.json").exists()


@pytest.mark.parametrize("printed", ["127.0.0.1:\u00b2", "127.0.0.1:70000", "127.0.0.1:0"])
def test_boot_on_host_refuses_a_published_port_that_is_not_a_port(tmp_path, printed):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok("c1d000000013\n"), "port": _ok(printed + "\n")})
    reason = f"no published port: docker printed {printed!r}"
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000013"]
    assert load_boot_receipt(qa).booted is False


@pytest.mark.parametrize("port", [1, 65535])
def test_docker_host_start_takes_a_port_at_either_end_of_the_range(port):
    fake = FakeDocker({"run": _ok("c1d000000014\n"), "port": _ok(f"127.0.0.1:{port}\n")})
    container = _host(fake).start("flow-x", 8000, product_host.new_boot_token(), 1.5, 5)
    assert container == product_host.Container("c1d000000014", f"http://127.0.0.1:{port}")
    assert "rm" not in fake.verbs()


RM_FAILS = [
    (product_host.Ran(1, "Error response from daemon: device or resource busy", False), "exit 1"),
    (product_host.Ran(None, "", True), "timed out after 5 s"),
]


def _removal(container: str, ran: product_host.Ran, why: str) -> str:
    printed = ran.output.strip()
    return f"removing container {container} failed ({why})" + (f": {printed}" if printed else "")


def _by_id_then_name(container: str, ran: product_host.Ran, why: str) -> str:
    """A removal by id that failed falls back to the owner-checked name; both are noted."""
    return f"{_removal(container, ran, why)}; {_removal(f'flow-{BUILD_ID}', ran, why)}"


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
            "run": _ok("c1d000000015\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("exited\n"),
            "logs": _ok("Traceback: boom"),
            "rm": rm,
        }
    )
    reason = "the product's container stopped before answering /health"
    note = _by_id_then_name("c1d000000015", rm, why)
    with pytest.raises(ProductDidNotStart, match=_with_note(reason, note)) as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [note]
    assert load_boot_receipt(qa).output_tail == f"[stdout]\nTraceback: boom\n{note}\n{reason}"


@pytest.mark.parametrize("rm,why", RM_FAILS)
@pytest.mark.parametrize("not_http", [b"SSH-2.0-OpenSSH\r\n"], indirect=True)
def test_a_failed_removal_after_the_container_started_is_noted_on_the_error_and_in_the_receipt(
    tmp_path, not_http, rm, why
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {"run": _ok("c1d000000016\n"), "port": _ok(f"127.0.0.1:{not_http}\n"), "rm": rm}
    )
    note = _by_id_then_name("c1d000000016", rm, why)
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
        {"run": _ok("c1d000000017\n"), "port": _ok(f"127.0.0.1:{not_http}\n")},
        raises={"rm": rm_error},
    )
    note = (
        f"removing container c1d000000017 failed (the docker client raised {rm_error!r}); "
        f"removing container flow-{BUILD_ID} failed (the docker client raised {rm_error!r})"
    )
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
        {"run": _ok("c1d000000018\n"), "port": _ok(f"127.0.0.1:{server.server_port}\n")},
        raises={"logs": interrupt},
    )
    with pytest.raises(type(interrupt)) as err:
        _boot(fake, product, qa, start)
    assert err.value is interrupt
    assert fake.verbs()[-2:] == ["logs", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000018"]
    assert not (qa / "BOOT_RECEIPT.json").exists()


# --- Fix 4: every docker result checked; limits finite and above 0; only this
# start's container is removed; one removal per path. -------------------------

DOCKER_FAILS = [
    (product_host.Ran(1, "Error response from daemon: dial unix docker.sock", False), "exit 1"),
    (product_host.Ran(None, "daemon hung", True), "timed out after 3 s"),
]


@pytest.mark.parametrize("ran,why", DOCKER_FAILS)
def test_is_running_refuses_a_failed_inspect_instead_of_reading_it_as_stopped(ran, why):
    fake = FakeDocker({"inspect": ran})
    with pytest.raises(product_host.HostFailed) as err:
        _host(fake).is_running("c1d000000020", 3)
    assert str(err.value) == (
        f"the state of container c1d000000020 could not be read ({why}): {ran.output.strip()}"
    )


@pytest.mark.parametrize("printed", ["\n", "<no value>\n", "true\n"])
def test_is_running_refuses_an_answer_that_is_not_a_status(printed):
    fake = FakeDocker({"inspect": _ok(printed)})
    with pytest.raises(product_host.HostFailed) as err:
        _host(fake).is_running("c1d000000021", 3)
    assert str(err.value) == (
        f"the state of container c1d000000021 could not be read: docker printed {printed.strip()!r}"
    )


@pytest.mark.parametrize(
    "printed,running",
    [
        ("exited\n", False),
        ("running", True),
        ("restarting\n", False),
        ("paused\n", False),
        ("created\n", False),
        ("dead\n", False),
    ],
)
def test_is_running_reads_a_clean_inspect(printed, running):
    assert _host(FakeDocker({"inspect": _ok(printed)})).is_running("c1d000000022", 3) is running


@pytest.mark.parametrize("ran,why", DOCKER_FAILS)
def test_logs_refuses_a_failed_docker_logs_instead_of_returning_it_as_the_log(ran, why):
    fake = FakeDocker({"logs": ran})
    with pytest.raises(product_host.HostFailed) as err:
        _host(fake).logs("c1d000000023", 3)
    assert str(err.value) == (
        f"the log of container c1d000000023 could not be read ({why}): {ran.output.strip()}"
    )


@pytest.mark.parametrize(
    "ran,why",
    [
        (product_host.Ran(1, "Error response from daemon: dial unix docker.sock", False), "exit 1"),
        (product_host.Ran(None, "daemon hung", True), "timed out after 5 s"),
    ],
)
def test_a_failed_inspect_during_the_health_wait_is_the_reason_and_the_container_is_removed(
    tmp_path, server, ran, why
):
    server.ok_path = "/nowhere"
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000024\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": ran,
        }
    )
    reason = (
        "HostFailed after the container started: the state of container c1d000000024 "
        f"could not be read ({why}): {ran.output.strip()}"
    )
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$") as err:
        _boot(fake, product, qa, start)
    assert isinstance(err.value.__cause__, product_host.HostFailed)
    assert fake.verbs() == ["build", "run", "port", "inspect", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", "c1d000000024"]
    assert (load_boot_receipt(qa).booted, load_boot_receipt(qa).output_tail) == (False, reason)


@pytest.mark.parametrize(
    "ran,why",
    [
        (product_host.Ran(1, "Error response from daemon: dial unix docker.sock", False), "exit 1"),
        (product_host.Ran(None, "", True), "timed out after 5 s"),
    ],
)
def test_a_failed_docker_logs_after_no_health_keeps_the_reason_and_says_the_log_was_not_read(
    tmp_path, server, ran, why
):
    server.ok_path = "/nowhere"
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000025\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("exited\n"),
            "logs": ran,
        }
    )
    reason = "the product's container stopped before answering /health"
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    printed = ran.output.strip()
    logs_failed = f"the log of container c1d000000025 could not be read ({why})" + (
        f": {printed}" if printed else ""
    )
    assert load_boot_receipt(qa).output_tail == f"{logs_failed}\n{reason}"
    assert [c for c in fake.calls if c[1] == "rm"] == [["docker", "rm", "-f", "c1d000000025"]]


@pytest.mark.parametrize("ran", [DOCKER_FAILS[0][0], product_host.Ran(None, "", True)])
def test_a_failed_docker_logs_after_health_removes_the_container_and_writes_booted_false(
    tmp_path, server, ran
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000026\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "logs": ran,
        }
    )
    with pytest.raises(
        ProductDidNotStart,
        match=r"^HostFailed after the container started: the log of container c1d000000026 could not be read",
    ):
        _boot(fake, product, qa, start)
    assert fake.verbs()[-2:] == ["logs", "rm"]
    assert [c for c in fake.calls if c[1] == "rm"] == [["docker", "rm", "-f", "c1d000000026"]]
    assert load_boot_receipt(qa).booted is False


@pytest.mark.parametrize(
    "values,named",
    [
        ((float("nan"), 1, 1, 1), "build_timeout_s"),
        ((1, float("nan"), 1, 1), "boot_timeout_s"),
        ((1, 1, float("inf"), 1), "http_timeout_s"),
        ((1, 1, 1, float("-inf")), "stop_timeout_s"),
    ],
)
def test_host_limits_refuse_nan_and_infinity_by_name(values, named):
    with pytest.raises(ValueError, match=f"^{named} must be a positive number, got "):
        product_host.HostLimits(*values)


@pytest.mark.parametrize(
    "kwargs,named",
    [
        ({"poll_s": 0, "tail_chars": 200}, "poll_s must be a positive number"),
        ({"poll_s": float("nan"), "tail_chars": 200}, "poll_s must be a positive number"),
        ({"poll_s": float("inf"), "tail_chars": 200}, "poll_s must be a positive number"),
        ({"poll_s": 0.05, "tail_chars": 0}, "tail_chars must be a positive integer"),
        ({"poll_s": 0.05, "tail_chars": -1}, "tail_chars must be a positive integer"),
        ({"poll_s": 0.05, "tail_chars": True}, "tail_chars must be a positive integer"),
    ],
)
def test_boot_on_host_refuses_a_bad_poll_or_tail_before_any_docker_call(tmp_path, kwargs, named):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({})
    with pytest.raises(ValueError, match=f"^{named}, got "):
        product_host.boot_on_host(_host(fake), product, qa, start, BUILD_ID, LIMITS, **kwargs)
    assert fake.calls == []
    assert not (qa / "BOOT_RECEIPT.json").exists()


@pytest.mark.parametrize("timeout_s", [float("nan"), 0, -1, float("inf")])
def test_docker_host_refuses_a_command_limit_that_is_not_a_finite_positive_number(
    tmp_path, timeout_s
):
    fake = FakeDocker({})
    with pytest.raises(ValueError, match="^timeout_s must be a positive number, got "):
        _host(fake).build(tmp_path, "flow-x", timeout_s)
    assert fake.calls == []


@pytest.mark.parametrize(
    "args,named",
    [
        ((0, 1.5, 5), "port must be an integer from 1 to 65535"),
        ((70000, 1.5, 5), "port must be an integer from 1 to 65535"),
        ((8000, float("nan"), 5), "timeout_s must be a positive number"),
        ((8000, 1.5, float("nan")), "stop_timeout_s must be a positive number"),
        ((8000, 1.5, 0), "stop_timeout_s must be a positive number"),
    ],
)
def test_docker_host_start_refuses_a_bad_argument_before_docker_run(args, named):
    fake = FakeDocker({})
    with pytest.raises(ValueError, match=f"^{named}, got "):
        _host(fake).start("flow-x", args[0], product_host.new_boot_token(), *args[1:])
    assert fake.calls == []


@pytest.mark.parametrize(
    "timeout_s,tail_chars,named",
    [
        (float("nan"), 200, "timeout_s must be a positive number"),
        (5, 0, "tail_chars must be a positive integer"),
    ],
)
def test_remove_container_refuses_a_bad_limit_before_docker_rm(timeout_s, tail_chars, named):
    fake = FakeDocker({})
    with pytest.raises(ValueError, match=f"^{named}, got "):
        product_host.remove_container(_host(fake), "c1d000000027", timeout_s, tail_chars)
    assert fake.calls == []


@pytest.mark.parametrize(
    "owner,note_end",
    [
        (_ok("0123456789abcdef0123456789abcdef\n"), "it was not made by this start"),
        (_ok("\n"), "it was not made by this start"),
        (
            product_host.Ran(1, "Error: No such object: flow-x", False),
            "docker inspect could not show its owner (exit 1): Error: No such object: flow-x",
        ),
        (
            product_host.Ran(None, "", True),
            "docker inspect could not show its owner (timed out after 5 s)",
        ),
    ],
)
def test_a_failed_run_never_removes_a_container_this_start_did_not_make(tmp_path, owner, note_end):
    product, qa, start = _product(tmp_path, 8000)
    printed = 'Conflict. The container name "/flow-x" is already in use'
    fake = FakeDocker({"run": product_host.Ran(125, printed, False)}, owner=owner)
    reason = f"the container did not start (exit 125): {printed}"
    note = f"container flow-{BUILD_ID} was not removed: {note_end}"
    with pytest.raises(ProductDidNotStart, match=_with_note(reason, note)) as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [note]
    assert "rm" not in fake.verbs()
    assert fake.verbs()[-1] == "inspect"
    assert load_boot_receipt(qa).output_tail == f"{note}\n{reason}"


@pytest.mark.parametrize("error", [OSError(32, "Broken pipe"), RuntimeError("client gone")])
def test_an_owner_check_that_raises_is_noted_and_nothing_is_removed(tmp_path, error):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": product_host.Ran(125, "busy", False)}, raises={"inspect": error})
    note = f"container flow-{BUILD_ID} was not removed: the docker client raised {error!r}"
    with pytest.raises(ProductDidNotStart) as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [note]
    assert "rm" not in fake.verbs()


@pytest.mark.parametrize(
    "inspect,reason",
    [
        ("exited\n", "the product's container stopped before answering /health"),
        ("running\n", "/health gave no 2xx answer within 1.5 s"),
    ],
)
def test_a_receipt_that_cannot_be_written_after_the_removal_brings_no_second_rm(
    tmp_path, server, monkeypatch, inspect, reason
):
    import app.factory.flow.probe_run as probe_run

    def refuse(qa_root, receipt):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(probe_run, "write_boot_receipt", refuse)
    server.ok_path = "/nowhere"
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000028\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok(inspect),
            "logs": _ok("boom"),
        }
    )
    with pytest.raises(OSError, match="Read-only file system") as err:
        _boot(fake, product, qa, start)
    assert not isinstance(err.value, ProductDidNotStart)
    assert [c for c in fake.calls if c[1] == "rm"] == [["docker", "rm", "-f", "c1d000000028"]]
    assert getattr(err.value, "__notes__", []) == []


@pytest.mark.parametrize("rm,why", RM_FAILS)
def test_a_receipt_that_cannot_be_written_after_a_failed_removal_carries_the_removal_note(
    tmp_path, server, monkeypatch, rm, why
):
    import app.factory.flow.probe_run as probe_run

    def refuse(qa_root, receipt):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(probe_run, "write_boot_receipt", refuse)
    server.ok_path = "/nowhere"
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000029\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("exited\n"),
            "logs": _ok("boom"),
            "rm": rm,
        }
    )
    with pytest.raises(OSError, match="Read-only file system") as err:
        _boot(fake, product, qa, start)
    assert err.value.__notes__ == [_by_id_then_name("c1d000000029", rm, why)]
    # One discard: by id, then by the owner-checked name; none after the receipt failed.
    assert [c for c in fake.calls if c[1] == "rm"] == [
        ["docker", "rm", "-f", "c1d000000029"],
        ["docker", "rm", "-f", f"flow-{BUILD_ID}"],
    ]
    assert fake.verbs()[-1] == "rm"


# --- Fix 5: the id comes from standard output only; a docker failure is never
# read as the product's exit; the start token pinned (grade 2453980). ----------

FULL_ID = "0123456789abcdef" * 4
STDERR_WARNINGS = [
    "WARNING: Your kernel does not support swap limit capabilities or the cgroup is not"
    " mounted. Memory limited without swap.\n",
    "WARNING: The requested image's platform (linux/amd64) does not match the detected host"
    " platform (linux/arm64/v8) and no specific platform was requested\n",
]


@pytest.mark.parametrize("warning", STDERR_WARNINGS)
def test_a_warning_on_standard_error_is_never_read_as_the_container_id(tmp_path, server, warning):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": product_host.Ran(0, f"{FULL_ID}\n", False, warning),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("serving"),
        }
    )
    hosted = _boot(fake, product, qa, start)
    assert hosted.container.id == FULL_ID
    assert fake.calls[2] == ["docker", "port", FULL_ID, "8000/tcp"]
    assert "rm" not in fake.verbs()
    assert load_boot_receipt(qa).booted is True


@pytest.mark.parametrize("warning", STDERR_WARNINGS)
def test_a_failed_start_after_a_warning_removes_the_real_container_by_its_id(tmp_path, warning):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": product_host.Ran(0, f"{FULL_ID}\n", False, warning),
            "port": product_host.Ran(1, "", False, "Error response from daemon: no port"),
        }
    )
    with pytest.raises(ProductDidNotStart, match="^no published port"):
        _boot(fake, product, qa, start)
    assert [c for c in fake.calls if c[1] == "rm"] == [["docker", "rm", "-f", FULL_ID]]


@pytest.mark.parametrize(
    "printed",
    [
        "not-an-id\n",
        "c1d00000000\n",  # 11 characters: shorter than a short id
        "0123456789ABCDEF\n",  # docker prints lowercase hex
        f"{FULL_ID}\n{FULL_ID}\n",  # two lines are not one id
        "f" * 65 + "\n",  # longer than a full id
    ],
)
def test_a_run_that_prints_no_hex_id_is_refused_and_removed_by_its_owner_checked_name(
    tmp_path, printed
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok(printed)})
    reason = (
        "the container did not start: docker printed no container id on its standard"
        f" output (it printed {printed.strip()!r})"
    )
    with pytest.raises(ProductDidNotStart, match=f"^{re.escape(reason)}$"):
        _boot(fake, product, qa, start)
    assert fake.verbs() == ["build", "run", "inspect", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", f"flow-{BUILD_ID}"]
    assert "port" not in fake.verbs()


@pytest.mark.parametrize(
    "rm_by_id",
    [
        product_host.Ran(1, "", False, "Error response from daemon: No such container"),
        product_host.Ran(None, "", True),
    ],
)
def test_a_failed_removal_by_id_falls_back_to_the_owner_checked_name(tmp_path, rm_by_id):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok(f"{FULL_ID}\n"), "port": _ok("garbage\n")})

    def runner(argv, timeout_s):
        if argv[1] == "rm" and argv[3] == FULL_ID:
            fake.calls.append(list(argv))
            return rm_by_id
        return fake(argv, timeout_s)

    host = product_host.DockerHost("docker", memory="512m", cpus="1", runner=runner, tail_chars=200)
    with pytest.raises(ProductDidNotStart) as err:
        product_host.boot_on_host(
            host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
        )
    # The container went by its name, so nothing is left and nothing is noted.
    assert getattr(err.value, "__notes__", []) == []
    assert [c for c in fake.calls if c[1] in ("rm", "inspect")] == [
        ["docker", "rm", "-f", FULL_ID],
        ["docker", "inspect", "--type", "container", "-f", OWNER_LABEL, f"flow-{BUILD_ID}"],
        ["docker", "rm", "-f", f"flow-{BUILD_ID}"],
    ]


OWNER_LABEL = "{{index .Config.Labels " + '"flow.boot"' + "}}"

STUB_DOCKER = """#!/bin/sh
echo "$*" >> "{log}"
case "$1" in
  run) echo "{cid}"; printf '%s\\n' "{warning}" >&2; exit 0;;
  port) if [ "$2" = "{cid}" ]; then echo "{port_answer}"; exit {port_exit}; fi
        echo "Error response from daemon: No such container: $2" >&2; exit 1;;
  rm) if [ "$3" = "{cid}" ]; then echo "$3"; exit 0; fi
      echo "Error response from daemon: No such container: $3" >&2; exit 1;;
  *) exit 0;;
esac
"""


def _stub_docker(
    tmp_path: Path, warning: str, port_answer: str, port_exit: int
) -> tuple[Path, Path]:
    log = tmp_path / "docker.log"
    script = tmp_path / "docker"
    script.write_text(
        STUB_DOCKER.format(
            log=log,
            cid=FULL_ID,
            warning=warning.strip(),
            port_answer=port_answer,
            port_exit=port_exit,
        ),
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, log


@pytest.mark.parametrize("warning", STDERR_WARNINGS)
def test_the_real_local_runner_reads_the_id_from_standard_output_only(tmp_path, warning):
    script, log = _stub_docker(tmp_path, warning, "127.0.0.1:49153", 0)
    host = product_host.DockerHost(
        str(script), memory="512m", cpus="1", runner=product_host.local_runner, tail_chars=400
    )
    container = host.start("flow-x", 8000, product_host.new_boot_token(), 5, 5)
    assert container == product_host.Container(FULL_ID, "http://127.0.0.1:49153")
    assert log.read_text().splitlines()[1] == f"port {FULL_ID} 8000/tcp"


@pytest.mark.parametrize("warning", STDERR_WARNINGS)
def test_the_real_local_runner_removes_the_real_container_when_the_start_fails(tmp_path, warning):
    script, log = _stub_docker(tmp_path, warning, "garbage", 0)
    host = product_host.DockerHost(
        str(script), memory="512m", cpus="1", runner=product_host.local_runner, tail_chars=400
    )
    with pytest.raises(product_host.HostFailed, match="^no published port") as err:
        host.start("flow-x", 8000, product_host.new_boot_token(), 5, 5)
    assert getattr(err.value, "__notes__", []) == []
    assert log.read_text().splitlines()[-1] == f"rm -f {FULL_ID}"


def _item(exit_code: int):
    from app.factory.flow.qa_brief import TestingItem

    return TestingItem.model_validate(
        {
            "id": "T1",
            "covers": [{"unassigned": 0}],
            "probe": {"kind": "command", "argv": ["app", "--bad-flag"], "timeout_s": 5},
            "expect": {"exit_code": exit_code},
        }
    )


def _hosted(container_id: str = "0123abcd0123") -> product_host.HostedProduct:
    return product_host.HostedProduct(
        product_host.Container(container_id, "http://127.0.0.1:1"),
        0.5,
        None,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "exec_ran,inspect,error_start",
    [
        (
            product_host.Ran(
                1, "", False, "Error response from daemon: container 0123abcd0123 is not running"
            ),
            _ok("exited\n"),
            "the command exited 1 but container 0123abcd0123 is not running",
        ),
        (
            product_host.Ran(
                1, "", False, "Error response from daemon: Container 0123abcd0123 is restarting"
            ),
            _ok("restarting\n"),
            "the command exited 1 but container 0123abcd0123 is not running",
        ),
        (
            product_host.Ran(
                1, "", False, "Error response from daemon: Container 0123abcd0123 is paused"
            ),
            _ok("paused\n"),
            "the command exited 1 but container 0123abcd0123 is not running",
        ),
        (
            product_host.Ran(
                1,
                "",
                False,
                "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
                " Is the docker daemon running?",
            ),
            product_host.Ran(1, "", False, "Cannot connect to the Docker daemon"),
            "the command exited 1 and the container's state could not be read",
        ),
        (
            product_host.Ran(1, "", False, "error during connect: context deadline exceeded"),
            product_host.Ran(None, "", True),
            "the command exited 1 and the container's state could not be read",
        ),
    ],
)
def test_a_docker_failure_is_never_read_as_the_products_exit(exec_ran, inspect, error_start):
    from app.factory.flow.probe_run import check_expectations

    item = _item(1)
    fake = FakeDocker({"exec": exec_ran, "inspect": inspect})
    obs = product_host.run_command_probe(_host(fake), _hosted(), item.probe)
    assert obs.ran is False
    assert obs.exit_code is None
    assert obs.error.startswith(error_start)
    assert check_expectations(item, obs) != []
    assert fake.calls[1] == [
        "docker",
        "inspect",
        "--type",
        "container",
        "-f",
        "{{.State.Status}}",
        "0123abcd0123",
    ]


@pytest.mark.parametrize("code", [1, 3])
def test_a_real_product_exit_is_still_the_observation(code):
    from app.factory.flow.probe_run import check_expectations

    item = _item(code)
    fake = FakeDocker(
        {
            "exec": product_host.Ran(code, "usage: app\n", False, "error: bad flag\n"),
            "inspect": _ok("running\n"),
        }
    )
    obs = product_host.run_command_probe(_host(fake), _hosted(), item.probe)
    assert (obs.ran, obs.exit_code, obs.body) == (True, code, "usage: app\nerror: bad flag\n")
    assert check_expectations(item, obs) == []


@pytest.mark.parametrize("code", sorted(product_host.DOCKER_EXEC_OWN_EXITS))
def test_an_exit_docker_keeps_for_itself_is_a_probe_that_did_not_run(code):
    from app.factory.flow.probe_run import check_expectations

    item = _item(code)
    printed = 'OCI runtime exec failed: exec: "app": executable file not found in $PATH'
    fake = FakeDocker({"exec": product_host.Ran(code, "", False, printed)})
    obs = product_host.run_command_probe(_host(fake), _hosted(), item.probe)
    assert (obs.ran, obs.exit_code) == (False, None)
    assert obs.error == f"docker could not run the command (exit {code}): {printed}"
    assert check_expectations(item, obs) != []
    assert fake.verbs() == ["exec"]


@pytest.mark.parametrize("boots", [2, 3])
def test_each_start_of_the_same_tag_gets_its_own_token(tmp_path, server, boots):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok(f"{FULL_ID}\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("serving"),
        }
    )
    host = _host(fake)
    tokens = []
    for _ in range(boots):
        product_host.boot_on_host(
            host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
        )
        tokens.append(fake.token)
    assert len(set(tokens)) == boots
    assert all(re.fullmatch(r"[0-9a-f]{32}", t) for t in tokens)


@pytest.mark.parametrize("token", ["a" * 32, "0f" * 16])
def test_a_host_refuses_a_token_an_earlier_start_used(token):
    fake = FakeDocker({"run": _ok(f"{FULL_ID}\n"), "port": _ok("127.0.0.1:49153\n")})
    host = _host(fake)
    host.start("flow-x", 8000, token, 1.5, 5)
    calls = len(fake.calls)
    with pytest.raises(ValueError, match="^token was already used by an earlier start"):
        host.start("flow-x", 8000, token, 1.5, 5)
    assert len(fake.calls) == calls


@pytest.mark.parametrize("token", ["", "A" * 32, "a" * 31, "g" * 32, 123])
def test_a_host_refuses_a_token_that_is_not_one_made_by_new_boot_token(token):
    fake = FakeDocker({})
    with pytest.raises(ValueError, match="^token must be 32 lowercase hex characters, got "):
        _host(fake).start("flow-x", 8000, token, 1.5, 5)
    assert fake.calls == []


@pytest.mark.parametrize(
    "conflict",
    [
        product_host.Ran(
            125, "", False, 'Conflict. The container name "/flow-x" is already in use'
        ),
        product_host.Ran(
            125, "", False, "Error response from daemon: Conflict. You have to remove it"
        ),
    ],
)
def test_a_later_start_that_fails_on_a_name_conflict_never_removes_the_earlier_starts_container(
    tmp_path, server, conflict
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok(f"{FULL_ID}\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("serving"),
        }
    )
    host = _host(fake)
    product_host.boot_on_host(
        host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
    )
    earlier = fake.token
    # The daemon now shows the earlier start's container at the name.
    fake.owner = _ok(f"{earlier}\n")
    fake.answers["run"] = conflict
    first = len(fake.calls)
    with pytest.raises(ProductDidNotStart) as err:
        product_host.boot_on_host(
            host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
        )
    assert fake.token != earlier
    later = fake.calls[first:]
    assert [c[1] for c in later] == ["build", "run", "inspect"]
    assert err.value.__notes__ == [
        f"container flow-{BUILD_ID} was not removed: it was not made by this start"
    ]


@pytest.mark.parametrize(
    "build_fails",
    [product_host.Ran(1, "", False, "COPY failed"), product_host.Ran(None, "", True)],
)
def test_a_later_boot_that_fails_before_its_run_never_touches_the_earlier_container(
    tmp_path, server, build_fails
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok(f"{FULL_ID}\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("serving"),
        }
    )
    host = _host(fake)
    product_host.boot_on_host(
        host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
    )
    fake.answers["build"] = build_fails
    first = len(fake.calls)
    with pytest.raises(ProductDidNotStart) as err:
        product_host.boot_on_host(
            host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
        )
    assert [c[1] for c in fake.calls[first:]] == ["build"]
    assert getattr(err.value, "__notes__", []) == []


@pytest.mark.parametrize("error", [KeyboardInterrupt(), RuntimeError("worker shut down")])
def test_an_error_between_the_start_returning_and_the_health_wait_removes_the_container(
    tmp_path, server, monkeypatch, error
):
    def raise_at_once(*args, **kwargs):
        raise error

    monkeypatch.setattr(product_host, "_wait_for_health", raise_at_once)
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {"run": _ok(f"{FULL_ID}\n"), "port": _ok(f"127.0.0.1:{server.server_port}\n")}
    )
    with pytest.raises((type(error), ProductDidNotStart)):
        _boot(fake, product, qa, start)
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", FULL_ID]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(3)])
def test_an_interrupt_inside_the_start_after_the_run_removes_the_container_by_its_id(
    tmp_path, interrupt
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok(f"{FULL_ID}\n")}, raises={"port": interrupt})
    with pytest.raises(type(interrupt)):
        _boot(fake, product, qa, start)
    assert [c for c in fake.calls if c[1] == "rm"] == [["docker", "rm", "-f", FULL_ID]]


@pytest.mark.parametrize(
    "exit_code,timed_out",
    [(0, True), (1, True), (True, False), ("0", False)],
)
def test_ran_refuses_an_exit_code_with_a_timeout_and_a_code_that_is_not_an_int(
    exit_code, timed_out
):
    with pytest.raises(ValueError):
        product_host.Ran(exit_code, "", timed_out)


@pytest.mark.parametrize("ran", [product_host.Ran(None, "", True), product_host.Ran(0, "", False)])
def test_remove_container_reads_a_timeout_as_a_failure_and_exit_0_as_removed(ran):
    fake = FakeDocker({"rm": ran})
    got = product_host.remove_container(_host(fake), FULL_ID, 5, 200)
    assert got == (
        None if ran.exit_code == 0 else f"removing container {FULL_ID} failed (timed out after 5 s)"
    )


@pytest.mark.parametrize(
    "ran,log",
    [
        (
            product_host.Ran(0, "serving\n", False, "warning: slow\n"),
            "[stdout]\nserving\n[stderr]\nwarning: slow",
        ),
        (product_host.Ran(0, "", False, "Traceback: boom\n"), "[stderr]\nTraceback: boom"),
        (product_host.Ran(0, "", False, ""), ""),
    ],
)
def test_logs_keeps_each_stream_under_its_own_label(ran, log):
    assert _host(FakeDocker({"logs": ran})).logs(FULL_ID, 3) == log


class _InterruptedAsStartReturns:
    """A host whose start has run its container and returned when an interrupt
    lands, before the boot has the container in hand."""

    def __init__(self, inner: product_host.DockerHost, interrupt: BaseException) -> None:
        self._inner = inner
        self._interrupt = interrupt

    def start(self, *args):
        self._inner.start(*args)
        raise self._interrupt

    def __getattr__(self, name):
        return getattr(self._inner, name)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(4)])
def test_an_interrupt_as_the_start_returns_still_removes_the_container(tmp_path, interrupt):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker({"run": _ok(f"{FULL_ID}\n"), "port": _ok("127.0.0.1:49153\n")})
    host = _InterruptedAsStartReturns(_host(fake), interrupt)
    with pytest.raises(type(interrupt)):
        product_host.boot_on_host(
            host,  # type: ignore[arg-type]
            product,
            qa,
            start,
            BUILD_ID,
            LIMITS,
            poll_s=0.05,
            tail_chars=200,
        )
    assert fake.verbs() == ["build", "run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", FULL_ID]


@pytest.mark.parametrize("signal_number", [9, 15])
def test_a_docker_client_killed_by_a_signal_is_a_probe_that_did_not_run(signal_number):
    from app.factory.flow.probe_run import check_expectations

    item = _item(1)
    fake = FakeDocker({"exec": product_host.Ran(-signal_number, "", False)})
    obs = product_host.run_command_probe(_host(fake), _hosted(), item.probe)
    assert (obs.ran, obs.exit_code) == (False, None)
    assert obs.error.startswith(f"the docker client was killed by signal {signal_number}")
    assert check_expectations(item, obs) != []
    assert fake.verbs() == ["exec"]


@pytest.mark.parametrize(
    "code, errors",
    [
        (1, "error during connect: Post http://docker/exec/4f2a/start: EOF"),
        (2, "unexpected EOF"),
    ],
)
def test_the_limit_a_docker_error_without_the_daemon_line_while_running_reads_as_the_products(
    code, errors
):
    """The stated limit of ``run_command_probe``: with the status ``running``
    and no ``Error response from daemon:`` line, a docker client failure
    cannot be told from the product's own exit."""
    fake = FakeDocker(
        {"exec": product_host.Ran(code, "", False, errors), "inspect": _ok("running\n")}
    )
    obs = product_host.run_command_probe(_host(fake), _hosted(), _item(code).probe)
    assert (obs.ran, obs.exit_code, obs.body) == (True, code, errors)


@pytest.mark.parametrize(
    "code, errors",
    [
        (1, "Error response from daemon: failed to create exec: context deadline exceeded"),
        (2, "starting\nError response from daemon: No such exec instance: 4f2a\n"),
    ],
)
def test_the_daemons_own_error_line_is_a_probe_that_did_not_run_while_running(code, errors):
    from app.factory.flow.probe_run import check_expectations

    item = _item(code)
    fake = FakeDocker(
        {"exec": product_host.Ran(code, "", False, errors), "inspect": _ok("running\n")}
    )
    obs = product_host.run_command_probe(_host(fake), _hosted(), item.probe)
    assert (obs.ran, obs.exit_code) == (False, None)
    assert obs.error.startswith(
        f"the command exited {code} and docker printed the daemon's own error, so the exit"
        " is docker's, not the product's"
    )
    assert check_expectations(item, obs) != []


@pytest.mark.parametrize(
    "errors",
    [
        "warning: Error response from daemon: is quoted, not first\n",
        "error: bad flag\n",
        "Traceback:\n    Error response from daemon: printed by the product\n",
        "  Error response from daemon: indented\n",
    ],
)
def test_a_daemon_prefix_not_at_a_line_start_leaves_the_products_exit(errors):
    fake = FakeDocker({"exec": product_host.Ran(3, "", False, errors), "inspect": _ok("running\n")})
    obs = product_host.run_command_probe(_host(fake), _hosted(), _item(3).probe)
    assert (obs.ran, obs.exit_code) == (True, 3)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(5)])
def test_docker_host_start_itself_removes_its_container_on_an_interrupt_at_port(interrupt):
    """Straight on ``DockerHost.start``, with no boot around it to clean up."""
    fake = FakeDocker({"run": _ok(f"{FULL_ID}\n")}, raises={"port": interrupt})
    host = _host(fake)
    with pytest.raises(type(interrupt)) as err:
        host.start("prod-tag", 8000, "cd" * 16, 3, 5)
    assert err.value is interrupt
    assert fake.verbs() == ["run", "port", "rm"]
    assert fake.calls[-1] == ["docker", "rm", "-f", FULL_ID]


@pytest.mark.parametrize("tag", ["same-tag", "prod-nwire-7"])
def test_two_starts_of_the_same_tag_keep_their_own_records(tag):
    """An overlapping second start at the same tag does not replace the
    first one's record: each discard removes its own start's container."""
    first_id, second_id = "a" * 64, "b" * 64
    answers = iter([_ok(f"{first_id}\n"), _ok(f"{second_id}\n")])

    class Two(FakeDocker):
        def __call__(self, argv, timeout_s):
            if argv[1] == "run":
                self.calls.append(list(argv))
                self.timeouts.append(timeout_s)
                return next(answers)
            return super().__call__(argv, timeout_s)

    fake = Two({"port": _ok("127.0.0.1:49153\n")})
    host = _host(fake)
    first_token, second_token = "c1" * 16, "c2" * 16
    host.start(tag, 8000, first_token, 3, 5)
    host.start(tag, 8000, second_token, 3, 5)
    assert host.discard(tag, first_token, 5) is None
    assert host.discard(tag, second_token, 5) is None
    removed = [c[-1] for c in fake.calls if c[1] == "rm"]
    assert removed == [first_id, second_id]
    # Once discarded, each start is forgotten.
    assert host.discard(tag, first_token, 5) is None
    assert [c for c in fake.calls if c[1] == "rm"][2:] == []


class _RmInterruptedOnce:
    """A docker client whose first ``docker rm`` is cut by an interrupt."""

    def __init__(self, fake: FakeDocker, interrupt: BaseException) -> None:
        self.fake = fake
        self.interrupt = interrupt
        self.cut = False

    def __call__(self, argv, timeout_s):
        if argv[1] == "rm" and not self.cut:
            self.cut = True
            self.fake.calls.append(list(argv))
            raise self.interrupt
        return self.fake(argv, timeout_s)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(7)])
def test_an_interrupt_during_the_removal_keeps_the_record_so_the_guard_retries_once(
    tmp_path, interrupt
):
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {"run": _ok("c1d000000064\n")}, raises={"port": product_host.HostFailed("port lost")}
    )
    runner = _RmInterruptedOnce(fake, interrupt)
    host = product_host.DockerHost("docker", memory="512m", cpus="1", runner=runner, tail_chars=200)
    with pytest.raises(type(interrupt)) as err:
        product_host.boot_on_host(
            host, product, qa, start, BUILD_ID, LIMITS, poll_s=0.05, tail_chars=200
        )
    assert err.value is interrupt
    # Start's own discard was cut; the boot's guard found the record and
    # removed the container once more, with no note of a removal twice.
    assert [c for c in fake.calls if c[1] == "rm"] == [["docker", "rm", "-f", "c1d000000064"]] * 2
    assert getattr(err.value, "__notes__", []) == []
    # Then the start is forgotten.
    assert host.discard(f"flow-{BUILD_ID}", fake.token, 5.0) is None
    assert len([c for c in fake.calls if c[1] == "rm"]) == 2


RM_BUSY = product_host.Ran(1, "", False, "Error response from daemon: device busy")


def _late_interrupt_boot(tmp_path, server, monkeypatch, interrupt, *, written, after, rm):
    """Boot until the booted receipt, then raise ``interrupt``: inside the
    write (after the file is on disk when ``written``) or, with ``after``,
    once the write has returned. ``rm`` is docker's answer to the removal."""
    real_write = product_host.write_boot_receipt

    def write(qa_root, receipt):
        if written or after:
            real_write(qa_root, receipt)
        if not after:
            raise interrupt

    def hosted_then_interrupt(*args, **kwargs):
        raise interrupt

    monkeypatch.setattr(product_host, "write_boot_receipt", write)
    if after:
        monkeypatch.setattr(product_host, "HostedProduct", hosted_then_interrupt)
    product, qa, start = _product(tmp_path, 8000)
    answers = {
        "run": _ok("c1d000000065\n"),
        "port": _ok(f"127.0.0.1:{server.server_port}\n"),
        "inspect": _ok("running\n"),
        "logs": _ok("serving"),
    }
    if rm is not None:
        answers["rm"] = rm
    fake = FakeDocker(answers)
    with pytest.raises(type(interrupt)) as err:
        _boot(fake, product, qa, start)
    assert err.value is interrupt
    assert ["docker", "rm", "-f", "c1d000000065"] in fake.calls
    receipt = load_boot_receipt(qa)
    assert receipt.booted is False
    # The rewrite still names the host that booted the product.
    assert receipt.host == "DockerHost"
    return receipt, err.value


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(8)])
@pytest.mark.parametrize("written", [True, False])
def test_an_interrupt_during_the_booted_receipt_write_leaves_it_booted_false(
    tmp_path, server, monkeypatch, interrupt, written
):
    receipt, _ = _late_interrupt_boot(
        tmp_path, server, monkeypatch, interrupt, written=written, after=False, rm=None
    )
    assert receipt.output_tail.endswith(
        f"{type(interrupt).__name__} while the booted receipt was being written;"
        " the container was removed"
    )
    assert "after the booted receipt was written" not in receipt.output_tail


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(10)])
def test_an_interrupt_once_the_booted_receipt_is_written_leaves_it_booted_false(
    tmp_path, server, monkeypatch, interrupt
):
    receipt, _ = _late_interrupt_boot(
        tmp_path, server, monkeypatch, interrupt, written=True, after=True, rm=None
    )
    assert receipt.output_tail.endswith(
        f"{type(interrupt).__name__} after the booted receipt was written;"
        " the container was removed"
    )


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(11)])
@pytest.mark.parametrize(
    "after, when",
    [
        (True, "after the booted receipt was written"),
        (False, "while the booted receipt was being written"),
    ],
)
def test_a_late_interrupt_whose_removal_fails_says_the_container_could_not_be_removed(
    tmp_path, server, monkeypatch, interrupt, after, when
):
    receipt, raised = _late_interrupt_boot(
        tmp_path, server, monkeypatch, interrupt, written=True, after=after, rm=RM_BUSY
    )
    assert receipt.output_tail.endswith(
        f"{type(interrupt).__name__} {when}; the container could not be removed"
    )
    assert "the container was removed" not in receipt.output_tail
    # The removal's own trouble is kept: in the receipt and on the interrupt.
    assert "removing container c1d000000065 failed (exit 1)" in receipt.output_tail
    assert "Error response from daemon: device busy" in receipt.output_tail
    assert any("device busy" in note for note in raised.__notes__)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(9)])
def test_a_booted_receipt_that_cannot_be_rewritten_is_a_note_on_the_interrupt(
    tmp_path, server, monkeypatch, interrupt
):
    def write_then_interrupt(qa_root, receipt):
        raise interrupt

    def cannot_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(product_host, "write_boot_receipt", write_then_interrupt)
    monkeypatch.setattr(product_host, "failed_boot", cannot_write)
    product, qa, start = _product(tmp_path, 8000)
    fake = FakeDocker(
        {
            "run": _ok("c1d000000066\n"),
            "port": _ok(f"127.0.0.1:{server.server_port}\n"),
            "inspect": _ok("running\n"),
            "logs": _ok("serving"),
        }
    )
    with pytest.raises(type(interrupt)) as err:
        _boot(fake, product, qa, start)
    assert err.value is interrupt
    assert err.value.__notes__ == [
        "the booted: true receipt could not be rewritten as booted: false: OSError('disk full')"
    ]


@pytest.mark.parametrize(
    "docker_env",
    [
        {"DOCKER_HOST": "tcp://10.0.0.9:2376", "DOCKER_CONFIG": "/srv/dockercfg"},
        {"DOCKER_CONTEXT": "builder", "DOCKER_HOST": "unix:///run/user/1000/docker.sock"},
        {
            "DOCKER_HOST": "tcp://10.0.0.9:2376",
            "DOCKER_TLS_VERIFY": "1",
            "DOCKER_CERT_PATH": "/srv/docker-certs",
        },
        {"DOCKER_CONTEXT": "remote", "DOCKER_TLS_VERIFY": "1", "DOCKER_CERT_PATH": "/ci/tls"},
    ],
)
def test_the_docker_client_keeps_its_own_variables_and_nothing_else(monkeypatch, docker_env):
    import json

    from app.factory.flow.build_selftest import minimal_env

    for name in product_host.DOCKER_CLIENT_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in docker_env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("NWIRE_SECRET_PROBE", "present")
    code = (
        "import os, json; print(json.dumps({k: os.environ.get(k) for k in"
        f" {(*product_host.DOCKER_CLIENT_ENV, 'NWIRE_SECRET_PROBE')!r}}}))"
    )
    ran = product_host.local_runner([sys.executable, "-c", code], 10)
    seen = json.loads(ran.output)
    want = {name: docker_env.get(name) for name in product_host.DOCKER_CLIENT_ENV}
    assert seen == {**want, "NWIRE_SECRET_PROBE": None}
    # Every variable the operator set reaches the client, TLS ones included.
    assert {name: seen.get(name) for name in docker_env} == docker_env
    # The product's own environment never gets them.
    assert not set(product_host.DOCKER_CLIENT_ENV) & set(minimal_env(Path("/tmp")))


@pytest.mark.parametrize("tag, other", [("flow-a1", "flow-b2"), ("prod-x", "prod-y")])
def test_a_token_given_with_another_tag_removes_nothing_and_says_so(tag, other):
    fake = FakeDocker({"run": _ok(f"{FULL_ID}\n"), "port": _ok("127.0.0.1:49153\n")})
    host = _host(fake)
    token = "c3" * 16
    host.start(tag, 8000, token, 3, 5)
    said = host.discard(other, token, 5)
    assert said == (
        f"nothing was removed for tag {other}: the start with this token ran at tag {tag}"
    )
    assert "rm" not in fake.verbs()
    # The record is kept: its own tag still removes its container, once.
    assert host.discard(tag, token, 5) is None
    assert [c[-1] for c in fake.calls if c[1] == "rm"] == [FULL_ID]
    assert host.discard(tag, token, 5) is None

"""Step 8's product host: where the Writer's product is built and booted.

The host is a parameter. Code never decides where the product runs: the
caller passes a host, and every time and resource limit is a parameter with
no default.

``DockerHost`` builds the product from its own Dockerfile and runs the
image's own command, so what boots is what the dock certifies
(``start.argv`` equals the Dockerfile's exec-form CMD). ``docker run`` is
given no variable, and the docker client itself runs with
``build_selftest.minimal_env``: no key of the Factory process reaches the
product. The published port is bound to 127.0.0.1 only. The container is
named after the image tag (``flow-<build_id>``) and labelled with a token
made for that one start (``flow.boot=<token>``). A start that fails, times
out or is interrupted removes its container: by the id ``docker run``
printed, or, with no id, by the name once ``docker inspect`` shows the
container carries this start's token. A container of another start (a name
already in use) is never removed; that it was left is a note on the error.

Every docker result is checked: a command that exits non-zero or times out
is a ``HostFailed`` with its exit or timeout and the tail of its output
(``tail_chars``), never read as an answer. ``docker run_in``'s result is the
one exception by design: a command probe's exit code is the observation.
Every time limit is a finite number above 0 and every count an integer of 1
or more, refused by name otherwise.

A container that could not be removed is never passed over in silence: the
failed ``docker rm -f`` (its exit or timeout and the tail of its output) is
added as a note on the error that is raised and is written into the
``booted: false`` receipt.

``BOOT_RECEIPT.json`` is written in the same form as the plain-process boot
(``probe_run.failed_boot`` and ``qa_receipts.BootReceipt``, one source).
"""

from __future__ import annotations

import math
import secrets
import subprocess
import tempfile
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from app.factory.flow.build_selftest import minimal_env
from app.factory.flow.probe_run import (
    Observation,
    ProductDidNotStart,
    _get_status,
    dockerfile_sha256,
    failed_boot,
)
from app.factory.flow.qa_brief import CommandProbe
from app.factory.flow.qa_receipts import BootReceipt, write_boot_receipt


class HostFailed(RuntimeError):
    """The host could not do what was asked; the message is the reason."""


BOOT_LABEL = "flow.boot"
"""The label a start puts on its container, valued with that start's own token."""


def _positive_number(name: str, value: object) -> None:
    """Refuse a limit that is not a finite number above 0 (NaN and inf included)."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a positive number, got {value!r}")


def _positive_count(name: str, value: object) -> None:
    """Refuse a count that is not an integer of 1 or more."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")


def _port_number(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError(f"{name} must be an integer from 1 to 65535, got {value!r}")


@dataclass(frozen=True)
class Ran:
    """What one host command did. ``exit_code`` is ``None`` when it never finished."""

    exit_code: Optional[int]
    output: str
    timed_out: bool


Runner = Callable[[Sequence[str], float], Ran]


@dataclass(frozen=True)
class HostLimits:
    """Every limit of one boot, in seconds. All are required, finite and above 0."""

    build_timeout_s: float
    boot_timeout_s: float
    http_timeout_s: float
    stop_timeout_s: float

    def __post_init__(self) -> None:
        for field in fields(self):
            _positive_number(field.name, getattr(self, field.name))


@dataclass(frozen=True)
class Container:
    id: str
    base_url: str


class ProductHost(Protocol):
    def build(self, root: Path, tag: str, timeout_s: float) -> None: ...

    def start(self, tag: str, port: int, timeout_s: float, stop_timeout_s: float) -> Container: ...

    def is_running(self, container_id: str, timeout_s: float) -> bool: ...

    def logs(self, container_id: str, timeout_s: float) -> str: ...

    def run_in(self, container_id: str, argv: Sequence[str], timeout_s: float) -> Ran: ...

    def stop(self, container_id: str, timeout_s: float) -> Ran: ...


def local_runner(argv: Sequence[str], timeout_s: float) -> Ran:
    """Run one host command with no shell and the minimal environment."""
    home = Path(tempfile.gettempdir())
    try:
        done = subprocess.run(
            list(argv),
            env=minimal_env(home),
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"") + (exc.stderr or b"")
        return Ran(None, out.decode("utf-8", "replace"), True)
    except OSError as exc:
        return Ran(None, f"could not start {argv[0]!r}: {exc}", False)
    return Ran(done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace"), False)


class DockerHost:
    """A ``ProductHost`` on a Docker daemon, reached through the ``docker`` client."""

    def __init__(
        self, docker: str, *, memory: str, cpus: str, runner: Runner, tail_chars: int
    ) -> None:
        for name, value in (("docker", docker), ("memory", memory), ("cpus", cpus)):
            if not (isinstance(value, str) and value):
                raise ValueError(f"{name} must be a non-empty string")
        _positive_count("tail_chars", tail_chars)
        self._docker = docker
        self._memory = memory
        self._cpus = cpus
        self._runner = runner
        self._tail_chars = tail_chars

    def _ran(self, argv: Sequence[str], timeout_s: float) -> Ran:
        _positive_number("timeout_s", timeout_s)
        return self._runner([self._docker, *argv], timeout_s)

    def _ok(self, argv: Sequence[str], timeout_s: float, what: str) -> str:
        ran = self._ran(argv, timeout_s)
        if ran.exit_code != 0:
            why = f"timed out after {timeout_s} s" if ran.timed_out else f"exit {ran.exit_code}"
            printed = ran.output.strip()[-self._tail_chars :]
            raise HostFailed(f"{what} ({why}): {printed}" if printed else f"{what} ({why})")
        return ran.output

    def build(self, root: Path, tag: str, timeout_s: float) -> None:
        self._ok(["build", "-t", tag, str(root)], timeout_s, "the image did not build")

    def start(self, tag: str, port: int, timeout_s: float, stop_timeout_s: float) -> Container:
        """Run the image as a container named after its tag and labelled with
        a token made for this start.

        Anything raised from the run on (an exit, a timeout, no id, no
        published port, an error of the docker client, an interrupt) removes
        this start's container, within ``stop_timeout_s``, before it is raised
        again: by the id ``docker run`` printed, or, with no id, by the name
        when the container there carries this start's token. A container that
        is not this start's is left. A removal that fails or was not made is a
        note on that error.
        """
        _port_number("port", port)
        _positive_number("timeout_s", timeout_s)
        _positive_number("stop_timeout_s", stop_timeout_s)
        token = secrets.token_hex(16)
        container_id: Optional[str] = None
        try:
            out = self._ok(
                [
                    "run",
                    "-d",
                    "--name",
                    tag,
                    "--label",
                    f"{BOOT_LABEL}={token}",
                    "-p",
                    f"127.0.0.1::{port}",
                    "--memory",
                    self._memory,
                    "--cpus",
                    self._cpus,
                    tag,
                ],
                timeout_s,
                "the container did not start",
            )
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            if not lines:
                raise HostFailed("the container did not start: docker printed no container id")
            container_id = lines[-1]
            mapped = self._ok(["port", container_id, f"{port}/tcp"], timeout_s, "no published port")
            host_port = _published_port(mapped)
            if host_port is None:
                raise HostFailed(f"no published port: docker printed {mapped.strip()!r}")
        except BaseException as exc:
            if container_id is not None:
                trouble = remove_container(self, container_id, stop_timeout_s, self._tail_chars)
            else:
                trouble = self._remove_own(tag, token, stop_timeout_s)
            if trouble is not None:
                exc.add_note(trouble)
            raise
        return Container(container_id, f"http://127.0.0.1:{host_port}")

    def _remove_own(self, name: str, token: str, timeout_s: float) -> Optional[str]:
        """Remove the container at ``name`` only if it carries this start's token.

        ``None`` when it was removed; otherwise the sentence that says why it
        was not, or that no container could be found there to remove."""
        label = "{{index .Config.Labels " + f'"{BOOT_LABEL}"' + "}}"
        try:
            owner = self._ok(
                ["inspect", "-f", label, name], timeout_s, "docker inspect could not show its owner"
            ).strip()
        except HostFailed as exc:
            return f"container {name} was not removed: {exc}"
        except Exception as exc:
            return f"container {name} was not removed: the docker client raised {exc!r}"
        if owner != token:
            return f"container {name} was not removed: it was not made by this start"
        return remove_container(self, name, timeout_s, self._tail_chars)

    def is_running(self, container_id: str, timeout_s: float) -> bool:
        """``True`` or ``False`` from a clean ``docker inspect``; any other
        result (an exit, a timeout, an answer that is neither) is a
        ``HostFailed``, never read as stopped."""
        what = f"the state of container {container_id} could not be read"
        state = self._ok(
            ["inspect", "-f", "{{.State.Running}}", container_id], timeout_s, what
        ).strip()
        if state in ("true", "false"):
            return state == "true"
        raise HostFailed(f"{what}: docker printed {state[-self._tail_chars :]!r}")

    def logs(self, container_id: str, timeout_s: float) -> str:
        """The container's log; a ``docker logs`` that exits non-zero or times
        out is a ``HostFailed``, never a log tail."""
        return self._ok(
            ["logs", container_id],
            timeout_s,
            f"the log of container {container_id} could not be read",
        )

    def run_in(self, container_id: str, argv: Sequence[str], timeout_s: float) -> Ran:
        return self._ran(["exec", container_id, *argv], timeout_s)

    def stop(self, container_id: str, timeout_s: float) -> Ran:
        return self._ran(["rm", "-f", container_id], timeout_s)


def _published_port(mapped: str) -> Optional[int]:
    """The host port in ``docker port``'s first line, or ``None`` when it is not
    one: ASCII digits only (``str.isdigit`` alone would take ``'²'``), 1 to 65535."""
    text = (mapped.strip().splitlines() or [""])[0].rpartition(":")[2]
    if not (text.isascii() and text.isdigit()):
        return None
    number = int(text)
    return number if 1 <= number <= 65535 else None


def remove_container(
    host: ProductHost, container: str, timeout_s: float, tail_chars: int
) -> Optional[str]:
    """Remove a container after a failure. ``None`` when it was removed;
    otherwise the sentence that says why not, for the caller to note on its
    error and write into its receipt. The sentence has one form:
    ``removing container <name> failed (<why>)``, where ``<why>`` is
    ``exit N``, ``timed out after S s`` or ``the docker client raised <error>``,
    followed by ``: <tail of docker's output>`` when docker printed any."""
    _positive_number("timeout_s", timeout_s)
    _positive_count("tail_chars", tail_chars)
    try:
        ran = host.stop(container, timeout_s)
    except Exception as exc:
        return f"removing container {container} failed (the docker client raised {exc!r})"
    if ran.exit_code == 0:
        return None
    why = f"timed out after {timeout_s} s" if ran.timed_out else f"exit {ran.exit_code}"
    printed = ran.output.strip()[-tail_chars:]
    return f"removing container {container} failed ({why})" + (f": {printed}" if printed else "")


def _did_not_start(
    qa_root: Path,
    build_id: str,
    start: Mapping[str, Any],
    docker_hash: str,
    reason: str,
    cause: BaseException,
) -> ProductDidNotStart:
    """The ``booted: false`` receipt and its error for a failure with a cause.

    Every note on the cause (a container that could not be removed) is
    written into the receipt and carried onto the error. When even the
    receipt cannot be written, the cause itself is raised with that noted.
    """
    notes = list(getattr(cause, "__notes__", ()))
    try:
        did_not_start = failed_boot(qa_root, build_id, start, docker_hash, reason, "\n".join(notes))
    except Exception as receipt_exc:
        cause.add_note(f"the booted: false receipt could not be written: {receipt_exc!r}")
        raise cause
    for note in notes:
        did_not_start.add_note(note)
    return did_not_start


@dataclass
class HostedProduct:
    container: Container
    http_timeout_s: float
    receipt: BootReceipt


def _start_problem(start: Mapping[str, Any]) -> Optional[str]:
    argv, port, health = start.get("argv"), start.get("port"), start.get("health")
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
        return "start.argv is not a non-empty list of strings"
    if not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        return "start.port is not an integer from 1 to 65535"
    if not (isinstance(health, str) and health.startswith("/")):
        return "start.health is not a path starting with /"
    return None


def boot_on_host(
    host: ProductHost,
    product_root: Path,
    qa_root: Path,
    start: Mapping[str, Any],
    build_id: str,
    limits: HostLimits,
    *,
    poll_s: float,
    tail_chars: int,
) -> HostedProduct:
    """Build the product's image, run it, and wait for its health path.

    ``BOOT_RECEIPT.json`` is written whether it booted or not; when it did
    not, ``probe_run.ProductDidNotStart`` follows with the reason, and no
    container is left running. Any error from the host or after the
    container started (a health port that does not answer HTTP, a receipt
    that cannot be written) stops the container first; the error itself is
    the cause of the ``ProductDidNotStart``, or is re-raised when even the
    ``booted: false`` receipt cannot be written. An interrupt
    (``KeyboardInterrupt``, ``SystemExit``) stops the container and is
    raised again, with no receipt. A container that could not be removed is
    a note on the error raised and a line of the receipt. The container is
    removed once on every path; a receipt that cannot be written after the
    removal never brings a second ``docker rm``.
    """
    _positive_number("poll_s", poll_s)
    _positive_count("tail_chars", tail_chars)
    root = Path(product_root)
    docker_hash = dockerfile_sha256(root)
    if docker_hash is None:
        raise failed_boot(qa_root, build_id, start, None, "the product has no Dockerfile")
    problem = _start_problem(start)
    if problem is not None:
        raise failed_boot(qa_root, build_id, start, docker_hash, problem)
    port = int(start["port"])
    tag = f"flow-{build_id}"

    try:
        host.build(root, tag, limits.build_timeout_s)
        container = host.start(tag, port, limits.boot_timeout_s, limits.stop_timeout_s)
    except Exception as exc:
        reason = (
            str(exc)
            if isinstance(exc, HostFailed)
            else f"{type(exc).__name__} from the host: {exc}"
        )
        raise _did_not_start(qa_root, build_id, start, docker_hash, reason, exc) from exc

    health = str(start["health"])
    try:
        unhealthy = _wait_for_health(host, container, health, limits, poll_s)
        if unhealthy is None:
            receipt = BootReceipt(
                build_id=build_id,
                booted=True,
                start_argv=list(start["argv"]),
                dockerfile_sha256=docker_hash,
                health=health,
                output_tail=host.logs(container.id, limits.stop_timeout_s)[-tail_chars:],
            )
            write_boot_receipt(qa_root, receipt)
            return HostedProduct(container, limits.http_timeout_s, receipt)
        try:
            tail = host.logs(container.id, limits.stop_timeout_s)[-tail_chars:]
        except HostFailed as logs_exc:
            tail = str(logs_exc)
    except BaseException as exc:
        trouble = remove_container(host, container.id, limits.stop_timeout_s, tail_chars)
        if trouble is not None:
            exc.add_note(trouble)
        if not isinstance(exc, Exception):
            raise
        reason = f"{type(exc).__name__} after the container started: {exc}"
        raise _did_not_start(qa_root, build_id, start, docker_hash, reason, exc) from exc

    # The product did not answer: remove its container once, then write why.
    trouble = remove_container(host, container.id, limits.stop_timeout_s, tail_chars)
    output = "\n".join(part for part in (tail, trouble) if part)
    try:
        did_not_start = failed_boot(qa_root, build_id, start, docker_hash, unhealthy, output)
    except Exception as receipt_exc:
        if trouble is not None:
            receipt_exc.add_note(trouble)
        raise
    if trouble is not None:
        did_not_start.add_note(trouble)
    raise did_not_start


def _wait_for_health(
    host: ProductHost, container: Container, health: str, limits: HostLimits, poll_s: float
) -> Optional[str]:
    """``None`` once the health path answers 2xx; otherwise why it never did."""
    url = container.base_url + health
    deadline = time.monotonic() + limits.boot_timeout_s
    while True:
        status = _get_status(url, limits.http_timeout_s)
        if status is not None and 200 <= status < 300:
            return None
        if not host.is_running(container.id, limits.stop_timeout_s):
            return f"the product's container stopped before answering {health}"
        if time.monotonic() >= deadline:
            return f"{health} gave no 2xx answer within {limits.boot_timeout_s} s"
        time.sleep(poll_s)


def run_command_probe(host: ProductHost, hosted: HostedProduct, probe: CommandProbe) -> Observation:
    """Make a command probe inside the product's container, exactly as written."""
    ran = host.run_in(hosted.container.id, probe.argv, probe.timeout_s)
    if ran.timed_out:
        return Observation(False, error=f"the command did not finish within {probe.timeout_s} s")
    if ran.exit_code is None:
        return Observation(False, error=f"the command could not be launched: {ran.output}")
    return Observation(True, body=ran.output, exit_code=ran.exit_code)

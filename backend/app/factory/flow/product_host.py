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
named after the image tag (``flow-<build_id>``), so a start that fails or
times out is removed by that name.

``BOOT_RECEIPT.json`` is written in the same form as the plain-process boot
(``probe_run.failed_boot`` and ``qa_receipts.BootReceipt``, one source).
"""

from __future__ import annotations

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


@dataclass(frozen=True)
class Ran:
    """What one host command did. ``exit_code`` is ``None`` when it never finished."""

    exit_code: Optional[int]
    output: str
    timed_out: bool


Runner = Callable[[Sequence[str], float], Ran]


@dataclass(frozen=True)
class HostLimits:
    """Every limit of one boot, in seconds. All are required and positive."""

    build_timeout_s: float
    boot_timeout_s: float
    http_timeout_s: float
    stop_timeout_s: float

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{field.name} must be a positive number, got {value!r}")


@dataclass(frozen=True)
class Container:
    id: str
    base_url: str


class ProductHost(Protocol):
    def build(self, root: Path, tag: str, timeout_s: float) -> None: ...

    def start(self, tag: str, port: int, timeout_s: float) -> Container: ...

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

    def __init__(self, docker: str, *, memory: str, cpus: str, runner: Runner) -> None:
        for name, value in (("docker", docker), ("memory", memory), ("cpus", cpus)):
            if not (isinstance(value, str) and value):
                raise ValueError(f"{name} must be a non-empty string")
        self._docker = docker
        self._memory = memory
        self._cpus = cpus
        self._runner = runner

    def _ran(self, argv: Sequence[str], timeout_s: float) -> Ran:
        return self._runner([self._docker, *argv], timeout_s)

    def _ok(self, argv: Sequence[str], timeout_s: float, what: str) -> str:
        ran = self._ran(argv, timeout_s)
        if ran.exit_code != 0:
            why = f"timed out after {timeout_s} s" if ran.timed_out else f"exit {ran.exit_code}"
            raise HostFailed(f"{what} ({why}): {ran.output.strip()[-1000:]}")
        return ran.output

    def build(self, root: Path, tag: str, timeout_s: float) -> None:
        self._ok(["build", "-t", tag, str(root)], timeout_s, "the image did not build")

    def start(self, tag: str, port: int, timeout_s: float) -> Container:
        """Run the image as a container named after its tag.

        The name is known before ``docker run`` answers, so any failure from
        the run on (an exit, a timeout, no id, no published port) removes the
        container by that name before the failure is raised.
        """
        try:
            out = self._ok(
                [
                    "run",
                    "-d",
                    "--name",
                    tag,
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
            host_port = (mapped.strip().splitlines() or [""])[0].rpartition(":")[2]
            if not host_port.isdigit():
                raise HostFailed(f"no published port: docker printed {mapped.strip()!r}")
        except HostFailed:
            self.stop(tag, timeout_s)
            raise
        return Container(container_id, f"http://127.0.0.1:{int(host_port)}")

    def is_running(self, container_id: str, timeout_s: float) -> bool:
        ran = self._ran(["inspect", "-f", "{{.State.Running}}", container_id], timeout_s)
        return ran.exit_code == 0 and ran.output.strip() == "true"

    def logs(self, container_id: str, timeout_s: float) -> str:
        return self._ran(["logs", container_id], timeout_s).output

    def run_in(self, container_id: str, argv: Sequence[str], timeout_s: float) -> Ran:
        return self._ran(["exec", container_id, *argv], timeout_s)

    def stop(self, container_id: str, timeout_s: float) -> Ran:
        return self._ran(["rm", "-f", container_id], timeout_s)


@dataclass
class HostedProduct:
    container: Container
    http_timeout_s: float
    receipt: BootReceipt


def _start_problem(start: Mapping[str, Any]) -> Optional[str]:
    argv, port, health = start.get("argv"), start.get("port"), start.get("health")
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
        return "start.argv is not a non-empty list of strings"
    if not (isinstance(port, int) and not isinstance(port, bool) and port > 0):
        return "start.port is not a positive integer"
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
    container is left running. Any error after the container started (a
    health port that does not answer HTTP, a receipt that cannot be
    written) stops the container first; the error itself is the cause of
    the ``ProductDidNotStart``, or is re-raised when even the ``booted:
    false`` receipt cannot be written.
    """
    root = Path(product_root)
    docker_hash = dockerfile_sha256(root)
    if docker_hash is None:
        raise failed_boot(qa_root, build_id, start, None, "the product has no Dockerfile")
    problem = _start_problem(start)
    if problem is not None:
        raise failed_boot(qa_root, build_id, start, docker_hash, problem)
    port = int(start["port"])

    try:
        host.build(root, f"flow-{build_id}", limits.build_timeout_s)
        container = host.start(f"flow-{build_id}", port, limits.boot_timeout_s)
    except HostFailed as exc:
        raise failed_boot(qa_root, build_id, start, docker_hash, str(exc)) from exc

    try:
        return _serve_until_healthy(
            host,
            container,
            qa_root,
            start,
            build_id,
            docker_hash,
            limits,
            poll_s=poll_s,
            tail_chars=tail_chars,
        )
    except ProductDidNotStart:
        raise  # the container is already stopped and the receipt written
    except BaseException as exc:
        _stop_after_failure(host, container, limits, exc)
        if not isinstance(exc, Exception):
            raise
        reason = f"{type(exc).__name__} after the container started: {exc}"
        try:
            did_not_start = failed_boot(qa_root, build_id, start, docker_hash, reason)
        except Exception as receipt_exc:
            exc.add_note(f"the booted: false receipt could not be written: {receipt_exc!r}")
            raise exc
        raise did_not_start from exc


def _stop_after_failure(
    host: ProductHost, container: Container, limits: HostLimits, exc: BaseException
) -> None:
    """Remove the container after an error; a failed stop is noted on that error."""
    try:
        host.stop(container.id, limits.stop_timeout_s)
    except Exception as stop_exc:
        exc.add_note(f"stopping container {container.id} also failed: {stop_exc!r}")


def _serve_until_healthy(
    host: ProductHost,
    container: Container,
    qa_root: Path,
    start: Mapping[str, Any],
    build_id: str,
    docker_hash: str,
    limits: HostLimits,
    *,
    poll_s: float,
    tail_chars: int,
) -> HostedProduct:
    health = str(start["health"])
    url = container.base_url + health
    deadline = time.monotonic() + limits.boot_timeout_s
    reason = ""
    while True:
        status = _get_status(url, limits.http_timeout_s)
        if status is not None and 200 <= status < 300:
            break
        if not host.is_running(container.id, limits.stop_timeout_s):
            reason = f"the product's container stopped before answering {health}"
            break
        if time.monotonic() >= deadline:
            reason = f"{health} gave no 2xx answer within {limits.boot_timeout_s} s"
            break
        time.sleep(poll_s)
    if reason:
        tail = host.logs(container.id, limits.stop_timeout_s)[-tail_chars:]
        host.stop(container.id, limits.stop_timeout_s)
        raise failed_boot(qa_root, build_id, start, docker_hash, reason, tail)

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


def run_command_probe(host: ProductHost, hosted: HostedProduct, probe: CommandProbe) -> Observation:
    """Make a command probe inside the product's container, exactly as written."""
    ran = host.run_in(hosted.container.id, probe.argv, probe.timeout_s)
    if ran.timed_out:
        return Observation(False, error=f"the command did not finish within {probe.timeout_s} s")
    if ran.exit_code is None:
        return Observation(False, error=f"the command could not be launched: {ran.output}")
    return Observation(True, body=ran.output, exit_code=ran.exit_code)

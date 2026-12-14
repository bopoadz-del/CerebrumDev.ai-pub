"""Step 8's product host: where the Writer's product is built and booted.

The host is a parameter. Code never decides where the product runs: the
caller passes a host, and every time and resource limit is a parameter with
no default.

``DockerHost`` builds the product from its own Dockerfile and runs the
image's own command, so what boots is what the dock certifies
(``start.argv`` equals the Dockerfile's exec-form CMD). ``docker run`` is
given no variable, and the docker client itself runs with
``build_selftest.minimal_env`` plus only its own ``DOCKER_HOST``,
``DOCKER_CONTEXT`` and ``DOCKER_CONFIG`` when they are set
(``DOCKER_CLIENT_ENV``): no key of the Factory process reaches the product.
The published port is bound to 127.0.0.1 only.

Each boot makes one token (``new_boot_token``) and passes it to the start;
the host refuses a token it has seen before, so two starts never share one.
The container is named after the image tag (``flow-<build_id>``) and
labelled ``flow.boot=<token>``. The container id is read from ``docker
run``'s standard output only, and only when that output is one hex id of 12
to 64 characters; what docker prints on standard error (a cgroup or pull
warning) is never read as an id. A start that fails, times out or is
interrupted removes its container: by its id, and, when that removal fails
or there is no id, by the name once ``docker inspect --type container``
shows the container carries this start's token. The host keeps one
record per start under its token until the removal is done or its failure
is returned to be noted, so an interrupt during a removal leaves the record
for the guard to retry. A container of another start (a name already in
use) is never removed; that it was left is a note on the error. ``boot_on_host`` holds one guard from before the start to its
return, so no point between the start returning and the health wait leaves
a container behind.

Every docker result is checked: a command that exits non-zero or times out
is a ``HostFailed`` with its exit or timeout and the tail of its standard
output and standard error (``tail_chars``), never read as an answer. A
command probe's exit is the product's only when docker itself did not fail:
an exit docker reserves for its own failures (125, 126, 127), any other
non-zero exit after which a checked ``docker inspect`` does not show the
container's status as ``running``, or one whose standard error has the
daemon's own error line (``DOCKER_DAEMON_ERROR``), is a probe that did not
run, never an exit code.
Every time limit is a finite number above 0 and every count an integer of 1
or more, refused by name otherwise. ``Ran`` refuses an exit code together
with a timeout: a timeout is a failure everywhere.

A container that could not be removed is never passed over in silence: the
failed ``docker rm -f`` (its exit or timeout and the tail of its output) is
added as a note on the error that is raised and is written into the
``booted: false`` receipt.

``BOOT_RECEIPT.json`` is written in the same form as the plain-process boot
(``probe_run.failed_boot`` and ``qa_receipts.BootReceipt``, one source).
"""

from __future__ import annotations

import math
import os
import re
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
    dockerfile_sha256,
    failed_boot,
    get_status,
    http_probe,
)
from app.factory.flow.qa_brief import CommandProbe, HttpProbe, TestingItem
from app.factory.flow.qa_receipts import BootReceipt, write_boot_receipt


class HostFailed(RuntimeError):
    """The host could not do what was asked; the message is the reason."""


BOOT_LABEL = "flow.boot"
"""The label a start puts on its container, valued with that start's own token."""

BOOT_TOKEN_BYTES = 16
"""Random bytes in one start's token (``secrets.token_hex``: twice as many hex characters)."""

_TOKEN = re.compile(f"[0-9a-f]{{{2 * BOOT_TOKEN_BYTES}}}")

CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}")
"""A container id as docker prints it: 12 (short) to 64 (full) lowercase hex characters."""

DOCKER_EXEC_OWN_EXITS = frozenset({125, 126, 127})
"""``docker exec`` exits Docker keeps for its own failures (docker's documented
exit statuses): 125 the docker command failed, 126 the command could not be
invoked, 127 the command was not found. Never read as the product's exit."""

DOCKER_DAEMON_ERROR = "Error response from daemon:"
"""How the docker client starts the line it prints on standard error when the
daemon refused a request. A ``docker exec`` whose standard error has a line
that starts so failed in docker, not in the product."""

DOCKER_CLIENT_ENV = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
)
"""Variables the docker client reads to find its daemon and its own config,
passed on to it, each only when set in this process, on top of
``build_selftest.minimal_env``; with ``HOME`` moved, the client would
otherwise lose a daemon or context the operator chose, and a TLS
``tcp://`` daemon its certificates. Never passed to the
product: ``docker run`` gets no variable."""


def new_boot_token() -> str:
    """A fresh token for one start: ``BOOT_TOKEN_BYTES`` random bytes in hex."""
    return secrets.token_hex(BOOT_TOKEN_BYTES)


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
    """What one host command did, its standard output and standard error apart.

    ``exit_code`` is ``None`` when it never finished: it timed out
    (``timed_out``) or could not be launched. A timeout with an exit code is
    refused, so a timeout is never read as an exit, ``0`` least of all."""

    exit_code: Optional[int]
    output: str
    timed_out: bool
    errors: str = ""

    def __post_init__(self) -> None:
        if self.exit_code is not None and (
            isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int)
        ):
            raise ValueError(f"exit_code must be an integer or None, got {self.exit_code!r}")
        if not isinstance(self.timed_out, bool):
            raise ValueError(f"timed_out must be a bool, got {self.timed_out!r}")
        if self.timed_out and self.exit_code is not None:
            raise ValueError(
                f"a command that timed out has no exit code, got exit {self.exit_code}"
            )
        for name in ("output", "errors"):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a string, got {getattr(self, name)!r}")

    def failed(self) -> bool:
        """It timed out, never finished, or exited non-zero."""
        return self.timed_out or self.exit_code != 0

    def why(self, timeout_s: float) -> str:
        """How it failed: ``timed out after S s``, ``exit N`` or ``it never ran``."""
        if self.timed_out:
            return f"timed out after {timeout_s} s"
        if self.exit_code is None:
            return "it never ran"
        return f"exit {self.exit_code}"

    def text(self) -> str:
        """All it printed, standard output then standard error, each stripped."""
        return "\n".join(part for part in (self.output.strip(), self.errors.strip()) if part)

    def printed(self, tail_chars: int) -> str:
        """The last ``tail_chars`` characters of ``text()``."""
        return self.text()[-tail_chars:]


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

    def start(
        self, tag: str, port: int, token: str, timeout_s: float, stop_timeout_s: float
    ) -> Container: ...

    def discard(self, tag: str, token: str, timeout_s: float) -> Optional[str]: ...

    def is_running(self, container_id: str, timeout_s: float) -> bool: ...

    def logs(self, container_id: str, timeout_s: float) -> str: ...

    def run_in(self, container_id: str, argv: Sequence[str], timeout_s: float) -> Ran: ...

    def stop(self, container_id: str, timeout_s: float) -> Ran: ...


def local_runner(argv: Sequence[str], timeout_s: float) -> Ran:
    """Run one host command with no shell and the minimal environment, plus
    the docker client's own variables (``DOCKER_CLIENT_ENV``) when they are set.

    Standard output and standard error are kept apart (``Ran.output`` and
    ``Ran.errors``); a program that cannot be launched says so in ``errors``."""
    home = Path(tempfile.gettempdir())
    env = minimal_env(home)
    env.update({name: os.environ[name] for name in DOCKER_CLIENT_ENV if name in os.environ})
    try:
        done = subprocess.run(
            list(argv),
            env=env,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return Ran(None, _text(exc.stdout), True, _text(exc.stderr))
    except OSError as exc:
        return Ran(None, "", False, f"could not start {argv[0]!r}: {exc}")
    return Ran(done.returncode, _text(done.stdout), False, _text(done.stderr))


def _text(data: Optional[bytes]) -> str:
    return (data or b"").decode("utf-8", "replace")


# Every value docker gives ``{{.State.Status}}``.
CONTAINER_STATUSES = frozenset(
    {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
)


@dataclass(frozen=True)
class _Started:
    """What one start made: the tag it ran at and, once ``docker run`` printed
    it, the id. Kept under the start's token, so a second start at the same
    tag never replaces the first one's record."""

    tag: str
    container_id: Optional[str]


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
        # One record per start, by its token, until its container is removed
        # or its removal failed and was returned to be noted.
        self._started: dict[str, _Started] = {}
        self._tokens_seen: set[str] = set()

    def _ran(self, argv: Sequence[str], timeout_s: float) -> Ran:
        _positive_number("timeout_s", timeout_s)
        return self._runner([self._docker, *argv], timeout_s)

    def _checked(self, argv: Sequence[str], timeout_s: float, what: str) -> Ran:
        ran = self._ran(argv, timeout_s)
        if ran.failed():
            printed = ran.printed(self._tail_chars)
            why = ran.why(timeout_s)
            raise HostFailed(f"{what} ({why}): {printed}" if printed else f"{what} ({why})")
        return ran

    def _ok(self, argv: Sequence[str], timeout_s: float, what: str) -> str:
        """Standard output of a command that succeeded; any failure is a ``HostFailed``."""
        return self._checked(argv, timeout_s, what).output

    def build(self, root: Path, tag: str, timeout_s: float) -> None:
        self._ok(["build", "-t", tag, str(root)], timeout_s, "the image did not build")

    def start(
        self, tag: str, port: int, token: str, timeout_s: float, stop_timeout_s: float
    ) -> Container:
        """Run the image as a container named after its tag and labelled with
        this start's token.

        ``token`` is the boot's own (``new_boot_token``); one this host has
        already been given is refused, so two starts never share a token.
        The container id is ``docker run``'s standard output, and only when
        that is one hex id (``CONTAINER_ID``); anything else is a
        ``HostFailed``. Anything raised from the run on (an exit, a timeout,
        no id, no published port, an error of the docker client, an
        interrupt) removes this start's container (``discard``), within
        ``stop_timeout_s``, before it is raised again. A container that is not
        this start's is left. A removal that fails or was not made is a note
        on that error.
        """
        if not isinstance(tag, str) or not tag:
            raise ValueError(f"tag must be a non-empty string, got {tag!r}")
        _port_number("port", port)
        _positive_number("timeout_s", timeout_s)
        _positive_number("stop_timeout_s", stop_timeout_s)
        if not (isinstance(token, str) and _TOKEN.fullmatch(token)):
            raise ValueError(
                f"token must be {2 * BOOT_TOKEN_BYTES} lowercase hex characters, got {token!r}"
            )
        if token in self._tokens_seen:
            raise ValueError("token was already used by an earlier start; each start needs its own")
        self._tokens_seen.add(token)
        self._started[token] = _Started(tag, None)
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
            ).strip()
            if not CONTAINER_ID.fullmatch(out):
                printed = out[-self._tail_chars :]
                raise HostFailed(
                    "the container did not start: docker printed no container id on its"
                    f" standard output (it printed {printed!r})"
                )
            container_id = out
            self._started[token] = _Started(tag, container_id)
            mapped = self._ok(["port", container_id, f"{port}/tcp"], timeout_s, "no published port")
            host_port = _published_port(mapped)
            if host_port is None:
                raise HostFailed(f"no published port: docker printed {mapped.strip()!r}")
        except BaseException as exc:
            trouble = self.discard(tag, token, stop_timeout_s)
            if trouble is not None:
                exc.add_note(trouble)
            raise
        return Container(container_id, f"http://127.0.0.1:{host_port}")

    def discard(self, tag: str, token: str, timeout_s: float) -> Optional[str]:
        """Remove the container the start with ``token`` made at ``tag``.

        ``None`` when it was removed or no start was made with ``token``
        (nothing of its own to remove); otherwise the sentence that says why
        it was not removed. It is removed by its id; when that removal fails,
        or ``docker run`` printed no id, by the name once its label shows
        ``token``. A container of another start is never removed. A
        ``token`` whose start ran at another tag removes nothing and says
        so, and its record is kept for a discard with its own tag.

        The record stays until the removal succeeded or its failure is
        returned to be noted; then the start is forgotten, so a later call
        removes nothing again and adds no second note. An interrupt during
        the removal leaves the record, so the guard around the start
        (``boot_on_host``) retries it once."""
        _positive_number("timeout_s", timeout_s)
        record = self._started.get(token)
        if record is None:
            return None
        if record.tag != tag:
            return (
                f"nothing was removed for tag {tag}: the start with this token ran at tag"
                f" {record.tag}"
            )
        trouble = self._remove_started(record, token, timeout_s)
        del self._started[token]
        return trouble

    def _remove_started(self, record: _Started, token: str, timeout_s: float) -> Optional[str]:
        """Remove one start's container: by its id, else by its owner-checked name."""
        if record.container_id is None:
            return self._remove_own(record.tag, token, timeout_s)
        by_id = remove_container(self, record.container_id, timeout_s, self._tail_chars)
        if by_id is None:
            return None
        by_name = self._remove_own(record.tag, token, timeout_s)
        if by_name is None:
            return None
        return f"{by_id}; {by_name}"

    def _remove_own(self, name: str, token: str, timeout_s: float) -> Optional[str]:
        """Remove the container at ``name`` only if it carries this start's token.

        ``None`` when it was removed; otherwise the sentence that says why it
        was not, or that no container could be found there to remove."""
        label = "{{index .Config.Labels " + f'"{BOOT_LABEL}"' + "}}"
        try:
            owner = self._ok(
                ["inspect", "--type", "container", "-f", label, name],
                timeout_s,
                "docker inspect could not show its owner",
            ).strip()
        except HostFailed as exc:
            return f"container {name} was not removed: {exc}"
        except Exception as exc:
            return f"container {name} was not removed: the docker client raised {exc!r}"
        if owner != token:
            return f"container {name} was not removed: it was not made by this start"
        return remove_container(self, name, timeout_s, self._tail_chars)

    def is_running(self, container_id: str, timeout_s: float) -> bool:
        """``True`` only when a clean ``docker inspect`` shows the status
        ``running``; ``False`` for any other status docker keeps
        (``CONTAINER_STATUSES``: created, restarting, paused, removing,
        exited, dead). dockerd keeps ``State.Running`` true while a container
        is restarting or paused, when ``docker exec`` cannot run in it, so the
        status is read, not ``State.Running``. Any other result (an exit, a
        timeout, an answer that is not a status) is a ``HostFailed``, never
        read as stopped."""
        what = f"the state of container {container_id} could not be read"
        state = self._ok(
            ["inspect", "--type", "container", "-f", "{{.State.Status}}", container_id],
            timeout_s,
            what,
        ).strip()
        if state in CONTAINER_STATUSES:
            return state == "running"
        raise HostFailed(f"{what}: docker printed {state[-self._tail_chars :]!r}")

    def logs(self, container_id: str, timeout_s: float) -> str:
        """The container's log, each stream the product wrote under its own
        label (``[stdout]``, ``[stderr]``); a ``docker logs`` that exits
        non-zero or times out is a ``HostFailed``, never a log tail."""
        ran = self._checked(
            ["logs", container_id],
            timeout_s,
            f"the log of container {container_id} could not be read",
        )
        streams = (("[stdout]", ran.output), ("[stderr]", ran.errors))
        return "\n".join(f"{label}\n{text.rstrip()}" for label, text in streams if text.strip())

    def run_in(self, container_id: str, argv: Sequence[str], timeout_s: float) -> Ran:
        """The command's ``Ran`` as docker reported it; ``run_command_probe``
        decides whether its exit is the product's."""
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
    ``exit N``, ``timed out after S s``, ``it never ran`` or ``the docker
    client raised <error>``, followed by ``: <tail of docker's output>`` when
    docker printed any."""
    _positive_number("timeout_s", timeout_s)
    _positive_count("tail_chars", tail_chars)
    try:
        ran = host.stop(container, timeout_s)
    except Exception as exc:
        return f"removing container {container} failed (the docker client raised {exc!r})"
    if not ran.failed():
        return None
    printed = ran.printed(tail_chars)
    why = ran.why(timeout_s)
    return f"removing container {container} failed ({why})" + (f": {printed}" if printed else "")


def _did_not_start(
    qa_root: Path,
    build_id: str,
    start: Mapping[str, Any],
    docker_hash: str,
    reason: str,
    cause: BaseException,
    host: str,
) -> ProductDidNotStart:
    """The ``booted: false`` receipt and its error for a failure with a cause.

    Every note on the cause (a container that could not be removed) is
    written into the receipt and carried onto the error. When even the
    receipt cannot be written, the cause itself is raised with that noted.
    """
    notes = list(getattr(cause, "__notes__", ()))
    try:
        did_not_start = failed_boot(
            qa_root, build_id, start, docker_hash, reason, "\n".join(notes), host=host
        )
    except Exception as receipt_exc:
        cause.add_note(f"the booted: false receipt could not be written: {receipt_exc!r}")
        raise cause
    for note in notes:
        did_not_start.add_note(note)
    return did_not_start


def _unbook(
    qa_root: Path,
    build_id: str,
    start: Mapping[str, Any],
    docker_hash: str,
    interrupt: BaseException,
    written: bool,
    trouble: Optional[str],
    host: str,
) -> None:
    """Rewrite the receipt as ``booted: false`` after an interrupt that came
    once the ``booted: true`` receipt was (or may have been) written. The
    reason says what happened: whether the write had finished (``written``)
    and whether the guard's discard removed the container (``trouble`` is
    ``None``) or not (its text is already a note on the interrupt, so it is
    in the receipt's output). A rewrite that fails is a note on the
    interrupt."""
    notes = list(getattr(interrupt, "__notes__", ()))
    when = (
        "after the booted receipt was written"
        if written
        else "while the booted receipt was being written"
    )
    removed = (
        "the container was removed" if trouble is None else "the container could not be removed"
    )
    reason = f"{type(interrupt).__name__} {when}; {removed}"
    try:
        failed_boot(qa_root, build_id, start, docker_hash, reason, "\n".join(notes), host=host)
    except Exception as receipt_exc:
        interrupt.add_note(
            f"the booted: true receipt could not be rewritten as booted: false: {receipt_exc!r}"
        )


@dataclass
class HostedProduct:
    container: Container
    http_timeout_s: float
    receipt: BootReceipt

    @property
    def base_url(self) -> str:
        """Where an http probe reaches the product: the container's published port."""
        return self.container.base_url


def host_name(host: ProductHost) -> str:
    """What ``BootReceipt.host`` says booted the product: the host's class name."""
    return type(host).__name__


@dataclass(frozen=True)
class HostBoot:
    """Step 8's host and every limit of its boot, passed from the run to the Tester.

    No field has a default: the caller names the host and each limit."""

    host: ProductHost
    limits: HostLimits
    poll_s: float
    tail_chars: int

    def __post_init__(self) -> None:
        if not isinstance(self.limits, HostLimits):
            raise ValueError(f"limits must be HostLimits, got {self.limits!r}")
        _positive_number("poll_s", self.poll_s)
        _positive_count("tail_chars", self.tail_chars)

    def boot(
        self, product_root: Path, qa_root: Path, start: Mapping[str, Any], build_id: str
    ) -> HostedProduct:
        """``boot_on_host`` with this host and these limits."""
        return boot_on_host(
            self.host,
            product_root,
            qa_root,
            start,
            build_id,
            self.limits,
            poll_s=self.poll_s,
            tail_chars=self.tail_chars,
        )

    def probe(
        self,
        hosted: HostedProduct,
        item: TestingItem,
        earlier: Optional[Mapping[str, Observation]] = None,
    ) -> Observation:
        """One testing item's probe against the hosted product, exactly as written:
        an http probe to the container's published port, a command probe inside
        the container (``run_command_probe``)."""
        if isinstance(item.probe, HttpProbe):
            return http_probe(item.probe, hosted, earlier)
        return run_command_probe(self.host, hosted, item.probe)

    def remove(self, hosted: HostedProduct) -> Optional[str]:
        """Remove the hosted product's container (``remove_container``): ``None``
        when it was removed, otherwise the sentence that says why not."""
        return remove_container(
            self.host, hosted.container.id, self.limits.stop_timeout_s, self.tail_chars
        )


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
    raised again, with no receipt; if it came once the ``booted: true``
    receipt was being written, that receipt is rewritten as ``booted:
    false``, so no receipt says booted for a container that was removed. A
    container that could not be removed is
    a note on the error raised and a line of the receipt. The container is
    removed once on every path; a receipt that cannot be written after the
    removal never brings a second ``docker rm``. The boot makes one token and
    holds one guard from before the start to its return, so an error or an
    interrupt anywhere (inside the start, between the start returning and the
    health wait, during it) removes the container that token made and no
    other.
    """
    _positive_number("poll_s", poll_s)
    _positive_count("tail_chars", tail_chars)
    name = host_name(host)
    root = Path(product_root)
    docker_hash = dockerfile_sha256(root)
    if docker_hash is None:
        raise failed_boot(
            qa_root, build_id, start, None, "the product has no Dockerfile", host=name
        )
    problem = _start_problem(start)
    if problem is not None:
        raise failed_boot(qa_root, build_id, start, docker_hash, problem, host=name)
    port = int(start["port"])
    tag = f"flow-{build_id}"
    token = new_boot_token()
    health = str(start["health"])

    # One guard from before the start to the return: whatever is raised at
    # any point, the container this boot's token made is discarded, once.
    started = False
    booted_receipt = False
    receipt_written = False
    try:
        host.build(root, tag, limits.build_timeout_s)
        container = host.start(tag, port, token, limits.boot_timeout_s, limits.stop_timeout_s)
        started = True
        unhealthy = _wait_for_health(host, container, health, limits, poll_s)
        if unhealthy is None:
            receipt = BootReceipt(
                build_id=build_id,
                booted=True,
                host=name,
                start_argv=list(start["argv"]),
                dockerfile_sha256=docker_hash,
                health=health,
                output_tail=host.logs(container.id, limits.stop_timeout_s)[-tail_chars:],
            )
            # Set before the write: an interrupt during or after it must not
            # leave a booted: true receipt for a container the guard removes.
            booted_receipt = True
            write_boot_receipt(qa_root, receipt)
            receipt_written = True
            return HostedProduct(container, limits.http_timeout_s, receipt)
        try:
            tail = host.logs(container.id, limits.stop_timeout_s)[-tail_chars:]
        except HostFailed as logs_exc:
            tail = str(logs_exc)
    except BaseException as exc:
        trouble = host.discard(tag, token, limits.stop_timeout_s)
        if trouble is not None:
            exc.add_note(trouble)
        if not isinstance(exc, Exception):
            if booted_receipt:
                _unbook(qa_root, build_id, start, docker_hash, exc, receipt_written, trouble, name)
            raise
        if started:
            reason = f"{type(exc).__name__} after the container started: {exc}"
        elif isinstance(exc, HostFailed):
            reason = str(exc)
        else:
            reason = f"{type(exc).__name__} from the host: {exc}"
        raise _did_not_start(qa_root, build_id, start, docker_hash, reason, exc, name) from exc

    # The product did not answer: remove its container once, then write why.
    trouble = host.discard(tag, token, limits.stop_timeout_s)
    output = "\n".join(part for part in (tail, trouble) if part)
    try:
        did_not_start = failed_boot(
            qa_root, build_id, start, docker_hash, unhealthy, output, host=name
        )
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
        status = get_status(url, limits.http_timeout_s)
        if status is not None and 200 <= status < 300:
            return None
        if not host.is_running(container.id, limits.stop_timeout_s):
            return f"the product's container stopped before answering {health}"
        if time.monotonic() >= deadline:
            return f"{health} gave no 2xx answer within {limits.boot_timeout_s} s"
        time.sleep(poll_s)


def run_command_probe(host: ProductHost, hosted: HostedProduct, probe: CommandProbe) -> Observation:
    """Make a command probe inside the product's container, exactly as written.

    The exit is the product's only when docker did not fail. A timeout, a
    command that never ran, a docker client killed by a signal (a negative
    exit), an exit docker keeps for itself
    (``DOCKER_EXEC_OWN_EXITS``), or any other non-zero exit after which a
    checked ``docker inspect`` (within the probe's own ``timeout_s``) does not
    show the container's status as ``running``, is a probe that did not run
    (``Observation.ran`` false, with the reason), never an exit code. A
    non-zero exit whose standard error has a line starting
    ``DOCKER_DAEMON_ERROR`` is one too, whatever the status, since the daemon
    refused the exec. The body is standard output then standard error, as
    the plain-process probe.

    The limit: a docker failure on exec that prints no daemon line (a client
    error such as a connection dropped mid-exec) while the container's status
    is ``running`` cannot be told from the product's own exit, and is read as
    the product's. A product that itself prints a line starting with the
    daemon's prefix on standard error is read as a probe that did not run."""
    container_id = hosted.container.id
    ran = host.run_in(container_id, probe.argv, probe.timeout_s)
    printed = ran.text()
    if ran.timed_out:
        return Observation(False, error=f"the command did not finish within {probe.timeout_s} s")
    if ran.exit_code is None:
        return Observation(False, error=f"the command could not be launched: {printed}")
    if ran.exit_code < 0:
        return Observation(
            False,
            error=(
                f"the docker client was killed by signal {-ran.exit_code}, so the product's"
                f" exit is unknown: {printed}"
            ),
        )
    if ran.exit_code in DOCKER_EXEC_OWN_EXITS:
        return Observation(
            False, error=f"docker could not run the command (exit {ran.exit_code}): {printed}"
        )
    if ran.exit_code != 0:
        try:
            running = host.is_running(container_id, probe.timeout_s)
        except HostFailed as exc:
            return Observation(
                False,
                error=(
                    f"the command exited {ran.exit_code} and the container's state could not"
                    f" be read, so the exit is not taken as the product's: {exc}"
                    f" (docker printed: {printed})"
                ),
            )
        if not running:
            return Observation(
                False,
                error=(
                    f"the command exited {ran.exit_code} but container {container_id} is not"
                    f" running, so the exit is docker's, not the product's: {printed}"
                ),
            )
        if _daemon_refused(ran.errors):
            return Observation(
                False,
                error=(
                    f"the command exited {ran.exit_code} and docker printed the daemon's own"
                    f" error, so the exit is docker's, not the product's: {printed}"
                ),
            )
    return Observation(True, body=ran.output + ran.errors, exit_code=ran.exit_code)


def _daemon_refused(errors: str) -> bool:
    """A line of standard error starts, at its first character, with
    ``DOCKER_DAEMON_ERROR``: the docker client prints it at column 0, so an
    indented line is text the product printed, not the daemon's."""
    return any(line.startswith(DOCKER_DAEMON_ERROR) for line in errors.splitlines())

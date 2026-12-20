"""Step 8's Tester, as code: boot the Writer's product, run typed probes,
state what was observed.

The product and every command probe run with ``build_selftest.minimal_env``:
no variable of the Factory process reaches them except what a process needs
to start, so code the Writer wrote never sees the Factory's keys.

The Tester does not read the Writer's code and does not judge: it starts the
product with the argv the Writer declared, makes each probe exactly as
written, and reports facts. A probe that cannot run is never a pass.

An item is NQA's ``qa_brief.TestingItem`` (step 6 owns the form and its
checks: an id, a typed probe, at least one expectation that fits the probe):

* ``item.probe``: an ``HttpProbe`` (method, path, a body or an upload, carry) or a
  ``CommandProbe`` (argv, timeout_s);
* ``item.expect``: ``status``, ``body_contains``, ``json_path_equals``
  (``path`` of keys or indexes, ``value``) and ``exit_code``; an expectation
  that is ``None`` is not stated and is skipped.
"""

from __future__ import annotations

import hashlib
import http.cookies
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Protocol, Tuple

from app.factory.flow.build_selftest import minimal_env, packages_dir
from app.factory.flow.codewhale_worker import WORKER_CLI_HOME_DIR
from app.factory.flow.qa_brief import CommandProbe, HttpProbe, JsonPathEquals, TestingItem, Upload
from app.factory.flow.qa_receipts import PLAIN_PROCESS, BootReceipt, write_boot_receipt


class CarryUnresolved(LookupError):
    """A value a probe declares it carries is not in the earlier reply it names."""


class ProductDidNotStart(RuntimeError):
    """The declared start command did not bring the product up."""


@dataclass
class RunningProduct:
    process: "subprocess.Popen[bytes]"
    base_url: str
    product_root: Path
    http_timeout_s: float
    log_path: Path
    receipt: BootReceipt
    settings: Mapping[str, str] = field(default_factory=dict)


@dataclass
class Observation:
    ran: bool
    status: Optional[int] = None
    body: str = ""
    exit_code: Optional[int] = None
    error: str = ""
    headers: Dict[str, List[str]] = field(default_factory=dict)


def dockerfile_sha256(product_root: Path) -> Optional[str]:
    path = Path(product_root) / "Dockerfile"
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tail(path: Path, chars: int) -> str:
    return path.read_text(encoding="utf-8", errors="replace")[-chars:]


def get_status(url: str, timeout_s: float) -> Optional[int]:
    """The HTTP status of a GET of ``url``, error statuses included; ``None``
    when no HTTP answer came (refused, timed out, not HTTP)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, OSError):
        return None


def port_answers(port: int, timeout_s: float = 1.0) -> bool:
    """Whether something on this machine already accepts connections on
    ``port``: another process holds it, so the product cannot."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout_s)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def free_port() -> int:
    """A port nothing holds now, picked by the operating system."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def argv_on_port(argv: List[str], declared: int, port: int) -> Optional[List[str]]:
    """``argv`` with the declared port number replaced by ``port`` wherever it
    stands as a whole number in a word; ``None`` when no word carries it, so
    the start command cannot be moved to another port."""
    whole = re.compile(rf"(?<!\d){declared}(?!\d)")
    moved = [whole.sub(str(port), word) for word in argv]
    return moved if moved != list(argv) else None


def failed_boot(
    qa_root: Path,
    build_id: str,
    start: Mapping[str, Any],
    docker_hash: Optional[str],
    reason: str,
    tail: str = "",
    *,
    host: str,
) -> ProductDidNotStart:
    """Write the ``booted: false`` receipt and return the error to raise.
    ``host`` names what was to boot the product (``BootReceipt.host``)."""
    argv = start.get("argv")
    write_boot_receipt(
        qa_root,
        BootReceipt(
            build_id=build_id,
            booted=False,
            host=host,
            start_argv=[str(a) for a in argv] if isinstance(argv, list) else [],
            dockerfile_sha256=docker_hash,
            health=str(start.get("health") or ""),
            output_tail=(tail + "\n" + reason).strip(),
        ),
    )
    return ProductDidNotStart(reason)


#: Folders under a product root a Tester round does not copy: the coder CLI's
#: own home and state, VCS internals, bytecode and tool caches. They are the
#: coder's, not what the product boots from, and its home can hold a socket or
#: a pipe that no copy takes. A test holds this set equal to
#: ``grader.WORKSPACE_DIRS`` less the folders a product boots from.
ROUND_SKIP_DIRS = frozenset({
    WORKER_CLI_HOME_DIR, ".codewhale", ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})


def _root_forms(product_root: Path) -> List[str]:
    """The product root as it may be written in a value: as given and resolved,
    longest first so the longer form is replaced before a shorter one."""
    given = str(Path(product_root))
    resolved = str(Path(product_root).resolve())
    return sorted({given, resolved}, key=len, reverse=True)


def repoint_setting(product_root: Path, ground: Path, value: str, holder: Optional[Path] = None) -> str:
    """``value`` as the product run from ``ground`` must see it. Only where a
    path lands is read, never the setting's name or wording.

    - Every place the product root's path stands in the value, followed by a
      separator or the end of the value (a path, a ``sqlite:///`` address, a
      ``key=path`` pair), becomes the same place inside ``ground``.
    - An absolute path outside the root that does not exist when the round
      starts would be made by the product in round 1 and found again in round
      2: it becomes the same path under ``holder``'s ``outside`` folder (made
      as deep as the original's deepest existing folder), which goes with the
      round. An outside path that exists is left as it is, and so is one
      with no existing folder below the filesystem root (a URL prefix such
      as a route is no place the product stores data).
    - A relative path already resolves against the working folder, which is
      ``ground``; any other value is left as it is."""
    moved = value
    for form in _root_forms(product_root):
        moved = re.sub(re.escape(form) + r"(?=[/\\\\]|$)", lambda _m: str(ground), moved)
    if moved != value or holder is None:
        return moved
    path = Path(value)
    if not path.is_absolute() or path.exists():
        return value
    existing = next(parent for parent in path.parents if parent.exists())
    if existing == Path(path.anchor):
        # Nothing of it exists below the filesystem root: no path the product
        # could make there (a URL prefix, a route), so it is no stored data.
        return value
    relocated = Path(holder) / "outside" / path.relative_to(path.anchor)
    (Path(holder) / "outside" / existing.relative_to(existing.anchor)).mkdir(parents=True, exist_ok=True)
    return str(relocated) + (os.sep if value.endswith(("/", os.sep)) else "")


def _round_ignore(folder: str, names: List[str]) -> List[str]:
    """For ``copytree``: the coder's folders (``ROUND_SKIP_DIRS``) and every
    entry that is not a regular file, a folder or a link (a socket, a pipe, a
    device), which no copy can take."""
    skipped = []
    for name in names:
        mode = os.lstat(os.path.join(folder, name)).st_mode
        if name in ROUND_SKIP_DIRS or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            skipped.append(name)
    return skipped


def _retarget_links(root: Path, ground: Path) -> None:
    """A link copied as it was still points where it pointed. One whose target
    lands inside the product root would write through to the root, so it is
    pointed at the same place inside ``ground``; a link that is relative or
    lands outside the root is kept as it is."""
    for folder, dirs, files in os.walk(ground):
        for name in [*dirs, *files]:
            link = Path(folder) / name
            if not link.is_symlink():
                continue
            target = Path(os.readlink(link))
            if not target.is_absolute():
                continue
            try:
                inside = target.resolve().relative_to(root)
            except ValueError:
                continue
            link.unlink()
            link.symlink_to(ground / inside, target_is_directory=(ground / inside).is_dir())


@contextmanager
def round_ground(
    product_root: Path, settings: Optional[Mapping[str, str]]
) -> Iterator[Tuple[Path, Dict[str, str]]]:
    """A fresh copy of the product root, outside it, for one Tester round, and
    the start settings re-pointed for that copy (``repoint_setting``).

    The product runs and the command probes run in the copy, so what the
    product writes while the Tester runs it (stored data, uploads, a database)
    never reaches the next round, the Grader's evidence or the package; the
    copy is removed when the round ends, however it ends, and the product root
    is left as it was found. The copy leaves out the coder's own folders
    (``ROUND_SKIP_DIRS``) and what is not a file, folder or link; a link into
    the root points into the copy. The packages the Factory installed beside
    the root (``build_selftest.packages_dir``) are copied beside the copy, so the
    product imports them as it does from the root and its imports never write
    into the original; the copy goes with the round."""
    root = Path(product_root).resolve()
    holder = Path(tempfile.mkdtemp(prefix="tester_round_"))
    try:
        ground = holder / root.name
        shutil.copytree(root, ground, symlinks=True, ignore=_round_ignore)
        _retarget_links(root, ground)
        if packages_dir(root).is_dir():
            shutil.copytree(packages_dir(root), packages_dir(ground), symlinks=True)
        yield ground, {name: repoint_setting(root, ground, value, holder) for name, value in (settings or {}).items()}
    finally:
        shutil.rmtree(holder)


def start_env(root: Path, settings: Optional[Mapping[str, str]]) -> Dict[str, str]:
    """``minimal_env`` plus the QA brief's start settings, and nothing else."""
    return {**minimal_env(Path(root)), **dict(settings or {})}


def start_product(
    product_root: Path,
    qa_root: Path,
    start: Mapping[str, Any],
    build_id: str,
    *,
    boot_timeout_s: float,
    http_timeout_s: float,
    poll_s: float = 0.1,
    tail_chars: int = 2000,
    settings: Optional[Mapping[str, str]] = None,
) -> RunningProduct:
    """Start the product with ``start['argv']`` and wait for its health path.

    The product's environment is ``minimal_env`` plus ``settings``: the deploy
    settings of the sealed QA brief (``qa_brief.load_start_settings``), the
    only variables the Tester adds. The command probes run with the same.

    ``BOOT_RECEIPT.json`` is written whether it booted or not. When it did
    not, :class:`ProductDidNotStart` follows, with the reason.
    """
    root = Path(product_root)
    argv = start.get("argv")
    port = start.get("port")
    health = start.get("health")

    docker_hash = dockerfile_sha256(root)

    if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
        raise failed_boot(
            qa_root,
            build_id,
            start,
            docker_hash,
            "start.argv is not a non-empty list of strings",
            host=PLAIN_PROCESS,
        )
    if not (isinstance(port, int) and not isinstance(port, bool) and port > 0):
        raise failed_boot(
            qa_root,
            build_id,
            start,
            docker_hash,
            "start.port is not a positive integer",
            host=PLAIN_PROCESS,
        )
    if not (isinstance(health, str) and health.startswith("/")):
        raise failed_boot(
            qa_root,
            build_id,
            start,
            docker_hash,
            "start.health is not a path starting with /",
            host=PLAIN_PROCESS,
        )

    # Another process on this machine may hold the declared port (the Factory's
    # own server does, where the two share a port number). Its answers are not
    # the product's: the product is started on a free port instead.
    if port_answers(port):
        free = free_port()
        moved = argv_on_port(argv, port, free)
        if moved is None:
            raise failed_boot(
                qa_root,
                build_id,
                start,
                docker_hash,
                f"port {port} is held by another process on this machine and start.argv does not carry "
                "the port, so the product cannot be started on a free one",
                host=PLAIN_PROCESS,
            )
        argv, port = moved, free

    log = tempfile.NamedTemporaryFile(prefix="boot_", suffix=".log", delete=False)
    log.close()
    log_path = Path(log.name)
    try:
        with open(log_path, "wb") as sink:
            process = subprocess.Popen(
                argv, cwd=root, env=start_env(root, settings), stdout=sink, stderr=subprocess.STDOUT
            )
    except OSError as exc:
        raise failed_boot(
            qa_root,
            build_id,
            start,
            docker_hash,
            f"start.argv could not be launched: {exc}",
            host=PLAIN_PROCESS,
        ) from exc

    url = f"http://127.0.0.1:{port}{health}"
    deadline = time.monotonic() + boot_timeout_s
    while True:
        status = get_status(url, http_timeout_s)
        # an answer counts only while the product's own process is running
        if status is not None and 200 <= status < 300 and process.poll() is None:
            break
        if process.poll() is not None:
            tail = _tail(log_path, tail_chars)
            raise failed_boot(
                qa_root,
                build_id,
                start,
                docker_hash,
                f"the product exited with code {process.returncode} before answering {health}",
                tail,
                host=PLAIN_PROCESS,
            )
        if time.monotonic() >= deadline:
            process.kill()
            process.wait()
            raise failed_boot(
                qa_root,
                build_id,
                start,
                docker_hash,
                f"{health} gave no 2xx answer within {boot_timeout_s} s",
                _tail(log_path, tail_chars),
                host=PLAIN_PROCESS,
            )
        time.sleep(poll_s)

    receipt = BootReceipt(
        build_id=build_id,
        booted=True,
        host=PLAIN_PROCESS,
        start_argv=list(argv),
        dockerfile_sha256=dockerfile_sha256(root),
        health=health,
        output_tail=_tail(log_path, tail_chars),
    )
    write_boot_receipt(qa_root, receipt)
    return RunningProduct(
        process, f"http://127.0.0.1:{port}", root, http_timeout_s, log_path, receipt, dict(settings or {})
    )


def stop_product(running: RunningProduct) -> None:
    if running.process.poll() is None:
        running.process.terminate()
        try:
            running.process.wait(timeout=running.http_timeout_s)
        except subprocess.TimeoutExpired:
            running.process.kill()
            running.process.wait()
    running.log_path.unlink(missing_ok=True)


def carried_headers(probe: HttpProbe, earlier: Mapping[str, Observation]) -> Dict[str, str]:
    """The request headers ``probe`` declares it carries from earlier replies, and
    nothing else. A value that is not there raises ``CarryUnresolved``."""
    headers: Dict[str, str] = {}
    cookies: List[str] = []
    for carry in probe.carry:
        source = earlier.get(carry.from_probe)
        if source is None or not source.ran:
            raise CarryUnresolved(f"the reply of {carry.from_probe} is not there to carry from")
        value: Any = None
        if carry.reply_header is not None:
            values = source.headers.get(carry.reply_header.lower(), [])
            if carry.into == "cookie" and carry.reply_header.lower() == "set-cookie":
                value = _set_cookie_value(values, carry.name)
            elif values:
                value = ", ".join(values)
        else:
            try:
                value = _json_path(json.loads(source.body), list(carry.reply_json_path or []))
            except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                value = None
        if value is None:
            where = carry.reply_header or carry.reply_json_path
            if carry.into == "cookie" and (carry.reply_header or "").lower() == "set-cookie":
                where = f"cookie {carry.name} in its Set-Cookie headers"
            raise CarryUnresolved(f"the reply of {carry.from_probe} has no {where}")
        text = f"{carry.prefix}{value}"
        if carry.into == "cookie":
            cookies.append(f"{carry.name}={text}")
        else:
            headers[carry.name] = text
    if cookies:
        headers["Cookie"] = "; ".join(cookies)
    return headers


def _set_cookie_value(set_cookies: List[str], name: str) -> Optional[str]:
    """The value of the cookie ``name`` among a reply's ``Set-Cookie`` header values,
    read with the standard library's cookie parser (RFC 6265 name and value, never the
    attributes), sent back as the reply wrote it, or ``None`` when no value sets it. A
    later value for the same name replaces an earlier one, as RFC 6265 says."""
    found: Optional[str] = None
    for line in set_cookies:
        jar: http.cookies.SimpleCookie = http.cookies.SimpleCookie()
        jar.load(line)
        if name in jar:
            found = jar[name].coded_value
    return found


def _reply_headers(message: Any) -> Dict[str, List[str]]:
    """Every value of every reply header, by lower-cased name: a repeated header such as
    ``Set-Cookie`` keeps all its values, in the order the reply sent them."""
    return {name.lower(): list(message.get_all(name)) for name in message.keys()}


def multipart(upload: Upload) -> tuple[str, bytes]:
    """The request's Content-Type and body for ``upload``: one multipart/form-data part
    (RFC 7578) with its Content-Disposition (name and filename) and Content-Type, lines
    ended with CRLF. The boundary is the sha256 of the content, which the content
    cannot hold, and the same upload is sent the same way on every replay."""
    content = upload.content.encode("utf-8")
    boundary = hashlib.sha256(content).hexdigest()
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{upload.field_name}"; filename="{upload.file_name}"\r\n'
        f"Content-Type: {upload.content_type}\r\n"
        "\r\n"
    )
    tail = f"\r\n--{boundary}--\r\n"
    return f"multipart/form-data; boundary={boundary}", head.encode("utf-8") + content + tail.encode("ascii")


class Reachable(Protocol):
    """What an http probe needs of a booted product: where it answers and how long to wait."""

    base_url: str
    http_timeout_s: float


def http_probe(
    probe: HttpProbe,
    running: Reachable,
    earlier: Optional[Mapping[str, Observation]] = None,
) -> Observation:
    try:
        headers = carried_headers(probe, earlier or {})
    except CarryUnresolved as exc:
        return Observation(False, error=f"the probe's carry could not be resolved: {exc}")
    body = probe.body
    data: Optional[bytes] = None
    if probe.upload is not None:
        content_type, data = multipart(probe.upload)
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(data))
    elif body is not None:
        if isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        running.base_url + probe.path,
        data=data,
        method=probe.method,
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=running.http_timeout_s) as response:
            return Observation(
                True,
                status=int(response.status),
                body=response.read().decode("utf-8", "replace"),
                headers=_reply_headers(response.headers),
            )
    except urllib.error.HTTPError as exc:
        return Observation(
            True,
            status=int(exc.code),
            body=exc.read().decode("utf-8", "replace"),
            headers=_reply_headers(exc.headers),
        )
    except (urllib.error.URLError, OSError) as exc:
        return Observation(False, error=f"the request could not be made: {exc}")


def _command(probe: CommandProbe, running: RunningProduct) -> Observation:
    timeout_s = probe.timeout_s
    try:
        done = subprocess.run(
            probe.argv,
            cwd=running.product_root,
            env=start_env(running.product_root, running.settings),
            capture_output=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return Observation(False, error=f"the command did not finish within {timeout_s} s")
    except OSError as exc:
        return Observation(False, error=f"the command could not be launched: {exc}")
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    return Observation(True, body=text, exit_code=done.returncode)


def run_probe(
    item: TestingItem,
    running: RunningProduct,
    earlier: Optional[Mapping[str, Observation]] = None,
) -> Observation:
    """Make the probe of one testing item against the running product, exactly as written.

    ``earlier`` holds the observations of the probes already made, by item id; an http
    probe takes from them only what its ``carry`` declares."""
    if isinstance(item.probe, HttpProbe):
        return http_probe(item.probe, running, earlier)
    return _command(item.probe, running)


def _json_path(document: Any, path: List[Any]) -> Any:
    node = document
    for part in path:
        node = node[part]
    return node


def check_expectations(item: TestingItem, observation: Observation) -> List[str]:
    """The expectations of ``item`` that ``observation`` does not meet.

    Empty means every stated expectation was met. A probe that did not run is
    never met.
    """
    if not observation.ran:
        return [f"the probe did not run: {observation.error}"]
    stated = item.expect.model_dump(mode="json", exclude_none=True)
    unmet: List[str] = []
    for key, want in stated.items():
        if key == "status" and observation.status != want:
            unmet.append(f"status was {observation.status}, expected {want}")
        elif key == "exit_code" and observation.exit_code != want:
            unmet.append(f"exit code was {observation.exit_code}, expected {want}")
        elif key == "body_contains" and str(want) not in observation.body:
            unmet.append(f"the output does not contain {want!r}")
        elif key == "json_path_equals" and item.expect.json_path_equals is not None:
            # The typed object, not the dump: exclude_none would drop a stated ``value: null``.
            unmet.extend(_json_unmet(item.expect.json_path_equals, observation.body))
    return unmet


def _json_unmet(wanted: JsonPathEquals, body: str) -> List[str]:
    try:
        document = json.loads(body)
    except json.JSONDecodeError:
        return ["the body is not JSON"]
    try:
        found = _json_path(document, wanted.path)
    except (KeyError, IndexError, TypeError):
        return [f"{wanted.path} is not in the body"]
    if found != wanted.value:
        return [f"{wanted.path} was {found!r}, expected {wanted.value!r}"]
    return []

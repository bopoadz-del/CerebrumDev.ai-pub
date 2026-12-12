"""Step 8's Tester, as code: boot the Writer's product, run typed probes,
state what was observed.

The Tester does not read the Writer's code and does not judge: it starts the
product with the argv the Writer declared, makes each probe exactly as
written, and reports facts. A probe that cannot run is never a pass.

Probe forms (from the QA brief; an unknown kind or expectation is an unmet
expectation, never skipped):

An item is the QA brief's testing item: ``{"id", "probe": {...}, "expect": {...}}``.

* ``probe``: ``{"kind": "http", "method", "path", "body"?}`` or
  ``{"kind": "command", "argv", "timeout_s"}``
* ``expect`` (a key whose value is ``None`` is not stated and is skipped):
  ``status``, ``body_contains``, ``json_path_equals`` (``{"path": [key or
  index, ...], "value": ...}``) for ``http``; ``exit_code`` for ``command``.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from app.factory.flow.qa_receipts import BootReceipt, write_boot_receipt

#: Which expectations make sense for which probe kind: the form itself.
EXPECTATIONS = {
    "http": ("status", "body_contains", "json_path_equals"),
    "command": ("exit_code",),
}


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


@dataclass
class Observation:
    ran: bool
    status: Optional[int] = None
    body: str = ""
    exit_code: Optional[int] = None
    error: str = ""


def dockerfile_sha256(product_root: Path) -> Optional[str]:
    path = Path(product_root) / "Dockerfile"
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tail(path: Path, chars: int) -> str:
    return path.read_text(encoding="utf-8", errors="replace")[-chars:]


def _get_status(url: str, timeout_s: float) -> Optional[int]:
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, OSError):
        return None


def failed_boot(
    qa_root: Path,
    build_id: str,
    start: Mapping[str, Any],
    docker_hash: Optional[str],
    reason: str,
    tail: str = "",
) -> ProductDidNotStart:
    """Write the ``booted: false`` receipt and return the error to raise."""
    argv = start.get("argv")
    write_boot_receipt(
        qa_root,
        BootReceipt(
            build_id=build_id,
            booted=False,
            start_argv=[str(a) for a in argv] if isinstance(argv, list) else [],
            dockerfile_sha256=docker_hash,
            health=str(start.get("health") or ""),
            output_tail=(tail + "\n" + reason).strip(),
        ),
    )
    return ProductDidNotStart(reason)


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
) -> RunningProduct:
    """Start the product with ``start['argv']`` and wait for its health path.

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
            qa_root, build_id, start, docker_hash, "start.argv is not a non-empty list of strings"
        )
    if not (isinstance(port, int) and not isinstance(port, bool) and port > 0):
        raise failed_boot(
            qa_root, build_id, start, docker_hash, "start.port is not a positive integer"
        )
    if not (isinstance(health, str) and health.startswith("/")):
        raise failed_boot(
            qa_root, build_id, start, docker_hash, "start.health is not a path starting with /"
        )

    log = tempfile.NamedTemporaryFile(prefix="boot_", suffix=".log", delete=False)
    log.close()
    log_path = Path(log.name)
    try:
        with open(log_path, "wb") as sink:
            process = subprocess.Popen(argv, cwd=root, stdout=sink, stderr=subprocess.STDOUT)
    except OSError as exc:
        raise failed_boot(
            qa_root, build_id, start, docker_hash, f"start.argv could not be launched: {exc}"
        ) from exc

    url = f"http://127.0.0.1:{port}{health}"
    deadline = time.monotonic() + boot_timeout_s
    while True:
        status = _get_status(url, http_timeout_s)
        if status is not None and 200 <= status < 300:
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
            )
        time.sleep(poll_s)

    receipt = BootReceipt(
        build_id=build_id,
        booted=True,
        start_argv=list(argv),
        dockerfile_sha256=dockerfile_sha256(root),
        health=health,
        output_tail=_tail(log_path, tail_chars),
    )
    write_boot_receipt(qa_root, receipt)
    return RunningProduct(
        process, f"http://127.0.0.1:{port}", root, http_timeout_s, log_path, receipt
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


def _probe_of(item: Mapping[str, Any]) -> Mapping[str, Any]:
    probe = item.get("probe")
    return probe if isinstance(probe, Mapping) else {}


def _http(probe: Mapping[str, Any], running: RunningProduct) -> Observation:
    body = probe.get("body")
    data: Optional[bytes] = None
    headers: Dict[str, str] = {}
    if body is not None:
        if isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        running.base_url + str(probe.get("path", "")),
        data=data,
        method=str(probe.get("method", "GET")).upper(),
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=running.http_timeout_s) as response:
            return Observation(
                True, status=int(response.status), body=response.read().decode("utf-8", "replace")
            )
    except urllib.error.HTTPError as exc:
        return Observation(True, status=int(exc.code), body=exc.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError) as exc:
        return Observation(False, error=f"the request could not be made: {exc}")


def _command(probe: Mapping[str, Any], running: RunningProduct) -> Observation:
    argv = probe.get("argv")
    timeout_s = probe.get("timeout_s")
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
        return Observation(False, error="command probe has no argv list of strings")
    if not (
        isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool) and timeout_s > 0
    ):
        return Observation(False, error="command probe has no positive timeout_s")
    try:
        done = subprocess.run(
            argv, cwd=running.product_root, capture_output=True, timeout=timeout_s
        )
    except subprocess.TimeoutExpired:
        return Observation(False, error=f"the command did not finish within {timeout_s} s")
    except OSError as exc:
        return Observation(False, error=f"the command could not be launched: {exc}")
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    return Observation(True, body=text, exit_code=done.returncode)


def run_probe(item: Mapping[str, Any], running: RunningProduct) -> Observation:
    """Make the probe of one testing item against the running product, exactly as written."""
    probe = _probe_of(item)
    kind = probe.get("kind")
    if kind == "http":
        return _http(probe, running)
    if kind == "command":
        return _command(probe, running)
    return Observation(False, error=f"unknown probe kind {kind!r}")


def _json_path(document: Any, path: List[Any]) -> Any:
    node = document
    for part in path:
        node = node[part]
    return node


def check_expectations(item: Mapping[str, Any], observation: Observation) -> List[str]:
    """The expectations of ``item`` that ``observation`` does not meet.

    Empty means every expectation was met. A probe that did not run, or that
    states no expectation, is never met.
    """
    if not observation.ran:
        return [f"the probe did not run: {observation.error}"]
    kind = _probe_of(item).get("kind")
    expect = item.get("expect")
    stated = (
        {k: v for k, v in expect.items() if v is not None} if isinstance(expect, Mapping) else {}
    )
    if not stated:
        return ["the probe states no expectation"]
    allowed = EXPECTATIONS.get(str(kind), ())
    unmet: List[str] = []
    for key, want in stated.items():
        if key not in allowed:
            unmet.append(f"expectation {key!r} does not apply to a {kind!r} probe")
        elif key == "status" and observation.status != want:
            unmet.append(f"status was {observation.status}, expected {want}")
        elif key == "exit_code" and observation.exit_code != want:
            unmet.append(f"exit code was {observation.exit_code}, expected {want}")
        elif key == "body_contains" and str(want) not in observation.body:
            unmet.append(f"the output does not contain {want!r}")
        elif key == "json_path_equals":
            unmet.extend(_json_unmet(want, observation.body))
    return unmet


def _json_unmet(wanted: Any, body: str) -> List[str]:
    if not (
        isinstance(wanted, Mapping)
        and isinstance(wanted.get("path"), list)
        and wanted["path"]
        and "value" in wanted
    ):
        return ["json_path_equals is not {path: [keys or indexes], value}"]
    try:
        document = json.loads(body)
    except json.JSONDecodeError:
        return ["the body is not JSON"]
    path = wanted["path"]
    try:
        found = _json_path(document, path)
    except (KeyError, IndexError, TypeError):
        return [f"{path} is not in the body"]
    if found != wanted["value"]:
        return [f"{path} was {found!r}, expected {wanted['value']!r}"]
    return []

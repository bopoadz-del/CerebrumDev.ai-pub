"""The one way the Factory runs code that a customer's build wrote.

The product's tests, its model file and the product itself are written by a coding agent on
a customer's words, so they are run as a stranger's code: with an environment of their own
(never the server's), inside the same filesystem ruleset as the coding agent
(``agent_confine``), with a temporary folder of their own, and with limits on what they
write, how many processes they start and how long they take. When a run ends, however it
ends, nothing it started is left running.

A run is found again by a mark it cannot take off. ``RLIMIT_RSS`` has no effect on Linux;
its hard value can be lowered by a process but never raised, and every process it starts
inherits it, a detached one too. The value names the server and the run.

Not covered here: the network, and signals to other processes of the same user (the
server's own exit signals are refused while a run is live, ``agent_process.track_agent``).
"""

from __future__ import annotations

import errno
import itertools
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence

from app.factory.flow.agent_confine import confinement_popen_kwargs
from app.factory.flow.agent_process import agent_popen_kwargs, kill_agent_tree, track_agent

#: What one run may add to the folders it can write in.
DISK_LIMIT_BYTES = 4 * 1024**3
#: How much of what a run printed is read back.
OUTPUT_LIMIT_BYTES = 16 * 1024**2
_DISK_LOOK_S = 5.0
_POLL_S = 0.05
_TEMP_NAMES = ("TMPDIR", "TEMP", "TMP")

_MARK = 1 << 52
_RUNS_PER_SERVER = 1 << 20
_counter = itertools.count(1)
_live: set[int] = set()
_live_lock = threading.Lock()


@dataclass(frozen=True)
class Finished:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def out(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def err(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


def _confines() -> bool:
    """The server runs on Linux, where a run without the ruleset is refused. A developer's
    Windows or macOS machine has no such ruleset and holds nobody's data."""
    return sys.platform.startswith("linux")


def _new_mark() -> int:
    mark = _MARK + os.getpid() * _RUNS_PER_SERVER + next(_counter) % _RUNS_PER_SERVER
    with _live_lock:
        _live.add(mark)
    return mark


def _mark_of(pid: str) -> Optional[int]:
    """The hard RSS limit of a process, or None when it has none or is gone."""
    try:
        with open(f"/proc/{pid}/limits", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("Max resident set"):
                    hard = line.split()[4]
                    return int(hard) if hard.isdigit() else None
    except OSError:
        pass
    return None


def _confined(pid: str) -> bool:
    """Every confined process has given up new privileges, and cannot take that back."""
    try:
        with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as handle:
            return any(line.split() == ["NoNewPrivs:", "1"] for line in handle)
    except OSError:
        return False


def _nobodys(mark: int) -> bool:
    """A mark no live run carries: a process that lowered its own to hide."""
    owner = (mark - _MARK) // _RUNS_PER_SERVER
    if mark < _MARK or owner == os.getpid():
        with _live_lock:
            return mark not in _live
    return not os.path.isdir(f"/proc/{owner}")


def _marked(mark: int) -> list[int]:
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit() and int(name) != os.getpid():
            has = _mark_of(name)
            if has is not None and (has == mark or (_nobodys(has) and _confined(name))) and not _is_dead(name):
                found.append(int(name))
    return found


def _is_dead(pid: str) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as handle:
            return handle.read().rpartition(")")[2].split()[0] in ("Z", "X")
    except (OSError, IndexError):
        return True


def end_product(proc: Any, mark: Optional[int]) -> None:
    """End a run: its process, and everything it started, detached or not."""
    if getattr(proc, "returncode", None) is None and proc.poll() is None:
        try:
            kill_agent_tree(proc)
        except OSError:
            pass
    if mark is not None:
        try:
            # A process being started while the list is read shows up in the next one.
            for _ in range(200):
                left = _marked(mark)
                if not left:
                    break
                for pid in left:
                    try:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, os.WNOHANG)
                    except OSError:
                        pass
                time.sleep(0.01)
        finally:
            with _live_lock:
                _live.discard(mark)
    proc.wait()


def _size_of(folders: Iterable[Path]) -> int:
    total = 0
    for folder in folders:
        for where, _dirs, names in os.walk(folder):
            for name in names:
                try:
                    total += os.lstat(os.path.join(where, name)).st_blocks * 512
                except (OSError, AttributeError):
                    pass
    return total


class DiskWatch:
    """Whether the folders grew by more than a run may write. A walk over a slow disk is
    made less often, so that watching never costs a run more than a tenth of its time."""

    def __init__(self, folders: Iterable[Path | str], limit: Optional[int] = None) -> None:
        self.folders = [Path(folder) for folder in folders]
        self.limit = DISK_LIMIT_BYTES if limit is None else limit
        self.start = _size_of(self.folders)
        self._next = time.monotonic() + _DISK_LOOK_S

    def over(self) -> bool:
        now = time.monotonic()
        if now < self._next:
            return False
        grown = _size_of(self.folders) - self.start
        took = time.monotonic() - now
        self._next = time.monotonic() + max(_DISK_LOOK_S, 10 * took)
        return grown > self.limit

    def said(self) -> str:
        return f"stopped by the Factory: it wrote more than {self.limit // 1024**2} MB"


def start_product(
    argv: Sequence[str],
    *,
    root: Path | str,
    env: Mapping[str, str],
    scratch: Path | str,
    cwd: Optional[Path | str] = None,
    beside: Iterable[Path | str] = (),
    reads: Iterable[Path | str] = (),
    **popen: Any,
) -> tuple[Any, Optional[int]]:
    """Start a run and answer with its process and its mark; the caller ends it with
    ``end_product``. It may write in ``root``, in ``scratch`` (its temporary folder) and in
    the folders ``beside`` the root, and read ``reads``; nothing else of the disk."""
    child_env = {**env, **{name: str(scratch) for name in _TEMP_NAMES}}
    where = Path(cwd or root)
    # Said before the start: a confined child has no way left to report either.
    if not where.is_dir():
        raise FileNotFoundError(errno.ENOENT, "the folder to run in is not there", str(where))
    program = str(argv[0])
    if shutil.which(str(where / program) if os.path.dirname(program) else program, path=child_env.get("PATH")) is None:
        raise FileNotFoundError(errno.ENOENT, "no such program", program)
    confine: dict[str, Any] = {}
    mark = None
    if _confines():
        confine = confinement_popen_kwargs(
            root, str(argv[0]), beside, scratch=scratch, reads=[sys.base_prefix, sys.prefix, *reads]
        )
        mark = mark_run(confine)
    try:
        proc = subprocess.Popen(
            list(argv), cwd=str(cwd or root), env=child_env, shell=False, **confine, **agent_popen_kwargs(), **popen
        )
    except BaseException:
        with _live_lock:
            _live.discard(mark or 0)
        raise
    return track_agent(proc), mark


def mark_run(confine: dict[str, Any]) -> Optional[int]:
    """Give a confined start its mark; ``end_product`` with it ends all the run left behind.
    None when the start is not a confined one."""
    if confine.get("preexec_fn") is None:
        return None
    mark = _new_mark()
    confine["preexec_fn"] = _marked_start(mark, confine["preexec_fn"])
    return mark


def _marked_start(mark: int, confine: Callable[[], None]) -> Callable[[], None]:
    def _preexec() -> None:
        import resource

        resource.setrlimit(resource.RLIMIT_RSS, (mark, mark))
        confine()

    return _preexec


@contextmanager
def _folder(given: Optional[Path | str]) -> Iterator[Path]:
    if given is not None:
        yield Path(given)
        return
    made = Path(tempfile.mkdtemp(prefix="product_run_"))
    try:
        yield made
    finally:
        shutil.rmtree(made, ignore_errors=True)


def _tail(handle: Any) -> bytes:
    size = handle.seek(0, os.SEEK_END)
    handle.seek(max(0, size - OUTPUT_LIMIT_BYTES))
    return handle.read()


def run_product(
    argv: Sequence[str],
    *,
    root: Path | str,
    env: Mapping[str, str],
    timeout_s: float,
    cwd: Optional[Path | str] = None,
    scratch: Optional[Path | str] = None,
    beside: Iterable[Path | str] = (),
    reads: Iterable[Path | str] = (),
    stdin: str = "",
) -> Finished:
    """Run a command of the product to its end (``start_product`` says inside what), and
    answer with what it printed. Out of time is ``subprocess.TimeoutExpired``."""
    beside = list(beside)
    with _folder(scratch) as temp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, \
            tempfile.TemporaryFile() as told:
        told.write(stdin.encode("utf-8"))
        told.seek(0)
        watch = DiskWatch([root, temp, *beside])
        # Files, not pipes: a process left behind would hold a pipe open and the run would
        # seem to go on until its time is up.
        proc, mark = start_product(
            argv, root=root, env=env, scratch=temp, cwd=cwd, beside=beside, reads=reads, stdin=told, stdout=out, stderr=err
        )
        deadline = time.monotonic() + timeout_s
        stopped = ""
        try:
            while proc.poll() is None:
                if time.monotonic() >= deadline:
                    break
                if watch.over():
                    stopped = watch.said()
                    break
                time.sleep(_POLL_S)
            late = proc.poll() is None and not stopped
        finally:
            end_product(proc, mark)
        said, errors = _tail(out), _tail(err)
        if late:
            raise subprocess.TimeoutExpired(list(argv), timeout_s, output=said, stderr=errors)
        if stopped:
            return Finished(proc.returncode or 1, said, errors + b"\n" + stopped.encode("utf-8") + b"\n")
        return Finished(proc.returncode, said, errors)

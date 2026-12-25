"""The facts and bounds of a writer pass cut at its wall.

The bounds (passes, the window, the least time worth starting) and what the
cut pass left on disk: its own progress log, the source it authored and the
tests pytest last recorded as failing. Read from typed facts and files only;
no product, brief or file name is read here. The readers of the old build's
event stream stay with that build.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: The run-state key that is True only while THIS writer pass resumed a kept
#: checkout (set at every WRITER phase start; ``writer_resumed`` is sticky).
RESUMED_KEY = "writer_pass_resumed"

#: Writer passes one build may run when each cut pass was still working
#: (the first pass plus two continuations). Operator override below.
DEFAULT_MAX_PASSES = 3
#: How far back from the cut the progress record is read: "the last minutes".
DEFAULT_PROGRESS_WINDOW_S = 600.0
#: The least time a continuation pass must have under the ceiling; less than
#: this and the pass could not do anything, so the build stops as today.
DEFAULT_MIN_PASS_S = 600.0

#: The worker's record of a pass, one JSON object a line (``codewhale_worker``).
PROGRESS_RELPATH = Path("docs") / "writer_progress.jsonl"

#: How many file paths the continue section lists before it summarises.
FILES_LISTED = 200


def _env_float(name: str, default: float, *, floor: float) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return max(floor, value)


def max_writer_passes() -> int:
    """Writer passes per build (``FACTORY_WRITER_MAX_PASSES``, at least 1)."""
    return int(_env_float("FACTORY_WRITER_MAX_PASSES", DEFAULT_MAX_PASSES, floor=1))


def progress_window_s() -> float:
    """The window before the cut the progress record is read over."""
    return _env_float("FACTORY_WRITER_PROGRESS_WINDOW_S", DEFAULT_PROGRESS_WINDOW_S, floor=60.0)


def min_pass_s() -> float:
    """The least time under the ceiling a continuation pass must be given."""
    return _env_float("FACTORY_WRITER_MIN_PASS_S", DEFAULT_MIN_PASS_S, floor=60.0)


#: The two bounds that can leave a continued pass too little time.
NO_ROOM_CEILING = "the build's time ceiling leaves no room for another writer pass"
NO_ROOM_ALLOWANCE = "one writer pass's time allowance is shorter than the shortest pass worth starting"


def no_room_reason(*, elapsed_s: float, ceiling_s: float, allowance_s: float) -> str:
    """Why a continued pass has too little time, naming the bound that
    decided: the build's ceiling when what is left under it is below
    ``min_pass_s``; otherwise one pass's own allowance."""
    ceiling = float(ceiling_s or 0.0)
    if ceiling > 0 and ceiling - max(0.0, float(elapsed_s or 0.0)) < min_pass_s():
        return NO_ROOM_CEILING
    return NO_ROOM_ALLOWANCE


def is_wall_cut(exc: Optional[BaseException]) -> bool:
    """The writer's own wall fired: the exception, or anything it was raised
    from, is a ``WorkerWallTimeout`` by type."""
    from app.factory.flow.codewhale_worker import WorkerWallTimeout

    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, WorkerWallTimeout):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Decision:
    """Whether the cut pass continues, and the facts the Floor line states."""

    go: bool
    reason: str
    pass_next: int
    max_passes: int
    steps: int
    files_grown: int


def decide(
    *, passes_done: int, max_passes: int, progress: Dict[str, int], staging_kept: bool
) -> Decision:
    """Continue only a pass that was working when cut, while passes remain and
    its files are still on disk. ``reason`` is a plain sentence either way."""
    steps = int(progress.get("steps") or 0)
    grown = int(progress.get("files_grown") or 0)

    def _out(go: bool, reason: str) -> Decision:
        return Decision(go, reason, passes_done + 1, max_passes, steps, grown)

    if steps <= 0 and grown <= 0:
        return _out(False, "the writer reported no step and wrote no new file in its last minutes")
    if passes_done >= max_passes:
        return _out(False, f"the writer has used all {max_passes} of its passes")
    if not staging_kept:
        return _out(False, "the writer's files from the cut pass are no longer on disk")
    return _out(True, "the writer was still working when its time ran out")


def progress_on_disk(checkout: Path, *, now: float, window_s: float) -> Dict[str, int]:
    """What the cut pass visibly did in the ``window_s`` before ``now``, for
    ``decide``: ``steps`` are the tool calls its own progress record holds in
    the window, ``files_grown`` the authored files written in it."""
    start = now - float(window_s)
    steps = 0
    try:
        lines = (Path(checkout) / PROGRESS_RELPATH).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            record = json.loads(line)
            at = datetime.fromisoformat(record["ts"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        steps += "tool" in record and start <= at <= now
    written = [(Path(checkout) / rel).stat().st_mtime for rel in done_files(checkout)]
    return {"steps": steps, "files_grown": sum(start <= at <= now for at in written)}


def done_steps(checkout: Path) -> Tuple[str, ...]:
    """The lines of the writer's own progress log, in the order it wrote
    them, an exact repeat listed once. The log is the writer's own report of
    what it did, so it is passed back whole: nothing here reads its words to
    pick which lines count."""
    log = Path(checkout) / "docs" / "writer_progress.log"
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()
    lines = (" ".join(raw.split()) for raw in text.splitlines())
    return tuple(dict.fromkeys(line for line in lines if line))


def done_files(checkout: Path) -> Tuple[str, ...]:
    """The source the writer has authored, the Factory's own view
    (``iter_authored_source``: no caches, build output or databases), minus
    the worker's dispatch audit files, sorted."""
    from app.factory.flow.codewhale_worker import DISPATCH_AUDIT_FILES, iter_authored_source

    try:
        return tuple(sorted(p for p in iter_authored_source(Path(checkout)) if p not in DISPATCH_AUDIT_FILES))
    except OSError:
        return ()


#: How many failing tests the continue section lists before it summarises.
TESTS_LISTED = 200
#: Directories whose pytest records are never the product's own tests.
_NOT_PRODUCT_TEST_DIRS = frozenset({"vendor", ".git", "node_modules"})


def failing_tests(checkout: Path) -> Tuple[str, ...]:
    """The tests pytest's own record in the kept checkout says failed on
    their last run (``cache/lastfailed``), keeping only those whose file is
    still on disk. A file key (a collection error) is listed as the file.

    Only failures are read: pytest keeps no record of a pass (its
    ``nodeids`` lists every collected test, including ones a ``-x`` run
    never reached, skips and xfails), so no test is ever named as passing.
    Records under vendored blocks or installed packages are not the
    product's. Each record is read relative to the directory it sits in.
    Empty when pytest never ran or left no failure."""
    base = Path(checkout)
    failing: List[str] = []
    for dirpath, dirnames, _files in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in _NOT_PRODUCT_TEST_DIRS]
        if Path(dirpath).name != ".pytest_cache":
            continue
        dirnames[:] = []
        rootdir = Path(dirpath).parent
        try:
            failed = json.loads((Path(dirpath) / "v" / "cache" / "lastfailed").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(failed, dict):
            continue
        prefix = rootdir.relative_to(base).as_posix()
        for key in failed:
            node = str(key)
            if not (rootdir / node.split("::", 1)[0]).is_file():
                continue
            failing.append(node if prefix == "." else f"{prefix}/{node}")
    return tuple(sorted(dict.fromkeys(failing)))


#: What a pass that goes on where one was cut is told.
GO_ON = (
    "ALREADY DONE -- do not redo this work.",
    "Keep every file below as it is unless a test you run now fails on it. "
    "Run your existing tests first; fix only what fails, then do the steps "
    "that are not listed here.",
)
#: What a pass that comes back to a finished product is told.
ON_DISK = (
    "YOUR PRODUCT IS ON DISK -- you wrote it in an earlier pass; do not write it again.",
    "Keep what works. Change what the Facts at the end name, and what a test of yours "
    "shows to be wrong. Run all your tests before you close.",
)


def render_done_section(
    steps: Iterable[str],
    files: Iterable[str],
    *,
    pass_label: str = "",
    failing: Iterable[str] = (),
    lead: Sequence[str] = GO_ON,
) -> str:
    """The ALREADY DONE block a resumed pass reads before the brief: the steps
    it reported, the files on disk and the tests pytest last recorded as
    failing. ``lead``: its first line and what to do with the list, for a pass
    cut in the middle unless said. Empty when there is nothing to list."""
    steps = [s for s in steps if str(s).strip()]
    files = [f for f in files if str(f).strip()]
    failing = [t for t in failing if str(t).strip()]
    if not steps and not files and not failing:
        return ""
    lines: List[str] = [lead[0]]
    if pass_label:
        lines.append(f"This is {pass_label}.")
    lines.append(lead[1])
    if steps:
        lines.append(f"Steps you reported ({len(steps)}):")
        lines.extend(f"  {s}" for s in steps)
    if failing:
        lines.append(f"Tests that failed on their last run ({len(failing)}); fix these first:")
        lines.extend(f"  {t}" for t in failing[:TESTS_LISTED])
        if len(failing) > TESTS_LISTED:
            lines.append(f"  ... and {len(failing) - TESTS_LISTED} more")
    if files:
        lines.append(f"Files on disk ({len(files)}):")
        lines.extend(f"  {f}" for f in files[:FILES_LISTED])
        if len(files) > FILES_LISTED:
            lines.append(f"  ... and {len(files) - FILES_LISTED} more")
    return "\n".join(lines) + "\n\n"



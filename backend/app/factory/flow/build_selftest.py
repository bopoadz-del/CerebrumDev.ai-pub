"""Step 7 self-test: run the Writer's own test command in the product root.

The command runs with no shell, ``cwd`` set to the product root and a minimal
environment: no variable of the parent process is passed on except those
named in ``PASSTHROUGH`` (what a process needs to start). Nothing from step 6
reaches it. A non-zero exit or a timeout is a red FACT in the result, not an
exception; only a malformed call raises.

Honest limit: this is a child process, not an OS sandbox.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict

TAIL_CHARS = 4000
PASSTHROUGH = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR")
#: The variables set to the product root itself in the self-test's process.
ROOT_VARS = ("HOME", "USERPROFILE")


class SelfTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    argv: list[str]
    exit_code: int | None
    timed_out: bool
    output_tail: str
    seconds: float


def minimal_env(root: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in PASSTHROUGH if k in os.environ}
    env.update({k: str(root) for k in ROOT_VARS})
    return env


def how_it_runs() -> str:
    """How ``run_selftest`` runs the Writer's declared command, worded for the
    Writer from this module's own constants, so the Writer declares a command
    that works there. The command itself is never rewritten."""
    return (
        "The Factory runs your test_command once, after your pass, as the argv list you declare with no shell, "
        "with the product root as the working directory, in a new process whose environment holds only "
        f"{', '.join(PASSTHROUGH)} (each only where the Factory's own process has it) and "
        f"{', '.join(ROOT_VARS)} set to the product root. No other variable is set and nothing from your own "
        "shell or session reaches that process: declare a command that passes there."
    )


def run_selftest(root: Path, argv: list[str], timeout_s: float) -> SelfTestResult:
    if not argv or not all(isinstance(a, str) and a for a in argv):
        raise ValueError("the self-test command must be a non-empty list of non-empty strings")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"the product root {root} is not a directory")
    started = time.monotonic()
    try:
        done = subprocess.run(
            argv,
            cwd=root,
            env=minimal_env(root),
            shell=False,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        code: int | None = done.returncode
        out = done.stdout + done.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        code = None
        out = (exc.stdout or b"") + (exc.stderr or b"")
        timed_out = True
    except OSError as exc:
        code = None
        out = f"could not start {argv[0]!r}: {exc}".encode()
        timed_out = False
    text = out.decode("utf-8", errors="replace")[-TAIL_CHARS:]
    return SelfTestResult(
        argv=list(argv),
        exit_code=code,
        timed_out=timed_out,
        output_tail=text,
        seconds=round(time.monotonic() - started, 3),
    )

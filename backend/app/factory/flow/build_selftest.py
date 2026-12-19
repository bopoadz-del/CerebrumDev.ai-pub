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
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from app.factory.flow import factory_stamp

TAIL_CHARS = 4000
PASSTHROUGH = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR")
#: What ``minimal_env`` sets itself, beside what it passes through: each to the
#: product root. ``PYTHONPATH`` puts the root on the import path, as the
#: product's image does and as the old engine's graders ran, so a command that
#: imports the product's packages finds them from the root.
SET_BY_START = ("HOME", "USERPROFILE", "PYTHONPATH")


#: The product's own list of what it needs installed, and the Factory's pins for it.
REQUIREMENTS_NAME = "requirements.txt"
CONSTRAINTS_RELPATH = (factory_stamp.STAMPED_RELPATH / factory_stamp.CONSTRAINTS_NAME).as_posix()


def packages_dir(root: Path | str) -> Path:
    """Where the Factory installs the product's requirements for its own runs
    of the product: beside the product root, never in it (it is not shipped,
    graded or shown to the Writer)."""
    root = Path(root)
    return root.parent / f"{root.name}.packages"


def install_argv(root: Path | str) -> list[str] | None:
    """The install the Factory makes before it runs the product: the command
    the Writer is told to install with (``factory_stamp.writer_lines``), into
    ``packages_dir``. The command line asks pip for built wheels only; an
    option line inside the requirements file applies as pip applies it. The
    interpreter runs isolated (``-I``): neither the product root nor any
    ``PYTHON*`` variable is on its path, so nothing in the product can stand
    in for pip. ``None`` when the product has no requirements file."""
    root = Path(root)
    if not (root / REQUIREMENTS_NAME).is_file():
        return None
    argv = [
        sys.executable, "-I", "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--no-cache-dir",
        "--only-binary", ":all:", "--target", str(packages_dir(root)),
    ]
    if (root / CONSTRAINTS_RELPATH).is_file():
        argv += ["-c", CONSTRAINTS_RELPATH]
    return [*argv, "-r", REQUIREMENTS_NAME]


def remove_packages(root: Path | str) -> None:
    """Take away what ``install_requirements`` installed for this product."""
    shutil.rmtree(packages_dir(root), ignore_errors=True)


def install_requirements(root: Path | str, timeout_s: float) -> "SelfTestResult | None":
    """Install the product's requirements afresh for the Factory's own runs of
    it; the result is a fact like the self-test's (a failed install is red).
    ``None`` when the product has no requirements file.

    The install writes nothing into the product root and reads no setting of
    the product's: its home is a folder of its own, removed after, and pip is
    given no configuration file."""
    root = Path(root)
    remove_packages(root)
    argv = install_argv(root)
    if argv is None:
        return None
    home = tempfile.mkdtemp(prefix="factory_install_")
    try:
        return _run(root, argv, timeout_s, install_env(root, home))
    finally:
        shutil.rmtree(home, ignore_errors=True)


def install_env(root: Path | str, home: str) -> dict[str, str]:
    """The install's environment: what is passed through, a home outside the
    product, and no pip configuration file."""
    env = {name: value for name, value in minimal_env(Path(root)).items() if name not in SET_BY_START}
    env.update({"HOME": home, "USERPROFILE": home, "PIP_CONFIG_FILE": os.devnull})
    return env


def clean_process_fact() -> str:
    """How ``run_selftest`` runs a declared command, as one line the Writer is told."""
    return (
        "The Factory runs that command itself, once, from the product root, as a plain process with no shell "
        f"and a clean environment: only {', '.join(PASSTHROUGH)} are passed through from its own; "
        f"{', '.join(SET_BY_START)} are each set to the product root. Before it, the Factory installs "
        f"{REQUIREMENTS_NAME} (asking for built wheels, with {CONSTRAINTS_RELPATH} when that file is there) into a "
        "folder of its own that follows the product root on PYTHONPATH; an install that fails is the red "
        "result. Nothing of your own shell reaches the command (no activated environment, no variable you "
        "exported, no package you installed, no other working directory): what it imports is the product's "
        f"own files, what {REQUIREMENTS_NAME} names and what that interpreter already has."
    )


class SelfTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    argv: list[str]
    exit_code: int | None
    timed_out: bool
    output_tail: str
    seconds: float


def minimal_env(root: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in PASSTHROUGH if k in os.environ}
    for name in SET_BY_START:
        env[name] = str(root)
    packages = packages_dir(root)
    if packages.is_dir():
        env["PYTHONPATH"] = os.pathsep.join([str(root), str(packages)])
    return env


def run_selftest(root: Path, argv: list[str], timeout_s: float) -> SelfTestResult:
    if not argv or not all(isinstance(a, str) and a for a in argv):
        raise ValueError("the self-test command must be a non-empty list of non-empty strings")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"the product root {root} is not a directory")
    return _run(root, argv, timeout_s, minimal_env(root))


def _run(root: Path, argv: list[str], timeout_s: float, env: dict[str, str]) -> SelfTestResult:
    started = time.monotonic()
    try:
        done = subprocess.run(
            argv,
            cwd=root,
            env=env,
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

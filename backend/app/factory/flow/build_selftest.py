"""Step 7 self-test: run the Writer's own test command in the product root.

The command runs with no shell, ``cwd`` set to the product root and a minimal
environment: no variable of the parent process is passed on except those
named in ``PASSTHROUGH`` (what a process needs to start). Nothing from step 6
reaches it. A non-zero exit or a timeout is a red FACT in the result, not an
exception; only a malformed call raises.

Every run goes through ``product_process``: the coding agent's own filesystem
ruleset, a temporary folder of its own, limits, and nothing left running.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import venv
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from app.factory.flow import factory_stamp
from app.factory.flow.product_process import run_product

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
    packages_dir(root).mkdir()  # a run is given only folders that are there when it starts
    try:
        return _run(root, argv, timeout_s, install_env(root, home), home)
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
        "folder of its own that follows the product root on PYTHONPATH and that the interpreter knows by itself "
        "too, so a test that starts Python with another PYTHONPATH still finds it; an install that fails is the "
        "red result. Nothing of your own shell reaches the command (no activated environment, no variable you "
        "exported, no package you installed, no other working directory): what it imports is the product's "
        f"own files, what {REQUIREMENTS_NAME} names and what Python itself comes with. A bare "
        f"interpreter of the Factory's stands first on PATH under the name python, and the programs of the packages in {REQUIREMENTS_NAME} next: what your tests need (the test runner too) is in {REQUIREMENTS_NAME}, or the "
        "command fails here as it does on the user's computer."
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
    with tempfile.TemporaryDirectory(prefix="flow_clean_python_") as folder:
        env = {**minimal_env(root), "PATH": clean_path(root, Path(folder))}
        result = _run(root, on_bare_python(argv, env["PATH"]), timeout_s, env, folder)
    return result.model_copy(update={"argv": list(argv)})


def clean_path(root: Path, folder: Path) -> str:
    """Where a product's own runs look for a program: the bare interpreter made in
    *folder* first, then the programs of the packages the product lists."""
    programs = str(packages_dir(root) / "bin")
    return os.pathsep.join([bare_python(folder, packages_dir(root)), programs, os.environ.get("PATH", os.defpath)])


def bare_python(folder: Path, packages: Path) -> str:
    """Make an interpreter in *folder* that has only *packages*, what the product lists,
    and return the folder its programs are in. The Factory's own interpreter has a test
    runner and a web framework of its own: a product that forgot to list one passed here
    and failed on every other computer. The interpreter itself knows where *packages* is,
    as one they were installed into does: a product's test that starts Python with a
    PYTHONPATH of its own finds them here as it does on every other computer."""
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(folder)
    base = str(folder)
    site_packages = Path(sysconfig.get_path("purelib", "venv", {"base": base, "platbase": base}))
    (site_packages / "product_packages.pth").write_text(f"{packages.resolve()}\n", encoding="utf-8")
    return str(folder / ("Scripts" if os.name == "nt" else "bin"))


def on_bare_python(argv: list[str], path: str) -> list[str]:
    """The declared command as it is started: a program given by its name is looked
    for on *path*, where the bare interpreter stands first, and a Python program the
    Factory has installed for itself runs on the bare interpreter too. A program
    that is not found, or is given by its whole path, is left as it was declared."""
    found = shutil.which(argv[0], path=path)
    if found is None or os.path.dirname(argv[0]):
        return list(argv)
    with open(found, "rb") as program:
        first = program.readline(200)
    if first.startswith(b"#!") and b"python" in first:
        return [str(shutil.which("python", path=path)), found, *argv[1:]]
    return [found, *argv[1:]]


def _run(root: Path, argv: list[str], timeout_s: float, env: dict[str, str], scratch: str) -> SelfTestResult:
    started = time.monotonic()
    try:
        done = run_product(
            argv, root=root, env=env, timeout_s=timeout_s, scratch=scratch,
            beside=[folder for folder in [packages_dir(root)] if folder.is_dir()],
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

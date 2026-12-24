#!/usr/bin/env python3
"""Say whether a pull request changed anything a CI job reads.

    python3 scripts/changed_paths.py --base HEAD^1 frontend/ scripts/dep_audit.py

Each path is a file, or a folder when it ends in ``/``. ``run=true`` goes to
``$GITHUB_OUTPUT`` when one of them changed, when the CI workflow or this
script changed, or when the diff cannot be read; else ``run=false``. The job
always starts and always reports: only its work is skipped, so a required
check never goes missing.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ALWAYS = (".github/workflows/ci.yml", "scripts/changed_paths.py")


def touched(changed: Sequence[str], reads: Sequence[str]) -> list[str]:
    """The changed files a job reads."""
    return [c for c in changed if any(c == r or (r.endswith("/") and c.startswith(r)) for r in (*ALWAYS, *reads))]


def changed_files(base: str, cwd: Path) -> list[str] | None:
    """Files that differ between ``base`` and HEAD (both sides of a rename), or ``None``."""
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD"], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [p for p in out.split("\0") if p]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", required=True, help="the commit to compare HEAD with")
    ap.add_argument("reads", nargs="+", help="files and folders/ the job reads")
    a = ap.parse_args(argv)
    changed = changed_files(a.base, Path.cwd())
    hits = None if changed is None else touched(changed, a.reads)
    run = hits is None or bool(hits)
    why = "the diff could not be read" if hits is None else f"changed: {', '.join(hits[:10])}" if hits else "nothing this job reads has changed"
    print(f"run={'true' if run else 'false'} ({why})")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

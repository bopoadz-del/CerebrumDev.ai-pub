#!/usr/bin/env python3
"""The "Backend (pytest)" job of a pull request: run the tests its change can
affect, and only those.

The selection is ``coverage_test_map.select_tests``, the one the mutation
gate's map uses, read against the last full run's saved map and fingerprint
(``--baseline-dir``). The whole suite runs here only when the selection says
it must (no baseline, a changed conftest.py or shared helper, requirements,
store.pin, a workflow or selection script, or more than 60 per cent selected).
It runs on master after every merge (.github/workflows/cim-map-baseline.yml).

``--only FILE`` limits the run to the named files that are in the selection.
A run that selects nothing is green and says so; a selection that collects no
test fails (pytest's exit code).

The whole suite runs in ``WORKERS`` parts side by side: every test file is in
exactly one part, and each part has its own copy of the repository and its own
temporary folder, so no test sees another part's files.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage_test_map as cm
from mutation_gate import by_folder

#: How many parts the whole suite runs in, side by side. A hosted runner has
#: four processors; one is left for the servers and browsers the tests start.
WORKERS = 3
#: pytest's exit code when it collected no test.
NO_TESTS = 5

#: What a deploy to production stands on: the image, the deploy and its smoke, readiness.
DEPLOY = re.compile(
    r"""docker-entrypoint\.sh|deploy-aws|post[-_]deploy[-_]smoke|cycle_gate|["']/(?:ready|version)["']"""
    r"""|\b(?:ROOT|REPO)\w*\s*/\s*["']Dockerfile["']"""
)


def choose(
    repo: Path, src_roots: Sequence[str], test_roots: Sequence[str], baseline_dir: str
) -> tuple[list[str], list[str] | None, str, dict[str, str]]:
    """``(every test file, the selected ones or None for all, reason, texts)``."""
    files = cm.repo_files(repo)
    texts = cm.repo_texts(repo, files)
    tests = cm.find_tests(repo, test_roots)
    base = Path(baseline_dir)
    selected, why = cm.select_tests(
        cm.load_mapping(base, cm.MAP_FILE), cm.load_mapping(base, cm.FINGERPRINT_FILE),
        cm.fingerprint(files, texts, src_roots), [], tests, texts, test_roots,
    )
    return tests, selected, why, texts


def summary(tests: Sequence[str], selected: Sequence[str] | None, why: str, texts: dict[str, str]) -> str:
    """What ran and why; a run that is not full names the tests a deploy depends on."""
    if selected is None:
        return f"## Backend tests: all {len(tests)} files\n\nWhy all: {why}.\n"
    deploy = [t for t in tests if DEPLOY.search(texts.get(t, ""))]
    ran = [t for t in deploy if t in selected]
    left = [t for t in deploy if t not in selected]
    lines = [f"## Backend tests: {len(selected)} of {len(tests)} files", "", f"Why these: {why}. All of them run on master after the merge.", ""]
    for title, group in (("Tests a deploy depends on, run here", ran), ("Tests a deploy depends on, not affected and left to master", left)):
        lines += [f"{title} ({len(group)}):", *(f"- `{t}`" for t in group), ""]
    lines += ["<details><summary>Files run</summary>", "", *(f"- `{t}`" for t in selected), "", "</details>"]
    return "\n".join(lines) + "\n"


def split(tests: Sequence[str], parts: int) -> list[list[str]]:
    """Every test file in exactly one part; no part is empty."""
    return [part for part in (list(tests[n::parts]) for n in range(parts)) if part]


def run_part(repo: Path, room: Path, workdir: str, tests: Sequence[str], pytest_args: Sequence[str]) -> list[int]:
    """Run one part in its own copy of the repository; pytest's exit code per
    folder. The output of a folder is printed when the folder is done, so the
    parts do not mix their lines."""
    copy, temp = room / repo.name, room / "tmp"
    shutil.copytree(repo, copy, symlinks=True)
    temp.mkdir()
    codes = []
    for group in by_folder(tests):
        paths = [Path(t).relative_to(workdir).as_posix() for t in group]
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-rfs", *pytest_args, *paths],
            cwd=copy / workdir, env={**os.environ, "TMPDIR": str(temp)}, check=False,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        )
        print(f"{room.name}: {len(paths)} path(s) in {Path(group[0]).parent.as_posix()}, exit {proc.returncode}\n{proc.stdout}", flush=True)
        codes.append(proc.returncode)
    return codes


def run_all(repo: Path, workdir: str, tests: Sequence[str], pytest_args: Sequence[str]) -> int:
    """The whole suite in parts side by side: 0 only when every part is green.
    A folder without a test is no failure here; a suite without one is."""
    parts = split(tests, WORKERS)
    if not parts:
        return NO_TESTS
    with tempfile.TemporaryDirectory(prefix="suite-", ignore_cleanup_errors=True) as top:
        rooms = [Path(top) / f"part{n}" for n in range(1, len(parts) + 1)]
        with ThreadPoolExecutor(len(parts)) as pool:
            done = pool.map(lambda room, part: run_part(repo, room, workdir, part, pytest_args), rooms, parts)
            codes = [code for part_codes in done for code in part_codes]
    red = [code for code in codes if code not in (0, NO_TESTS)]
    return red[0] if red else min(codes)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline-dir", default="", help="the last full run's saved map and fingerprint")
    ap.add_argument("--src", action="append", default=[], help="source root(s), e.g. backend/app")
    ap.add_argument("--tests", action="append", default=[], help="test root(s), e.g. backend/tests")
    ap.add_argument("--workdir", default="backend", help="directory pytest runs from")
    ap.add_argument("--only", action="append", default=[], help="run only this file (repo-relative), if it is selected")
    ap.add_argument("--summary", default="", help="markdown file the summary is added to")
    ap.add_argument("--pytest-arg", action="append", default=[], help="extra pytest args")
    a = ap.parse_args(argv)

    repo = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip())
    test_roots = a.tests or ["backend/tests"]
    tests, selected, why, texts = choose(repo, a.src or ["backend/app"], test_roots, a.baseline_dir)
    text = summary(tests, selected, why, texts)
    print(text, flush=True)
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as fh:
            fh.write(text)

    if a.only:
        groups = [[t for t in a.only if selected is None or t in selected]]
    elif selected is None:
        return run_all(repo, a.workdir, tests, a.pytest_arg)
    else:
        groups = by_folder(selected)
    code = 0
    for group in filter(None, groups):
        paths = [Path(t).relative_to(a.workdir).as_posix() for t in group]
        print(f"targeted pytest: {len(paths)} path(s): {' '.join(paths)}", flush=True)
        rc = subprocess.run([sys.executable, "-m", "pytest", "-rfs", *a.pytest_arg, *paths], cwd=repo / a.workdir, check=False).returncode
        code = code or rc
    return code


if __name__ == "__main__":
    sys.exit(main())

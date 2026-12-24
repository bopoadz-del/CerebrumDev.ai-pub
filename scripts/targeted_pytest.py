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
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage_test_map as cm
from mutation_gate import by_folder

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
        groups = [list(test_roots)]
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

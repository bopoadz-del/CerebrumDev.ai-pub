#!/usr/bin/env python3
"""Has the full test run of this very commit passed? A push is deployed only then.

Every push to master starts two workflows: the whole test suite (cim-map-baseline.yml) and
the deploy (deploy-aws.yml). The deploy asks this script first and waits for the other one:

  * passed           -> exit 0, the deploy goes on
  * anything else it ended with (failed, cancelled, timed out) -> exit 1, nothing is deployed
  * no run shows up, or it does not end in time               -> exit 1, nothing is deployed

A run is cancelled when newer merges are waiting behind it: the newest one is tested and
deployed, and it holds the ones before it. Run the failed test run again and then this
workflow's failed job again to deploy the same commit. A deploy started by hand (Actions ->
deploy-aws -> Run workflow) does not ask: that is the way back to a version that worked.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Callable, Optional

TEST_WORKFLOW = "cim-map-baseline.yml"
#: A run may wait for the one before it (one at a time), then takes up to two hours.
WAIT_S = 5 * 3600
#: GitHub starts both workflows within seconds; without a run by then there is none.
APPEARS_S = 15 * 60
ASK_EVERY_S = 30


def newest_run(repo: str, sha: str) -> Optional[dict]:
    """The newest test run a push of ``sha`` started, or None. A failed question is asked again."""
    asked = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/workflows/{TEST_WORKFLOW}/runs?head_sha={sha}&event=push"],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    if asked.returncode != 0:
        print(f"the test run could not be read, asking again: {asked.stderr.strip()[:200]}", flush=True)
        return None
    runs = [run for run in json.loads(asked.stdout)["workflow_runs"] if run["head_sha"] == sha]
    return max(runs, key=lambda run: run["id"], default=None)


def passed(find: Callable[[], Optional[dict]], *, now: Callable[[], float] = time.monotonic,
           wait: Callable[[float], None] = time.sleep) -> tuple[bool, str]:
    """(deploy it, why) once the test run has ended or can no longer be waited for."""
    began, seen = now(), None
    while True:
        run = find()
        if run is not None:
            seen = run
            if run["status"] == "completed":
                return run["conclusion"] == "success", f"the test run ended with {run['conclusion']}: {run['html_url']}"
        waited = now() - began
        if seen is None and waited >= APPEARS_S:
            return False, "no test run of this commit was found"
        if waited >= WAIT_S:
            return False, f"the test run did not end in time: {seen['html_url'] if seen else ''}"
        wait(ASK_EVERY_S)


def main() -> int:
    repo, sha = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    ok, why = passed(lambda: newest_run(repo, sha))
    print(why if ok else f"::error::{sha[:7]} is not deployed: {why}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

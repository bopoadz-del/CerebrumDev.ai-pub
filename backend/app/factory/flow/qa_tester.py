"""Step 8's Tester for the code-generated Testing List: run the sealed pytest
module in-process against the built product and write ``TESTER_RECEIPT.json``.

The module ``qa_gen`` wrote (``test_qa_generated.py``) holds black-box tests
that drive the product through a test client, with the product's app imported
by its declared entry after the data-folder setting points at a fresh empty
folder. This runner copies the product to clean ground (``round_ground``, so a
round never sees the last round's data), writes the module, a small result
recorder and an empty pytest settings file in a folder of their own BESIDE the
copy, and runs each test in a fresh process of its own, working in the copy,
with the sealed start settings in the environment. A fresh process per test
means no test sees what another imported or stored; the folder of its own and
``--noconftest`` mean the product's own test settings and fixtures never reach
the Tester's run. No server, no port, no health wait.

Each test's outcome is one ``ProbeResult`` (``item_id`` the test's node id): a
passed test ``ran`` and is met; a failed test ``ran`` and carries its failure
message as ``unmet``; a skipped test did NOT run and carries its reason as
``unmet`` (a route whose prerequisite did not succeed). Only the failure
message is kept, never the test's code. When the module cannot be collected or
imported, the round ``could_not_run``: the receipt is a FAIL with the reason,
and the caller sends the build back to QA once (a QA fault), never to the
Writer as a product fault. The receipt keeps the ``PASS | FAIL`` vocabulary.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional, Sequence

from app.factory.flow import qa_story
from app.factory.flow.product_process import run_product
from app.factory.flow.qa_gen import QA_TESTING_MODULE_NAME
from app.factory.flow.qa_ground import BuiltProduct, dockerfile_sha256, require_build_ended, round_ground, start_env
from app.factory.flow.qa_receipts import (
    PLAIN_PROCESS,
    BootReceipt,
    ProbeResult,
    TesterReceipt,
    write_boot_receipt,
    write_tester_receipt,
)

BOOT_TEST_ID = "test_the_app_boots"

#: How many tests run at once, each in a fresh process of its own.
RUN_AT_ONCE = 4
#: The outcome of a test that was still running, or not begun, when the time was over.
LATE = "late"
RUN_DIR_NAME = "qa_run"
SETTINGS_NAME = "qa_pytest.ini"
RECORDER_NAME = "_qa_record.py"
REPORT_NAME = "_qa_report.json"
REPORT_ENV = "QA_REPORT_PATH"

#: A pytest plugin written beside the generated module. It records each test's
#: outcome and any collection error to a JSON file, so this runner reads facts,
#: not pytest's text. It names nothing of the product.
_RECORDER = '''\
import json
import os

_results = []
_collect_errors = []


_said = {}
_calls = {}


def pytest_runtest_makereport(item, call):
    """Keep what a failed or skipped test itself said (its message alone, never
    the test's code), read from the exception pytest caught."""
    if call.excinfo is not None:
        value = call.excinfo.value
        said = getattr(value, "msg", None) or str(value)
        _said[item.nodeid] = str(said).splitlines()[0] if str(said).strip() else type(value).__name__
        _calls[item.nodeid] = list(getattr(item.module, "CALLS", []))


def pytest_runtest_logreport(report):
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        _results.append({
            "id": report.nodeid,
            "outcome": report.outcome,
            "longrepr": "" if report.passed else _said.get(report.nodeid, ""),
            "calls": [] if report.passed else _calls.get(report.nodeid, []),
        })


def pytest_collectreport(report):
    if report.failed:
        _collect_errors.append({"id": report.nodeid, "longrepr": str(report.longrepr)})


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("QA_REPORT_PATH")
    if path:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(
                {"results": _results, "collect_errors": _collect_errors, "exitstatus": int(exitstatus)},
                handle,
            )
'''


@dataclass(frozen=True)
class GeneratedOutcome:
    """The Tester's receipt for a generated-module round, and whether the module
    could not be collected (the round is a QA fault, sent back to QA once)."""

    receipt: TesterReceipt
    could_not_run: bool


def _short(text: str, limit: int = 500) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + " ..."


def _results_from_report(report: dict) -> List[ProbeResult]:
    results: List[ProbeResult] = []
    for entry in report.get("results", []):
        outcome = entry.get("outcome")
        said = _short(entry.get("longrepr", "") or "")
        if outcome == "passed":
            unmet: List[str] = []
        elif outcome == LATE:
            unmet = [said]
        elif outcome == "skipped":
            unmet = [said or "the test was skipped and did not run"]
        else:
            unmet = [said or "the test failed"]
        results.append(
            ProbeResult(
                item_id=entry.get("id") or "unknown",
                ran=outcome not in ("skipped", LATE),
                observation=f"outcome={outcome}" + (f" {said}" if unmet else ""),
                unmet=unmet,
                calls=entry.get("calls") or [],
            )
        )
    return results


def run_generated_round(
    build: BuiltProduct,
    round_: int,
    product_root: Path,
    qa_root: Path,
    module_text: str,
    test_ids: Sequence[str],
    *,
    fingerprint: str,
    tests_timeout_s: float,
    settings: Optional[Mapping[str, str]] = None,
) -> GeneratedOutcome:
    """Run the generated module's tests (``test_ids``, the ids of the sealed
    coverage manifest), each in a process of its own, against a clean copy of
    the product and
    write ``TESTER_RECEIPT.json``. ``settings`` are the sealed start settings;
    the module forces its own fresh data folder on top of them. The round's
    ``BOOT_RECEIPT.json`` is written too: ``booted`` is the result of the
    generated module's own ``test_the_app_boots`` (the app imported and served
    in-process), with the Dockerfile and start command the build declared, so
    the Store gate's environment check reads the same receipt as before."""
    start = require_build_ended(build, round_)
    began = time.monotonic()
    deadline = began + tests_timeout_s
    report: dict = {"results": [], "collect_errors": []}
    with round_ground(product_root, settings) as (ground, carried):
        run_dir = ground.parent / RUN_DIR_NAME
        run_dir.mkdir()
        module_path = run_dir / QA_TESTING_MODULE_NAME
        module_path.write_text(module_text, encoding="utf-8")
        (run_dir / RECORDER_NAME).write_text(_RECORDER, encoding="utf-8")
        (run_dir / SETTINGS_NAME).write_text("[pytest]\n", encoding="utf-8")
        env = start_env(ground, carried)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(run_dir), str(ground), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
        )
        ids = list(test_ids)

        def run_one(test_id: str) -> Optional[dict]:
            """One test in a fresh process; its report, or None when out of time."""
            own_report = run_dir / f"{test_id}.{REPORT_NAME}"
            # A run with no time left ends at once as out of time, like any other.
            remaining = max(deadline - time.monotonic(), 0.001)
            try:
                run_product(
                    [sys.executable, "-m", "pytest", f"{module_path}::{test_id}",
                     "-c", str(run_dir / SETTINGS_NAME), "--rootdir", str(run_dir), "--noconftest",
                     "-p", RECORDER_NAME[:-3], "-p", "no:cacheprovider", "-q", "--no-header"],
                    root=ground.parent,
                    cwd=ground,
                    env={**env, REPORT_ENV: str(own_report)},
                    timeout_s=remaining,
                )
            except subprocess.TimeoutExpired:
                return None
            return _read_report(own_report)

        # Whether it starts is asked first: calls that never answer can take all the time there is.
        first = sorted(ids, key=lambda one: one != BOOT_TEST_ID)
        with ThreadPoolExecutor(max_workers=RUN_AT_ONCE) as pool:
            came = dict(zip(first, pool.map(run_one, first)))
        reports = [came[one] for one in ids]

    took = time.monotonic() - began
    late = [test_id for test_id, one in zip(ids, reports) if one is None]
    for test_id, one in zip(ids, reports):
        if one is None:  # what the others saw stands beside it
            report["results"].append({"id": f"{QA_TESTING_MODULE_NAME}::{test_id}", "outcome": LATE,
                                      "longrepr": f"{test_id} did not finish within the {tests_timeout_s:g}s the tests have"})
            continue
        report["collect_errors"] += one.get("collect_errors") or []
        if one.get("results"):
            report["results"] += one["results"]
        elif not one.get("collect_errors"):
            report["collect_errors"].append(
                {"id": test_id, "longrepr": f"the generated test {test_id} produced no result"}
            )

    collect_errors = report.get("collect_errors") or []
    if collect_errors or not report.get("results"):
        reason = (
            "; ".join(_short(e.get("longrepr", "")) for e in collect_errors)
            if collect_errors
            else "the generated test module produced no result"
        )
        receipt = _fail_receipt(
            build, fingerprint,
            [ProbeResult(item_id=(collect_errors[0]["id"] if collect_errors else QA_TESTING_MODULE_NAME),
                         ran=False, unmet=[f"could not run: {reason}"], observation="")],
            reason=f"could not run: {reason}",
        )
        _write_boot(qa_root, build, start, product_root, booted=False)
        write_tester_receipt(qa_root, receipt)
        return GeneratedOutcome(receipt, could_not_run=True)

    told = _results_from_report(report)
    results = [r for r in told if not qa_story.is_story_test(r.item_id)]
    clean = all(not r.unmet for r in results)
    booted = any(r.item_id.rsplit("::", 1)[-1].split("[")[0] == BOOT_TEST_ID and not r.unmet for r in results)
    receipt = TesterReceipt(
        build_id=build.build_id,
        fingerprint=fingerprint,
        status="PASS" if clean else "FAIL",
        results=results,
        seconds=round(took, 1),
        limit_s=tests_timeout_s,
        notes=[r for r in told if qa_story.is_story_test(r.item_id) and r.unmet and (r.ran or not qa_story.is_twice(r.item_id))],
        not_shown=[r.item_id.rsplit("::", 1)[-1] for r in told if qa_story.is_twice(r.item_id) and not r.ran],
        reason="" if clean else "; ".join(
            [r.item_id for r in results if r.unmet]
            + ([f"{len(late)} of {len(ids)} generated tests did not finish within {tests_timeout_s:g}s"] if late else [])
        ),
    )
    _write_boot(qa_root, build, start, product_root, booted=booted)
    write_tester_receipt(qa_root, receipt)
    return GeneratedOutcome(receipt, could_not_run=False)


def _write_boot(qa_root: Path, build: BuiltProduct, start, product_root: Path, *, booted: bool) -> None:
    """The round's boot receipt for an in-process run: the boot fact plus the
    Dockerfile sha and start command the build declared, which the Store gate
    reads unchanged. The boot is in-process, not a container boot."""
    write_boot_receipt(
        qa_root,
        BootReceipt(
            build_id=build.build_id,
            booted=booted,
            host=PLAIN_PROCESS,
            start_argv=list(start.argv),
            dockerfile_sha256=dockerfile_sha256(Path(product_root)),
            health=start.health,
            output_tail="",
        ),
    )


def _fail_receipt(build: BuiltProduct, fingerprint: str, results: List[ProbeResult], *, reason: str) -> TesterReceipt:
    return TesterReceipt(build_id=build.build_id, fingerprint=fingerprint, status="FAIL", results=results, reason=reason)


def _read_report(report_path: Path) -> dict:
    try:
        return json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

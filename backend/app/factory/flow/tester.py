"""Step 8's Tester: run every probe of the Testing List against the booted
product and write ``TESTER_RECEIPT.json``.

The Tester is code. It cannot run before step 7 has ended: the build must say
``BUILT`` and its ``round`` must be the round being tested. It does not read
the Writer's code and does not judge; PASS means every probe ran and met its
expectation, and a product that did not boot is a FAIL with the reason.

``build`` is any object with ``build_id``, ``round``, ``status`` and ``start``
(``argv``, ``port``, ``health``): step 7's build receipt has that form.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Protocol, Sequence

from app.factory.flow.qa_brief import TestingItem
from app.factory.flow.probe_run import (
    Observation,
    ProductDidNotStart,
    check_expectations,
    run_probe,
    start_product,
    stop_product,
)
from app.factory.flow.qa_receipts import ProbeResult, TesterReceipt, write_tester_receipt


class BuildNotEnded(RuntimeError):
    """Step 7 has not ended for the round being tested."""


class TestingListMalformed(ValueError):
    """The Testing List cannot be run as given."""

    __test__ = False  # not a pytest class


class _Start(Protocol):
    argv: Sequence[str]
    port: int
    health: str


class BuiltProduct(Protocol):
    build_id: str
    round: int
    status: str
    start: Optional[_Start]


def require_build_ended(build: BuiltProduct, round_: int) -> _Start:
    """The build's ``start`` when step 7 ended for ``round_``; else refuse."""
    if build.status != "BUILT":
        raise BuildNotEnded(f"the build is {build.status}, not BUILT")
    if build.round != round_:
        raise BuildNotEnded(f"the build is round {build.round}; round {round_} is being tested")
    if build.start is None:
        raise BuildNotEnded("the build declares no start")
    return build.start


def _item_ids(items: Sequence[TestingItem]) -> List[str]:
    """The ids, in order. Step 6's ``QaReply`` already refuses a missing or repeated
    id; an empty list is refused here, because a PASS on no probe is no pass."""
    if not items:
        raise TestingListMalformed("the Testing List has no probe")
    return [item.id for item in items]


def run_testing_list(
    build: BuiltProduct,
    round_: int,
    product_root: Path,
    qa_root: Path,
    items: Sequence[TestingItem],
    *,
    fingerprint: str,
    boot_timeout_s: float,
    http_timeout_s: float,
) -> TesterReceipt:
    """Boot the product, make every probe, write and return the receipt."""
    start = require_build_ended(build, round_)
    ids = _item_ids(items)
    start_map = {"argv": list(start.argv), "port": start.port, "health": start.health}

    try:
        running = start_product(
            product_root,
            qa_root,
            start_map,
            build.build_id,
            boot_timeout_s=boot_timeout_s,
            http_timeout_s=http_timeout_s,
        )
    except ProductDidNotStart as exc:
        receipt = TesterReceipt(
            build_id=build.build_id,
            fingerprint=fingerprint,
            status="FAIL",
            results=[
                ProbeResult(
                    item_id=item_id,
                    ran=False,
                    observation="",
                    unmet=[f"the product did not boot: {exc}"],
                )
                for item_id in ids
            ],
            reason=f"the product did not boot: {exc}",
        )
        write_tester_receipt(qa_root, receipt)
        return receipt

    results: List[ProbeResult] = []
    observed: Dict[str, Observation] = {}
    try:
        for item_id, item in zip(ids, items):
            observation = run_probe(item, running, observed)
            observed[item_id] = observation
            summary = (
                f"status={observation.status} exit_code={observation.exit_code} "
                f"body={observation.body[:500]!r}"
                if observation.ran
                else observation.error
            )
            results.append(
                ProbeResult(
                    item_id=item_id,
                    ran=observation.ran,
                    observation=summary,
                    unmet=check_expectations(item, observation),
                )
            )
    finally:
        stop_product(running)

    clean = all(r.ran and not r.unmet for r in results)
    receipt = TesterReceipt(
        build_id=build.build_id,
        fingerprint=fingerprint,
        status="PASS" if clean else "FAIL",
        results=results,
        reason="" if clean else "; ".join(r.item_id for r in results if r.unmet or not r.ran),
    )
    write_tester_receipt(qa_root, receipt)
    return receipt

"""Step 8's Tester: run every probe of the Testing List against the booted
product and write ``TESTER_RECEIPT.json``.

The Tester is code. It cannot run before step 7 has ended: the build must say
``BUILT`` and its ``round`` must be the round being tested. It does not read
the Writer's code and does not judge; PASS means every probe ran and met its
expectation, and a product that did not boot is a FAIL with the reason.

``build`` is any object with ``build_id``, ``round``, ``status`` and ``start``
(``argv``, ``port``, ``health``): step 7's build receipt has that form.

Where the product boots is the caller's: given a ``host_boot``
(``product_host.HostBoot``), the product is built and booted on that host
(``boot_on_host``), its http probes go to the container's published port, its
command probes run inside the container, and its container is removed after
the last probe. Given none, it starts as a plain process (``start_product``).
``BOOT_RECEIPT.json`` names which (``BootReceipt.host``). A container that
could not be removed is raised as ``HostFailed`` once the Tester's receipt is
written, or noted on the error already in flight; it is never passed over.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Mapping, Optional, Protocol, Sequence, Union

from app.factory.flow.qa_brief import TestingItem
from app.factory.flow.probe_run import (
    Observation,
    ProductDidNotStart,
    RunningProduct,
    check_expectations,
    round_ground,
    run_probe,
    start_product,
    stop_product,
)
from app.factory.flow.product_host import HostBoot, HostedProduct, HostFailed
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


class HostStartSettingsNotCarried(RuntimeError):
    """The sealed brief names start settings and the boot is on a host, which
    takes no variable. Refused before any probe, never run without them."""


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
    host_boot: Optional[HostBoot] = None,
    settings: Optional[Mapping[str, str]] = None,
) -> TesterReceipt:
    """Boot the product (on ``host_boot`` when given), make every probe, write
    and return the receipt. ``settings`` are the sealed QA brief's start
    settings: the product and its command probes run with them."""
    start = require_build_ended(build, round_)
    ids = _item_ids(items)
    if host_boot is not None and settings:
        raise HostStartSettingsNotCarried(
            "the QA brief names start settings and a host boot does not carry them: no probe ran"
        )
    if host_boot is not None:
        _same_limits(host_boot, boot_timeout_s, http_timeout_s)
    start_map = {"argv": list(start.argv), "port": start.port, "health": start.health}
    if host_boot is not None:
        return _boot_and_probe(
            build, product_root, qa_root, ids, items, start_map,
            fingerprint=fingerprint, boot_timeout_s=boot_timeout_s, http_timeout_s=http_timeout_s,
            host_boot=host_boot, settings=settings,
        )
    # A plain process runs from a fresh copy of the product root, so a round
    # starts on clean ground and leaves the root as it found it.
    with round_ground(product_root, settings) as (ground, carried):
        return _boot_and_probe(
            build, ground, qa_root, ids, items, start_map,
            fingerprint=fingerprint, boot_timeout_s=boot_timeout_s, http_timeout_s=http_timeout_s,
            host_boot=None, settings=carried,
        )


def _boot_and_probe(
    build: BuiltProduct,
    product_root: Path,
    qa_root: Path,
    ids: List[str],
    items: Sequence[TestingItem],
    start_map: Dict[str, object],
    *,
    fingerprint: str,
    boot_timeout_s: float,
    http_timeout_s: float,
    host_boot: Optional[HostBoot],
    settings: Optional[Mapping[str, str]],
) -> TesterReceipt:
    """Boot what ``product_root`` holds (on ``host_boot`` when given), make every
    probe, stop it, write and return the receipt."""
    running: Union[RunningProduct, HostedProduct]
    try:
        if host_boot is None:
            running = start_product(
                product_root,
                qa_root,
                start_map,
                build.build_id,
                boot_timeout_s=boot_timeout_s,
                http_timeout_s=http_timeout_s,
                settings=settings,
            )
        else:
            running = host_boot.boot(product_root, qa_root, start_map, build.build_id)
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
            if host_boot is None:
                observation = run_probe(item, running, observed)
            else:
                observation = host_boot.probe(running, item, observed)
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
    except BaseException as exc:
        trouble = _stop(running, host_boot)
        if trouble is not None:
            exc.add_note(trouble)
        raise
    trouble = _stop(running, host_boot)

    clean = all(r.ran and not r.unmet for r in results)
    receipt = TesterReceipt(
        build_id=build.build_id,
        fingerprint=fingerprint,
        status="PASS" if clean else "FAIL",
        results=results,
        reason="" if clean else "; ".join(r.item_id for r in results if r.unmet or not r.ran),
    )
    write_tester_receipt(qa_root, receipt)
    if trouble is not None:
        raise HostFailed(f"the Tester's receipt is written, but {trouble}")
    return receipt


def _same_limits(host_boot: HostBoot, boot_timeout_s: float, http_timeout_s: float) -> None:
    """On a host the boot and http timeouts are the host's (``host_boot.limits``):
    a different figure passed beside it is refused, never dropped unread."""
    given = {"boot_timeout_s": boot_timeout_s, "http_timeout_s": http_timeout_s}
    for name, value in given.items():
        own = getattr(host_boot.limits, name)
        if value != own:
            raise ValueError(
                f"{name} is {value} but the host's limits say {own}: the product was not booted"
            )


def _stop(
    running: Union[RunningProduct, HostedProduct], host_boot: Optional[HostBoot]
) -> Optional[str]:
    """Stop what booted: ``None`` once it is gone, otherwise why the container stays."""
    if host_boot is None:
        stop_product(running)
        return None
    return host_boot.remove(running)

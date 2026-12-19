"""The run through steps 5 to 9, end to end, under one run record.

``run_flow`` drives a run whose steps 2 to 4 are recorded
(``flow_run.record_planned``). Step 5 is ``flow_run.run_step5`` and step 6 is
``flow_run.run_step6``. Step 7 is ``build_round.run_step7_from_roles``, which
runs the moved CodeWhale Writer behind the approved plan and closes the build
from the Writer's declaration.
Step 8 is ``flow_run.run_step8`` and step 9 is ``flow_run.run_step9``.

Every model call of the run is built here from its own role setting
(``roles.role_call``, ``FLOW_<ROLE>_LLM_*``) and from nothing else: step 5's
plan review and step 6's QA lists are the Architect's, step 5's revise is the
Writer's, step 8's Grader is the grader's. The caller chooses no model; it
passes only ``env`` and ``post``. All three roles are read before any step
runs, so an unset role is refused by name and no step ran.

The driver decides nothing of its own. It follows the typed outcome each step
writes, as the spec's workflow says:
- a step-5 plan that is not approved ends the run;
- a step 7 whose round ended ``NOT_BUILT`` (its passes spent) ends the run
  ``not_built`` in the record, and step 8 does not run;
- a step-8 RETRY sends the round's outcome back to step 7;
- PASS goes on to step 9;
- HOLD ends the run.
The cap on rounds belongs to the record (``flow_run.require_next``) and to
the round (``qa_round``), not to this loop.

A run needs no host. Without ``host_boot`` every step-8 round boots the
product as a plain process, and the caller gives ``boot_timeout_s`` and
``http_timeout_s``. With a ``host_boot`` (``product_host.HostBoot``) every
round boots on it under its own limits (``host_boot.limits``), and the caller
gives no timeout. Each round's ``BOOT_RECEIPT.json`` names where it booted.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from app.factory.flow import build_receipt, build_round, build_selftest, flow_run, roles, runner
from app.factory.flow.llm import CallStopped, Post
from app.factory.flow.product_host import HostBoot, _positive_number
from app.factory.flow.step_events import StepEvents


def _step8_limits(
    host_boot: Optional[HostBoot], boot_timeout_s: Optional[float], http_timeout_s: Optional[float]
) -> Tuple[float, float]:
    """Step 8's boot and probe timeouts: the caller's with no host, the
    host's own limits with one. Checked before any step runs."""
    if host_boot is not None and not isinstance(host_boot, HostBoot):
        raise ValueError(
            f"host_boot must be a HostBoot, got a {type(host_boot).__name__}: no step ran"
        )
    if host_boot is None:
        for name, value in (("boot_timeout_s", boot_timeout_s), ("http_timeout_s", http_timeout_s)):
            _positive_number(name, value)
        return float(boot_timeout_s), float(http_timeout_s)  # type: ignore[arg-type]
    if (boot_timeout_s, http_timeout_s) != (None, None):
        raise ValueError("the host's limits set the step-8 timeouts, so give none: no step ran")
    return host_boot.limits.boot_timeout_s, host_boot.limits.http_timeout_s


def drive(
    chat_brief: Dict[str, Any],
    product_root: Path | str,
    qa_root: Path | str,
    store_root: Path | str,
    *,
    session_id: str,
    timeout_s: float,
    evidence_max_bytes: int,
    host_boot: Optional[HostBoot] = None,
    boot_timeout_s: Optional[float] = None,
    http_timeout_s: Optional[float] = None,
    env: Optional[Dict[str, str]] = None,
    post: Optional[Post] = None,
    tenant_store: Any = None,
    product_id: str = "",
) -> Dict[str, Any]:
    """Run a started run from the step its record takes next
    (``flow_run.next_step``) until no step comes next, and return the last
    record written. A fresh run starts at step 2; a run picked up again by
    Try again starts at the step it stopped on, with every recorded step kept.

    Every model call is given the owner's Stop (``build_receipt.stop_requested``
    on this product root), and the Stop is read again before each step. A
    stop ends the run as ``owner_stopped`` with the step it stopped in written
    to ``docs/FLOW_STOP.json``; nothing after it runs. Every step start, end,
    refusal and stop is one ledger line and one server log line
    (``step_events``). A step that raises any other error raises it unchanged
    after its refusal line, and the record is left as it was.

    What step 7 installs for the Factory's own runs of the product
    (``build_selftest.install_requirements``) is not kept past this call,
    however it ends. A step 8 that this call reaches without a step 7 of its
    own (Try again picking a run up at step 8) installs it first; an install
    that fails refuses that step 8 (``RequirementsNotInstalled``)."""
    root, qa, store = Path(product_root), Path(qa_root), Path(store_root)
    boot_s, http_s = _step8_limits(host_boot, boot_timeout_s, http_timeout_s)
    should_stop = partial(build_receipt.stop_requested, root)
    calls = {
        role: roles.role_call(role, env=env, post=post, should_stop=should_stop)
        for role in roles.ROLES
    }
    record = flow_run.load_flow_run(root)
    events = StepEvents(root, session_id, record["build_id"])
    steps: Dict[int, Callable[[], Any]] = {
        2: lambda: _planned(2),
        3: lambda: _planned(3),
        4: lambda: _planned(4),
        5: lambda: flow_run.run_step5(
            root, reviewer=calls["architect"], writer_revise=runner.writer_reviser(root, calls["writer"])
        ),
        6: lambda: flow_run.run_step6(root, qa, llm=calls["architect"]),
        7: lambda: build_round.run_step7_from_roles(
            root,
            qa,
            retry=flow_run.retry_outcome(root, qa),
            timeout_s=timeout_s,
            tenant_store=tenant_store,
            product_id=product_id,
        ),
        8: lambda: _step8(),
        9: lambda: flow_run.run_step9(root, qa, store),
    }

    def _step8() -> Any:
        if 7 not in ran:
            _install_for_step8(root, timeout_s)
        return flow_run.run_step8(
            root,
            qa,
            llm=calls["grader"],
            evidence_max_bytes=evidence_max_bytes,
            boot_timeout_s=boot_s,
            http_timeout_s=http_s,
            host_boot=host_boot,
        )

    def _planned(step: int) -> Any:
        runner.planned_step(
            step,
            chat_brief,
            workspace=root,
            store_root=store,
            architect_llm=calls["architect"],
            writer_llm=calls["writer"],
        )
        return flow_run.record_planned_step(root, step)

    ran: set[int] = set()
    try:
        # Bounded: a run never takes more steps than the record allows.
        for _ in range(flow_run.MOST_STEPS + 1):
            step = flow_run.next_step(record)
            if step is None:
                break
            before = record
            ran.add(step)
            record = _run_one(root, step, steps[step], events)
            if record["outcome"] in flow_run.STOPPED_OUTCOMES:
                break
            flow_run.require_progress(before, record, step)
            events.ended(step, record["steps"][-1]["status"])
    finally:
        build_selftest.remove_packages(root)
    return record


class RequirementsNotInstalled(RuntimeError):
    """The product's requirements did not install before a step 8 that had no
    step 7 of its own: the Tester would start a product that cannot import."""


def _install_for_step8(root: Path, timeout_s: float) -> None:
    """Install the product's requirements for step 8's runs of it, as step 7's
    close does; a failed install raises with the install's own facts."""
    installed = build_selftest.install_requirements(root, timeout_s)
    if installed is not None and installed.exit_code != 0:
        raise RequirementsNotInstalled(
            f"the product's requirements did not install before step 8 "
            f"(exit {installed.exit_code}, timed out: {installed.timed_out}): {' '.join(installed.argv)}"
        )


def _run_one(root: Path, step: int, work: Callable[[], Any], events: StepEvents) -> Dict[str, Any]:
    """Run one step after the Stop is read and its start is written, and give
    back the record as it stands: the stopped record on the owner's Stop; a
    step that raises anything else is written as refused and raises."""
    try:
        build_receipt.check_stop(root)
        events.started(step)
        work()
    except (CallStopped, build_receipt.OwnerStopped):
        return stop_run(root, step, events)
    except Exception as exc:
        events.refused(step, exc)
        raise
    return flow_run.load_flow_run(root)


def stop_run(product_root: Path, step: int, events: StepEvents) -> Dict[str, Any]:
    """End the run as ``owner_stopped`` in ``step``: the step's entry is not
    written, the open model call is closed, the stop is written to
    ``docs/FLOW_STOP.json`` and is one ledger and log line."""
    root = Path(product_root)
    build_receipt.set_model_call(root, open=False)
    record = flow_run.end_run(root, "owner_stopped")
    stop = build_receipt.stop_record(root)
    flow_run.write_flow_stop(
        root,
        kind="owner_stopped",
        step=step,
        by=stop.by if stop is not None else None,
        at=stop.at if stop is not None else None,
    )
    events.stopped(step, "owner_stopped")
    return record


def run_flow(
    product_root: Path | str,
    qa_root: Path | str,
    store_root: Path | str,
    *,
    host_boot: Optional[HostBoot] = None,
    boot_timeout_s: Optional[float] = None,
    http_timeout_s: Optional[float] = None,
    timeout_s: float,
    evidence_max_bytes: int,
    env: Optional[Dict[str, str]] = None,
    post: Optional[Post] = None,
    tenant_store: Any = None,
    product_id: str = "",
) -> Dict[str, Any]:
    """Run steps 5 to 9 and return the last run record written.

    ``tenant_store`` is the build owner's bound store handle
    (``tenant_bind.bind_tenant_store``) and ``product_id`` names the product in
    the worker's own record; both go to step 7's Writer worker unchanged. The
    worker refuses to run with no handle (``no_authenticated_tenant``)."""
    boot_timeout_s, http_timeout_s = _step8_limits(host_boot, boot_timeout_s, http_timeout_s)
    calls = {role: roles.role_call(role, env=env, post=post) for role in roles.ROLES}
    root, qa = Path(product_root), Path(qa_root)
    record = flow_run.run_step5(
        root,
        reviewer=calls["architect"],
        writer_revise=runner.writer_reviser(root, calls["writer"]),
    )
    if record["outcome"] != "running":
        return record
    flow_run.run_step6(root, qa, llm=calls["architect"])
    retry = None
    try:
        while True:
            record, _ = build_round.run_step7_from_roles(
                root,
                qa,
                retry=retry,
                timeout_s=timeout_s,
                tenant_store=tenant_store,
                product_id=product_id,
            )
            if record["outcome"] != "running":
                return record
            record, outcome = flow_run.run_step8(
                root,
                qa,
                llm=calls["grader"],
                evidence_max_bytes=evidence_max_bytes,
                boot_timeout_s=boot_timeout_s,
                http_timeout_s=http_timeout_s,
                host_boot=host_boot,
            )
            if outcome.status != "RETRY":
                break
            retry = outcome
    finally:
        # what step 7 installed for the Factory's own runs of the product is not kept past them
        build_selftest.remove_packages(root)
    if outcome.status == "PASS":
        record, _ = flow_run.run_step9(root, qa, Path(store_root))
    return record

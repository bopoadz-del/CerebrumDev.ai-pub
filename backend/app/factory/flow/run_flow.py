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
Writer's, step 8's Grader is the grader's, and whose a red of the first tests is, the
Architect says (``red_sorting``). The caller chooses no model; it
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
A step that raises an error of the Factory's own (a model that did not answer,
a reply no check could take, a file that could not be read) is run again by
the driver itself, as the user's Try again would run it: the record is as it
was and the steps before it are kept. Only when it fails after every wait too
does the run end. A verdict on the product is not an error and is never
repeated here.

The cap on rounds belongs to the record (``flow_run.require_next``) and to
the round (``qa_round``), not to this loop.

A run needs no host. Step 8 runs the code-generated Tester in-process against
a clean copy of the product (no server, no port); the caller gives one
``boot_timeout_s`` for that test run. Each round's ``BOOT_RECEIPT.json`` records
the in-process boot for the Store gate's environment check.
"""

from __future__ import annotations

import math
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.core.model_ladder import NOT_CONFIGURED, PAYMENT_REFUSED, ModelUnavailable
from app.factory.flow import approved_papers, build_receipt, build_round, build_selftest, flow_run, plan_audit, roles, runner
from app.factory.flow.beside_build import Beside, Left, SealFailed
from app.factory.flow.build_round import SEAL_STEP
from app.factory.flow.collector import seal_collection
from app.factory.flow.llm import CallStopped, Post
from app.factory.flow.step_events import StepEvents


def _step8_boot_timeout(boot_timeout_s: Optional[float]) -> float:
    """Step 8 runs the code-generated Tester in-process; it needs one positive
    timeout for the test run. Checked before any step runs."""
    if (
        not isinstance(boot_timeout_s, (int, float))
        or isinstance(boot_timeout_s, bool)
        or not math.isfinite(boot_timeout_s)
        or boot_timeout_s <= 0
    ):
        raise ValueError(f"boot_timeout_s must be a positive number, got {boot_timeout_s!r}: no step ran")
    return float(boot_timeout_s)


def drive(
    chat_brief: Dict[str, Any],
    product_root: Path | str,
    qa_root: Path | str,
    store_root: Path | str,
    *,
    session_id: str,
    timeout_s: float,
    evidence_max_bytes: int,
    boot_timeout_s: Optional[float] = None,
    env: Optional[Dict[str, str]] = None,
    post: Optional[Post] = None,
    tenant_store: Any = None,
    product_id: str = "",
    built: Optional[Callable[[], Any]] = None,
    inspection: bool = False,
    audit_s: float = 0.0,
    plan_faults: bool = False,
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
    (``step_events``). A step that raises any other error leaves the record as
    it was and is run again (``_run_until_done``); its last error is raised
    unchanged after its refusal line.

    ``built`` is called after each step 7 that recorded what it built.
    ``inspection`` has step 8 use the running product too (``_inspectors``).
    ``audit_s`` is how long the Architect has for his one audit of the approved plan's
    technical part (``plan_audit``). The Writer builds meanwhile: step 6 then goes on
    beside step 7 (``beside_build``). 0 is no audit, and step 6 then runs before step 7.
    ``plan_faults`` has step 5 go through a plan it passes once more for faults in the plan
    itself, before anything is built (``plan_review.ask_faults``).

    What step 7 installs for the Factory's own runs of the product
    (``build_selftest.install_requirements``) is not kept past this call,
    however it ends. A step 8 that this call reaches without a step 7 of its
    own (Try again picking a run up at step 8) installs it first; an install
    that fails refuses that step 8 (``RequirementsNotInstalled``)."""
    root, qa, store = Path(product_root), Path(qa_root), Path(store_root)
    boot_s = _step8_boot_timeout(boot_timeout_s)
    should_stop = partial(build_receipt.stop_requested, root)
    calls = {
        role: roles.role_call(role, env=env, post=post, should_stop=should_stop)
        for role in roles.ROLES
    }
    inspectors = _inspectors(calls, env, post, should_stop) if inspection else []
    record = flow_run.load_flow_run(root)
    events = StepEvents(root, session_id, record["build_id"])
    steps: Dict[int, Callable[[], Any]] = {
        2: lambda: _planned(2),
        3: lambda: _planned(3),
        4: lambda: _planned(4),
        5: lambda: flow_run.run_step5(
            root, reviewer=calls["architect"], writer_revise=runner.writer_reviser(root, calls["writer"]), plan_faults=plan_faults
        ),
        6: lambda: _seal_and_build() if audit_s > 0 else flow_run.run_step6(root, qa, llm=calls["architect"]),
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

    def _seal(side: Beside) -> None:
        """Beside the build: the audit with its note, then the lists from the locked plan."""
        plan_audit.audit_and_lock(root, qa, record["build_id"], llm=side.ask, limit_s=audit_s, should_stop=side.gone)
        side.note_is_there()
        if flow_run.next_step(flow_run.load_flow_run(root)) == SEAL_STEP:
            approved_papers.put_back(root, qa, record["build_id"])  # the Writer works meanwhile
            flow_run.run_step6(root, qa, llm=side.ask)

    def _seal_and_build() -> Any:
        side = Beside(calls["architect"], lambda side: _until_sealed(root, lambda: _seal(side), events, side.gone), should_stop)
        try:
            return build_round.run_step7_from_roles(
                root, qa, retry=None, timeout_s=timeout_s, tenant_store=tenant_store, product_id=product_id, beside=side
            )
        finally:
            side.leave()

    def _step8() -> Any:
        if 7 not in ran:
            _install_for_step8(root, timeout_s)
        return flow_run.run_step8(
            root,
            qa,
            llm=calls["grader"],
            evidence_max_bytes=evidence_max_bytes,
            boot_timeout_s=boot_s,
            inspector_llms=inspectors,
            architect=calls["architect"],
            models=roles.models(env),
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
        if step == runner.COLLECT_STEP:
            seal_collection(root, qa)
        return flow_run.record_planned_step(root, step)

    ran: set[int] = set()
    try:
        # Bounded: a run never takes more steps than the record allows.
        for _ in range(flow_run.MOST_STEPS + 1):
            step = flow_run.next_step(record)
            if step is None:
                break
            before = record
            # Beside the build, step 6 has lines of its own; the run stands at step 7.
            stands = build_round.BUILD_STEP if step == SEAL_STEP and audit_s > 0 else step
            ran.add(stands)
            try:
                record = _run_until_done(root, stands, steps[step], events)
            except SealFailed as exc:
                raise (exc.__cause__ or exc) from None
            if record["outcome"] in flow_run.STOPPED_OUTCOMES:
                break
            flow_run.require_progress(before, record, stands)
            events.ended(stands, record["steps"][-1]["status"])
            if stands == build_round.BUILD_STEP and built is not None:
                built()
    finally:
        build_selftest.remove_packages(root)
    return record


def _inspectors(
    calls: Dict[str, roles.RoleCall], env: Optional[Dict[str, str]], post: Optional[Post], should_stop: Callable[[], bool]
) -> List[roles.RoleCall]:
    """Who uses the running product in step 8: the Grader's model, in a call of its own so
    that what it used is counted by itself, then the second inspector where one is named."""
    calls["inspector"] = roles.role_call("grader", env=env, post=post, should_stop=should_stop)
    second = roles.second_inspector_call(env=env, post=post, should_stop=should_stop)
    if second is not None:
        calls["second_inspector"] = second
    seats = [calls[seat] for seat in ("inspector", "second_inspector") if seat in calls]
    for call in seats:
        call.conversation = True
    return seats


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


#: A step that raised is run again after each of these waits; the error of the run
#: after the last one ends the build. A provider that is busy or slow needs a moment.
WAITS_S = (15.0, 90.0)


def _is_final(error: BaseException) -> bool:
    """No repeat helps: a model with no account or key behind it stays so."""
    kind = error.kind if isinstance(error, ModelUnavailable) else ""
    return kind in (PAYMENT_REFUSED, NOT_CONFIGURED) or isinstance(error, (roles.RoleNotConfigured, SealFailed))


def _run_until_done(root: Path, step: int, work: Callable[[], Any], events: StepEvents) -> Dict[str, Any]:
    """Run one step, and again when it raised, once after each of ``WAITS_S``. Every run
    is one start and one refusal line, so the ledger shows each. The owner's
    Stop is heard while waiting."""
    for wait in WAITS_S:
        try:
            return _run_one(root, step, work, events)
        except Exception as exc:
            if _is_final(exc):
                raise
        build_receipt.set_model_call(root, open=False)
        _wait(root, wait)
    return _run_one(root, step, work, events)


def _wait(root: Path, seconds: float, gone: Callable[[], bool] = lambda: False) -> None:
    until = time.monotonic() + seconds
    while time.monotonic() < until and not build_receipt.stop_requested(root) and not gone():
        time.sleep(min(1.0, max(0.0, until - time.monotonic())))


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
    except SealFailed:
        raise  # step 6 wrote its own refusal
    except Exception as exc:
        events.refused(step, exc)
        raise
    return flow_run.load_flow_run(root)


def _until_sealed(root: Path, work: Callable[[], None], events: StepEvents, gone: Callable[[], bool]) -> None:
    """Step 6 beside the build: run again when it raised, as any step is, with its own
    lines in the ledger. A stop goes up as it is: the round beside it ends the run."""
    for wait in (*WAITS_S, None):
        try:
            build_receipt.check_stop(root)
            events.started(SEAL_STEP)
            work()
            events.ended(SEAL_STEP, "written")
            return
        except CallStopped:
            raise
        except Exception as exc:
            events.refused(SEAL_STEP, exc)
            if wait is None or _is_final(exc):
                raise SealFailed("the sealed lists were not written") from exc
        _wait(root, wait, gone)
        if gone():
            raise Left("the round this stood beside has ended")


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
    boot_timeout_s: Optional[float] = None,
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
    boot_timeout_s = _step8_boot_timeout(boot_timeout_s)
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
                architect=calls["architect"],
                models=roles.models(env),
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

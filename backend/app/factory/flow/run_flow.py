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

from pathlib import Path
from typing import Any, Dict, Optional

from app.factory.flow import build_round, build_selftest, flow_run, roles, runner
from app.factory.flow.llm import Post
from app.factory.flow.product_host import HostBoot, _positive_number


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
    if host_boot is not None and not isinstance(host_boot, HostBoot):
        raise ValueError(
            f"host_boot must be a HostBoot, got a {type(host_boot).__name__}: no step ran"
        )
    given = (boot_timeout_s, http_timeout_s)
    if host_boot is None:
        for name, value in zip(("boot_timeout_s", "http_timeout_s"), given):
            _positive_number(name, value)
    else:
        if given != (None, None):
            raise ValueError("the host's limits set the step-8 timeouts, so give none: no step ran")
        boot_timeout_s = host_boot.limits.boot_timeout_s
        http_timeout_s = host_boot.limits.http_timeout_s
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

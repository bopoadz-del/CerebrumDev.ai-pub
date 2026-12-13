"""The run through steps 5 to 9, end to end, under one run record.

``run_flow`` drives a run whose steps 2 to 4 are recorded
(``flow_run.record_planned``). Step 5 is ``flow_run.run_step5`` and step 6 is
``flow_run.run_step6``. Step 7 is ``build_round.run_step7_from_roles``, with the
Writer's and the coder sub-agent's calls built from their own role settings.
Step 8 is ``flow_run.run_step8`` and step 9 is ``flow_run.run_step9``.

The driver decides nothing of its own. It follows the typed outcome each step
writes, as the spec's workflow says:
- a step-5 plan that is not approved ends the run;
- a step-8 RETRY sends the round's outcome back to step 7;
- PASS goes on to step 9;
- HOLD ends the run.
The cap on rounds belongs to the record (``flow_run.require_next``) and to
the round (``qa_round``), not to this loop.

``host_boot`` (``product_host.HostBoot``) is where every step-8 round boots
the product, and each round's ``BOOT_RECEIPT.json`` names that host. A run
always has one: anything that is not a ``HostBoot``, ``None`` included, is
refused before any step runs, so a run never boots the product as a plain
process. The boot and http timeouts of step 8 are the host's own
(``host_boot.limits``); the run takes them from there and nowhere else.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from app.factory.flow import build_round, flow_run
from app.factory.flow.llm import Post
from app.factory.flow.product_host import HostBoot


def run_flow(
    product_root: Path | str,
    qa_root: Path | str,
    store_root: Path | str,
    *,
    reviewer: Any,
    writer_revise: Any,
    qa_llm: Any,
    grader_llm: Any,
    host_boot: HostBoot,
    max_turns: int,
    selftest_argv: List[str],
    timeout_s: float,
    evidence_max_bytes: int,
    env: Optional[Dict[str, str]] = None,
    post: Optional[Post] = None,
) -> Dict[str, Any]:
    """Run steps 5 to 9 and return the last run record written."""
    if not isinstance(host_boot, HostBoot):
        raise ValueError(
            f"host_boot must be a HostBoot, got a {type(host_boot).__name__}: no step ran"
        )
    root, qa = Path(product_root), Path(qa_root)
    record = flow_run.run_step5(root, reviewer=reviewer, writer_revise=writer_revise)
    if record["outcome"] != "running":
        return record
    flow_run.run_step6(root, qa, llm=qa_llm)
    retry = None
    while True:
        build_round.run_step7_from_roles(
            root,
            qa,
            retry=retry,
            max_turns=max_turns,
            selftest_argv=selftest_argv,
            timeout_s=timeout_s,
            env=env,
            post=post,
        )
        record, outcome = flow_run.run_step8(
            root,
            qa,
            llm=grader_llm,
            evidence_max_bytes=evidence_max_bytes,
            boot_timeout_s=host_boot.limits.boot_timeout_s,
            http_timeout_s=host_boot.limits.http_timeout_s,
            host_boot=host_boot,
        )
        if outcome.status != "RETRY":
            break
        retry = outcome
    if outcome.status == "PASS":
        record, _ = flow_run.run_step9(root, qa, Path(store_root))
    return record

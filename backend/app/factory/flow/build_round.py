"""Step 7 as one round of the run: the moved CodeWhale Writer under the run record.

``run_step7_round`` runs the moved Writer (``codewhale_worker.run_worker_job``)
behind the approved plan (``build_run.execution_handoff`` holds the one gate,
``plan_review.require_approved``). The Writer writes the product files and, at
the end of its pass, its close declaration (``close_declaration``: the start
command, the environment items and the self-test command). Code reads that file
and closes the build through ``build_run.close_build`` -- which runs the
declared self-test once in a clean process -- then records the round as the
run's step 7 (``flow_run.record_step7``), as ``run_step8`` records its own.

A pass that did not end well, or a pass that wrote to a Factory-owned file
(``factory_owned``, taken back), is **not** closed (R-b): the reason is a
named fact (``WorkerPassNotBuilt``), never a raw error, and no receipt is
recorded. The Factory-owned guard the old JSON loop ran each turn runs here
once around the whole pass, and again around the self-test the close runs.

A missing or malformed close declaration is a round that did not close: its
receipt is written ``NOT_BUILT`` from the product root with the refusal named
(``declaration_refused``) and no self-test run (none was declared), and it is
recorded as the run's step 7 like any other round.

The retry (orders section 12): after a step-8 round that asked for one, the
Writer gets only the failed behaviour as facts (``retry_facts``), never the
tests. The facts come from the round's own ``RoundOutcome.feedback`` (made by
code in ``qa_round``); its ``reasons`` are never read here. After a step-7
round that did not close (``NOT_BUILT``), the Writer gets that round's facts,
made by code from its build receipt (``not_built_facts``: the refused
declaration, the self-test command as run with its exit and the end of its
output, the manifest files missing, the environment ids not declared), never
the QA lists. The first round takes no facts; a retry takes exactly the
outcome of the last round. The cap on rounds is the record's
(``flow_run.require_next``).

``run_step7_from_roles`` builds the Writer from the moved CodeWhale worker; the
worker reads its own provider/model/key settings, and there is no coder
sub-agent role -- CodeWhale directs its own helpers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from app.factory.flow import build_run, close_declaration, factory_owned, flow_run
from app.factory.flow.architect_order import load_order
from app.factory.flow.build_receipt import NOT_BUILT, RECEIPT_RELPATH, BuildReceipt, make_receipt, write_receipt
from app.factory.flow.plan_review import require_approved
from app.factory.flow.codewhale_worker import WorkerReceipt, run_worker_job
from app.factory.flow.qa_round import RoundOutcome

RETRY_FACTS_PATH = Path(__file__).resolve().parent / "standards" / "retry_facts.json"
QA_STEP, BUILD_STEP = flow_run.RETRY

#: What the next step 7 takes after a round: the step-8 round's outcome after a
#: RETRY, or the build receipt of a step 7 that did not close.
Retry = Union[RoundOutcome, BuildReceipt]

#: ``(prompt, product_root) -> WorkerReceipt``. The moved CodeWhale Writer's
#: pass; a parameter so a run can drive it with a double (the chain test).
WriterJob = Callable[[str, Path], WorkerReceipt]


class RetryOutOfTurn(ValueError):
    """QA feedback that is not the outcome of the run's last step-8 round."""


class WorkerPassNotBuilt(RuntimeError):
    """The CodeWhale pass did not end in a closed build: a bad exit, or a write
    to a Factory-owned file. ``str(err)`` is the named fact."""


def rounds_run(record: Dict[str, Any]) -> int:
    """How many rounds the record holds: one per step 7."""
    return sum(entry["step"] == BUILD_STEP for entry in record["steps"])


def not_built_facts(receipt: BuildReceipt, path: Path = RETRY_FACTS_PATH) -> List[str]:
    """The facts of a round that did not close, made by code from its build
    receipt alone, each line from the ``not_built`` texts of ``path``: the
    refused close declaration, the self-test command as run with how it ended
    and the end of its output, the manifest files missing, the environment ids
    not declared. A field with no value gives no line; a receipt with no fact
    at all, or one that is BUILT, is refused."""
    if receipt.status != NOT_BUILT:
        raise RetryOutOfTurn(f"the build receipt of round {receipt.round} is {receipt.status}: it has no facts to send back")
    texts = json.loads(Path(path).read_text(encoding="utf-8"))["not_built"]
    lines: List[str] = []
    if receipt.declaration_refused is not None:
        lines.append(texts["declaration_refused"].format(fact=receipt.declaration_refused))
    test = receipt.selftest
    if test is not None and (test.exit_code != 0 or test.timed_out):
        argv = json.dumps(test.argv)
        if test.timed_out:
            lines.append(texts["selftest_timed_out"].format(argv=argv, seconds=test.seconds))
        elif test.exit_code is None:
            lines.append(texts["selftest_not_started"].format(argv=argv))
        else:
            lines.append(texts["selftest_exit"].format(argv=argv, exit_code=test.exit_code, seconds=test.seconds))
        if test.output_tail.strip():
            lines.append(texts["selftest_tail"].format(tail=test.output_tail.strip("\n")))
    if receipt.manifest_missing:
        lines.append(texts["manifest_missing"].format(paths=", ".join(receipt.manifest_missing)))
    if receipt.environment_missing:
        lines.append(texts["environment_missing"].format(ids=", ".join(receipt.environment_missing)))
    if not lines:
        raise RetryOutOfTurn(f"the build receipt of round {receipt.round} is {NOT_BUILT} with no fact that says why")
    return lines


def not_built_restart(path: Path = RETRY_FACTS_PATH) -> str:
    """The restart offer for a run that ended ``not_built``, for the user."""
    texts = json.loads(Path(path).read_text(encoding="utf-8"))["not_built"]
    return texts["restart"].format(rounds=flow_run.MAX_ROUNDS)


def _not_built_retry(record: Dict[str, Any], retry: Any, path: Path) -> List[str]:
    """The facts for the step 7 that follows a step 7 that did not close: the
    lead, then ``not_built_facts`` of that round's receipt, which must be passed."""
    done = rounds_run(record)
    if not isinstance(retry, BuildReceipt):
        raise RetryOutOfTurn(
            f"step 7 round {done} did not close: its build receipt must be passed, not a {type(retry).__name__}"
        )
    if retry.build_id != record["build_id"]:
        raise RetryOutOfTurn(
            f"the build receipt is of build {retry.build_id!r}, this run is build {record['build_id']!r}"
        )
    if retry.round != done:
        raise RetryOutOfTurn(f"the build receipt is of round {retry.round}, the last round run is {done}")
    lead = json.loads(Path(path).read_text(encoding="utf-8"))["not_built"]["lead"].format(round=done)
    return [lead, *not_built_facts(retry, path)]


def _check_outcome(record: Dict[str, Any], retry: Any) -> None:
    if not isinstance(retry, RoundOutcome):
        raise RetryOutOfTurn(
            f"the QA feedback is a {type(retry).__name__}, not a step-8 round outcome"
        )
    if isinstance(retry.round, bool) or not isinstance(retry.round, int):
        raise RetryOutOfTurn(f"the outcome's round {retry.round!r} is not a whole number")
    if not isinstance(retry.feedback, list) or not all(
        isinstance(line, str) and line.strip() for line in retry.feedback
    ):
        raise RetryOutOfTurn("the outcome's failed behaviour is not a list of non-empty text lines")
    for name, receipt in (("Tester", retry.tester), ("Grader", retry.grader)):
        if getattr(receipt, "build_id", None) != record["build_id"]:
            raise RetryOutOfTurn(
                f"the outcome's {name} receipt is of build {getattr(receipt, 'build_id', None)!r}, "
                f"this run is build {record['build_id']!r}"
            )


def retry_facts(
    record: Dict[str, Any], retry: Optional[Retry], path: Path = RETRY_FACTS_PATH
) -> List[str]:
    """The Writer's facts from the last round: after a step-8 RETRY, the lead
    line and the failed behaviour; after a step 7 that did not close, its lead
    and ``not_built_facts``. ``[]`` for the first round, which has no round
    before it."""
    last = record["steps"][-1] if record["steps"] else None
    if last is not None and last["step"] == BUILD_STEP:
        return _not_built_retry(record, retry, path)
    if retry is not None:
        _check_outcome(record, retry)
    if last is None or last["step"] != QA_STEP:
        if retry is not None:
            raise RetryOutOfTurn(
                "no step-8 round has run in this build: there is no QA feedback to give"
            )
        return []
    done = rounds_run(record)
    if retry is None:
        raise RetryOutOfTurn(f"step 8 round {done} ran last: its outcome must be passed")
    if last["status"] != "RETRY" or retry.status != "RETRY":
        raise RetryOutOfTurn(
            f"step 8 round {done} is recorded {last['status']} and the outcome is {retry.status}: "
            "step 7 runs again only after a RETRY"
        )
    if retry.round != done:
        raise RetryOutOfTurn(
            f"the outcome is of step 8 round {retry.round}, the last round run is {done}"
        )
    if not retry.feedback:
        raise RetryOutOfTurn(f"step 8 round {done} asked for a retry with no failed behaviour")
    lead = json.loads(Path(path).read_text(encoding="utf-8"))["lead"].format(round=done)
    return [lead, *retry.feedback]


def close_refused(root: Path, *, build_id: str, round: int, fact: str) -> BuildReceipt:
    """Close a round whose close declaration was refused: its receipt, written
    ``NOT_BUILT`` from the product root's own facts (``make_receipt``), names
    the refusal; no self-test runs, because no command was declared, and no
    start or environment entry is taken. Only for an approved plan
    (``require_approved``), as ``build_run.close_build``."""
    require_approved(root)
    ledger = build_run.open_ledger(root)
    receipt = make_receipt(
        root,
        build_id=build_id,
        round=round,
        selftest=None,
        start=None,
        environment=[],
        declaration_refused=fact,
        dispatches=ledger.dispatches,
        takeovers=ledger.takeovers(),
    )
    write_receipt(root, receipt)
    return receipt


def _ended_well(receipt: WorkerReceipt) -> bool:
    """The CodeWhale pass ended in a product worth closing: a completed status
    and no error. Anything else is never closed as built."""
    return receipt.status == "completed" and not receipt.error


def run_step7_round(
    product_root: Path | str,
    qa_root: Path | str,
    *,
    writer_job: WriterJob,
    retry: Optional[Retry],
    timeout_s: float,
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """Run one step-7 round: the Writer's pass, then the close from its
    declaration (or, when the declaration is refused, a ``NOT_BUILT`` receipt
    that names why); record it as the run's step 7 and return record and receipt."""
    root, qa = Path(product_root), Path(qa_root)
    record = flow_run.load_flow_run(root)
    flow_run.require_next(record, 7, max_rounds=flow_run.MAX_ROUNDS)
    facts = retry_facts(record, retry)
    prompt = flow_run.check_blind(
        build_run.execution_handoff(
            root, facts=[*close_declaration.declaration_instructions(load_order(root).level), *facts]
        ),
        qa,
        root,
    )
    # The Factory-owned files are pinned before the pass. Any write the pass --
    # or, below, the declared self-test -- makes to one is taken back, and a
    # pass that touched one is never closed as built. This is the guard the old
    # JSON loop ran each turn (``factory_owned``), now run once around the whole
    # CodeWhale pass: CodeWhale writes files, so code polices the Factory's own.
    owned = factory_owned.owned_record(root)
    kept = factory_owned.owned_copy(root, owned)
    receipt_w = writer_job(prompt, root)
    refused = factory_owned.refuse_changes(root, owned, kept)
    if not _ended_well(receipt_w):
        raise WorkerPassNotBuilt(
            f"the CodeWhale pass did not end well (status={receipt_w.status!r}, "
            f"reason={receipt_w.termination_reason or '-'}): the build is not closed"
        )
    if refused:
        raise WorkerPassNotBuilt(
            "the pass changed Factory-owned files, which were taken back; the build "
            "is not closed: " + "; ".join(refused)
        )
    try:
        declaration = close_declaration.read_close_declaration(root)
    except close_declaration.CloseDeclarationError as exc:
        receipt = close_refused(
            root,
            build_id=record["build_id"],
            round=rounds_run(record) + 1,
            fact=close_declaration.declaration_fact(exc),
        )
        return flow_run.record_step7(root), receipt
    try:
        receipt = build_run.close_build(
            root,
            build_id=record["build_id"],
            round=rounds_run(record) + 1,
            start=declaration.start,
            environment=list(declaration.environment),
            selftest_argv=declaration.test_command,
            timeout_s=timeout_s,
        )
    finally:
        refused = factory_owned.refuse_changes(root, owned, kept)
    if refused:
        (root / RECEIPT_RELPATH).unlink(missing_ok=True)
        raise WorkerPassNotBuilt(
            "the self-test changed Factory-owned files, which were taken back; the "
            "build is not closed: " + "; ".join(refused)
        )
    return flow_run.record_step7(root), receipt


def run_step7_from_roles(
    product_root: Path | str,
    qa_root: Path | str,
    *,
    retry: Optional[Retry],
    timeout_s: float,
    tenant_store: Any = None,
    product_id: str = "",
    progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """``run_step7_round`` with the Writer built from the moved CodeWhale worker.
    The worker reads its own settings; no model role is passed and there is no
    coder sub-agent."""

    def writer_job(prompt: str, root: Path) -> WorkerReceipt:
        return run_worker_job(
            prompt,
            root,
            tenant_store=tenant_store,
            timeout_s=timeout_s,
            product_id=product_id,
            progress=progress,
        )

    return run_step7_round(
        product_root,
        qa_root,
        writer_job=writer_job,
        retry=retry,
        timeout_s=timeout_s,
    )

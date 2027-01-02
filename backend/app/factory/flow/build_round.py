"""Step 7 as one round of the run: the moved CodeWhale Writer under the run record.

``run_step7_round`` runs the moved Writer (``codewhale_worker.run_worker_job_with_stall_retry``:
a pass that goes silent is stopped and started once more on the same files)
behind the approved plan (``build_run.execution_handoff`` holds the one gate,
``plan_review.require_approved``). The Writer writes the product files and, at
the end of its pass, its close declaration (``close_declaration``: the start
command, the environment items and the self-test command). Code reads that file
and closes the build through ``build_run.close_build`` -- which runs the
declared self-test once in a clean process -- then records the round as the
run's step 7 (``flow_run.record_step7``), as ``run_step8`` records its own.

A pass that did not end well, a missing or malformed close declaration, or a
pass that wrote to a Factory-owned file (``factory_owned``, taken back) is
**not** closed as built (R-b): the reason is a named fact for the Writer
(``WorkerPassNotBuilt``), never a raw error, and no receipt is recorded. The
Factory-owned guard the old JSON loop ran each turn runs here once around the
whole pass, and again around the self-test the close runs.

The retry (orders section 12): after a step-8 round that asked for one, the
Writer gets only the failed behaviour as facts (``retry_facts``), never the
tests. The facts come from the round's own ``RoundOutcome.feedback`` (made by
code in ``qa_round``); its ``reasons`` are never read here. The first round
takes no QA feedback; a retry takes exactly the outcome of the last step-8
round. It starts from the product on disk, and says so.

The second look: a build that closed with rows of its sheet untested goes to the
Writer once more (``_look_again``), after the product is copied (``second_look``).
A look that does not close the build changes nothing: the copy is put back and the
build goes on as it closed. It takes none of the ``CLOSE_PASSES`` and ends no build. The cap on rounds is the record's (``flow_run.require_next``).

``run_step7_from_roles`` builds the Writer from the moved CodeWhale worker; the
worker reads its own provider/model/key settings, and there is no coder
sub-agent role -- CodeWhale directs its own helpers.
"""

from __future__ import annotations

import json
import logging
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.factory.flow import (
    approved_papers,
    build_run,
    close_declaration,
    factory_owned,
    flow_run,
    own_files,
    page_findings,
    page_walk,
    plan_audit,
    plan_review,
    second_look,
    store_gate,
    writer_continuation,
    writer_note,
)
from app.factory.flow.architect_order import load_order
from app.factory.flow.beside_build import Beside
from app.factory.flow.build_receipt import BUILT, RECEIPT_RELPATH, BuildReceipt, ReceiptError, load_receipt, write_receipt
from app.factory.flow.build_selftest import install_requirements
from app.factory.flow.codewhale_worker import WorkerReceipt, WorkerWallTimeout, run_worker_job_with_stall_retry
from app.factory.flow.grader import WORKSPACE_DIRS
from app.factory.flow.ledger import Ledger, StepEvent
from app.factory.flow.prompt import WriterPrompt
from app.factory.flow.qa_round import RoundOutcome

logger = logging.getLogger("cerebrumdev.factory.flow")

RETRY_FACTS_PATH = Path(__file__).resolve().parent / "standards" / "retry_facts.json"
SEAL_STEP = 6
BUILD_STEP = 7
QA_STEP = 8
#: Passes the Writer has to close one step-7 round: a pass that is not closed
#: as built is returned to him once, with the facts, before the round ends.
CLOSE_PASSES = 2
#: How a line of the walk reads among the notes of a closed build.
ON_THE_PAGES = "On the pages:"
NOTE_NOT_READ = "The Writer closed the build without saying that he read the note he was sent"
#: How much of the self-test's output the Writer is shown when it was red.
NOT_BUILT_TAIL_CHARS = 2000
NOT_CLOSED_LEAD = json.loads(RETRY_FACTS_PATH.read_text(encoding="utf-8"))["not_closed_lead"]
SHEET_LEAD = json.loads(RETRY_FACTS_PATH.read_text(encoding="utf-8"))["sheet_lead"]
WALK_LEAD = json.loads(RETRY_FACTS_PATH.read_text(encoding="utf-8"))["walk_lead"]


def not_built_restart(path: Path = RETRY_FACTS_PATH) -> str:
    """The restart offer, for the user, of a run that ended ``not_built``: a
    step-7 round spent its ``CLOSE_PASSES`` passes without closing the build."""
    return json.loads(Path(path).read_text(encoding="utf-8"))["not_built_restart"].format(passes=CLOSE_PASSES)

#: ``(prompt, product_root) -> WorkerReceipt``. The moved CodeWhale Writer's
#: pass; a parameter so a run can drive it with a double (the chain test).
WriterJob = Callable[[str, Path], WorkerReceipt]


class RetryOutOfTurn(ValueError):
    """QA feedback that is not the outcome of the run's last step-8 round."""


class WorkerPassNotBuilt(RuntimeError):
    """The CodeWhale pass did not end in a closed build: a bad exit, or a
    missing/invalid close declaration. ``str(err)`` is the named fact worded
    for the Writer."""


class ToldOnce(WorkerPassNotBuilt):
    """The close declaration does not name the note in force, or its walk cannot be done as
    it is written: the Writer is told once, and it is not taken from his passes."""


class PaperNotRight(WorkerPassNotBuilt):
    """The close declaration is there and is not of the form. The product may be sound, so the
    first time it is not taken from the Writer's passes."""


class StartDiffers(PaperNotRight):
    """The paper is of the form, and its start is not the Dockerfile's. That is another thing than
    the form and is said once for itself."""


#: In the QA root: why the last pass of a round was refused, when no receipt says it.
REFUSED_NAME = "not_closed.json"


def _keep_refusal(qa: Path, record: Dict[str, Any], why: str) -> None:
    said = {"build_id": record["build_id"], "round": rounds_run(record) + 1, "why": why}
    (qa / REFUSED_NAME).write_text(json.dumps(said), encoding="utf-8")


def _kept_refusal(qa: Path, record: Dict[str, Any]) -> List[str]:
    """What this very round was refused for before the run was gone on with."""
    try:
        said = json.loads((qa / REFUSED_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [said["why"]] if (said["build_id"], said["round"]) == (record["build_id"], rounds_run(record) + 1) else []


def _only_the_paper(receipt: BuildReceipt) -> bool:
    """All is there and green, and the declaration alone keeps the build open."""
    test = receipt.selftest
    return bool(receipt.environment_missing) and not receipt.manifest_missing and test.exit_code == 0 and not test.timed_out


def rounds_run(record: Dict[str, Any]) -> int:
    """How many step-8 rounds the record holds."""
    return sum(flow_run.is_round(entry) for entry in record["steps"])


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
    record: Dict[str, Any], retry: Optional[RoundOutcome], path: Path = RETRY_FACTS_PATH
) -> List[str]:
    """The Writer's facts from the last step-8 round: the lead line, then the
    failed behaviour. ``[]`` for the first round, which has no QA round before it."""
    if retry is not None:
        _check_outcome(record, retry)
    last = flow_run.asked_by(record) or (record["steps"][-1] if record["steps"] else None)
    if last is None or last["step"] not in (QA_STEP, flow_run.LAST_STEP):
        if retry is not None:
            raise RetryOutOfTurn(
                "no step-8 round has run in this build: there is no QA feedback to give"
            )
        return []
    done = rounds_run(record)
    if retry is None:
        raise RetryOutOfTurn(f"step 8 round {done} ran last: its outcome must be passed")
    if flow_run.asked_by(record) is None or retry.status != "RETRY":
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
    lead = json.loads(Path(path).read_text(encoding="utf-8"))["gate_lead" if last["step"] == flow_run.LAST_STEP else "lead"].format(round=done)
    return [lead, *retry.feedback]


def _ended_well(receipt: WorkerReceipt) -> bool:
    """The CodeWhale pass ended in a product worth closing: a completed status
    and no error. Anything else is never closed as built."""
    return receipt.status == "completed" and not receipt.error


def not_built_facts(receipt: BuildReceipt) -> List[str]:
    """Why the close left the build not built, read from its receipt: the
    self-test as the Factory ran it, the planned files not on disk, the
    environment items with no file declared. Facts only."""
    lines: List[str] = []
    test = receipt.selftest
    if test.timed_out or test.exit_code != 0:
        ended = "did not finish in time" if test.timed_out else f"ended with exit {test.exit_code}"
        lines.append(
            f"The Factory ran {json.dumps(test.argv)} from the product root and it {ended}. "
            f"The end of its output:\n{test.output_tail[-NOT_BUILT_TAIL_CHARS:]}"
        )
    if receipt.manifest_missing:
        lines.append("Files of the plan's manifest that are not on disk: " + ", ".join(receipt.manifest_missing))
    if receipt.environment_missing:
        lines.append(
            "These entries under environment in your close declaration are not as asked (one entry for each item, each of its paths a "
            "file that is on disk and in the plan's file manifest, and no item that was not asked for): " + ", ".join(receipt.environment_missing)
        )
    return lines


def _close_pass(
    root: Path,
    qa: Path,
    record: Dict[str, Any],
    receipt_w: Any,
    owned: Any,
    kept: Any,
    timeout_s: float,
    note_in: Optional[Path] = None,
    walk: bool = False,
    start_told: bool = False,
) -> BuildReceipt:
    """Close the build from the pass just made; a pass that cannot be closed is
    a named fact (``WorkerPassNotBuilt``). ``note_in`` is the QA root when the note
    in force must have been read; ``walk``, that the walk must be one that can be done (``ToldOnce``).
    ``start_told``: that the start differs from the Dockerfile was said, or may be, and is now the Store gate's."""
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
        there = (root / close_declaration.CLOSE_DECLARATION_RELPATH).is_file()
        raise (PaperNotRight if there else WorkerPassNotBuilt)(close_declaration.declaration_fact(exc)) from exc
    left = writer_note.unread(root, note_in, record["build_id"]) if note_in is not None else None
    told = [*([left] if left is not None else []), *(page_walk.form_faults(root) if walk else [])]
    if told:
        raise ToldOnce("\n".join(told))
    differs = "" if start_told else store_gate.start_differs(root, declaration.start.argv)
    if differs:
        raise StartDiffers(differs)
    _refuse_links(root)
    try:
        receipt = build_run.close_build(
            root,
            build_id=record["build_id"],
            round=rounds_run(record) + 1,
            start=declaration.start,
            environment=list(declaration.environment),
            selftest_argv=declaration.test_command,
            timeout_s=timeout_s,
            papers_back=partial(approved_papers.put_back, root, qa, record["build_id"]),
        )
    finally:
        refused = factory_owned.refuse_changes(root, owned, kept)
    if refused:
        (root / RECEIPT_RELPATH).unlink(missing_ok=True)
        raise WorkerPassNotBuilt(
            "the self-test changed Factory-owned files, which were taken back; the "
            "build is not closed: " + "; ".join(refused)
        )
    _refuse_links(root)
    return receipt


def _refuse_links(root: Path) -> None:
    foreign = own_files.not_its_own(root, WORKSPACE_DIRS)
    if foreign:
        (root / RECEIPT_RELPATH).unlink(missing_ok=True)
        raise WorkerPassNotBuilt(
            "these are links or second names of a file, and a product is handed over as files of its own; "
            "write each as a file itself, or take it away: " + ", ".join(foreign[:20])
        )


def _continued(
    prompt: WriterPrompt, root: Path, label: str = "", lead: Sequence[str] = writer_continuation.GO_ON
) -> WriterPrompt:
    """The same brief with what an earlier pass already did: that it did comes first, then the
    facts of this pass, then the list, which can be hundreds of lines long. The
    list is the Writer's own files and test record, so he holds it."""
    done = writer_continuation.render_done_section(
        writer_continuation.done_steps(root),
        writer_continuation.done_files(root),
        pass_label=label,
        failing=writer_continuation.failing_tests(root),
        lead=lead,
    )
    if not done:
        return prompt
    said = 3 if label else 2  # the lead's two lines, and which pass it is between them
    head, listed = "\n".join(done.split("\n")[:said]) + "\n\n", "\n".join(done.split("\n")[said:])
    at, held_at = prompt.after_facts
    more = WriterPrompt(head + prompt[:at] + listed + prompt[at:])
    more.held = head + prompt.held[:held_at] + listed + prompt.held[held_at:]
    more.after_facts = (len(head) + at, len(head) + held_at)
    return more


def _coder_pass(writer_job: WriterJob, prompt: WriterPrompt, root: Path, qa: Path) -> WorkerReceipt:
    """One pass of the Writer; a pass cut by its time limit while it was still
    working goes on in a fresh one on the same files, at most
    ``writer_continuation.max_writer_passes`` in all. A cut pass that was not
    working, or the last one allowed, ends the step as before. Each further
    pass is a step 7 start in the ledger, with which pass it is and why."""
    limit = writer_continuation.max_writer_passes()
    brief, passes = prompt, 1
    while True:
        try:
            return writer_job(prompt, root)
        except WorkerWallTimeout:
            decision = writer_continuation.decide(
                passes_done=passes,
                max_passes=limit,
                progress=writer_continuation.progress_on_disk(
                    root, now=time.time(), window_s=writer_continuation.progress_window_s()
                ),
                staging_kept=root.is_dir(),
            )
            if not decision.go:
                raise
            passes = decision.pass_next
            label = f"pass {passes} of {limit}"
            Ledger(root).append(BUILD_STEP, StepEvent.started, f"{label}: {decision.reason}")
            prompt = flow_run.check_blind(_continued(brief, root, label), qa, root)


def _put_back(root: Path, qa: Path, timeout_s: float) -> BuildReceipt:
    """The build as it first closed: its files, its receipt and, for the Factory's own
    runs of it, its requirements."""
    second_look.put_back(root, qa)
    _install_again(root, timeout_s)
    return load_receipt(root)


def _install_again(root: Path, timeout_s: float) -> None:
    installed = install_requirements(root, timeout_s)
    if installed is not None and installed.exit_code != 0:
        raise WorkerPassNotBuilt(f"the product's requirements did not install again (exit {installed.exit_code})")


def _look_again(
    writer_job: WriterJob, root: Path, qa: Path, record: Dict[str, Any], closed: BuildReceipt,
    facts: List[str], owned: Any, kept: Any, timeout_s: float, why: str,
) -> BuildReceipt:
    """One more pass of the Writer on a build that closed, with what his sheet lacks and
    what his walk met.
    Whatever goes wrong in it, the build is the one that closed before; only the owner's
    Stop still stops the run, and the next run finds the copy."""
    try:
        second_look.keep(root, qa, closed)
    except OSError as exc:  # no copy, no look: nothing is changed that cannot be put back
        logger.warning("flow second look not started, no copy: %s", type(exc).__name__)
        return closed
    Ledger(root).append(BUILD_STEP, StepEvent.started, f"second look: {why}")
    try:
        prompt = build_run.execution_handoff(root, facts=facts)
        prompt = flow_run.check_blind(_continued(prompt, root, lead=writer_continuation.ON_DISK), qa, root)
        stood = closed.start is not None and bool(store_gate.start_differs(root, closed.start.argv))
        again = _close_pass(root, qa, record, writer_job(prompt, root), owned, kept, timeout_s, qa, start_told=stood)
        if again.status == BUILT:
            return again
    except Exception as exc:  # noqa: BLE001 — a look that fails is no failure of the build
        logger.warning("flow second look did not close: %s", type(exc).__name__)
    except BaseException:
        second_look.put_back(root, qa)
        raise
    return _put_back(root, qa, timeout_s)


def run_step7_round(
    product_root: Path | str,
    qa_root: Path | str,
    *,
    writer_job: WriterJob,
    retry: Optional[RoundOutcome],
    timeout_s: float,
    beside: Optional[Beside] = None,
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """Run one step-7 round: the Writer's pass, then the close from its
    declaration; record it as the run's step 7 and return record and receipt.
    ``beside`` is what goes on while he builds, in the first round (``beside_build``):
    the plan's audit with its note, and step 6."""
    root, qa = Path(product_root), Path(qa_root)
    record = flow_run.load_flow_run(root)
    sealed = any(entry["step"] == SEAL_STEP for entry in record["steps"])
    flow_run.require_next(record, BUILD_STEP if beside is None or sealed else SEAL_STEP, max_rounds=flow_run.MAX_ROUNDS)
    approved_papers.stand(root, qa, record["build_id"])
    given_job = writer_job

    def writer_job(prompt: str, root: Path) -> WorkerReceipt:
        try:
            return given_job(prompt, root)
        finally:  # whatever ended the pass, what comes next reads the papers as they were approved
            approved_papers.put_back(root, qa, record["build_id"])

    facts = retry_facts(record, retry) or flow_run.unjudged_facts(record)
    own_files.make_way(root / store_gate.GATE_RELPATH)
    (root / store_gate.GATE_RELPATH).unlink(missing_ok=True)  # it quotes the Grader's notes; the QA root keeps it
    if retry is not None and retry.notes:
        writer_note.deliver(root, qa, record["build_id"], by=f"grader {retry.round}", lines=[f"- {note}" for note in retry.notes],
                            heading=f"From the Grader, after round {retry.round}: seen in the product, and no reason it came back")
    writer_note.stand(root, qa, record["build_id"])

    def instructions() -> List[str]:
        awaited = beside is not None and not writer_note.has(qa, record["build_id"], plan_audit.BY)
        return [*(writer_note.coming() if awaited else writer_note.instructions(qa, record["build_id"])),
                *page_walk.instructions(root), *close_declaration.declaration_instructions(load_order(root).level)]

    # The Factory-owned files are pinned before the first pass. Any write a pass
    # -- or the declared self-test -- makes to one is taken back, and a pass
    # that touched one is never closed as built. This is the guard the old
    # JSON loop ran each turn (``factory_owned``), now run around each whole
    # CodeWhale pass: CodeWhale writes files, so code polices the Factory's own.
    if second_look.kept(qa, record["build_id"], rounds_run(record) + 1):
        # This round had closed, and its second look was cut off: it goes on as it closed.
        return _recorded(root, qa, _put_back(root, qa, timeout_s), beside=beside)
    if _closed_unrecorded(root, record):
        # It closed, and the run ended before it could be recorded: nothing is built again.
        _install_again(root, timeout_s)
        return _recorded(root, qa, load_receipt(root), beside=beside)
    owned = factory_owned.owned_record(root)
    kept = factory_owned.owned_copy(root, owned)
    # Gone on with after a round that did not close: the facts it ended with come first.
    unclosed = bool(record["steps"]) and record["steps"][-1]["step"] == BUILD_STEP
    why = _kept_refusal(qa, record) or (not_built_facts(load_receipt(root)) if unclosed else [])
    not_closed: List[str] = [NOT_CLOSED_LEAD, *why] if why else []
    # A pass that did all but read the note, or wrote a walk nobody can do, comes back once for
    # it, and that one is not taken from his passes. Still open, it is said on the closed build.
    # So does one whose paper alone was not right, once in the round, and once where its start is not the Dockerfile's.
    attempt, passes, note_in, paper_told, start_told = 0, CLOSE_PASSES, qa, False, False
    while True:
        attempt += 1
        last = attempt == passes
        prompt = build_run.execution_handoff(root, facts=[*not_closed, *facts, *instructions()])
        if facts:
            prompt = _continued(prompt, root, lead=writer_continuation.ON_DISK)
        prompt = flow_run.check_blind(prompt, qa, root)
        if beside is not None:
            beside.start()
        # A pass the owner stops still has its writes to the Factory's own
        # files taken back, so a run picked up again starts from the
        # Factory's copies; a pass that returns is checked in ``_close_pass``.
        try:
            receipt_w = _coder_pass(writer_job, prompt, root, qa)
            if beside is not None:
                beside.wait_note()
        except BaseException:
            factory_owned.refuse_changes(root, owned, kept)
            raise
        try:
            receipt = _close_pass(root, qa, record, receipt_w, owned, kept, timeout_s, note_in, walk=note_in is not None, start_told=start_told)
        except ToldOnce as exc:
            passes, note_in = passes + 1, None
            not_closed = [NOT_CLOSED_LEAD, str(exc)]
            continue
        except WorkerPassNotBuilt as exc:
            not_closed = [NOT_CLOSED_LEAD, str(exc)]
            if isinstance(exc, StartDiffers):  # raised only while it was not told
                passes, start_told = passes + 1, True
            elif isinstance(exc, PaperNotRight) and not paper_told:
                passes, paper_told = passes + 1, True
            elif last:
                _keep_refusal(qa, record, str(exc))
                raise
            continue
        if receipt.status != BUILT and _only_the_paper(receipt) and not paper_told:
            passes, paper_told = passes + 1, True
        elif receipt.status == BUILT or last:
            break
        not_closed = [NOT_CLOSED_LEAD, *not_built_facts(receipt)]
    gaps = close_declaration.sheet_gaps(root, build_run.sheet_rows(root), build_run.uncalled_rows(root)) if receipt.status == BUILT else []
    walked = page_walk.seen(root, receipt, report=qa / page_findings.NAME) if receipt.status == BUILT else []
    if gaps or walked:
        told = [*([SHEET_LEAD, *gaps] if gaps else []), *([WALK_LEAD, *walked] if walked else []), *instructions()]
        why = " and ".join([*(["rows of the sheet have no test"] if gaps else []), *(["the walk met something"] if walked else [])])
        return _recorded(root, qa, _look_again(writer_job, root, qa, record, receipt, told, owned, kept, timeout_s, why), beside=beside)
    return _recorded(root, qa, receipt, walked, beside)


def _recorded(
    root: Path, qa: Path, receipt: BuildReceipt, walked: Optional[List[str]] = None, beside: Optional[Beside] = None
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """Write on the receipt what the sheet leaves open and what the walk still meets,
    let the copy go and record the round, once step 6 is recorded. ``walked`` is what the walk met on these very
    files, where it was just done; after a second look it is done again."""
    if receipt.status == BUILT:
        left = close_declaration.sheet_notes(root, build_run.sheet_rows(root), build_run.uncalled_rows(root))
        walked = page_walk.seen(root, receipt, report=qa / page_findings.NAME) if walked is None else walked
        note = writer_note.unread(root, qa, receipt.build_id)
        left += [NOTE_NOT_READ] if note is not None else []
        plan = plan_review.fault_lines(plan_review.load_review(root)) + plan_audit.open_lines(qa, receipt.build_id)
        left += plan
        receipt = receipt.model_copy(update={"sheet_open": [*left, *(f"{ON_THE_PAGES} {said}" for said in walked)], "plan_open": plan})
        write_receipt(root, receipt)
    second_look.drop(qa)
    (qa / REFUSED_NAME).unlink(missing_ok=True)
    if beside is not None:
        beside.wait_sealed()
    return flow_run.record_step7(root), receipt


def _closed_unrecorded(root: Path, record: Dict[str, Any]) -> bool:
    """This round's build stands closed on disk and no entry of the record is of it."""
    try:
        receipt = load_receipt(root)
    except ReceiptError:  # none, or none that can be read
        return False
    named = {file["sha256"] for entry in record["steps"] if entry["step"] == BUILD_STEP for file in entry["files"]}
    of_this_round = receipt.build_id == record["build_id"] and receipt.round == rounds_run(record) + 1
    return of_this_round and receipt.status == BUILT and plan_review.sha256_of(root / RECEIPT_RELPATH) not in named


def run_step7_from_roles(
    product_root: Path | str,
    qa_root: Path | str,
    *,
    retry: Optional[RoundOutcome],
    timeout_s: float,
    tenant_store: Any = None,
    product_id: str = "",
    progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    beside: Optional[Beside] = None,
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """``run_step7_round`` with the Writer built from the moved CodeWhale worker.
    The worker reads its own settings; no model role is passed and there is no
    coder sub-agent."""

    def writer_job(prompt: str, root: Path) -> WorkerReceipt:
        return run_worker_job_with_stall_retry(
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
        beside=beside,
    )

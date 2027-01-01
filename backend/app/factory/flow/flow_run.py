"""The run through steps 2 to 9: the run record (``docs/FLOW_RUN.json``).

The record is the fact of where one build stands: the build id minted once
per build, the outcome, and one entry per step that ran, in order. A step may
appear only after the step before it has appeared (the sequential gates of the
spec): each entry is the step right after the one before it (2 first, then
3 to 9), so a step never runs twice and never runs again once a later step
has run. The one exception is the retry the spec names: after step 8, step 7
runs again, then step 8 again on the SAME lists. The retry is capped: once
``max_rounds`` step-8 rounds have run, step 7 does not come back (the step 8
rule: HOLD after at most that many rounds). The run passes ``MAX_ROUNDS``.

The record lives in the product root, which the Writer can read, so an entry
holds only the step, its status, and the files that carry the step's result,
each named with its sha256 (``files``: a list of ``{file, sha256}``; step 8
names the Tester's and the Grader's receipts, every other step one file).
Any other key is refused: no seed and no QA item text can be carried here
(the Blind Rule).

Steps 2 to 4 (``runner.run``, through step 4) are recorded by
``record_planned`` from the files they wrote: the Architect's order, the
build brief and the Writer's work plan. Step 5
(``plan_review.review_plan``) is called by ``run_step5`` and step 6
(``qa_brief.write_qa_brief``) by ``run_step6``. The step-7 round that
``build_run.close_build`` closed is recorded by ``record_step7`` from its
receipt. Step 8 (``qa_round.run_qa_round``) is called by ``run_step8`` and
step 9 (``store_gate.run_store_gate``) by ``run_step9``. Every prompt the run hands to
the Writer at step 7 (``build_run.execution_handoff``) passes ``check_blind`` first.
"""
from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.factory.flow import architect_order, build_facts, build_receipt, build_run, grader, plan_review, qa_brief
from app.factory.flow import brief_compiler, fault_sorting, inspection, inspection_round, own_files, pilot_label, qa_receipts, quality_report, qa_round, qa_tester, red_sorting, store_gate, story_again, work_plan, writer_note
from app.factory.flow.build_receipt import NOT_BUILT
from app.factory.flow.prompt import WriterPrompt

FLOW_RUN_RELPATH = Path("docs") / "FLOW_RUN.json"
#: Where a stopped run says which step it stopped in, who stopped it and when.
FLOW_STOP_RELPATH = Path("docs") / "FLOW_STOP.json"
SCHEMA = "flow_run.v1"
FIRST_STEP = 2
LAST_STEP = 9
#: How a run ends when no step decided it: the owner pressed Stop
#: (``owner_stopped``), or the server went away while the run was running
#: (``interrupted``).
STOPPED_OUTCOMES = ("owner_stopped", "interrupted")
#: How a step's own verdict ends a run short of a finished product. The user may
#: go on from there (``reopen``): the work on disk is kept, the verdict stays in
#: the record, and the Writer gets what it said.
UNFINISHED_OUTCOMES = ("plan_blocked", "held_qa", "not_built", "not_ready")
OUTCOMES = ("running", *UNFINISHED_OUTCOMES, "store_green", *STOPPED_OUTCOMES)
ENTRY_KEYS = frozenset({"step", "status", "files"})
FILE_KEYS = frozenset({"file", "sha256"})
REPLY_RETURNS = 2  # orders section 11 item 11: the run passes 2 to every step
MAX_ROUNDS = 2  # the step 8 rule (orders sections 11 and 12): HOLD after at most 2 rounds, and 2 more each time the user goes on
#: The status of a step 8 whose own tests could not run: it holds the build and is
#: no round of it. Going on makes the lists again and tells the Writer what was seen:
#: a product that ends the test process looks the same as tests that are at fault.
NOT_JUDGED = "NOT_JUDGED"
RETRY = (8, 7)  # the spec's retry: after step 8, step 7 runs again
# The most entries a run can hold: steps 2 to 9 once, plus 7 and 8 again for
# every round after the first.
MOST_STEPS = LAST_STEP - FIRST_STEP + 1 + 2 * (MAX_ROUNDS - 1)
ROUNDS_DIR = "rounds"  # qa_root/rounds/<n>/: each step-8 round's receipts, kept
ROUND_RECEIPTS = (qa_receipts.BOOT_FILE, qa_receipts.TESTER_FILE, qa_receipts.GRADER_FILE)
# Steps 2 to 4 and the one file each writes in the product root (runner.run through step 4).
PLANNED = (
    (2, architect_order.ORDER_RELPATH),
    (3, brief_compiler.BRIEF_RELPATH),
    (4, work_plan.PLAN_RELPATH),
)


class FlowRunNotFound(FileNotFoundError):
    """No run record in this product root."""


class FlowRunInvalid(ValueError):
    """A run record that breaks the flow_run.v1 form or the step order."""


class RunNotRunning(FlowRunInvalid):
    """The run has ended (its outcome is not ``running``): no step runs and no
    Writer prompt is made."""


class StepNotCurrent(FlowRunInvalid):
    """A Writer turn asked for when the run's last recorded step is not the
    step that turn belongs to."""


class StepOutOfTurn(FlowRunInvalid):
    """A step whose input is not the one the record allows: a step-7 retry
    after a step 8 that did not ask for one, a step 9 after a step 8 that did
    not pass, or a step file written for another build or another round."""


class RunNotStopped(FlowRunInvalid):
    """Try again asked of a run that did not stop: its outcome is a step's own
    verdict (or the run is still going), so no step is picked up again."""


class BlindRuleBroken(ValueError):
    """A compiled Writer prompt that carries QA list text or lacks the blind sentence."""


def mint_build_id() -> str:
    """One build id per build; every step's output carries it."""
    return uuid.uuid4().hex


def goes_on_at(entry: Dict[str, Any]) -> Optional[int]:
    """The step a run takes up again when the user goes on after ``entry``'s own
    verdict ended it, or None when ``entry`` ended nothing: the plan is reviewed
    again, a build that did not close, was held or did not pass the Store gate
    goes back to the Writer."""
    ended = {(5, "plan_blocked"): 5, (7, NOT_BUILT): RETRY[1], (8, "HOLD"): RETRY[1], (8, NOT_JUDGED): 6, (LAST_STEP, "NOT_READY"): RETRY[1]}
    return ended.get((entry["step"], entry["status"]))


def is_round(entry: Dict[str, Any]) -> bool:
    return entry["step"] == RETRY[0] and entry["status"] != NOT_JUDGED


def rounds_allowed(steps: List[Dict[str, Any]], max_rounds: int = MAX_ROUNDS) -> int:
    """How many step-8 rounds the record may hold: ``max_rounds``, and as many
    again after each verdict on the finished work the user went on from."""
    allowed, rounds = max_rounds, 0
    for entry in steps:
        rounds += is_round(entry)
        if entry["step"] in (RETRY[0], LAST_STEP) and goes_on_at(entry) == RETRY[1]:
            allowed = rounds + max_rounds
    return allowed


def check_steps(steps: List[Dict[str, Any]], *, max_rounds: int) -> None:
    """Refuse an entry with a foreign key, or a step that is not the one right
    after the step before it (the first is step 2). The steps back are the
    retry 8 -> 7, refused once ``max_rounds`` step-8 rounds ran, and the one
    the user takes by going on after a verdict (``goes_on_at``), which gives
    the build ``max_rounds`` more (``rounds_allowed``)."""
    previous = FIRST_STEP - 1
    rounds = 0
    last: Optional[Dict[str, Any]] = None
    for at, entry in enumerate(steps):
        if set(entry) != ENTRY_KEYS:
            raise FlowRunInvalid(f"step entry keys {sorted(entry)} are not {sorted(ENTRY_KEYS)}")
        files = entry["files"]
        if not isinstance(files, list) or not files:
            raise FlowRunInvalid(f"step {entry['step']!r} files must be a list of one or more {sorted(FILE_KEYS)}")
        for named in files:
            if not isinstance(named, dict) or set(named) != FILE_KEYS:
                raise FlowRunInvalid(f"step {entry['step']!r} file entry {named!r} is not {sorted(FILE_KEYS)}")
        step = entry["step"]
        if not isinstance(step, int) or not FIRST_STEP <= step <= LAST_STEP:
            raise FlowRunInvalid(f"step {step!r} is not one of {FIRST_STEP} to {LAST_STEP}")
        gone_on = last is not None and goes_on_at(last) == step
        if last is not None and goes_on_at(last) is not None and not gone_on:
            raise FlowRunInvalid(f"step {step} cannot follow step {previous}, which ended {last['status']}")
        if step != previous + 1 and (previous, step) != RETRY and not gone_on:
            raise FlowRunInvalid(f"step {step} cannot follow step {previous}: steps run in order, the only step back is 8 -> 7")
        if (previous, step) == RETRY and not gone_on and rounds >= rounds_allowed(steps[:at], max_rounds):
            raise FlowRunInvalid(f"step 7 cannot run again after {rounds} step-8 rounds: the run holds after {max_rounds}")
        rounds += is_round(entry)
        previous, last = step, entry


def require_running(record: Dict[str, Any], step: int) -> None:
    """Refuse any work of ``step`` once the run has ended."""
    if record["outcome"] != "running":
        raise RunNotRunning(f"the run is {record['outcome']}: step {step} does not run")


def require_next(record: Dict[str, Any], step: int, *, max_rounds: int) -> None:
    """Refuse, before anything runs, a step the record could not take next."""
    require_running(record, step)
    probe = {"step": step, "status": "", "files": [{"file": "", "sha256": ""}]}
    check_steps(record["steps"] + [probe], max_rounds=max_rounds)


def require_current(record: Dict[str, Any], step: int) -> None:
    """Refuse a later turn of ``step`` unless the run is running and its last
    recorded step is ``step``."""
    require_running(record, step)
    last = record["steps"][-1]["step"] if record["steps"] else None
    if last != step:
        raise StepNotCurrent(f"the last step of the run is {last}, not {step}: no step-{step} turn")


def flow_run_record(
    build_id: str, outcome: str, steps: List[Dict[str, Any]], not_proven: Optional[List[str]] = None,
    safety_untried: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build a checked flow_run.v1 record. ``not_proven`` is what a finished product goes
    out with that nobody has shown (``pilot_label``); only a finished one has it. So with
    ``safety_untried``, the safety rules nobody tried: each stands until its owner accepts it."""
    if outcome not in OUTCOMES:
        raise FlowRunInvalid(f"outcome {outcome!r} is not one of {OUTCOMES}")
    if not isinstance(build_id, str) or not build_id:
        raise FlowRunInvalid("build_id is missing")
    check_steps(steps, max_rounds=MAX_ROUNDS)
    record = {"schema": SCHEMA, "build_id": build_id, "outcome": outcome, "steps": list(steps)}
    if not_proven is None:
        return record
    if outcome != "store_green" or not isinstance(not_proven, list) or not all(isinstance(line, str) and line for line in not_proven):
        raise FlowRunInvalid("not_proven is a list of lines, and only a finished product has one")
    record["not_proven"] = list(not_proven)
    if safety_untried is None:
        return record
    if not all(isinstance(one, dict) and one.get("id") and one.get("line") for one in safety_untried):
        raise FlowRunInvalid("safety_untried is a list of rules, each with its id and its line")
    return {**record, "safety_untried": [dict(one) for one in safety_untried]}


def write_flow_run(product_root: Path, record: Dict[str, Any]) -> Path:
    """Check the record again and write it to docs/FLOW_RUN.json."""
    checked = flow_run_record(record.get("build_id", ""), record.get("outcome", ""), record.get("steps", []), record.get("not_proven"),
                              record.get("safety_untried"))
    path = Path(product_root) / FLOW_RUN_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    own_files.replace_text(path, json.dumps(checked, indent=2, sort_keys=True))
    return path


def load_flow_run(product_root: Path) -> Dict[str, Any]:
    """Read and check docs/FLOW_RUN.json."""
    path = Path(product_root) / FLOW_RUN_RELPATH
    if not path.is_file():
        raise FlowRunNotFound(str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise FlowRunInvalid(f"schema {data.get('schema')!r} is not {SCHEMA}")
    return flow_run_record(data.get("build_id", ""), data.get("outcome", ""), data.get("steps", []), data.get("not_proven"),
                           data.get("safety_untried"))


def start_run(product_root: Path) -> Dict[str, Any]:
    """Mint the build id and write the first record: running, no step yet."""
    record = flow_run_record(mint_build_id(), "running", [])
    write_flow_run(product_root, record)
    return record


def record_planned(product_root: Path) -> Dict[str, Any]:
    """Record steps 2 to 4 of a started run, from the files ``runner.run``
    (through step 4) wrote: each entry names its one file with its sha256.
    A step whose file is not there is refused by name and nothing is
    recorded: the record keeps all three steps or none."""
    root = Path(product_root)
    record = load_flow_run(root)
    steps = list(record["steps"])
    for step, relpath in PLANNED:  # the step order is checked once, by flow_run_record below
        if not (root / relpath).is_file():
            raise StepOutOfTurn(f"step {step} wrote no {Path(relpath).as_posix()}: steps 2 to 4 are not recorded")
        steps.append({"step": step, "status": "written", "files": _named(root, relpath)})
    updated = flow_run_record(record["build_id"], "running", steps)
    write_flow_run(root, updated)
    return updated


def record_planned_step(product_root: Path, step: int) -> Dict[str, Any]:
    """Record one of steps 2 to 4 from the one file it wrote, as soon as it
    has run, so a run stopped at step 3 or 4 keeps the steps before it. The
    step must be the one the record takes next and its file must be there."""
    root = Path(product_root)
    relpath = dict(PLANNED).get(step)
    if relpath is None:
        raise StepOutOfTurn(f"step {step} is not one of the planned steps {[s for s, _ in PLANNED]}")
    record = load_flow_run(root)
    require_next(record, step, max_rounds=MAX_ROUNDS)
    if not (root / relpath).is_file():
        raise StepOutOfTurn(f"step {step} wrote no {Path(relpath).as_posix()}: it is not recorded")
    entry = {"step": step, "status": "written", "files": _named(root, relpath)}
    updated = flow_run_record(record["build_id"], "running", record["steps"] + [entry])
    write_flow_run(root, updated)
    return updated


def next_step(record: Dict[str, Any]) -> Optional[int]:
    """The step a running record takes next, from its own entries: step 2 on
    an empty record, step 7 again after a step-8 RETRY, step 9 after a step-8
    PASS, the step after the last one otherwise. A running record whose last
    entry is a verdict that ended it was reopened: it goes on where
    ``goes_on_at`` says. None when nothing comes next: the run ended, or the
    product passed step 9."""
    if record["outcome"] != "running":
        return None
    if not record["steps"]:
        return FIRST_STEP
    last = record["steps"][-1]
    again = goes_on_at(last)
    if again is not None:
        return again
    if last["step"] == LAST_STEP or (last["step"] == 5 and last["status"] != "approved"):
        return None
    if last["step"] == RETRY[0]:
        return {"RETRY": RETRY[1], "PASS": LAST_STEP}.get(last["status"])
    return last["step"] + 1


def require_progress(before: Dict[str, Any], after: Dict[str, Any], step: int) -> None:
    """Refuse a step that ran and wrote no entry: the run would take the same
    step again for ever."""
    if after["steps"] == before["steps"]:
        raise StepOutOfTurn(f"step {step} ran and recorded nothing: the run does not go on")


def end_run(product_root: Path, outcome: str) -> Dict[str, Any]:
    """End a running run that no step ended: the owner's Stop or an
    interrupted server. Its steps are kept as they are."""
    if outcome not in STOPPED_OUTCOMES:
        raise FlowRunInvalid(f"a run is ended here only as one of {STOPPED_OUTCOMES}, not {outcome!r}")
    record = load_flow_run(product_root)
    require_running(record, next_step(record) or LAST_STEP)
    updated = flow_run_record(record["build_id"], outcome, record["steps"])
    write_flow_run(product_root, updated)
    return updated


def write_flow_stop(
    product_root: Path, *, kind: str, step: int, by: Optional[str], at: Optional[float]
) -> Path:
    """Write ``docs/FLOW_STOP.json`` for a run ended as ``kind``: the build,
    the step it stopped in, who stopped it and when. No step's text."""
    record = load_flow_run(product_root)
    if record["outcome"] != kind or kind not in STOPPED_OUTCOMES:
        raise FlowRunInvalid(f"the run is {record['outcome']}: no {kind!r} stop is written")
    if not isinstance(step, int) or isinstance(step, bool) or not FIRST_STEP <= step <= LAST_STEP:
        raise FlowRunInvalid(f"step {step!r} is not one of {FIRST_STEP} to {LAST_STEP}")
    path = Path(product_root) / FLOW_STOP_RELPATH
    stop = {"build_id": record["build_id"], "kind": kind, "step": step, "by": by, "at": at}
    path.write_text(json.dumps(stop, indent=2, sort_keys=True), encoding="utf-8")
    return path


def reopen(product_root: Path, *, failed: bool) -> Dict[str, Any]:
    """Try again: set a stopped run (``STOPPED_OUTCOMES``), or one a verdict
    ended short of a finished product (``UNFINISHED_OUTCOMES``), running again,
    with the same build id and every recorded step kept, the verdict with them:
    it is answered, never taken back. ``failed`` says a step raised and left
    the run running; such a run is reopened as it is. Any other run is refused
    (``RunNotStopped``): a finished product is done, and a run that is going is
    not started twice."""
    record = load_flow_run(product_root)
    stopped = record["outcome"] in (*STOPPED_OUTCOMES, *UNFINISHED_OUTCOMES)
    if not (stopped or (failed and record["outcome"] == "running")):
        raise RunNotStopped(f"the run is {record['outcome']}: there is nothing to go on with")
    if next_step(dict(record, outcome="running")) is None:
        raise RunNotStopped(f"the run is {record['outcome']} after its last step: no step is left to run")
    updated = flow_run_record(record["build_id"], "running", record["steps"])
    write_flow_run(product_root, updated)
    return updated


def run_step5(product_root: Path, *, reviewer: Any, writer_revise: Any, plan_faults: bool = False) -> Dict[str, Any]:
    """Run step 5 under this run's build id and record its decision. ``plan_faults``: a plan
    that is passed is gone through once more for faults in the plan itself, and goes back for them once.

    The reviewer (the Architect LLM) and the Writer's revise entry are passed
    in. An approved plan keeps the run going; a blocked plan ends it as
    plan_blocked. When step 5 writes nothing (no reviewer, a refused reply),
    its error goes up and the record is left as it was."""
    record = load_flow_run(product_root)
    require_next(record, 5, max_rounds=MAX_ROUNDS)
    review = plan_review.review_plan(
        product_root,
        build_id=record["build_id"],
        reviewer=reviewer,
        writer_revise=writer_revise,
        reply_returns=REPLY_RETURNS,
        plan_faults=plan_faults,
    )
    entry = {
        "step": 5,
        "status": review.decision,
        "files": _named(Path(product_root), plan_review.REVIEW_RELPATH),
    }
    outcome = "running" if review.decision == "approved" else "plan_blocked"
    updated = flow_run_record(record["build_id"], outcome, record["steps"] + [entry])
    write_flow_run(product_root, updated)
    return updated


def run_step6(product_root: Path, qa_root: Path, *, llm: Any) -> Dict[str, Any]:
    """Run step 6 under this run's build id: the sealed QA brief, written once,
    right after an approved step 5.

    The entry names only the file (``QA_BRIEF.json``) and its sha256, never the
    sealed folder or any list text: the record lives where the Writer can read
    it. When step 6 writes nothing (no LLM, a refused reply, a QA root inside
    the product), its error goes up and the record is left as it was."""
    record = load_flow_run(product_root)
    require_next(record, 6, max_rounds=MAX_ROUNDS)
    path = qa_brief.write_qa_brief(
        product_root,
        qa_root,
        llm,
        build_id=record["build_id"],
        reply_returns=REPLY_RETURNS,
    )
    entry = {
        "step": 6,
        "status": "written",
        "files": [{"file": qa_brief.QA_BRIEF_NAME, "sha256": plan_review.sha256_of(path)}],
    }
    updated = flow_run_record(record["build_id"], "running", record["steps"] + [entry])
    write_flow_run(product_root, updated)
    return updated


def _named(base: Path, *relpaths: Any) -> List[Dict[str, str]]:
    """The ``files`` of an entry: each path relative to ``base``, with its sha256."""
    return [{"file": Path(rel).as_posix(), "sha256": plan_review.sha256_of(Path(base) / rel)} for rel in relpaths]


def _last_status(record: Dict[str, Any], step: int) -> str:
    """The status of the last recorded entry when it is ``step``, else ''."""
    last = record["steps"][-1] if record["steps"] else None
    return last["status"] if last and last["step"] == step else ""


def _rounds(record: Dict[str, Any]) -> int:
    """How many step-8 rounds the record holds: one that judged nothing is none."""
    return sum(is_round(entry) for entry in record["steps"])


def _same_build(record: Dict[str, Any], build_id: str, what: str) -> None:
    if build_id != record["build_id"]:
        raise StepOutOfTurn(f"{what} is for build {build_id}, not this run's build {record['build_id']}")


def record_step7(product_root: Path) -> Dict[str, Any]:
    """Record the step-7 round that ``build_run.close_build`` closed, from the
    receipt it wrote (``docs/BUILD_RECEIPT.json``): its status, the file and
    the file's sha256. The receipt must be this run's build and this round
    (one more than the step-8 rounds recorded). A step 7 after step 8 is the
    retry, taken only when that step 8 asked for it (RETRY). A round that
    ended ``NOT_BUILT`` has spent its passes (``build_round.CLOSE_PASSES``)
    and is never tested, so it ends the run ``not_built``."""
    record = load_flow_run(product_root)
    require_next(record, 7, max_rounds=MAX_ROUNDS)
    if record["steps"] and record["steps"][-1]["step"] == 8 and _last_status(record, 8) not in ("RETRY", "HOLD"):
        raise StepOutOfTurn(f"step 8 ended {_last_status(record, 8)}: step 7 runs again only after a RETRY")
    receipt = build_receipt.load_receipt(Path(product_root))
    _same_build(record, receipt.build_id, "the build receipt")
    if receipt.round != _rounds(record) + 1:
        raise StepOutOfTurn(f"the build receipt is round {receipt.round}, the run is at round {_rounds(record) + 1}")
    entry = {
        "step": 7,
        "status": receipt.status,
        "files": _named(Path(product_root), build_receipt.RECEIPT_RELPATH),
    }
    ended = "not_built" if receipt.status == NOT_BUILT else "running"
    updated = flow_run_record(record["build_id"], ended, record["steps"] + [entry])
    write_flow_run(product_root, updated)
    return updated


def _said_before(kept: Path) -> Optional[qa_receipts.GraderReceipt]:
    """The Grader's receipt of the round before, from its kept copies; None when no round was judged."""
    return qa_receipts.load_receipts(kept)[1] if (kept / qa_receipts.GRADER_FILE).is_file() else None


def _first_tests(
    root: Path, qa: Path, receipt: build_receipt.BuildReceipt, brief: qa_brief.QaBrief, architect: Any, timeout_s: float, round_: int
) -> Optional[qa_tester.GeneratedOutcome]:
    """The tests' run before a round is judged. What it showed stands for the round
    when nothing of ours was wrong; None when something was put right: then they run again."""
    def run() -> qa_tester.GeneratedOutcome:
        return qa_tester.run_generated_round(
            receipt, round_, root, qa, qa_brief.load_testing_module(qa), [entry["id"] for entry in qa_brief.load_testing_manifest(qa)],
            fingerprint=qa_brief.load_qa_brief(qa).fingerprint, tests_timeout_s=timeout_s, settings=qa_brief.load_start_settings(qa),
        )

    sorted_before = red_sorting.load(qa, brief.build_id, round_) is not None
    if sorted_before:
        red_sorting.in_force(root, qa, brief.build_id, round_)  # the run was cut off after he was asked
    tested = run()
    if tested.could_not_run:
        return tested
    if not sorted_before and tested.receipt.status != "PASS" and red_sorting.sort_out(root, qa, tested.receipt, llm=architect, round_=round_):
        tested = run()  # the tests of the plan as it is now
        if tested.could_not_run:
            return tested
    # A story whose own fault kept it from its rule is written again once; the round then runs the tests that hold it.
    if story_again.write_again(root, qa, tested.receipt, llm=architect, before=_judged_before(qa, brief.build_id, round_)):
        return None
    return tested


def _judged_before(qa: Path, build_id: str, round_: int) -> List[qa_receipts.JudgedFault]:
    """What the Architect said of stories and page findings in the rounds before, the last word last."""
    kept = [qa / ROUNDS_DIR / str(n) for n in range(1, round_)]
    told = [qa_receipts.load_receipts(folder)[0] for folder in kept if (folder / qa_receipts.TESTER_FILE).is_file()]
    return [one for receipt in told if receipt.build_id == build_id for one in receipt.judged]


def run_step8(
    product_root: Path,
    qa_root: Path,
    *,
    llm: Any,
    evidence_max_bytes: int,
    boot_timeout_s: float,
    inspector_llms: Sequence[Any] = (),
    architect: Any = None,
    models: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], qa_round.RoundOutcome]:
    """Run one step-8 round under this run's build id: the Tester and the
    Grader on the SAME lists step 6 sealed, against the product step 7 built.

    PASS and RETRY keep the run going; HOLD ends it as held_qa. The round's
    verdict is the Tester AND the Grader, and ``qa_round`` writes no file of
    its own, so the entry names the round's three receipts
    (``BOOT_RECEIPT.json``, ``TESTER_RECEIPT.json``, ``GRADER_RECEIPT.json``),
    each with its sha256: a changed verdict or boot fact shows in the record,
    and a later retry rebuilt from the kept copies checks them all. ``inspector_llms``
    are the models that use the running product (none: the inspection is off); the
    receipt each wrote is named beside the three. Names and hashes carry no list text. The round's
    ``feedback`` (failed behaviour, in the user's own texts) is what the next
    step-7 turn may get as facts; its ``reasons`` are for the user and never
    go into the product root. When the round writes nothing (the build is not
    BUILT, the evidence is too large, the Grader refused), its error goes up
    and the record is left as it was.

    Before a round is judged the tests run once, and ``architect`` says whose each failure on
    the plan's own sample is that no earlier round had (``red_sorting``; None: he is not asked).
    What is ours is put right, and the round begins with the tests of the corrected plan. Of the
    last run he says whose each story and page finding is (``fault_sorting``).

    Step 8 runs the code-generated Tester in-process against a clean copy of the
    product (no server, no port); the round's ``BOOT_RECEIPT.json`` records that
    in-process boot for the Store gate's environment check."""
    root, qa = Path(product_root), Path(qa_root)
    record = load_flow_run(root)
    require_next(record, 8, max_rounds=MAX_ROUNDS)
    receipt = build_receipt.load_receipt(root)
    _same_build(record, receipt.build_id, "the build receipt")
    brief = qa_brief.load_qa_brief(qa_brief.sealed_root(root, qa))
    _same_build(record, brief.build_id, "the QA brief")
    tested, judge, round_ = None, None, _rounds(record) + 1
    if architect is not None:
        tested = _first_tests(root, qa, receipt, brief, architect, boot_timeout_s, round_)
        judge = partial(fault_sorting.judge, root, qa, llm=architect,
                        before=[*_judged_before(qa, brief.build_id, round_), *story_again.judged_before(qa, brief.build_id)])
        brief = qa_brief.load_qa_brief(qa)
    order = architect_order.load_order(root)
    outcome = qa_round.run_qa_round(
        receipt,
        _rounds(record) + 1,
        root,
        qa,
        qa_brief.load_testing_module(qa),
        qa_brief.load_testing_manifest(qa),
        qa_brief.load_grading_list(qa),
        grader.collect_evidence(root, max_bytes=evidence_max_bytes),
        order=order,
        fingerprint=brief.fingerprint,
        level_id=order.level,
        llm=llm,
        reply_returns=REPLY_RETURNS,
        max_rounds=rounds_allowed(record["steps"]),
        boot_timeout_s=boot_timeout_s,
        settings=qa_brief.load_start_settings(qa),
        withheld=withheld_texts(root, qa),
        inspectors=inspection_round.inspectors(
            root, qa, order, receipt,
            fingerprint=brief.fingerprint, llms=inspector_llms, before=qa / ROUNDS_DIR / str(_rounds(record)),
        ),
        last=_said_before(qa / ROUNDS_DIR / str(_rounds(record))),
        tested=tested,
        judge=judge,
    )
    if not outcome.unjudged:
        quality_report.write(root, qa, round_, models or {}, withheld_texts(root, qa), inspections=outcome.inspections)
    receipts = (*ROUND_RECEIPTS, *qa_receipts.INSPECTION_FILES[: len(outcome.inspections)])
    keep_round(qa, _rounds(record) + 1, receipts)
    entry = {
        "step": 8,
        "status": NOT_JUDGED if outcome.unjudged else outcome.status,
        "files": _named(qa, *receipts),
    }
    updated = flow_run_record(record["build_id"], "held_qa" if outcome.status == "HOLD" else "running", record["steps"] + [entry])
    write_flow_run(root, updated)
    return updated, outcome


def retry_outcome(product_root: Path, qa_root: Path) -> Optional[qa_round.RoundOutcome]:
    """The step-8 round a step-7 retry answers, decided again from the
    receipts that round kept (``qa_root/rounds/<n>/``); None when no round sent
    the build back to the Writer. A round that held it counts once the user
    went on, and so does the round before a Store gate that was not passed:
    its feedback is then what the gate said (``_gate_feedback``).

    The kept receipts must be the ones the record names (same sha256) and of
    this run's build, so a run picked up again after a stop or a restart
    gives the Writer the same failed behaviour, and no other round's or other
    build's receipt is used."""
    root, qa = Path(product_root), Path(qa_root)
    record = load_flow_run(root)
    asked = asked_by(record)
    if asked is None:
        return None
    round_ = _rounds(record)
    judged = next(entry for entry in reversed(record["steps"]) if is_round(entry))
    kept = qa / ROUNDS_DIR / str(round_)
    named = {f["file"]: f["sha256"] for f in judged["files"]}
    for name, digest in named.items():
        if not (kept / name).is_file() or plan_review.sha256_of(kept / name) != digest:
            raise StepOutOfTurn(f"round {round_}'s kept {name} is not the receipt the run recorded")
    tester, grader_receipt = qa_receipts.load_receipts(kept)
    _same_build(record, tester.build_id, f"round {round_}'s receipts")
    boot = qa_receipts.load_boot_receipt(kept)
    _same_build(record, boot.build_id, f"round {round_}'s boot receipt")
    order = architect_order.load_order(root)
    outcome = qa_round.decide_round(
        round_,
        tester,
        grader_receipt,
        qa_brief.load_testing_manifest(qa),
        qa_brief.load_grading_list(qa),
        booted=boot.booted,
        targets={t.key: t.text for t in qa_brief.coverage_targets(order, order.level)},
        max_rounds=round_ + 1,
        withheld=withheld_texts(root, qa),
        inspections=load_inspections(kept, judged),
    )
    if asked["step"] == LAST_STEP:
        return replace(outcome, status="RETRY", feedback=_gate_feedback(root, qa, asked))
    # The user went on from a round that was held for what nobody could try.
    return replace(outcome, status="RETRY", reasons=[]) if outcome.status == "HOLD" else outcome


def load_inspections(folder: Path, entry: Dict[str, Any]) -> Tuple[qa_receipts.InspectionReceipt, ...]:
    """The receipts of the inspections that a step-8 ``entry`` names, from ``folder``."""
    named = {file["file"] for file in entry["files"]}
    return tuple(qa_receipts.load_inspection_receipt(folder, name) for name in qa_receipts.INSPECTION_FILES if name in named)


def asked_by(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The verdict step 7 answers now: the last entry behind any round of the
    Writer that did not close, when it sent the build back; else None."""
    steps = list(record["steps"])
    while steps and steps[-1]["step"] == RETRY[1] and steps[-1]["status"] == NOT_BUILT:
        steps.pop()
    last = steps[-1] if steps else None
    sent_back = last is not None and (last["step"], last["status"]) in ((8, "RETRY"), (8, "HOLD"), (LAST_STEP, "NOT_READY"))
    return last if sent_back else None


def unjudged_facts(record: Dict[str, Any]) -> List[str]:
    """For step 7 after a step 8 that judged nothing. What the Tester wrote down is
    the trace of a sealed test, so it is not for the Writer."""
    steps = [entry for entry in record["steps"] if entry["step"] != 6]
    while steps and steps[-1]["step"] == RETRY[1] and steps[-1]["status"] == NOT_BUILT:
        steps.pop()
    if not steps or (steps[-1]["step"], steps[-1]["status"]) != (RETRY[0], NOT_JUDGED):
        return []
    return [
        "The Factory's tests could not run on the product, so nothing in it was judged. If importing or starting the product "
        "ends the process, or never ends, put that right; if it does not, leave the product as it is and close the build again.",
    ]


def _gate_feedback(root: Path, qa: Path, entry: Dict[str, Any]) -> List[str]:
    """What the Store gate said was wrong, from the result the record names,
    less any line that carries a text of the sealed lists."""
    kept = (qa / store_gate.GATE_RELPATH.name, root / store_gate.GATE_RELPATH)
    recorded = entry["files"][0]["sha256"]
    path = next((p for p in kept if p.is_file() and plan_review.sha256_of(p) == recorded), None)
    if path is None:  # the run goes on all the same: the gate looks again at the end
        return ["The Store gate was not passed"]
    checks = json.loads(path.read_text(encoding="utf-8"))["checks"]
    sealed = withheld_texts(root, qa) + [text for item in qa_brief.load_grading_list(qa) for text in (item.criterion, item.evidence)]
    said = [f"The Store gate, {check['check']}: {reason}" for check in checks if check["state"] != store_gate.PASSED
            for reason in (check["reasons"] or ["not passed"])]
    free = [line for line in said if not any(text and text in line for text in sealed)]
    return free or ["The Store gate was not passed: " + ", ".join(c["check"] for c in checks if c["state"] != store_gate.PASSED)]


def keep_round(qa_root: Path, round_: int, receipts: Sequence[str] = ROUND_RECEIPTS) -> Path:
    """Copy the receipts step 8 round ``round_`` wrote (boot, Tester, Grader, inspections)
    to ``qa_root/rounds/<round_>/``, so a later round, which writes the same
    names again, does not erase them. A round that ran again before it was
    recorded (its error went up) overwrites its own copy only."""
    qa = Path(qa_root)
    kept = qa / ROUNDS_DIR / str(round_)
    kept.mkdir(parents=True, exist_ok=True)
    for name in receipts:
        shutil.copyfile(qa / name, kept / name)
    return kept


def run_step9(product_root: Path, qa_root: Path, store_root: Path) -> Tuple[Dict[str, Any], store_gate.StoreGateResult]:
    """Run step 9, the Store gate, right after a step 8 that passed. STORE_GREEN
    ends the run as store_green; any failed check ends it as not_ready, and the
    gate's result carries each check's reasons. The QA brief must be this run's build
    before the gate runs, so a gate for another build writes nothing. The entry's ``files`` name
    ``docs/STORE_GATE.json`` and its sha256."""
    root = Path(product_root)
    record = load_flow_run(root)
    require_next(record, 9, max_rounds=MAX_ROUNDS)
    if _last_status(record, 8) != "PASS":
        raise StepOutOfTurn(f"step 8 ended {_last_status(record, 8)}: step 9 runs only after a PASS")
    brief = qa_brief.load_qa_brief(qa_brief.sealed_root(root, Path(qa_root)))
    _same_build(record, brief.build_id, "the QA brief")
    result = store_gate.run_store_gate(root, Path(qa_root), Path(store_root))
    _same_build(record, result.build_id, "the Store gate")
    entry = {
        "step": 9,
        "status": result.status,
        "files": _named(root, store_gate.GATE_RELPATH),
    }
    # The Writer may work again after this, and the result quotes the Grader: his
    # folder loses it then (``build_round``), and this copy stays.
    shutil.copyfile(root / store_gate.GATE_RELPATH, Path(qa_root) / store_gate.GATE_RELPATH.name)
    outcome = "store_green" if result.status == "STORE_GREEN" else "not_ready"
    report = quality_report.load(Path(qa_root), record["build_id"]) if outcome == "store_green" else None
    left = [*_not_proven(root, Path(qa_root), record), *pilot_label.said_not_to_apply(report)] if outcome == "store_green" else None
    safety = pilot_label.safety_untried(report) if outcome == "store_green" else None
    updated = flow_run_record(record["build_id"], outcome, record["steps"] + [entry], left, safety)
    write_flow_run(root, updated)
    return updated, result


class NothingToAccept(ValueError):
    """The run holds no untried safety rule of that id that still stands."""


def accept_untried(product_root: Path, rule_id: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The owner takes one safety rule as it is, untried. It is named with the day from then
    on and no longer keeps the product from being called pilot ready."""
    record = load_flow_run(product_root)
    rules = [dict(one) for one in record.get("safety_untried") or []]
    mine = [one for one in rules if one["id"] == rule_id and not one.get("accepted_at")]
    if not mine:
        raise NothingToAccept("this build has no untried safety rule of that name that is still to be accepted")
    mine[0]["accepted_at"] = (now or datetime.now(timezone.utc)).date().isoformat()
    updated = {**record, "safety_untried": rules}
    write_flow_run(product_root, updated)
    return updated


def _not_proven(root: Path, qa: Path, record: Dict[str, Any]) -> List[str]:
    """What the finished product goes out with that nobody has shown. The record stands in
    the product's folder, so a sealed value an inspector wrote down is hidden in it."""
    inspections = load_inspections(qa, record["steps"][-1])
    left = pilot_label.not_proven(root, architect_order.load_order(root).level, build_receipt.load_receipt(root), inspections)
    sealed = withheld_texts(root, qa)
    return [inspection.hidden(line, sealed) for line in left]


def held_text(product_root: Path) -> str:
    """The texts the Writer is entitled to hold (orders section 23): its
    docs/BUILD_BRIEF.md, its own docs/WORK_PLAN.md, and the texts of
    ``qa_brief.coverage_targets`` for the order and its level, which are the
    user's own order and level texts that step 8's feedback sends by design."""
    root = Path(product_root)
    order = architect_order.load_order(root)
    texts = [
        (root / build_facts.BRIEF_RELPATH).read_text(encoding="utf-8"),
        (root / qa_brief.WORK_PLAN_RELPATH).read_text(encoding="utf-8"),
    ]
    texts += [target.text for target in qa_brief.coverage_targets(order, order.level)]
    return "\n".join(texts)


def _held_by_the_writer(root: Path, qa: Path) -> str:
    """``held_text``, and the note he was given while he built (``writer_note``)."""
    return "\n".join([held_text(root), writer_note.given(qa, load_flow_run(root)["build_id"])])


def withheld_texts(product_root: Path, qa_root: Path) -> List[str]:
    """The sealed brief's own texts that the Writer does not already hold: the
    ones ``check_blind`` refuses a prompt for. Step 8 leaves out a finding of
    the Grader that carries one, so a retry's prompt is never refused for it."""
    root = Path(product_root)
    held = _held_by_the_writer(root, Path(qa_root))
    return [text for _, text in qa_brief.sealed_pieces(qa_brief.sealed_root(root, Path(qa_root))) if text not in held]


def check_blind(prompt: str, qa_root: Path, product_root: Path) -> str:
    """Give the prompt back only when it carries the blind sentence and no
    text found only in the sealed QA lists. A ``WriterPrompt`` also says what
    the Factory wrote into it (``held``), which the Writer holds by being sent
    it; a plain text has no such part. The check is
    ``qa_brief.blind_leaks``; this code compares strings and does not judge.
    A leak refuses the prompt with every leak named. In the first round the Writer
    starts before the lists are written (``beside_build``): until step 6 is recorded
    there is no list text that could be in a prompt, and only the sentence is asked for."""
    sealed = qa_brief.sealed_root(product_root, qa_root)
    if not any(entry["step"] == 6 for entry in load_flow_run(product_root)["steps"]):
        if qa_brief.BLIND_SENTENCE not in prompt:
            raise BlindRuleBroken("the blind sentence is missing")
        return prompt
    held = _held_by_the_writer(Path(product_root), Path(qa_root))
    if isinstance(prompt, WriterPrompt):
        held = f"{held}\n\0\n{prompt.held}"
    leaks = qa_brief.blind_leaks(prompt, sealed, held)
    if leaks:
        raise BlindRuleBroken("; ".join(leaks))
    return prompt


def execution_handoff(product_root: Path, qa_root: Path, *, facts: List[str]) -> str:
    """Step 7's execution handoff: ``build_run.execution_handoff`` (the same
    stage-4 prompt + the approved plan block, behind the one approval gate),
    passed through ``check_blind``. Step 7 comes next only after step 6, or
    after step 8 for the retry; a retry's QA feedback reaches the Writer only
    through ``facts``."""
    require_next(load_flow_run(product_root), 7, max_rounds=MAX_ROUNDS)
    return check_blind(build_run.execution_handoff(product_root, facts=facts), qa_root, product_root)

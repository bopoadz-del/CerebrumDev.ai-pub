"""The run through steps 5 to 9: the run record (``docs/FLOW_RUN.json``).

The record is the fact of where one build stands: the build id minted once
per build, the outcome, and one entry per step that ran, in order. A step may
appear only after the step before it has appeared (the sequential gates of the
spec): 7 only after 6, 8 only after 7, and so on. A retry from 8 back to 7
appears as a second 7 then a second 8.

The record lives in the product root, which the Writer can read, so an entry
holds only the step, its status, the file it wrote and that file's sha256.
Any other key is refused: no seed and no QA item text can be carried here
(the Blind Rule).

The step calls join this module as each step lands on master. Step 5
(``plan_review.review_plan``) is called by ``run_step5`` and step 6
(``qa_brief.write_qa_brief``) by ``run_step6``; steps 7 to 9 join when their
entries are on master.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List

from app.factory.flow import plan_review, qa_brief

FLOW_RUN_RELPATH = Path("docs") / "FLOW_RUN.json"
SCHEMA = "flow_run.v1"
FIRST_STEP = 5
LAST_STEP = 9
OUTCOMES = ("running", "plan_blocked", "held_qa", "not_ready", "store_green")
ENTRY_KEYS = frozenset({"step", "status", "file", "sha256"})
REPLY_RETURNS = 2  # orders section 11 item 11: the run passes 2 to every step


class FlowRunNotFound(FileNotFoundError):
    """No run record in this product root."""


class FlowRunInvalid(ValueError):
    """A run record that breaks the flow_run.v1 form or the step order."""


class BlindRuleBroken(ValueError):
    """A compiled Writer prompt that carries QA list text or lacks the blind sentence."""


def mint_build_id() -> str:
    """One build id per build; every step's output carries it."""
    return uuid.uuid4().hex


def check_steps(steps: List[Dict[str, Any]]) -> None:
    """Refuse an entry with a foreign key or a step whose predecessor never ran."""
    seen = set()
    for entry in steps:
        if set(entry) != ENTRY_KEYS:
            raise FlowRunInvalid(f"step entry keys {sorted(entry)} are not {sorted(ENTRY_KEYS)}")
        step = entry["step"]
        if not isinstance(step, int) or not FIRST_STEP <= step <= LAST_STEP:
            raise FlowRunInvalid(f"step {step!r} is not one of {FIRST_STEP} to {LAST_STEP}")
        if step != FIRST_STEP and step - 1 not in seen:
            raise FlowRunInvalid(f"step {step} appears before step {step - 1} ran")
        seen.add(step)


def flow_run_record(build_id: str, outcome: str, steps: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Build a checked flow_run.v1 record."""
    if outcome not in OUTCOMES:
        raise FlowRunInvalid(f"outcome {outcome!r} is not one of {OUTCOMES}")
    if not isinstance(build_id, str) or not build_id:
        raise FlowRunInvalid("build_id is missing")
    check_steps(steps)
    return {"schema": SCHEMA, "build_id": build_id, "outcome": outcome, "steps": list(steps)}


def write_flow_run(product_root: Path, record: Dict[str, Any]) -> Path:
    """Check the record again and write it to docs/FLOW_RUN.json."""
    checked = flow_run_record(record.get("build_id", ""), record.get("outcome", ""), record.get("steps", []))
    path = Path(product_root) / FLOW_RUN_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(checked, indent=2, sort_keys=True), encoding="utf-8")
    return path


def load_flow_run(product_root: Path) -> Dict[str, Any]:
    """Read and check docs/FLOW_RUN.json."""
    path = Path(product_root) / FLOW_RUN_RELPATH
    if not path.is_file():
        raise FlowRunNotFound(str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise FlowRunInvalid(f"schema {data.get('schema')!r} is not {SCHEMA}")
    return flow_run_record(data.get("build_id", ""), data.get("outcome", ""), data.get("steps", []))


def start_run(product_root: Path) -> Dict[str, Any]:
    """Mint the build id and write the first record: running, no step yet."""
    record = flow_run_record(mint_build_id(), "running", [])
    write_flow_run(product_root, record)
    return record


def run_step5(product_root: Path, *, reviewer: Any, writer_revise: Any) -> Dict[str, Any]:
    """Run step 5 under this run's build id and record its decision.

    The reviewer (the Architect LLM) and the Writer's revise entry are passed
    in. An approved plan keeps the run going; a blocked plan ends it as
    plan_blocked. When step 5 writes nothing (no reviewer, a refused reply),
    its error goes up and the record is left as it was."""
    record = load_flow_run(product_root)
    if record["outcome"] != "running":
        raise FlowRunInvalid(f"the run is {record['outcome']}: step 5 does not run again")
    review = plan_review.review_plan(
        product_root,
        build_id=record["build_id"],
        reviewer=reviewer,
        writer_revise=writer_revise,
        reply_returns=REPLY_RETURNS,
    )
    entry = {
        "step": 5,
        "status": review.decision,
        "file": plan_review.REVIEW_RELPATH,
        "sha256": plan_review.sha256_of(Path(product_root) / plan_review.REVIEW_RELPATH),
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
    ran = [entry["step"] for entry in record["steps"]]
    if record["outcome"] != "running" or ran != [FIRST_STEP]:
        raise FlowRunInvalid(
            f"step 6 runs once, right after an approved step 5; the run is {record['outcome']} with steps {ran}")
    path = qa_brief.write_qa_brief(
        product_root,
        qa_root,
        llm,
        build_id=record["build_id"],
        reply_returns=REPLY_RETURNS,
    )
    entry = {"step": 6, "status": "written", "file": qa_brief.QA_BRIEF_NAME, "sha256": plan_review.sha256_of(path)}
    updated = flow_run_record(record["build_id"], "running", record["steps"] + [entry])
    write_flow_run(product_root, updated)
    return updated


def blind_compiler(compiler: Callable[..., str], qa_root: Path, product_root: Path) -> Callable[..., str]:
    """Wrap the Writer-prompt compiler so every prompt it gives, retry rounds
    included, is checked against the sealed QA brief before it reaches the Writer.

    What the Writer already holds is not a leak: the BUILD_BRIEF.md text passed
    to the compiler and the Writer's own docs/WORK_PLAN.md (orders section 20).
    The check is ``qa_brief.blind_leaks``; this code compares strings and does
    not judge. A leak refuses the prompt with every leak named."""
    sealed = qa_brief.sealed_root(product_root, qa_root)
    plan_path = Path(product_root) / qa_brief.WORK_PLAN_RELPATH

    def compile_blind(build_brief_md: str, *, system_alerts: List[str], facts: List[str]) -> str:
        prompt = compiler(build_brief_md, system_alerts=system_alerts, facts=facts)
        held = build_brief_md + "\n" + plan_path.read_text(encoding="utf-8")
        leaks = qa_brief.blind_leaks(prompt, sealed, held)
        if leaks:
            raise BlindRuleBroken("; ".join(leaks))
        return prompt

    return compile_blind

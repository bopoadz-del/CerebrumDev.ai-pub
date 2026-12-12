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

The step calls themselves join this module as each step lands on master.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, List

FLOW_RUN_RELPATH = Path("docs") / "FLOW_RUN.json"
SCHEMA = "flow_run.v1"
FIRST_STEP = 5
LAST_STEP = 9
OUTCOMES = ("running", "plan_blocked", "held_qa", "not_ready", "store_green")
ENTRY_KEYS = frozenset({"step", "status", "file", "sha256"})


class FlowRunNotFound(FileNotFoundError):
    """No run record in this product root."""


class FlowRunInvalid(ValueError):
    """A run record that breaks the flow_run.v1 form or the step order."""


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

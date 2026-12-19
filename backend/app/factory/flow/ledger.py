"""The flow's step ledger: one JSON line per step event, appended to
``<workspace>/docs/FLOW_LEDGER.jsonl``.

Copied from the old build ledger's append and read, stripped of the old
roles and phases: the flow records only which step started, finished, was
refused or was stopped, and why. A line that cannot be read back is a typed
error.
"""

from __future__ import annotations

import json
import time
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List

LEDGER_RELPATH = Path("docs") / "FLOW_LEDGER.jsonl"


class StepEvent(str, Enum):
    started = "STEP_STARTED"
    done = "STEP_DONE"
    refused = "STEP_REFUSED"
    stopped = "STEP_STOPPED"


class LedgerError(ValueError):
    """The ledger file holds a line that is not a step event."""


class Ledger:
    def __init__(self, workspace: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(workspace) / LEDGER_RELPATH
        self.clock = clock

    def append(self, step: int, event: StepEvent, detail: str = "") -> Dict[str, Any]:
        record = {"at": self.clock(), "step": step, "event": event.value, "detail": detail}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record

    def read(self) -> List[Dict[str, Any]]:
        if not self.path.is_file():
            return []
        out = []
        for n, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            try:
                record = json.loads(line)
            except ValueError as exc:
                raise LedgerError(f"ledger line {n} is not JSON: {exc}") from exc
            if not isinstance(record, dict) or record.get("event") not in {e.value for e in StepEvent}:
                raise LedgerError(f"ledger line {n} is not a step event")
            out.append(record)
        return out

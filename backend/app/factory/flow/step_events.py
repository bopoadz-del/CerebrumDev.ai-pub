"""One line per step event, written twice: to the run's ledger
(``docs/FLOW_LEDGER.jsonl``) and to the server log.

A server log line carries only typed facts: which session and build, which
step, and how it went, as the step's own typed status, the stop's kind or the
refusing error's class name. Never an error's text, a list's text, a key or
anything the user wrote: those can carry what the log must not hold.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app.factory.flow.ledger import Ledger, StepEvent

logger = logging.getLogger("cerebrumdev.factory.flow")

_LINE = "flow step event=%s session=%s build=%s step=%s outcome=%s"


@dataclass(frozen=True)
class StepEvents:
    """The run's step events: ``root`` is the product root, ``session_id``
    and ``build_id`` name the run in every line."""

    root: Path
    session_id: str
    build_id: str

    def _emit(self, step: int, event: StepEvent, outcome: str) -> None:
        Ledger(self.root).append(step, event, outcome)
        logger.info(_LINE, event.name, self.session_id or "-", self.build_id or "-", step, outcome or "-")

    def started(self, step: int) -> None:
        self._emit(step, StepEvent.started, "")

    def ended(self, step: int, status: str) -> None:
        """``status`` is the typed status the step recorded for itself."""
        self._emit(step, StepEvent.done, status)

    def stopped(self, step: int, kind: str) -> None:
        """``kind`` is the run's stopped outcome (``owner_stopped`` or ``interrupted``)."""
        self._emit(step, StepEvent.stopped, kind)

    def refused(self, step: int, error: BaseException) -> None:
        """Only the error's class name is written: its text stays in the run's own error file."""
        self._emit(step, StepEvent.refused, type(error).__name__)

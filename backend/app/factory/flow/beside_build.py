"""What goes on beside the Writer's first round: the audit of the plan's technical part with
the note to the Writer, and then the sealed lists of step 6.

The Writer builds from the approved plan at once and is told from his first message that a
note will come. The side starts when that message has been made, for the plan's files are
replaced when the plan is locked. The round asks it for two things:

* ``wait_note``: after a pass, before anything of it is closed or told on. The audit has a
  time limit, so nobody waits for ever.
* ``wait_sealed``: before the round is recorded, for the record takes step 6 before step 7.

``leave`` ends it when the round ended without it: what a model still answers then comes to
nobody and nothing more is written, so whoever ends the run finds the files at rest.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from app.factory.flow.llm import CallStopped, Messages

#: How often a wait looks whether the owner pressed Stop.
LOOK_S = 0.1


class SealFailed(RuntimeError):
    """The work beside the build failed after every try; ``__cause__`` is its own error."""


class Left(CallStopped):
    """The round this work stood beside has ended without it."""


class Beside:
    """One side thread for ``work``, which is given this object: it asks its model through
    ``ask``, says ``note_is_there`` once, and stops where ``gone`` is true."""

    def __init__(self, llm: Callable[[Messages], Any], work: Callable[["Beside"], None], should_stop: Callable[[], bool]) -> None:
        self._llm, self._work, self._should_stop = llm, work, should_stop
        self._thread: Optional[threading.Thread] = None
        self._note = threading.Event()
        self._lock = threading.Lock()
        self._asking = False  # the side's own thread waits for a model
        self._left = self._given = False
        self._error: Optional[BaseException] = None

    def gone(self) -> bool:
        return self._left

    def note_is_there(self) -> None:
        self._given = True
        self._note.set()

    def ask(self, messages: Messages) -> Any:
        """The model call of this side: once it was left, no question goes out and no answer comes in."""
        own = threading.current_thread() is self._thread
        with self._lock:
            self._refuse_left()
            self._asking = self._asking or own
        try:
            return self._llm(messages)
        finally:
            with self._lock:
                self._asking = self._asking and not own
                self._refuse_left()

    def _refuse_left(self) -> None:
        if self._left:
            raise Left("the round this stood beside has ended")

    def start(self) -> None:
        """Begin, once: a further call changes nothing."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="flow-beside-build", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        try:
            self._work(self)
        except BaseException as exc:  # noqa: BLE001 — told to the round, which waits for it
            self._error = exc
        finally:
            self._note.set()

    def _until(self, there: Callable[[], bool], *, note: bool = False) -> None:
        self.start()
        while not there():
            if self._should_stop():
                raise CallStopped("the owner pressed Stop while the build waited for the audit or the lists")
        if self._error is not None and not (note and self._given):
            raise self._error

    def wait_note(self) -> None:
        """Until the note is in the Writer's folder. What went wrong before is raised here; what
        goes wrong after it is told by ``wait_sealed``, when the build has closed and is kept."""
        self._until(lambda: self._note.wait(LOOK_S), note=True)

    def wait_sealed(self) -> None:
        """Until step 6 is recorded."""

        def ended() -> bool:
            assert self._thread is not None
            self._thread.join(LOOK_S)
            return not self._thread.is_alive()

        self._until(ended)

    def leave(self) -> None:
        """Nothing more of this side is written once this returns. A model that has not
        answered yet is not waited for."""
        with self._lock:
            self._left = True
        while self._thread is not None and self._thread.is_alive() and not self._asking:
            self._thread.join(0.02)

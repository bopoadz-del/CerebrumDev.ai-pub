"""The old build's readers of its own event stream, for a cut writer pass.

The pass limits and the done/failing-test facts are the new engine's
(``app.factory.flow.writer_continuation``) and are imported from there, so an
old caller still has one module to ask.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Sequence, Tuple

from app.factory.flow.writer_continuation import (  # noqa: F401
    DEFAULT_MAX_PASSES,
    DEFAULT_MIN_PASS_S,
    DEFAULT_PROGRESS_WINDOW_S,
    Decision,
    FILES_LISTED,
    NO_ROOM_ALLOWANCE,
    NO_ROOM_CEILING,
    RESUMED_KEY,
    TESTS_LISTED,
    _int,
    decide,
    done_files,
    done_steps,
    failing_tests,
    is_wall_cut,
    max_writer_passes,
    min_pass_s,
    no_room_reason,
    progress_window_s,
    render_done_section,
)

#: The run-state key holding the writer passes this run has used.
STATE_KEY = "writer_continuation"


#: The ledger payload key of the continue / stop NOTE.
NOTE_KEY = "writer_continuation"


def _ts(event: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(getattr(event, "ts", "") or ""))
    except ValueError:
        return None


def _step_key(event: Any, payload: Dict[str, Any]) -> Optional[Tuple[str, Any]]:
    """Which report a STEP record is: the relayed line itself, whole (the
    same line said again is the same report, not new work); a record with
    no line falls back to its own running counter."""
    line = " ".join(str(getattr(event, "detail", "") or "").split())
    if line:
        return ("line", line)
    counter = _int(payload.get("steps_reported"))
    return None if counter is None else ("count", counter)


def _is_writer_start(event: Any) -> bool:
    kind = getattr(getattr(event, "kind", None), "value", getattr(event, "kind", None))
    role = getattr(getattr(event, "role", None), "value", getattr(event, "role", None))
    return str(kind or "") == "PHASE_STARTED" and str(role or "") == "WRITER"


def progress_at_cut(events: Sequence[Any], *, now: datetime, window_s: float) -> Dict[str, int]:
    """What the coding agent visibly did in the ``window_s`` before ``now``.

    ``steps``: steps first reported inside the window. A STEP record (it
    carries ``steps_reported`` and no file count; a heartbeat carries both)
    counts once: a line already reported earlier in the run -- said again,
    or reported by an earlier pass -- is not new work.
    ``files_grown``: the last ``files_on_disk`` in the window minus this
    pass's highest count before the window (or, with none, the window's
    first count). A count that fell and came back is not growth, and a lone
    count has nothing to compare against, so it is 0. Each WRITER phase start opens a
    new pass (its counts are relative to its own start). Events without a
    readable timestamp are not evidence.
    """
    from app.factory.build.authorship import is_coding_agent_source
    from app.factory.flow.codewhale_worker import FILES_ON_DISK, STEPS_REPORTED

    start = now - timedelta(seconds=float(window_s))
    seen_steps: set = set()
    steps = 0
    peak_before: Optional[int] = None
    first_in: Optional[int] = None
    last: Optional[int] = None
    for event in events:
        if _is_writer_start(event):
            peak_before, first_in, last = None, None, None
            continue
        payload = getattr(event, "payload", None) or {}
        if not is_coding_agent_source(payload.get("source")):
            continue
        at = _ts(event)
        if at is None:
            continue
        if at.tzinfo is None and now.tzinfo is not None:
            at = at.replace(tzinfo=now.tzinfo)
        if at > now:
            continue
        files = _int(payload.get(FILES_ON_DISK))
        if _int(payload.get(STEPS_REPORTED)) is not None and files is None:
            key = _step_key(event, payload)
            if key is not None and key not in seen_steps:
                seen_steps.add(key)
                if at >= start:
                    steps += 1
        if files is None:
            continue
        if at < start:
            peak_before = files if peak_before is None else max(peak_before, files)
            continue
        if first_in is None:
            first_in = files
        last = files
    # The baseline is the highest count before the window; with none, the
    # window's own first count. A count that fell and came back is not
    # growth: only a rise above the baseline is.
    baseline = peak_before if peak_before is not None else first_in
    grown = 0
    if last is not None and baseline is not None:
        grown = max(0, last - baseline)
    return {"steps": steps, "files_grown": grown}


def pass_label(state: Dict[str, Any]) -> str:
    """"pass 2 of 3" while a continuation is running, else ""."""
    record = state.get(STATE_KEY) or {}
    running = _int(record.get("pass_running"))
    limit = _int(record.get("max_passes"))
    if running and limit and running > 1:
        return f"pass {running} of {limit}"
    return ""


#: The ledger kinds that end a continued writer pass by themselves: its gate
#: spoke (GATE_PASSED / GATE_FAILED), the pass died without being continued
#: (PHASE_ABORTED: a pass that IS continued writes the next decision note
#: instead, never an abort), or the run gave its verdict (RUN_SUCCEEDED /
#: RUN_FAILED). Every other kind (NOTE, REWORK, CLONE, PILOT_OPENED) follows
#: one of these or says nothing about the pass.
PASS_END_KINDS = frozenset({"GATE_PASSED", "GATE_FAILED", "PHASE_ABORTED", "RUN_SUCCEEDED", "RUN_FAILED"})


def _pass_ended(kind: str, event: Any) -> bool:
    """One of :data:`PASS_END_KINDS`, or a step other than the writer
    starting: the continued writer pass is over (its own start is a WRITER
    phase start)."""
    if kind in PASS_END_KINDS:
        return True
    role = getattr(event, "role", None)
    return kind == "PHASE_STARTED" and str(getattr(role, "value", role) or "") != "WRITER"


#: The payload key of the NOTE ``RoleRunner.run`` writes on every start,
#: before any phase (``RoleRunner._note_plan_budget``). A build is started
#: through ``build_jobs.start_runner_build`` (the chat's Try again, the
#: architect route, the boot-time resume of an interrupted call) or the CLI,
#: and each ends in ``RoleRunner.run``; so this one record marks a new runner
#: on the ledger whatever the door wrote before it -- a stalled build's
#: resume writes no ``resumed`` NOTE.
RUNNER_START_KEY = "plan_budget"


def _runner_took_over(kind: str, payload: Dict[str, Any]) -> bool:
    """A record of a runner starting on this workspace: the NOTE every
    ``RoleRunner.run`` writes before its first phase
    (:data:`RUNNER_START_KEY`), and the doors' own records -- a fresh run
    (RUN_STARTED), the pilot cycle (PILOT_OPENED), a resume (the NOTE
    carrying ``resumed``) and Continue with new answers (the NOTE carrying
    ``ledger.INPUTS_REBASED_KEY``)."""
    from app.factory.build.ledger import INPUTS_REBASED_KEY

    if kind in ("RUN_STARTED", "PILOT_OPENED"):
        return True
    return kind == "NOTE" and bool(
        payload.get(RUNNER_START_KEY) or payload.get("resumed") or payload.get(INPUTS_REBASED_KEY)
    )


def floor_view(events: Sequence[Any]) -> Optional[Dict[str, Any]]:
    """The newest continue / stop decision of this run, for the build card.

    Read from the NOTE the runner wrote (its typed payload and its own
    sentence), so the card states exactly what the runner decided: the pass
    now running and its limit, the writer time used and the ceiling. None
    when the runner that has the build now made no decision (a decision made
    before the last record of a runner starting -- a fresh run, a resume,
    the pilot cycle, Continue with new answers -- was another's), and None
    once a continued pass has ended (a gate verdict, the pass aborted, the
    run's own verdict, or another phase starting after the decision), so the
    card never says "continuing" afterwards.
    """
    found: Optional[Any] = None
    for event in events:
        kind = str(getattr(getattr(event, "kind", None), "value", getattr(event, "kind", None)) or "")
        payload = getattr(event, "payload", None) or {}
        if _runner_took_over(kind, payload):
            # Another runner has the build from here. Its continuation
            # record starts empty, so nothing an earlier runner decided (a
            # pass number, the writer time used, a grant) is this run's.
            found = None
            continue
        if isinstance(payload.get(NOTE_KEY), dict):
            found = event
        elif found is not None and found.payload[NOTE_KEY].get("go") and _pass_ended(kind, event):
            # The continued pass has ended (a gate gave its verdict, or the
            # next step started): "continuing" is no longer true.
            found = None
    if found is None:
        return None
    record = dict((getattr(found, "payload", None) or {})[NOTE_KEY])
    ceiling = float(record.get("ceiling_s") or 0.0)
    return {
        "continuing": bool(record.get("go")),
        "pass": _int(record.get("pass_next")),
        "max_passes": _int(record.get("max_passes")),
        "writer_minutes": round(float(record.get("writer_seconds") or 0.0) / 60.0),
        "ceiling_minutes": round(ceiling / 60.0) if ceiling > 0 else None,
        "text": str(getattr(found, "detail", "") or ""),
        "ts": str(getattr(found, "ts", "") or ""),
    }

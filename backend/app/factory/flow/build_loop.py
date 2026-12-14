"""Step 7: the Writer's loop, from the approved plan to the build receipt.

One turn: ``build_run.writer_prompt`` (the one gate, ``require_approved``, and
the one door, ``brief_compiler``) -> the Writer's call -> ``parse_turn`` ->
``apply_turn`` (code writes; delegation through the referee) -> the turn's
facts into the next prompt. The build ends only through
``build_run.close_build``, on the Writer's own ``close`` action.

The Writer learns the action form from ``standards/writer_actions.json`` (JSON
hints, passed as facts). Code decides nothing for the Writer: it checks. A
reply that is not a valid list of actions, a refused action and a close that
cannot run are each returned to the Writer as a fact, in the error's words.
``max_turns`` is the caller's bound on the Writer's turns: past it the build is
refused (``BuildNotClosed``), never looped. ``check_prompt`` is the caller's
check of every compiled prompt before it reaches the Writer (the run passes the
Blind Rule check, ``flow_run.check_blind``); a prompt it refuses raises and no
call is made. Nothing here reads anything of QA.

After every turn, and after the self-test that ``close_build`` runs, a change
to a Factory-owned file is refused and named (``factory_owned``): the turn's
close does not run, and a receipt already written is removed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, List, Optional

from app.factory.flow.build_actions import (
    ActionInvalid,
    CloseAction,
    Messages,
    SubAgentCall,
    TurnResult,
    apply_turn,
    parse_turn,
)
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_referee import FailLedger
from app.factory.flow.build_run import close_build, open_ledger, writer_prompt
from app.factory.flow.factory_owned import owned_copy, owned_record, refuse_changes
from app.factory.flow.llm import NoJsonObject

CATALOGUE_PATH = Path(__file__).resolve().parent / "standards" / "writer_actions.json"

WriterCall = Callable[[Messages], dict]


class BuildNotClosed(RuntimeError):
    """The Writer did not close the build within the caller's turns."""


def action_facts(path: Path = CATALOGUE_PATH) -> List[str]:
    """The action form, one line each, from the JSON catalogue."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    lines = [str(data["reply"])]
    for entry in data["actions"]:
        lines.append(f"{entry['action']} {{{', '.join(entry['fields'])}}}: {entry['code_does']}")
    return lines


def writer_messages(prompt: str) -> Messages:
    """The compiled prompt is the whole message: no second door to the Writer."""
    return [{"role": "user", "content": prompt}]


def _close_blocked(ledger: FailLedger, result: TurnResult) -> Optional[str]:
    if result.facts:
        return f"{len(result.facts)} action(s) of this turn were refused"
    waiting = sorted({d.work_item_id for d in ledger.dispatches if ledger.awaiting(d.work_item_id)})
    if waiting:
        return f"work item(s) {waiting} have a delivery awaiting your accept or reject"
    return None


def _turn_facts(result: TurnResult) -> List[str]:
    return [*(f"code wrote {p}" for p in result.written), *result.facts]


def run_writer_loop(
    root: Path | str,
    *,
    writer: WriterCall,
    subagent: SubAgentCall,
    facts: List[str],
    max_turns: int,
    build_id: str,
    round: int,
    selftest_argv: List[str],
    timeout_s: float,
    check_prompt: Callable[[str], str],
) -> BuildReceipt:
    """Run the Writer's turns until its ``close`` runs; return the receipt."""
    if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1:
        raise ValueError("max_turns must be a whole number of at least 1")
    root = Path(root)
    hints = action_facts()
    record = owned_record(root)
    kept = owned_copy(root, record)
    last: List[str] = []
    for _ in range(max_turns):
        prompt = check_prompt(writer_prompt(root, facts=[*hints, *facts, *last]))
        try:
            turn = parse_turn(writer(writer_messages(prompt)))
        except (NoJsonObject, ActionInvalid) as exc:
            last = [f"your last reply was refused: {exc}"]
            continue
        ledger = open_ledger(root)
        try:
            result = apply_turn(root, ledger, turn, subagent=subagent)
        finally:
            refused = refuse_changes(root, record, kept)
        result.facts.extend(refused)
        last = _turn_facts(result)
        close: Optional[CloseAction] = result.close
        if close is None:
            continue
        blocked = _close_blocked(ledger, result)
        if blocked:
            last.append(f"close not run: {blocked}")
            continue
        # The self-test runs inside the close and may change a Factory file
        # before the close stops with an error: the guard runs either way.
        try:
            receipt = close_build(
                root,
                build_id=build_id,
                round=round,
                start=close.start,
                environment=list(close.environment),
                selftest_argv=selftest_argv,
                timeout_s=timeout_s,
            )
        finally:
            refused = refuse_changes(root, record, kept)
        if not refused:
            return receipt
        (root / RECEIPT_RELPATH).unlink()
        last.extend(refused)
    raise BuildNotClosed(f"the Writer did not close the build in {max_turns} turn(s)")

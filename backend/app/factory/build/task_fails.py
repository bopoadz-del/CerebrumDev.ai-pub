"""The Writer's two-fails rule, as the referee: a recorded count per work item.

The Writer leads its agents; this module only produces facts. It counts the
fails of one work item, records each in the build ledger, and refuses a
third dispatch of that item to an agent. What the Writer does about a
taken-over item is the Writer's: the facts reach its prompt through the
brief compiler (``render_take_over_alerts``, FBRIEF), never through here.

The count is keyed on ``(build_id, plan_version, work_item_id)`` and never on
the agent, so changing the agent does not reset it. It is derived from the
ledger every time it is read, so a resume or a rework re-entry cannot lose it.

States of a work item (named and recorded):

* ``open``         -- no fail recorded; an agent may be dispatched.
* ``failed_once``  -- one fail; the Writer may give one piece of feedback and
  dispatch again.
* ``taken_over``   -- two fails; a third dispatch to an agent is refused and the
  Writer writes the item itself.
* ``failed``       -- the Writer's own attempt after the take-over failed too;
  the item is recorded as failed and the build goes down the existing fail
  path.

What counts as a fail is a fact handed in by the caller (the check the piece
was given, and that check's own reason). This module never looks at code, a
name, a file or a product.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from app.factory.build.ledger import BuildLedger, EventKind
from app.factory.build.roles_models import RoleError

STATE_OPEN = "open"
STATE_FAILED_ONCE = "failed_once"
STATE_TAKEN_OVER = "taken_over"
STATE_FAILED = "failed"

#: Fails of one work item after which no agent is dispatched for it again.
TAKE_OVER_AT = 2


class TaskRefused(RuntimeError):
    """A dispatch of a work item that has already failed twice."""

    def __init__(self, take_over: "TakeOver") -> None:
        self.take_over = take_over
        super().__init__(
            f"work item {take_over.work_item_id} failed {len(take_over.fails)} "
            f"times with an agent; it is the Writer's now, not dispatched again"
        )


#: The stop reason when a taken-over item fails again (state ``failed``): the
#: build ends on the existing fail path; no further rework is issued for it.
TAKEN_OVER_ITEM_FAILED = "taken_over_item_failed"

#: The check a taken-over item fails when the Writer's pass ends without it
#: written (3a.3: the item is recorded as failed, not left silent).
TAKE_OVER_UNWRITTEN = "take_over_unwritten"


class TakeOverUnwritten(RoleError):
    """The Writer's pass ended with a taken-over item not written.

    The role raises it; the runner records the item's failed row
    (``TAKE_OVER_UNWRITTEN``) and the build goes down the existing fail path."""

    def __init__(self, work_item_id: str, detail: str) -> None:
        super().__init__(detail, reason=TAKE_OVER_UNWRITTEN, location=work_item_id)
        self.work_item_id = work_item_id


#: The check a work item fails when the agent call made for it came back with
#: nothing: the dispatch happened, no body was returned.
AGENT_RETURNED_NOTHING = "agent_returned_nothing"


class AgentReturnedNothing(RoleError):
    """An agent dispatched for one work item returned nothing for it.

    The role raises it instead of templating the item; the runner records the
    item's fail (``AGENT_RETURNED_NOTHING``) and the build goes down the
    existing fail path."""

    def __init__(self, work_item_id: str, agent_name: str, detail: str) -> None:
        super().__init__(detail, reason=AGENT_RETURNED_NOTHING, location=work_item_id)
        self.work_item_id = work_item_id
        self.agent_name = agent_name


@dataclass(frozen=True)
class Fail:
    fail_no: int
    check: str
    reason: str
    ledger_seq: int

    def to_json(self) -> Dict[str, Any]:
        return {
            "fail_no": self.fail_no,
            "check": self.check,
            "reason": self.reason,
            "ledger_seq": self.ledger_seq,
        }


@dataclass(frozen=True)
class TakeOver:
    """What the brief compiler renders as the owner's alert, one per item."""

    work_item_id: str
    agent_name: str
    plan_version: str
    fails: Tuple[Fail, ...] = field(default_factory=tuple)

    def to_json(self) -> Dict[str, Any]:
        return {
            "work_item_id": self.work_item_id,
            "agent_name": self.agent_name,
            "plan_version": self.plan_version,
            "fails": [f.to_json() for f in self.fails],
        }


def _required(name: str, value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise ValueError(f"{name} is required to record a work item's fail")
    return text


def _fail_events(
    ledger: BuildLedger, build_id: str, plan_version: str, work_item_id: str
) -> List[Any]:
    out = []
    for event in ledger.events():
        if event.kind is not EventKind.TASK_FAILED:
            continue
        p = event.payload
        if (
            p.get("build_id") == build_id
            and p.get("plan_version") == plan_version
            and p.get("work_item_id") == work_item_id
        ):
            out.append(event)
    return out


def fail_count(
    ledger: BuildLedger, *, build_id: str, plan_version: str, work_item_id: str
) -> int:
    return len(_fail_events(ledger, build_id, plan_version, work_item_id))


def state_of(
    ledger: BuildLedger, *, build_id: str, plan_version: str, work_item_id: str
) -> str:
    count = fail_count(
        ledger, build_id=build_id, plan_version=plan_version, work_item_id=work_item_id
    )
    if count <= 0:
        return STATE_OPEN
    if count < TAKE_OVER_AT:
        return STATE_FAILED_ONCE
    if count == TAKE_OVER_AT:
        return STATE_TAKEN_OVER
    return STATE_FAILED


def take_over_of(
    ledger: BuildLedger, *, build_id: str, plan_version: str, work_item_id: str
) -> TakeOver | None:
    """The take-over fact of one item, or None while an agent may still try."""
    events = _fail_events(ledger, build_id, plan_version, work_item_id)
    if len(events) < TAKE_OVER_AT:
        return None
    agent_fails = events[:TAKE_OVER_AT]
    return TakeOver(
        work_item_id=work_item_id,
        agent_name=str(agent_fails[-1].payload.get("agent_name") or ""),
        plan_version=plan_version,
        fails=tuple(
            Fail(
                fail_no=int(e.payload.get("fail_no") or i + 1),
                check=str(e.payload.get("check") or ""),
                reason=str(e.payload.get("reason") or ""),
                ledger_seq=e.seq,
            )
            for i, e in enumerate(agent_fails)
        ),
    )


def record_fail(
    ledger: BuildLedger,
    *,
    build_id: str,
    plan_version: str,
    work_item_id: str,
    agent_name: str,
    round_no: int,
    check: str,
    reason: str,
) -> str:
    """Record one fail of a work item and return the item's new state.

    One gate round is one fail of an item: a second record of the same
    ``(item, round)`` counts once whatever checks it names, so a replayed
    round, whole or with only some of its checks, never moves the count. The
    Writer's own ``TAKE_OVER_UNWRITTEN`` fail is its own fact beside the
    round's gate fail. The second fail also records ``TASK_TAKEN_OVER``
    carrying the two fails.
    """
    build_id = _required("build_id", build_id)
    plan_version = _required("plan_version", plan_version)
    work_item_id = _required("work_item_id", work_item_id)
    agent_name = _required("agent_name", agent_name)
    check = _required("check", check)
    if isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1:
        raise ValueError(f"round_no must be a positive whole number, got {round_no!r}")
    reason = str(reason or "").strip()

    events = _fail_events(ledger, build_id, plan_version, work_item_id)
    unwritten = check == TAKE_OVER_UNWRITTEN
    for e in events:
        if e.payload.get("round") == round_no and (
            (e.payload.get("check") == TAKE_OVER_UNWRITTEN) == unwritten
        ):
            return state_of(
                ledger,
                build_id=build_id,
                plan_version=plan_version,
                work_item_id=work_item_id,
            )
    fail_no = len(events) + 1
    by = "agent" if fail_no <= TAKE_OVER_AT else "writer"
    ledger.append(
        EventKind.TASK_FAILED,
        detail=f"work item {work_item_id} failed check {check} (fail {fail_no}, {by})",
        payload={
            "build_id": build_id,
            "plan_version": plan_version,
            "work_item_id": work_item_id,
            "agent_name": agent_name,
            "round": round_no,
            "check": check,
            "reason": reason,
            "fail_no": fail_no,
            "by": by,
        },
    )
    if fail_no == TAKE_OVER_AT:
        take_over = take_over_of(
            ledger,
            build_id=build_id,
            plan_version=plan_version,
            work_item_id=work_item_id,
        )
        if take_over is None:
            raise RuntimeError(
                f"work item {work_item_id} reached fail {fail_no} but its"
                " take-over could not be read back from the ledger"
            )
        ledger.append(
            EventKind.TASK_TAKEN_OVER,
            detail=f"work item {work_item_id} taken over by the Writer after two fails",
            payload={"build_id": build_id, **take_over.to_json()},
        )
    return state_of(
        ledger, build_id=build_id, plan_version=plan_version, work_item_id=work_item_id
    )


def assert_dispatchable(
    ledger: BuildLedger, *, build_id: str, plan_version: str, work_item_id: str
) -> None:
    """Raise :class:`TaskRefused` for an item that already failed twice."""
    take_over = take_over_of(
        ledger, build_id=build_id, plan_version=plan_version, work_item_id=work_item_id
    )
    if take_over is not None:
        raise TaskRefused(take_over)


def split_dispatchable(
    ledger: BuildLedger,
    *,
    build_id: str,
    plan_version: str,
    work_item_ids: Sequence[str],
) -> Tuple[List[str], List[TakeOver]]:
    """Split ids into those an agent may take and the Writer's take-overs."""
    dispatchable: List[str] = []
    take_overs: List[TakeOver] = []
    seen: set = set()
    for wid in work_item_ids:
        if wid in seen:
            continue
        seen.add(wid)
        take_over = take_over_of(
            ledger, build_id=build_id, plan_version=plan_version, work_item_id=wid
        )
        if take_over is None:
            dispatchable.append(wid)
        else:
            take_overs.append(take_over)
    return dispatchable, take_overs


def take_overs_json(take_overs: Iterable[TakeOver]) -> List[Mapping[str, Any]]:
    return [t.to_json() for t in take_overs]


def take_overs_from_json(rows: Iterable[Mapping[str, Any]]) -> List[TakeOver]:
    """The ``TakeOver`` facts back from the JSON ``take_overs_json`` wrote."""
    return [
        TakeOver(
            work_item_id=str(row["work_item_id"]),
            agent_name=str(row["agent_name"]),
            plan_version=str(row["plan_version"]),
            fails=tuple(
                Fail(
                    fail_no=int(f["fail_no"]),
                    check=str(f["check"]),
                    reason=str(f["reason"]),
                    ledger_seq=int(f["ledger_seq"]),
                )
                for f in (row.get("fails") or ())
            ),
        )
        for row in rows
    ]


def record_round_fails(
    ledger: BuildLedger,
    *,
    build_id: str,
    plan_version: str,
    round_no: int,
    findings: Iterable[Any],
    dispatched: Mapping[str, str],
) -> Dict[str, str]:
    """Turn one gate round's typed findings into fails of the agents' items.

    ``dispatched`` maps each work item an agent wrote in this round to the
    agent's dispatch label. A finding counts against an item only when its
    typed ``capability_id`` names a dispatched item; a finding with no
    ``capability_id`` (infrastructure, a re-check line) is nobody's fail, and
    an item the Writer kept or wrote itself is not an agent's fail.

    One round is one fail of an item however many checks named it: the item's
    checks are joined (sorted, so a replay of the same round is the same fact)
    and recorded once. Returns ``{work_item_id: state}`` for each item failed.
    """
    checks: Dict[str, List[str]] = {}
    reasons: Dict[str, List[str]] = {}
    for f in findings or ():
        wid = getattr(f, "capability_id", None)
        if not wid or wid not in dispatched:
            continue
        check = str(getattr(f, "check_id", "") or "").strip()  # Finding fills it from the gate
        if not check:
            raise ValueError(f"finding on {wid} carries no check id")
        checks.setdefault(wid, [])
        if check not in checks[wid]:
            checks[wid].append(check)
        reasons.setdefault(wid, []).append(str(f))
    states: Dict[str, str] = {}
    for wid in sorted(checks):
        states[wid] = record_fail(
            ledger,
            build_id=build_id,
            plan_version=plan_version,
            work_item_id=wid,
            agent_name=dispatched[wid],
            round_no=round_no,
            check=",".join(sorted(checks[wid])),
            reason="; ".join(reasons[wid]),
        )
    return states


#: ``ctx.state`` key the WRITER role fills each pass: ``{work_item_id: label}``
#: for exactly the items an agent (a per-capability coder call) wrote.
AGENT_DISPATCHED_KEY = "agent_dispatched"

#: ``ctx.state`` keys the runner fills before each WRITER pass: the items no
#: agent may be dispatched again (the third dispatch is refused) and their
#: ``TakeOver`` facts as JSON, which the brief compiler renders as the alert.
REFUSED_DISPATCH_KEY = "refused_dispatch"
TAKE_OVERS_KEY = "take_overs"


def plan_version_of(plan: Any) -> str:
    """The content hash of the capability plan the Writer is given (Q15).

    Each capability id with its sorted block ids, sorted, sha256, first 12 hex.
    The same plan in any order is the same version; another capability or
    another block is another version, so the count starts again."""
    rows = sorted(
        str(cap.capability_id) + "\x00" + ",".join(sorted(str(b) for b in (cap.block_ids or ())))
        for cap in getattr(plan, "capabilities", ())
    )
    if not rows:
        raise ValueError("a plan with no capabilities has no version")
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()[:12]

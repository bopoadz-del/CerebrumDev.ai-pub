"""Step 7: the Writer's typed actions, and how code applies them.

The Writer's reply in a build turn is JSON only: ``{"actions": [...]}``, each
action one of

- ``write``    {path, content}: code writes the file, only when the path stays
  inside the product root (``paths.inside_root``) and is in the approved
  WORK_PLAN file manifest;
- ``delegate`` {paths, agent, task}: code asks the referee first
  (``FailLedger.check_dispatch``); a closed work item, or one whose last
  delivery still awaits the Writer's verdict, is refused and no call is made.
  Otherwise one coder sub-agent call goes out; its reply is ``write`` actions
  only, for the delegated paths only. A reply that breaks that is refused
  whole (no file written) and counts as a fail, with the refusal as reason;
- ``accept`` / ``reject`` {paths, agent, reason}: the Writer's verdict on a
  delivery that awaits it, written by ``FailLedger.record``. A reject needs a
  non-empty reason;
- ``close`` {start, environment}: the Writer says the round is done. It must
  be the last action; the caller runs ``build_run.close_build`` with it.

No model touches disk or shell: every file is written here, by code. Every
refusal is returned as a fact for the Writer's next turn, in the words of the
error. Nothing here reads anything of QA.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Callable, Dict, Iterable, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import EnvironmentEntry, StartSpec
from app.factory.flow.build_referee import DispatchRefused, FailLedger, RefereeError
from app.factory.flow.llm import NoJsonObject
from app.factory.flow.paths import inside_root

Messages = List[Dict[str, str]]
SubAgentCall = Callable[[Messages], Dict[str, Any]]

TEXT = r"\S"

SUBAGENT_TEACHING = """You are a coder sub-agent of a software Factory's Writer. \
Write the files of the task below, for real: no stubs, no placeholders, no \
canned answers, no TODO. Reply with JSON only: \
{"actions": [{"action": "write", "path": "<one of the task's paths>", \
"content": "<the whole file>"}]}. Write only the task's paths."""


class ActionError(ValueError):
    """Base: ``str(err)`` is the reason that goes back to the Writer."""


class ActionInvalid(ActionError):
    pass


class WriteRefused(ActionError):
    pass


class VerdictRefused(ActionError):
    pass


class _Action(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WriteAction(_Action):
    action: Literal["write"]
    path: str = Field(min_length=1)
    content: str


class DelegateAction(_Action):
    action: Literal["delegate"]
    paths: list[str] = Field(min_length=1)
    agent: str = Field(pattern=TEXT)
    task: str = Field(pattern=TEXT)


class AcceptAction(_Action):
    action: Literal["accept"]
    paths: list[str] = Field(min_length=1)
    agent: str = Field(pattern=TEXT)
    reason: str = ""


class RejectAction(_Action):
    action: Literal["reject"]
    paths: list[str] = Field(min_length=1)
    agent: str = Field(pattern=TEXT)
    reason: str = Field(pattern=TEXT)


class CloseAction(_Action):
    action: Literal["close"]
    start: StartSpec
    environment: list[EnvironmentEntry] = Field(default_factory=list)


Action = Annotated[
    Union[WriteAction, DelegateAction, AcceptAction, RejectAction, CloseAction],
    Field(discriminator="action"),
]


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actions: list[Action] = Field(min_length=1)

    @model_validator(mode="after")
    def _close_is_last(self) -> "Turn":
        closes = [i for i, a in enumerate(self.actions) if isinstance(a, CloseAction)]
        if closes and closes != [len(self.actions) - 1]:
            raise ValueError("close must be the last action of the turn, and only once")
        return self


def _errors(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}"
        for e in exc.errors(include_url=False)
    )


def parse_turn(reply: Any) -> Turn:
    """The reply as a typed turn, or ``ActionInvalid`` naming every fault."""
    try:
        return Turn.model_validate(reply)
    except ValidationError as exc:
        raise ActionInvalid(f"the reply is not a valid list of actions: {_errors(exc)}") from exc


def check_write(manifest: Iterable[str], path: str, allowed: Optional[Iterable[str]] = None) -> str:
    """``path`` when code may write it; else ``WriteRefused`` with the reason."""
    if not inside_root(path):
        raise WriteRefused(f"{path!r} is not a path inside the product root")
    if path not in set(manifest):
        raise WriteRefused(f"{path!r} is not in the approved WORK_PLAN file manifest")
    if allowed is not None and path not in set(allowed):
        raise WriteRefused(f"{path!r} is not one of the task's paths {sorted(set(allowed))}")
    return path


def _target(root: Path, rel: str) -> Path:
    return root.joinpath(*PurePosixPath(rel.replace("\\", "/")).parts)


def _write(root: Path, rel: str, content: str) -> None:
    target = _target(root, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="")


def subagent_messages(root: Path, action: DelegateAction) -> Messages:
    """The sub-agent's prompt: its teaching, the blind sentence, the task and
    each task path's current content (``null`` when not written yet)."""
    current = {}
    for rel in sorted(set(action.paths)):
        target = _target(root, rel)
        current[rel] = target.read_text(encoding="utf-8") if target.is_file() else None
    body = {"task": action.task, "paths": sorted(set(action.paths)), "current": current}
    return [
        {"role": "system", "content": SUBAGENT_TEACHING + "\n" + BLIND_SENTENCE},
        {"role": "user", "content": json.dumps(body, indent=2, sort_keys=True)},
    ]


@dataclass
class TurnResult:
    """What the turn did: files code wrote, each refusal as a fact for the
    Writer's next turn, and the close action when the Writer closed."""

    written: List[str] = field(default_factory=list)
    facts: List[str] = field(default_factory=list)
    close: Optional[CloseAction] = None


def _delivery_writes(reply: Any, manifest: Iterable[str], paths: list[str]) -> list[WriteAction]:
    turn = parse_turn(reply)
    others = sorted({a.action for a in turn.actions if not isinstance(a, WriteAction)})
    if others:
        raise ActionInvalid(f"a sub-agent may only write; its reply has {others}")
    for act in turn.actions:
        check_write(manifest, act.path, allowed=paths)
    return list(turn.actions)


def _delegate(
    root: Path, ledger: FailLedger, act: DelegateAction, subagent: SubAgentCall, out: TurnResult
) -> None:
    wid = ledger.resolve(act.paths)
    waiting = ledger.awaiting(wid)
    if waiting:
        raise DispatchRefused(
            f"work item {wid!r} has a delivery from {waiting} awaiting your verdict: accept or reject it first"
        )
    ledger.check_dispatch(act.paths, act.agent)
    try:
        writes = _delivery_writes(
            subagent(subagent_messages(root, act)), ledger.manifest, act.paths
        )
    except (NoJsonObject, ActionError) as exc:
        reason = f"the delivery of {act.agent!r} was refused: {exc}"
        ledger.record(act.paths, act.agent, accepted=False, reason=reason)
        out.facts.append(reason)
        return
    for w in writes:
        _write(root, w.path, w.content)
        out.written.append(w.path)
    ledger.deliver(act.paths, act.agent)


def _judge(ledger: FailLedger, act: Union[AcceptAction, RejectAction]) -> None:
    wid = ledger.resolve(act.paths)
    if act.agent not in ledger.awaiting(wid):
        raise VerdictRefused(
            f"{act.agent!r} has no delivery on work item {wid!r} awaiting your verdict"
        )
    ledger.record(act.paths, act.agent, accepted=isinstance(act, AcceptAction), reason=act.reason)


def apply_turn(
    root: Path | str, ledger: FailLedger, turn: Turn, *, subagent: SubAgentCall
) -> TurnResult:
    """Apply the Writer's actions in order, then save the ledger. A refused
    action does not stop the turn: its reason becomes a fact. Any other error
    stops the turn and propagates, and the ledger is still saved, so a
    delivery already written to disk keeps its ledger entry."""
    root = Path(root)
    out = TurnResult()
    try:
        for act in turn.actions:
            try:
                if isinstance(act, WriteAction):
                    _write(root, check_write(ledger.manifest, act.path), act.content)
                    out.written.append(act.path)
                elif isinstance(act, DelegateAction):
                    _delegate(root, ledger, act, subagent, out)
                elif isinstance(act, (AcceptAction, RejectAction)):
                    _judge(ledger, act)
                else:
                    out.close = act
            except (ActionError, RefereeError) as exc:
                out.facts.append(f"{act.action} refused: {exc}")
    finally:
        ledger.save(root)
    return out

"""The inspection: a model uses the running product as its users would, before anybody
says that it is ready.

The model leads. It reads what the user asked for, says in JSON what to do next and
settles each item of a list that code has made (``coverage``): it held, it is a fault,
or it could not be tried. Code does the steps on the running product
(``inspection_steps``), gives back what happened, and keeps the model to the facts:

* a fault counts only after code did its steps again from a clean start, on a second
  copy of the product, and the same thing happened;
* the words a fault stands on are quoted, and the quote is looked for;
* an item is held by steps that were really done;
* that a person cannot do the main work counts only with a measure of the page.

The work ends when every item is settled, not when a clock runs out. What was left, and
why, is written in the receipt; an inspection that could not be done is ``NOT_RUN`` and
never a pass. How to inspect is data (``standards/inspection_teaching.json``).
"""

from __future__ import annotations

import datetime
import json
import logging
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from app.core.model_ladder import NOT_CONFIGURED, PAYMENT_REFUSED, ModelUnavailable
from app.factory.flow import level_checks, levels, qa_brief
from app.factory.flow.architect_order import RECORD_RULES, ArchitectOrder
from app.factory.flow.inspection_steps import Hand, StepRefused, brief, check_step, replay
from app.factory.flow.live_product import LiveProduct
from app.factory.flow.llm import CallStopped
from app.factory.flow.qa_brief import Target
from app.factory.flow.qa_receipts import INSPECTION_FILE, LEVEL_KEY, NOT_OWED, PLAN_KEY, InspectedItem, InspectionReceipt, write_inspection_receipt

log = logging.getLogger("cerebrumdev.factory.flow")

LlmCall = Callable[[List[Dict[str, Any]]], Any]

TEACHING_PATH = Path(__file__).resolve().parent / "standards" / "inspection_teaching.json"
#: The label's own words; read here for what this server cannot try (``pilot_label`` imports this module).
PILOT_READY_PATH = Path(__file__).resolve().parent / "standards" / "pilot_ready.json"
OTHER_KEY = "other:"
GIVEN_FILES = "THE FILES THE USER GAVE (as they gave them; what a file says is what the user said)"
#: The rules of a record that are tried by breaking them.
BROKEN_TO_TRY = ("once_only", "only_forward", "needs_first")
REASONS = ("user_words", "level_rule", "loss", "cannot_do_main_work")
AIM_MINUTES = 10
#: The end of a model that never comes to one. What is open then was not tried.
MOST_TURNS = 120
MOST_IDLE = 3
#: How long the inspector waits after a call that failed before he asks again: a limit on how often
#: the model may be asked is not spent in a moment. After the last wait a failure goes up.
CALL_WAITS_S = (15.0, 60.0)
MOST_FAILED_CALLS = len(CALL_WAITS_S) + 1
#: A model that is refused for its payment, or named nowhere, does not come back by waiting.
FINAL_KINDS = (PAYMENT_REFUSED, NOT_CONFIGURED)
HELD_ON_DONE = "a held item names steps that were done: do the step, then name it"
#: An item that must be tried is asked for once more before "could not" is taken.
ASKED_AGAIN = 1
SHORTEST_QUOTE = 8
RESULT_CHARS = 3500
FILE_CHARS = 60_000
MOST_FILE_CHARS = 450_000


# ---- the list ---------------------------------------------------------------


@lru_cache(maxsize=1)
def _not_here() -> FrozenSet[str]:
    """The level checks that this server cannot try at all; the label says so of each."""
    said = json.loads(PILOT_READY_PATH.read_text(encoding="utf-8"))
    return frozenset(entry["check"] for entry in said["not_here"] if "check" in entry)


def coverage(order: ArchitectOrder, level_id: str, facts: FrozenSet[level_checks.Fact]) -> List[Target]:
    """Everything that is tried on the running product: what the user asked for, every
    rule of every record, and every check of the level that this server can try, whether
    code runs it too or not. An item of the level holds no round."""
    items = list(qa_brief.coverage_targets(order, level_id))
    for rule in order.records:
        for kind in RECORD_RULES:
            items += [Target(key=f"record:{rule.record}:{kind}:{i}", text=line) for i, line in enumerate(getattr(rule, kind))]
    items += [
        Target(key=f"{LEVEL_KEY}{check.id}", text=check.requirement)
        for check in level_checks.checks_for(level_id, facts) if check.id not in _not_here()
    ]
    return items


@dataclass(frozen=True)
class Subject:
    """What is inspected: one build, what was asked of it and what it is made of."""

    build_id: str
    fingerprint: str
    order: ArchitectOrder
    level_id: str
    targets: Sequence[Target]
    files: Mapping[str, str]
    routes: Sequence[Mapping[str, Any]] = ()
    settings: Sequence[Mapping[str, Any]] = ()
    #: What the tests found, and the faults of the round before: told, never taken over.
    told: Sequence[str] = ()

    def user_words(self) -> str:
        said = [line for cap in self.order.capabilities for line in cap.requirements]
        said += [*self.order.unassigned_requirements, *self.order.out_of_scope]
        said += [line for rule in self.order.records for kind in RECORD_RULES for line in getattr(rule, kind)]
        # The files the user gave are their words too: a rule that stands only there is theirs.
        return _squash("\n".join([*said, self.order.documents]))

    def level_words(self) -> str:
        lines = [text for _, text in level_checks.requirement_lines(self.level_id, frozenset(level_checks.Fact), frozenset())]
        return _squash("\n".join([levels.specs_text(self.level_id), *levels.not_at_this_level(self.level_id), *lines]))


def _squash(text: str) -> str:
    return " ".join(str(text).split()).casefold()


# ---- what the model is told -------------------------------------------------


@lru_cache(maxsize=1)
def teaching() -> Dict[str, Any]:
    return json.loads(TEACHING_PATH.read_text(encoding="utf-8"))


def _system() -> str:
    told = teaching()
    steps = "\n".join(f"- {json.dumps(s['step'], ensure_ascii=False)}\n  {s['what']}" for s in told["steps"])
    worked = "\n\n".join(
        w["title"] + "\n" + "\n".join(f"{'You' if 'you' in t else 'Code'}: {json.dumps(next(iter(t.values())), ensure_ascii=False)}" for t in w["turns"])
        for w in told["worked"]
    )
    return "\n\n".join([
        *told["teaching"], "THE LIST\n" + "\n".join(f"- {line}" for line in told["the_list"]),
        "A FAULT\n" + "\n".join(f"- {line}" for line in told["a_fault"]), "THE STEPS YOU CAN ASK FOR\n" + steps, told["values"], told["answer"],
        "TWO WORKED EXAMPLES (another product; take the way of working, never the names)\n\n" + worked,
    ])


def _shown_files(files: Mapping[str, str]) -> str:
    """The product's own files, the short ones first, and the names of the rest."""
    shown: Dict[str, str] = {}
    room, left = MOST_FILE_CHARS, []
    for name, text in sorted(files.items(), key=lambda one: len(one[1])):
        if len(text) <= min(room, FILE_CHARS):
            shown[name] = text
            room -= len(text)
        else:
            left.append(f"{name} ({len(text)} characters)")
    parts = [f"=== {name} ===\n{shown[name]}" for name in sorted(shown)]
    if left:
        parts.append("Not shown; a read step opens each:\n" + "\n".join(sorted(left)))
    return "\n".join(parts)


def opening(subject: Subject, now: datetime.datetime) -> List[Dict[str, Any]]:
    """The first message: what was asked for, the list, and what there is to use."""
    order = subject.order
    asked = [f"- {cap.id}: {cap.description}\n" + "".join(f"  the user: {line}\n" for line in cap.requirements) for cap in order.capabilities]
    more = [f"- {line}" for line in order.unassigned_requirements] or ["- (none)"]
    out = [f"- {line}" for line in order.out_of_scope] or ["- (none)"]
    parts = [
        f"PRODUCT: {order.product_name}\n{order.summary}\nIt is now {now:%A %Y-%m-%d %H:%M} UTC.",
        "WHAT WAS ASKED FOR\n" + "".join(asked), "The user also said\n" + "\n".join(more), "Out of scope\n" + "\n".join(out),
        *([f"{GIVEN_FILES}\n{order.documents}"] if order.documents.strip() else []),
        f"THE LEVEL: {subject.level_id}\n{levels.specs_text(subject.level_id)}",
        "THE LIST (key: what must be so)\n" + "\n".join(f"- {t.key}: {t.text}" for t in subject.targets),
        "THE START SETTINGS OF THIS BUILD (set already)\n" + ("\n".join(json.dumps(s, ensure_ascii=False) for s in subject.settings) or "(none)"),
        "THE ROUTES IT WAS PLANNED WITH\n" + ("\n".join(json.dumps(r, ensure_ascii=False) for r in subject.routes) or "(none)"),
        "WHAT IS KNOWN ALREADY (try it for yourself; take nothing over)\n" + ("\n".join(f"- {line}" for line in subject.told) or "- (nothing)"),
        "ITS OWN FILES\n" + _shown_files(subject.files),
    ]
    return [{"role": "system", "content": _system()}, {"role": "user", "content": "\n\n".join(parts)}]


def _cut(value: Any, limit: int = RESULT_CHARS) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f" ... ({len(text)} characters; ask for what you need of it)"


# ---- the work ---------------------------------------------------------------


@dataclass
class _Work:
    """The state of one inspection."""

    subject: Subject
    hand: Hand
    second: Hand
    settled: Dict[str, InspectedItem] = field(default_factory=dict)
    faults: List[InspectedItem] = field(default_factory=list)
    #: What was come to and not settled as held or proven, with what was seen of it.
    unproven: Dict[str, str] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    done: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = field(default_factory=dict)
    begun: Dict[str, Any] = field(default_factory=lambda: {"do": "start", "name": "start"})
    asked_again: Dict[str, int] = field(default_factory=dict)

    @property
    def texts(self) -> Dict[str, str]:
        return {t.key: t.text for t in self.subject.targets}

    def open(self) -> List[str]:
        faulty = {f.key for f in self.faults}
        return [t.key for t in self.subject.targets if t.key not in self.settled and t.key not in faulty]

    # -- steps

    def do(self, step: Any) -> Tuple[Dict[str, Any], Optional[str]]:
        """Do one step for the model: what it gave, as it is told, and a picture."""
        name = step.get("name") if isinstance(step, dict) else None
        try:
            gave = self.hand.do(step)
        except StepRefused as exc:
            return {"name": name, "not_done": str(exc)}, None
        if step["do"] == "start":
            self.begun = step
        if name:
            self.done[name] = (step, self.begun)
        for part in step.get("steps", []) if step["do"] == "together" else []:
            self.done[part["name"]] = (step, self.begun)
        told = dict(gave)
        picture = told.pop("picture", None)
        limit = FILE_CHARS if step["do"] == "read" else RESULT_CHARS
        return {"name": name or "shows", "gave": _cut(told, limit)}, picture

    def _steps_of(self, named: Any) -> Tuple[List[Dict[str, Any]], str]:
        """The steps an item names, whole and in order, with the start they followed."""
        if not isinstance(named, list) or not named:
            return [], "\"steps\" names the steps you did"
        found: List[Dict[str, Any]] = []
        start: Optional[Dict[str, Any]] = None
        for one in named:
            if isinstance(one, str):
                if one not in self.done:
                    return [], f"no step called {one!r} was done"
                step, begun = self.done[one]
                start = start or begun
            else:
                why = check_step(one)
                if why:
                    return [], why
                step = one
            if step["do"] != "start" and step not in found:
                found.append(step)
        return [start or self.begun, *found], ""

    # -- items

    def settle(self, raw: Any) -> Dict[str, Any]:
        """Take one item of the model's answer, or say why it is not taken."""
        key = raw.get("key") if isinstance(raw, dict) else None
        if not isinstance(key, str) or raw.get("status") not in ("held", "fault", "could_not_try"):
            return {"key": key, "returned": "an item has a \"key\" and a \"status\": held, fault or could_not_try"}
        own = key.startswith(OTHER_KEY) and len(key) > len(OTHER_KEY)
        if key not in self.texts and not (own and raw["status"] == "fault"):
            return {"key": key, "returned": f"no item of the list has this key; only a fault may have one of its own, beginning with \"{OTHER_KEY}\""}
        if not str(raw.get("seen") or "").strip():
            return {"key": key, "returned": "\"seen\" says what happened"}
        if raw["status"] == "could_not_try":
            return self._leave(key, str(raw["seen"]))
        steps, why = self._steps_of(raw.get("steps"))
        if not why and raw["status"] == "held":
            why = self._rests_on_done(raw["steps"])
        if why:
            return {"key": key, "returned": why}
        return self._hold(key, raw, steps) if raw["status"] == "held" else self._prove(key, raw, steps)

    def _rests_on_done(self, named: List[Any]) -> str:
        """Why a held item does not rest on what was done, or an empty string. It names steps
        that were done; a step written in it may only look at one of them again (``shows``), and
        what it looks at is measured as a replay measures it and must be so. A fault may write
        its steps whole: they are done again from a clean start."""
        inline = [one for one in named if not isinstance(one, str)]
        if len(inline) == len(named) or any(one["do"] != "shows" for one in inline):
            return HELD_ON_DONE
        for one in inline:
            try:
                gave = self.hand.do(one)
            except StepRefused as exc:  # among them, a step that was not done since the last start
                return f"{HELD_ON_DONE} ({exc})"
            if not gave["so"]:
                return f"what the item shows is not so: {gave['measured']}"
        return ""

    def _leave(self, key: str, seen: str) -> Dict[str, Any]:
        if not key.startswith(NOT_OWED) and self.asked_again.get(key, 0) < ASKED_AGAIN:
            self.asked_again[key] = self.asked_again.get(key, 0) + 1
            self.unproven[key] = seen  # he came to it: if the work ends before he says it again, his words stand
            return {"key": key, "returned": "the product does not pass while this is not tried. Look for another way to try it; if there is none, say so again"}
        self.settled[key] = InspectedItem(key=key, status="could_not_try", seen=seen)
        return {"key": key, "taken": "could_not_try"}

    def _hold(self, key: str, raw: Mapping[str, Any], steps: List[Dict[str, Any]]) -> Dict[str, Any]:
        kind, *rest = key.split(":")
        broken = key.startswith(PLAN_KEY) or (kind == "record" and len(rest) > 1 and rest[-2] in BROKEN_TO_TRY)
        if broken and not any(_changes(step) for step in steps):
            return {"key": key, "returned": "a rule of a record is tried by breaking it: name the step in which you tried"}
        self.settled[key] = InspectedItem(key=key, status="held", steps=steps, seen=str(raw["seen"]))
        self.unproven.pop(key, None)
        return {"key": key, "taken": "held"}

    def _prove(self, key: str, raw: Mapping[str, Any], steps: List[Dict[str, Any]]) -> Dict[str, Any]:
        why = self._not_a_fault(raw, steps)
        if why:
            return {"key": key, "returned": why}
        again, said, measured = replay(self.second, steps)
        if not again:
            self.unproven[key] = f"seen once and not again: {raw['seen']} ({said})"
            return {"key": key, "happened_again": False, "why": said, "measured": measured}
        self.settled.pop(key, None)
        self.unproven.pop(key, None)
        self.faults.append(InspectedItem(
            key=key, status="fault", steps=steps, seen=f"{str(raw['seen']).strip()} (measured: {'; '.join(measured)})",
            expected=str(raw["expected"]), whose_words=str(raw.get("whose_words") or ""), replayed=True, reason=raw["reason"],
        ))
        return {"key": key, "happened_again": True, "measured": measured}

    def _not_a_fault(self, raw: Mapping[str, Any], steps: List[Dict[str, Any]]) -> str:
        """Why the report of a fault is not taken as it is, or an empty string."""
        reason = raw.get("reason")
        if reason not in REASONS:
            return f"\"reason\" is one of {', '.join(REASONS)}; what is none of these is a note"
        if not str(raw.get("expected") or "").strip():
            return "\"expected\" says what should have been"
        shows = [step for step in steps if step["do"] == "shows"]
        if not shows:
            return "the steps end with a shows step, so that code can tell that it happened again"
        quote = _squash(raw.get("whose_words") or "")
        user, level = self.subject.user_words(), self.subject.level_words()
        where = {"user_words": user, "cannot_do_main_work": user, "level_rule": level, "loss": f"{user}\n{level}"}[reason]
        if (reason != "loss" or quote) and (len(quote) < SHORTEST_QUOTE or quote not in where):
            who = "a line of the level" if reason == "level_rule" else "what the user said"
            return f"\"whose_words\" is no exact quote of {who}"
        return self._no_measure(raw, steps, shows) if reason == "cannot_do_main_work" else ""

    @staticmethod
    def _no_measure(raw: Mapping[str, Any], steps: List[Dict[str, Any]], shows: List[Dict[str, Any]]) -> str:
        pages = {step.get("name") for step in steps if step["do"] == "page"}
        fields = [s["field"] for s in shows if s["step"] in pages]
        if any(len(path) > 2 and (path[0], path[-1]) == ("fields", "type") for path in (f.split(".") for f in fields)):
            return ""
        if "screens" not in fields:
            return "that a person cannot do the main work needs a measure of a page: the type of a field (\"fields.<label>.type\") or \"screens\""
        size = raw.get("stated_size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            return "\"stated_size\" is the number the user said they have; without one the length of a page is no fault"
        most = max([step.get("times", 1) for step in steps if step["do"] == "send"], default=1)
        return f"you made {most} at once, more than the {size} the user said they have" if most > size else ""

    # -- the end

    def receipt(self, why_ended: str) -> InspectionReceipt:
        texts = self.texts
        #: What the work never came to: it ended first. An item seen once and not again was come to.
        never = [k for k in self.open() if k in texts and k not in self.unproven]
        for key in [*self.open(), *(k for k in self.unproven if k not in texts)]:
            seen = self.unproven.get(key) or why_ended or "it was not come to"
            if key in texts:
                self.settled[key] = InspectedItem(key=key, status="could_not_try", seen=seen, come_to=key not in never)
            else:
                self.notes.append(f"{key}: {seen}")
        faulty = {f.key for f in self.faults}
        items = [*self.faults, *(self.settled[t.key] for t in self.subject.targets if t.key in self.settled and t.key not in faulty)]
        left = [i for i in items if i.status == "could_not_try"]
        must = [i for i in left if not i.key.startswith(NOT_OWED) and i.key not in never]
        status = "FAIL" if self.faults else "NOT_RUN" if must or never or not items else "PASS"
        not_tried = [f"{texts[i.key]} (not tried: {i.seen})" for i in left] or ([why_ended or "nothing was tried"] if status == "NOT_RUN" else [])
        if never:
            self.notes.append(f"The inspection ended early: {why_ended}")
        return InspectionReceipt(
            build_id=self.subject.build_id, fingerprint=self.subject.fingerprint, status=status, items=items, not_tried=not_tried,
            notes=list(dict.fromkeys(self.notes)), ended_early=why_ended if never else "", not_come_to=[i.key for i in items if not i.come_to],
        )


def _changes(step: Mapping[str, Any]) -> bool:
    """Whether a step may change what the product holds."""
    if step["do"] == "send":
        return str(step["method"]).upper() != "GET"
    if step["do"] == "together":
        return any(_changes(part) for part in step["steps"])
    return step["do"] == "page" and bool(step.get("steps"))


@dataclass(frozen=True)
class Inspected:
    receipt: InspectionReceipt
    turns: int
    minutes: float


def log_name(receipt_name: str, attempt: int = 1) -> str:
    """Where the whole work of an inspection is kept, beside its receipt."""
    return receipt_name.replace("RECEIPT", "LOG" if attempt == 1 else f"LOG_{attempt}")


def _ask(llm: LlmCall, messages: List[Dict[str, Any]], wait: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """One answer of the model. A call that fails is made again after each of ``CALL_WAITS_S``;
    the last error goes up, and at once where waiting cannot help."""
    pauses = list(CALL_WAITS_S)
    while True:
        try:
            raw = llm(messages)
            return raw if isinstance(raw, dict) else {}
        except CallStopped:
            raise
        except Exception as exc:
            final = isinstance(exc, ModelUnavailable) and exc.kind in FINAL_KINDS
            if not pauses or final:
                raise
            pause = pauses.pop(0)
            log.warning("the inspector's model did not answer (%s); asked again in %ss", type(exc).__name__, pause)
            wait(pause)


def inspect(
    subject: Subject,
    open_product: Callable[[], LiveProduct],
    product_root: Path,
    qa_root: Path,
    llm: LlmCall,
    *,
    receipt_name: str = INSPECTION_FILE,
    held_before: Sequence[InspectedItem] = (),
    attempt: int = 1,
    most_turns: int = MOST_TURNS,
    clock: Callable[[], float] = time.monotonic,
    wait: Callable[[float], None] = time.sleep,
) -> Inspected:
    """Inspect the product and write the receipt. Two copies of it run: the one the model
    uses, and one on which each fault is done again. ``held_before`` are items that the
    first part of the same inspection settled, when it is taken up again. An error of the
    Factory's own ends the work with what was settled so far; it is in the receipt. ``wait`` is
    how the inspector waits between calls to his model that failed (``CALL_WAITS_S``)."""
    began, turns, why = clock(), 0, ""
    work: Optional[_Work] = None
    steps_log: List[Dict[str, Any]] = []
    log_path = Path(qa_root) / log_name(receipt_name, attempt)

    def keep_log(status: str) -> None:
        """What was done so far, for whoever looks while it goes on and after."""
        record = {
            "status": status, "turns": turns, "minutes": round((clock() - began) / 60, 1), "used": getattr(llm, "used", None),
            "notes": work.notes if work else [], "work": steps_log,
        }
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(json.dumps(record, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

    try:
        with open_product() as live, open_product() as again:
            work = _Work(subject, Hand(live, subject.files, product_root), Hand(again, subject.files, product_root))
            for item in held_before:
                if item.status == "fault":
                    work.faults.append(item)
                elif item.status == "held":
                    work.settled[item.key] = item
                elif item.status == "could_not_try" and item.come_to:
                    work.unproven[item.key] = item.seen  # asked again, but what he could not try before was come to
            messages = opening(subject, datetime.datetime.now(datetime.timezone.utc))
            if held_before:
                messages[-1]["content"] += "\n\nOPEN ITEMS (the others are settled already)\n" + "\n".join(work.open())
            idle = 0
            while work.open() and turns < most_turns and idle < MOST_IDLE:
                answer = _ask(llm, messages, wait)
                turns += 1
                items = [i for i in answer.get("items") or [] if isinstance(i, dict)] if isinstance(answer.get("items"), list) else []
                asked = answer.get("steps") if isinstance(answer.get("steps"), list) else []
                idle = 0 if items or asked else idle + 1
                work.notes += [str(n) for n in answer.get("notes") or [] if str(n).strip()] if isinstance(answer.get("notes"), list) else []
                said: Dict[str, Any] = {"items": [work.settle(item) for item in items]}
                results = [work.do(step) for step in asked]
                minutes = round((clock() - began) / 60, 1)
                said.update({"results": [told for told, _ in results], "minutes": minutes, "open_items": work.open()})
                if not items and not asked:
                    said["returned"] = "your answer settles nothing and asks for nothing; the open items are still to be tried"
                elif minutes > AIM_MINUTES:
                    said["time"] = "over the aim of ten minutes: take what would cost somebody most first. The work ends when every item is settled"
                steps_log.append({"turn": turns, "minutes": minutes, "answer": answer, "said": said})
                keep_log("RUNNING")
                content: List[Dict[str, Any]] = [{"type": "text", "text": json.dumps(said, ensure_ascii=False, default=str)}]
                for told, picture in results:
                    if picture:
                        content.append({"type": "text", "text": f"The picture of {told['name']}:"})
                        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": picture}})
                messages = messages + [
                    {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
                    {"role": "user", "content": content if len(content) > 1 else content[0]["text"]},
                ]
            if work.open():
                why = f"the inspection ended after {turns} answers of its model without coming to it"
    except CallStopped:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever it was, it is said in the receipt and is never a pass
        log.warning("the inspection broke off: %s: %s", type(exc).__name__, exc)
        why = f"the inspection broke off: {type(exc).__name__}: {brief(exc, 300)}"
    if work is None:
        receipt = InspectionReceipt(
            build_id=subject.build_id, fingerprint=subject.fingerprint, status="NOT_RUN", items=[], not_tried=[why], ended_early=why,
        )
    else:
        receipt = work.receipt(why)
    write_inspection_receipt(qa_root, receipt, receipt_name)
    keep_log(receipt.status)
    return Inspected(receipt, turns, round((clock() - began) / 60, 1))


# ---- what the Writer and the user are told ----------------------------------

FOUND_LEAD = "Found by using the running product: "
NOT_TRIED_LEAD = "Could not be tried on the running product: "
#: What stands where a text was cut (``qa_gen``'s ``_words``).
CUT = "..."
#: The shortest beginning of a sealed value that is covered before a cut.
PART_CHARS = 4
REDACTED = "(a value of the Factory's own start)"


def hidden(text: str, withheld: Sequence[str]) -> str:
    """``text`` with every sealed value in it covered, also where only its beginning stands before a cut."""
    values = sorted((w for w in withheld if w), key=len, reverse=True)
    forms = [form for w in values for form in dict.fromkeys((w, json.dumps(w, ensure_ascii=False)[1:-1], json.dumps(w)[1:-1], " ".join(w.split()))) if form]
    for form in forms:
        text = text.replace(form, REDACTED)
    for form in forms:
        for end in range(len(form) - 1, PART_CHARS - 1, -1) if CUT in text else ():
            text = text.replace(form[:end] + CUT, REDACTED + CUT)
    return text


def fault_line(item: InspectedItem, withheld: Sequence[str] = ()) -> str:
    """One proven fault as the Writer gets it: what was seen, what should have been, whose
    words say so, and the exact steps. A sealed value in it is hidden."""
    steps = "\n".join(f"  {n}. {json.dumps(step, ensure_ascii=False, sort_keys=True)}" for n, step in enumerate(item.steps[1:], 1))
    whose = f" It goes against: \"{item.whose_words}\"." if item.whose_words else ""
    return hidden(f"{FOUND_LEAD}{item.seen} It should be: {item.expected}{whose} Done again from a clean start, it happens again. The steps:\n{steps}", withheld)


def untried_line(said: str, withheld: Sequence[str] = ()) -> str:
    """What could not be tried, for the Writer: it may be the product's doing or not."""
    return hidden(f"{said} If the product causes this, put it right; if it does not, leave the product as it is.", withheld)


def fault_reason(item: InspectedItem) -> str:
    """The same fault as the user reads it."""
    return f"{FOUND_LEAD}{item.seen} It should be: {item.expected}"

"""The one technical audit of an approved plan, and the locked version the tests are made from.

The rounds of step 5 judge the whole plan. Here the Architect goes once, line by line,
through its technical part: each route's fields, types, sample call, what it does and what
is called before it, what each file is for, how the product is started. He has a time limit.
What he corrects goes into the plan once and the plan is locked: ``WORK_PLAN.md`` and
``WORK_PLAN.json`` are the locked version from then on, and the version that was approved
stays in the QA root (``RECORD``).

He judges; code only checks: a correction may set the technical fields of a route, a file or
the plan and nothing else, it must be of the part he was given, and the plan must still meet
every check it met before. No route, file, capability or record comes or goes here: what is
wrong there is a fault in the plan itself, which is said and not put right.

Every line of the note to the Writer is made from the difference of the two versions, so
nothing the tests are made from differs from what he was told.
"""

from __future__ import annotations

import json
import logging
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow import approved_papers, own_files, plan_review, qa_brief, qa_gen, work_plan, writer_note
from app.factory.flow.architect_order import ArchitectOrder, load_order
from app.factory.flow.collector import Collection, load_collection
from app.factory.flow.llm import CallStopped, Messages, NoJsonObject, extract_json

logger = logging.getLogger("cerebrumdev.factory.flow")

RECORD = "plan_audit.json"
BY = "architect"
HEADING = "From the Architect: the technical part of the plan, gone through line by line"
#: Routes in one question. All questions are asked at once: a reply takes minutes, and in two
#: real runs the ones that waited for a place never came within the limit.
ROUTES_AT_ONCE = 10
#: Times a reply that fails its checks goes back.
RETURNS = 1

#: What a correction may set. A route's method, path and file, and which files and routes
#: there are, were approved and are not among them.
FIELDS: Dict[str, Tuple[str, ...]] = {
    "route": (
        "purpose", "request", "reply", "required", "fixed_set", "request_types", "reply_types", "id_sources", "sample",
        "sent_as", "needs_first", "refuses_sample_person", "sent_to_person",
    ),
    "file": ("purpose",),
    "plan": ("data_dir_setting", "app_entry", "credential"),
}
THE_PLAN = "plan"
#: How the plan's own facts are named to a reader.
PLAN_FACTS = "the data folder's setting, how the product is started and how a sign-in is carried"

_TEACHING = """You are the Architect of a software Factory. You approved this plan, and the Writer builds from it. The rounds \
judged the plan as a whole; now you go once, line by line, through its technical part, and only through the part named below. \
Nobody goes through it again after you: the tests are written by code from the version you leave.

For each route ask, with the user's words, the record's rules and the lines of the level beside it: is every field there that \
the work needs, and is each of the type its value has? Is a field required that the person cannot know yet, or left open that \
the rule turns on? Does the sample hold a value the route would really take, on the day it is sent and on an empty product? \
Does what the route is said to do agree with its fields, its reply and the routes around it? Do the calls named before it bring \
the record to the state it must be in, and does the person who makes the call hold the role by then? Where the plan has a file or \
a setting, does what is said of it agree with what the routes need from it?

Each route is tried on an empty product, after the calls named before it and no others. So when you change what is called before a \
route, go on from there: go through every route that is tried after the calls you put in, with its sample, on the records that are \
there by then, and correct those too, in the same reply. A sample that adds what a call before it has already added is refused by a \
right product. For this reason alone you may correct a route outside your part.

Correct what is wrong: give the whole new value of each field you set, and why. A correction must hold on its own, so that the \
plan is still one piece after it. Correct no wording that is right, and nothing you only would have done otherwise: the Writer is \
building already, and each correction costs him work. Give weight 1 to what makes the product wrong or a right product fail, 2 to \
what makes a page or an answer wrong, 3 to the rest.

You may set these fields and no others. {fields}
What was approved stays: no route, file, capability or record is added, taken away or renamed here, and no rule of the user is \
changed. What is wrong there is a fault in the plan itself. Name it under "faults" and correct nothing for it; the user reads it on \
the finished build.

Name in "looked_at" each item of your part you have gone through, with its name as it is given. One you had to leave is left out \
of it, and is then said to be left. Speak of the plan and of the product only, never of tests.
Reply with ONLY a JSON object:
{{"looked_at": ["<name>"],
 "corrections": [{{"part": "route | file | plan", "name": "<name>", "set": {{"<field>": <its whole new value>}}, "why": "...", "weight": 1}}],
 "faults": ["<what is wrong in the plan itself, and where>"]}}""".format(
    fields=" ".join(f"Of a {part}: {', '.join(names)}." for part, names in FIELDS.items())
)


class Correction(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    part: Literal["route", "file", "plan"]
    name: str = Field(min_length=1)
    values: Dict[str, Any] = Field(alias="set", min_length=1)
    why: str = Field(min_length=1)
    weight: int = Field(ge=1, le=3)


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    looked_at: List[str]
    corrections: List[Correction] = Field(default_factory=list)
    faults: List[str] = Field(default_factory=list)


class Change(BaseModel):
    """One field that differs between the approved and the locked version."""

    part: str
    name: str
    field: str
    was: Any = None
    now: Any = None
    why: str
    weight: int


class Audit(BaseModel):
    """What the audit of one build came to. ``approved`` and ``locked`` are the plan's two
    files as text, by their path; the two are equal when nothing was corrected."""

    model_config = ConfigDict(extra="forbid")

    build_id: str = Field(min_length=1)
    approved: Dict[str, str]
    locked: Dict[str, str]
    changes: List[Change] = Field(default_factory=list)
    faults: List[str] = Field(default_factory=list)
    #: Items he was to go through and did not, for the time or for a reply no check could take.
    left: List[str] = Field(default_factory=list)
    #: Corrections he asked for that code could not take, with the reason.
    not_taken: List[str] = Field(default_factory=list)


class AuditFault(ValueError):
    """A reply that cannot be taken; ``str(err)`` is what the Architect is told."""


Item = Tuple[str, str]


def _target(plan: work_plan.WorkPlan, item: Item) -> Any:
    part, name = item
    if part == "route":
        return next((route for route in plan.routes if route.key() == name), None)
    if part == "file":
        return next((file for file in plan.files if file.path == name), None)
    return plan if name == THE_PLAN else None


def parts_of(plan: work_plan.WorkPlan) -> List[List[Item]]:
    """What one question goes through: the routes some at a time, then the files and the plan's own facts."""
    routes: List[Item] = [("route", route.key()) for route in plan.routes]
    groups = [routes[at:at + ROUTES_AT_ONCE] for at in range(0, len(routes), ROUTES_AT_ONCE)]
    return [*groups, [*(("file", file.path) for file in plan.files), ("plan", THE_PLAN)]]


def _faults(plan: work_plan.WorkPlan, order: ArchitectOrder, collection: Collection) -> str:
    """What is wrong with a plan by the checks it passed at step 4 and the one step 6 makes. A plan
    approved before records gave their rules is not held for that: nobody can give them here."""
    try:
        work_plan.check_plan(plan, order, collection, approved=True)
        qa_gen.generate_testing(plan, order, order.level, "audit")
    except (work_plan.PlanError, qa_gen.QaGenError) as exc:
        return str(exc)
    return ""


def corrected(
    plan: work_plan.WorkPlan, correction: Correction, order: ArchitectOrder, collection: Collection
) -> work_plan.WorkPlan:
    """The plan with one correction in it, or ``AuditFault`` with what is wrong with it."""
    item = (correction.part, correction.name)
    foreign = sorted(set(correction.values) - set(FIELDS[correction.part]))
    if foreign:
        raise AuditFault(f"{correction.name}: {', '.join(foreign)} cannot be set here; what is wrong there is a fault in the plan itself")
    changed = plan.model_copy(deep=True)
    target = _target(changed, item)
    if target is None:
        raise AuditFault(f"the plan has no {correction.part} {correction.name}")
    try:
        whole = type(target).model_validate({**target.model_dump(), **correction.values})
    except ValidationError as exc:
        where = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise AuditFault(f"{correction.name}: {where}") from exc
    for name in correction.values:
        setattr(target, name, getattr(whole, name))
    said = _faults(changed, order, collection)
    if said and said != _faults(plan, order, collection):
        raise AuditFault(f"{correction.name}: with this correction the plan no longer holds: {said}")
    return changed


def audit_messages(root: Path, plan_text: str, items: List[Item], review: plan_review.PlanReview) -> Messages:
    """One question: the same beginning for each, then the part it is about."""
    agreed = [json.dumps(entry.model_dump(), ensure_ascii=False) for entry in plan_review.agreed_exceptions(review)]
    lines = [
        "BUILD_BRIEF.md, with the user's words, the rules and the level:",
        (Path(root) / plan_review.BRIEF_RELPATH).read_text(encoding="utf-8"),
        *plan_review.tests_lines(),
        "The approved plan:", plan_text, "",
        "Agreed exceptions, where the plan rightly does otherwise than a line of the level:", *(agreed or ["(none)"]),
        "What the round that approved it left for the Writer to close:", *(plan_review.open_points(review) or ["(none)"]), "",
        "YOUR PART. Go through these and no others:", *(f"- {part}: {name}" for part, name in items),
    ]
    return [{"role": "system", "content": _TEACHING}, {"role": "user", "content": "\n".join(lines)}]


class _Part:
    """What one question came to."""

    def __init__(self, items: List[Item]) -> None:
        self.items = items
        self.corrections: List[Correction] = []
        self.faults: List[str] = []
        self.looked: List[str] = []
        self.not_taken: List[str] = []


def _read(raw: Any, items: List[Item]) -> Reply:
    try:
        reply = Reply.model_validate(extract_json(raw) if isinstance(raw, str) else raw)
    except ValidationError as exc:
        where = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise AuditFault(f"the reply is not in the form: {where}") from exc
    return reply


def _ask(
    llm: Any, messages: Messages, items: List[Item], plan: work_plan.WorkPlan, order: ArchitectOrder, collection: Collection,
    keep: Callable[[_Part], None], over: Callable[[], bool],
) -> None:
    """One part of the plan. A reply goes back once with all that is wrong in it; what
    still cannot be taken then is said, and the rest of the reply stands. What a reply holds
    is handed on (``keep``) as soon as it is read, so a first reply that goes back for a small
    fault is not lost when the time ends (``over``) before the second is there."""
    names = {name for _, name in items}
    for again in range(RETURNS + 1):
        wrong: List[str] = []
        try:
            raw = llm(list(messages))
        except NoJsonObject as exc:
            wrong, raw = [str(exc)], None
        if raw is not None:
            try:
                reply = _read(raw, items)
            except AuditFault as exc:
                wrong = [str(exc)]
            else:
                part, seen = _Part(items), plan
                moved = any(c.part == "route" and "needs_first" in c.values and ("route", c.name) in items for c in reply.corrections)
                for correction in reply.corrections:
                    try:
                        if (correction.part, correction.name) not in items and not (moved and correction.part == "route"):
                            raise AuditFault(f"{correction.name} is not in your part")
                        seen = corrected(seen, correction, order, collection)
                        part.corrections.append(correction)
                    except AuditFault as exc:
                        part.not_taken.append(str(exc))
                part.faults = [" ".join(said.split()) for said in reply.faults if said.strip()]
                part.looked = [name for name in reply.looked_at if name in names]
                missing = [name for _, name in items if name not in part.looked]
                wrong = [*part.not_taken, *([f"not in looked_at: {', '.join(missing)}"] if missing else [])]
                keep(part)
        if not wrong or again == RETURNS or over():
            return
        said = [] if raw is None else [{"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)}]
        messages = [*messages, *said, {"role": "user", "content": "Your reply was returned: " + "; ".join(wrong) + ". Send the whole reply again."}]


Keep = Callable[[_Part], None]


def _all_parts(
    asks: List[Callable[[Keep, Callable[[], bool]], None]], groups: List[List[Item]], limit_s: float, clock: Callable[[], float],
    should_stop: Callable[[], bool],
) -> List[_Part]:
    """Ask every part at once, until the time is over. A question that is still out then is
    not waited for: its answer comes to nobody. What the part had given before it stands."""
    until = clock() + limit_s
    done: Dict[int, _Part] = {}
    stopped: List[BaseException] = []
    lock = threading.Lock()

    def over() -> bool:
        return bool(stopped) or clock() >= until

    def work(at: int) -> None:
        def keep(part: _Part) -> None:
            with lock:
                done[at] = part

        try:
            asks[at](keep, over)
        except CallStopped as exc:
            with lock:
                stopped.append(exc)
        except Exception as exc:  # noqa: BLE001 — a part that got no answer is one he did not finish
            logger.warning("flow plan audit: a part got no answer: %s", type(exc).__name__)

    threads = [threading.Thread(target=work, args=(at,), name="flow-plan-audit", daemon=True) for at in range(len(asks))]
    for thread in threads:
        thread.start()
    for thread in threads:
        while thread.is_alive() and not stopped and clock() < until:
            thread.join(0.05)
            if should_stop():
                raise CallStopped("the audit was stopped")
    with lock:
        if stopped:
            raise stopped[0]
        return [done.get(at) or _Part(items) for at, items in enumerate(groups)]


def changes(approved: work_plan.WorkPlan, locked: work_plan.WorkPlan, said: List[Correction]) -> List[Change]:
    """Every field that differs between the two versions, the weightiest first. Each has its
    reason: a difference with none would be one nobody asked for."""
    found: List[Change] = []
    for items in parts_of(approved):
        for item in items:
            old, new = _target(approved, item), _target(locked, item)
            for field in FIELDS[item[0]]:
                was, now = (one.model_dump(mode="json")[field] for one in (old, new))
                if was == now:
                    continue
                why = [c for c in said if (c.part, c.name) == item and field in c.values]
                found.append(Change(
                    part=item[0], name=item[1], field=field, was=was, now=now,
                    why=" ".join(" ".join(c.why.split()) for c in why), weight=min(c.weight for c in why),
                ))
    return sorted(found, key=lambda change: change.weight)


def _names(items: List[str]) -> str:
    return ", ".join(PLAN_FACTS if item == THE_PLAN else item for item in items)


def _shown(value: Any) -> str:
    return "nothing" if value is None else json.dumps(value, ensure_ascii=False)


def change_line(change: Change) -> str:
    """One change as the Writer reads it: of a field that holds several entries, those that differ."""
    where = change.name if change.part != "plan" else "the plan's own facts"
    was, now = change.was, change.now
    if isinstance(was, dict) and isinstance(now, dict):
        keys = [key for key in dict.fromkeys([*was, *now]) if was.get(key) != now.get(key) or (key in was) != (key in now)]
        told = "; ".join(f"{key} was {_shown(was[key]) if key in was else 'not there'}, is now {_shown(now[key]) if key in now else 'taken out'}" for key in keys)
        return f"- {where}, {change.field}: {told}. Why: {change.why}"
    return f"- {where}, {change.field}: was {_shown(was)}, is now {_shown(now)}. Why: {change.why}"


def note_lines(audit: Audit) -> List[str]:
    """The Architect's part of the note. It says that nothing was wrong only when he looked at all of it."""
    lines: List[str] = []
    if audit.changes:
        lines += ["These corrections are in the plan now and win over what you were given, the weightiest first:", ""]
        lines += [change_line(change) for change in audit.changes]
    elif not audit.left:
        lines += ["He went through all of it and corrected nothing."]
    if audit.left:
        lines += ["", "The audit did not finish. Not gone through, so build it as it was approved: " + _names(audit.left)]
    if audit.faults:
        lines += ["", "Faults in the plan itself. They are not put right here: build what was approved. The user reads them on the finished build.", ""]
        lines += [f"- {fault}" for fault in audit.faults]
    return lines


def open_lines(qa_root: Path | str, build_id: str) -> List[str]:
    """What the audit leaves for the one who gets the finished build."""
    audit = load(qa_root, build_id)
    if audit is None:
        return []
    lines = [f"A fault in the plan itself, seen by the Architect while it was built: {fault}" for fault in audit.faults]
    lines += [f"A correction of the Architect that could not be put into the plan: {said}" for said in audit.not_taken]
    if audit.left:
        lines.append("Of the plan's technical part the Architect did not get to: " + _names(audit.left))
    return lines


def load(qa_root: Path | str, build_id: str) -> Optional[Audit]:
    """This build's audit, None when it was not made: of another build it is none."""
    try:
        audit = Audit.model_validate_json((Path(qa_root) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return audit if audit.build_id == build_id else None


def plan_texts(plan: work_plan.WorkPlan, order: ArchitectOrder) -> Dict[str, str]:
    """The plan's two files, as step 4 writes them."""
    with tempfile.TemporaryDirectory() as folder:
        work_plan.write_plan(Path(folder), plan, order)
        return {rel: (Path(folder) / rel).read_text(encoding="utf-8") for rel in (plan_review.PLAN_RELPATH, plan_review.PLAN_JSON_RELPATH)}


def audit_plan(
    root: Path | str, build_id: str, *, llm: Any, limit_s: float, clock: Callable[[], float] = time.monotonic,
    should_stop: Callable[[], bool] = lambda: False,
) -> Audit:
    """The Architect's one pass over the approved plan. It writes nothing."""
    root = Path(root)
    review = plan_review.require_approved(root)
    order, collection = load_order(root), load_collection(root)
    approved = {rel: (root / rel).read_bytes().decode("utf-8") for rel in (plan_review.PLAN_RELPATH, plan_review.PLAN_JSON_RELPATH)}
    plan = work_plan.parse_plan(approved[plan_review.PLAN_JSON_RELPATH])
    groups = parts_of(plan)
    shown = json.dumps(plan.model_dump(mode="json"), ensure_ascii=False)
    asks = [
        lambda keep, over, items=items: _ask(llm, audit_messages(root, shown, items, review), items, plan, order, collection, keep, over)
        for items in groups
    ]
    parts = _all_parts(asks, groups, limit_s, clock, should_stop)
    locked, taken, not_taken = plan, [], [said for part in parts for said in part.not_taken]
    given = [(correction, (correction.part, correction.name) in part.items) for part in parts for correction in part.corrections]
    # What a route's own part says of it is put in last, and so wins over what another part said.
    for correction, _own in sorted(given, key=lambda entry: entry[1]):
        try:  # it held in its own part; it must hold beside the corrections of the others too
            locked = corrected(locked, correction, order, collection)
            taken.append(correction)
        except AuditFault as exc:
            not_taken.append(str(exc))
    found = changes(plan, locked, taken)
    return Audit(
        build_id=build_id,
        approved=approved,
        locked=plan_texts(locked, order) if found else approved,
        changes=found,
        faults=list(dict.fromkeys(fault for part in parts for fault in part.faults)),
        left=[name for part in parts for _, name in part.items if name not in part.looked],
        not_taken=not_taken,
    )


def put_in_force(root: Path, qa_root: Path, build_id: str, texts: Dict[str, str]) -> None:
    """Make ``texts`` the plan's two files, and the review name them as the version in force,
    also in the copy a pass of the Writer is put right from."""
    with approved_papers.PAPERS_LOCK:
        approved_papers.put_back(root, qa_root, build_id)  # a pass that runs now may have changed the review
        for rel, text in texts.items():
            own_files.replace_text(root / rel, text)
        review = plan_review.load_review(root)
        review = review.model_copy(update={
            "locked_plan_sha256": plan_review.sha256_of(root / plan_review.PLAN_RELPATH),
            "locked_plan_json_sha256": plan_review.sha256_of(root / plan_review.PLAN_JSON_RELPATH),
        })
        own_files.replace_text(root / plan_review.REVIEW_RELPATH, review.model_dump_json(indent=2, by_alias=True) + "\n")
        approved_papers.renew(root, qa_root, build_id)


def lock(root: Path | str, qa_root: Path | str, audit: Audit) -> None:
    """Put the locked version in force and the note in the Writer's folder. The audit is on
    disk first, so a run that is cut off here does the same again and asks nobody."""
    root, qa = Path(root), Path(qa_root)
    lines = note_lines(audit)
    sealed = [text for _, text in qa_brief.sealed_pieces(qa)] if (qa / qa_brief.QA_BRIEF_NAME).is_file() else []
    held = "\n".join([*audit.approved.values(), *audit.locked.values()])
    if any(text in line and text not in held for text in sealed for line in lines):
        raise qa_brief.QaError("the Architect's note holds a text of the sealed lists")
    qa.mkdir(parents=True, exist_ok=True)
    own_files.replace_text(qa / RECORD, audit.model_dump_json(indent=2) + "\n")
    if audit.changes:
        put_in_force(root, qa, audit.build_id, audit.locked)
    writer_note.deliver(root, qa, audit.build_id, by=BY, heading=HEADING, lines=lines)


def audit_and_lock(
    root: Path | str, qa_root: Path | str, build_id: str, *, llm: Any, limit_s: float, should_stop: Callable[[], bool] = lambda: False
) -> Audit:
    """The audit of this build: made once, however often the run is picked up again."""
    audit = load(qa_root, build_id)
    if audit is None:
        approved_papers.put_back(Path(root), Path(qa_root), build_id)
        audit = audit_plan(root, build_id, llm=llm, limit_s=limit_s, should_stop=should_stop)
    lock(root, qa_root, audit)
    return audit

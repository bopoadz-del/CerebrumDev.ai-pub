"""Step 4, the Writer's work plan: no production code yet.

The Writer LLM reads the single source the Collector wrote — ``docs/BUILD_BRIEF.md``
(level spec, forbidden list, the user's words verbatim, both block lists) and
``docs/BLOCKS_COLLECTED.json`` (pulled blocks, hashes, pulled block specs) — plus
the shared rules block, and returns a JSON plan: a file manifest, a route map, a
capability mapping and the block execution. The Writer decides what to use and
how; the blocks reach it as suggestions only. Code checks the plan against the
order and the collection; a plan that fails a check goes back to the Writer with
the reason, and a reply that cannot be read (no JSON object, or cut at the length
limit) is asked for again. The two share one limit of ``MAX_RETRIES`` re-asks; then
the run stops with ``PlanRefused``, or the reply's own ``NoJsonObject``. The plan
is written to ``docs/WORK_PLAN.json`` and rendered to ``docs/WORK_PLAN.md``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, Iterator, List, Literal, Mapping, Optional, Sequence, Set, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from app.factory.flow import moments
from app.factory.flow.architect_draft import MAX_RETRIES, LlmCall, Messages
from app.factory.flow.architect_order import ArchitectOrder, Usage, load_order
from app.factory.flow.brief_compiler import BRIEF_RELPATH, document_lines, level_kernel_lines, pack_line, pulled_line, quoted, scratch_lines
from app.factory.flow.collector import (
    COLLECTION_RELPATH,
    PACKS_VENDOR_RELPATH,
    VENDOR_RELPATH,
    Collection,
    block_uses,
    load_collection,
    shown,
)
from app.factory.flow.factory_stamp import STORE_RELPATH, writer_lines
from app.factory.flow.llm import NoJsonObject
from app.factory.flow.paths import inside_root
from app.factory.flow.plan_size import aim_lines
from app.factory.flow.rules import BLIND_SENTENCE, FACTORY_FILES_HEADER, RULES_BLOCK

PLAN_JSON_RELPATH = Path("docs") / "WORK_PLAN.json"
PLAN_RELPATH = Path("docs") / "WORK_PLAN.md"
SCRATCH_DIR = "scratch_blocks"
STATES_SECTION = "Records and their states"


class Decision(str, Enum):
    use_whole = "use_whole"
    use_part = "use_part"
    not_used = "not_used"
    build_new = "build_new"


class Method(str, Enum):
    get = "GET"
    post = "POST"
    put = "PUT"
    patch = "PATCH"
    delete = "DELETE"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


#: The closed set of field types the plan may declare for a request or reply
#: field. Code reads a field by its declared type, never by guessing from its
#: name (no rule keyed on a field's name). ``id_ref`` is a value that is an id
#: another route's reply produced; the route and field it comes from are given
#: in ``id_sources`` so a test can carry it (into a path, a body or a query).
#: ``file`` is an uploaded file; its sample is ``{"filename": ..., "content": ...}``.
FIELD_TYPES = frozenset(
    ("text", "whole_number", "number", "boolean", "date", "datetime", "list", "object", "id_ref", "file")
)

#: How a route's request fields are sent. Left out, a route that writes
#: (POST, PUT, PATCH) takes them as JSON and any other route as query values.
SENT_AS = ("json", "form", "query", "multipart")


def value_fits(value: Any, type_name: str) -> bool:
    """Whether a sample value is of the declared type (the type decides, never
    the field's name). A date or datetime may be told from the day of the test (``moments``)."""
    if type_name == "whole_number":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name in ("text", "date", "datetime"):
        return isinstance(value, str) or moments.fits(value, type_name)
    if type_name == "id_ref":
        return isinstance(value, (str, int)) and not isinstance(value, bool)
    if type_name == "list":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "file":
        return (
            isinstance(value, dict)
            and set(value) == {"filename", "content"}
            and all(isinstance(v, str) and v for v in value.values())
        )
    return False


_PATH_PARAM = re.compile(r"\{([^{}/]+)\}")


def _path_params(path: str) -> List[str]:
    """The names of the path parameters in a route path (``/a/{x}/b/{y}`` ->
    ``[x, y]``), in order, each once."""
    return list(dict.fromkeys(_PATH_PARAM.findall(path)))


class ReplyId(_Strict):
    """Where an id comes from: the route that makes the record (that route's
    ``key()``) and the reply field it returns the id in (that field is typed
    ``id_ref`` on that route). A test makes that record and takes the id from
    the reply, so it can fill a path parameter or a request field with it."""

    from_route: str = Field(min_length=1)
    field: str = Field(min_length=1)


class Credential(_Strict):
    """How a signed-in request carries the sign-in, where it is not a cookie the
    sign-in sets: the sign-in route's reply field that holds the token, the
    request header that carries it, and the scheme word that stands before the
    token in that header. The header carries ``<scheme> <token>``, one space
    between them, or the token alone when ``scheme`` is empty. A product whose
    sign-in is a cookie declares none."""

    reply_field: str = Field(min_length=1)
    header: str = Field(min_length=1)
    scheme: str = ""


class PlannedFile(_Strict):
    path: str = Field(min_length=1)
    purpose: str = Field(min_length=1)


class PlannedRoute(_Strict):
    method: Method
    path: str = Field(pattern=r"^/")
    file: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    request: List[str] = Field(default_factory=list)
    reply: List[str] = Field(default_factory=list)
    # Two marks, each naming request fields: ``required`` are the request
    # fields the route refuses the call without; ``fixed_set`` maps a request
    # field to the closed set of values it accepts. A field may be in both.
    # Every name in either mark is one of ``request``; ``check_plan`` refuses
    # a plan that marks a field the route does not take.
    required: List[str] = Field(default_factory=list)
    fixed_set: Dict[str, List[str]] = Field(default_factory=dict)
    # The three facts the QA Tester generator needs (step 6), declared by the
    # Writer and optional so a plan written before they existed still validates.
    # ``request_types`` / ``reply_types`` give each named field a type from
    # ``FIELD_TYPES`` (a reply field typed ``id_ref`` is the record's own id).
    # ``id_sources`` names, for each path parameter and each request field that
    # holds another record's id, which route makes that record and the reply
    # field it returns the id in — so the QA Tester makes the record, takes the
    # id from the reply and puts it in the address or the body.
    request_types: Dict[str, str] = Field(default_factory=dict)
    reply_types: Dict[str, str] = Field(default_factory=dict)
    id_sources: Dict[str, ReplyId] = Field(default_factory=dict)
    # ``sample`` is one request the route accepts whole: a value for each
    # request field it needs (a field whose id comes from ``id_sources`` is
    # filled by the test, so it needs no sample value). The code is written to
    # accept it and the QA Tester sends it. ``sent_as`` says how the request
    # fields are sent where that is not the usual way for the method.
    # ``needs_first`` names the routes that must have been called, in order,
    # before this one can succeed and that give it no id (the route that makes
    # a user, before the route that signs that user in).
    # ``refuses_sample_person`` is true on a route that must refuse the one
    # person the tests sign in (the person the sign-in route's sample signs
    # in): a route for another role, or one a rule keeps that person from. The
    # test of such a route checks the refusal; who may call it is the Grader's.
    sample: Dict[str, Any] = Field(default_factory=dict)
    sent_as: Optional[Literal["json", "form", "query", "multipart"]] = None
    needs_first: List[str] = Field(default_factory=list)
    refuses_sample_person: bool = False
    # ``sent_to_person`` names each path parameter or request field whose value
    # reaches the person in a message (a one-time link or code) and is in no
    # reply. No test can hold the real one, so the test of such a route checks
    # that a made-up one is refused.
    sent_to_person: List[str] = Field(default_factory=list)

    def key(self) -> str:
        return f"{self.method.value} {self.path}"


class CapabilityPlan(_Strict):
    capability_id: str = Field(min_length=1)
    files: List[str] = Field(default_factory=list)
    routes: List[str] = Field(default_factory=list)
    approach: str = Field(min_length=1)


class BlockPlan(_Strict):
    block_id: str = Field(min_length=1)
    decision: Decision
    how: str = Field(min_length=1)
    adapter: Optional[str] = None


class PlannedMove(_Strict):
    to: str = Field(min_length=1)
    by: str = Field(min_length=1)
    # The route that makes the move; None when no call makes it (a day that passes).
    route: Optional[str] = None


class PlannedBlock(_Strict):
    """What a state keeps another record from, and how that ends."""

    record: str = Field(min_length=1)
    what: str = Field(min_length=1)
    lifted_by: str = ""
    route: Optional[str] = None
    # Why it is meant to last for good; empty where it ends.
    never_lifted: str = ""


class PlannedState(_Strict):
    name: str = Field(min_length=1)
    end: bool = False
    moves: List[PlannedMove] = Field(default_factory=list)
    blocks: List[PlannedBlock] = Field(default_factory=list)


class CorrectedField(_Strict):
    """A field that is put right after it was used, and what rested on the old value."""

    field: str = Field(min_length=1)
    #: Each thing that rests on it and what becomes of it: an approval, a judgment, a total, a file, a button.
    changes: List[str] = Field(default_factory=list)
    #: Why nothing rests on it. Exactly one of the two is filled.
    nothing_because: str = ""


class RuleDoors(_Strict):
    """Every way in to what one rule forbids: the rule holds only when each of them keeps it."""

    rule: str = Field(min_length=1)
    routes: List[str] = Field(min_length=1)
    page_actions: List[str] = Field(default_factory=list)


class RecordRules(_Strict):
    """What the product does the second time: with another record like this one, with two people
    at once, with a refused one that comes back, and with a value put right afterwards."""

    can_there_be_two: str = Field(min_length=1)
    two_at_once: str = Field(min_length=1)
    refused_then_raised_again: str = Field(min_length=1)
    must_never_happen: List[str] = Field(min_length=1)
    corrected: List[CorrectedField] = Field(default_factory=list)
    #: The one timestamp the record's rules about time use, where it has any.
    time_field: str = ""
    doors: List[RuleDoors] = Field(default_factory=list)


class PlannedRecord(_Strict):
    record: str = Field(min_length=1)
    states: List[PlannedState] = Field(min_length=1)
    #: None only in a plan that was approved before plans gave them.
    rules: Optional[RecordRules] = None


class WorkPlan(_Strict):
    files: List[PlannedFile]
    routes: List[PlannedRoute] = Field(default_factory=list)
    capabilities: List[CapabilityPlan]
    blocks: List[BlockPlan] = Field(default_factory=list)
    # Each close-declaration item the plan provides, mapped to what provides
    # it: a path from ``files``, a route key from ``routes``, or a list of
    # route keys (which kind each item takes is the level kernel's own data).
    # The plan gate (step 5) refuses a plan when a level check that applies
    # needs a file or route item this map does not provide.
    readiness: Dict[str, Union[str, List[str]]] = Field(default_factory=dict)
    # Each part of the user's documents the brief gives, mapped to the files that hold and use it.
    document_parts: Dict[str, List[str]] = Field(default_factory=dict)
    # Each record with its states, the moves between them and what each state blocks.
    records: List[PlannedRecord] = Field(default_factory=list)
    # Why the plan is larger than its level's aim, in the Writer's words; None when it is not.
    size_reason: Optional[str] = None
    # Two facts the QA Tester generator needs (step 6), declared by the Writer
    # and optional for back-compatibility. ``data_dir_setting`` is the name of
    # the one deploy setting that holds the product's data folder, so the Tester
    # can force a fresh empty one before importing the app; ``app_entry`` is the
    # ASGI app's import path ``module:attr`` the Tester imports in-process. The
    # generator refuses and holds when it must run the product and either is
    # absent.
    data_dir_setting: Optional[str] = None
    app_entry: Optional[str] = None
    # How a signed-in request carries the sign-in when it is a token in a
    # header; None when the sign-in is a cookie or the product has no sign-in.
    credential: Optional[Credential] = None

    _reasks: Tuple[Tuple[int, str], ...] = PrivateAttr(default=())

    @property
    def reasks(self) -> Tuple[Tuple[int, str], ...]:
        """The re-asks it took to get this plan: (number, what was wrong)."""
        return self._reasks


# Told of each re-ask: which one it is and what was wrong with the last reply.
OnReask = Callable[[int, str], None]


class PlanError(ValueError):
    """The plan fails a check; ``str(err)`` is the reason the Writer is told."""


class PlanRefused(PlanError):
    def __init__(self, attempts: int, last: PlanError) -> None:
        self.attempts = attempts
        self.last = last
        super().__init__(f"the Writer's plan failed its checks {attempts} times; last reason: {last}")


class WriterUnavailable(RuntimeError):
    """No Writer LLM is configured; nothing was planned."""


class WriterProviderFailure(RuntimeError):
    """The Writer's provider sent a reply with no JSON object."""


class BriefMissing(RuntimeError):
    """Step 3 has not written the build brief; the Writer cannot plan."""


class PromptSourceError(ValueError):
    """The single source is incomplete; the step-4 Writer prompt is not built."""


def parse_plan(raw: Any) -> WorkPlan:
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise PlanError(f"the plan is not valid JSON: {exc}") from exc
    try:
        return WorkPlan.model_validate(raw)
    except ValidationError as exc:
        where = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'plan'}: {e['msg']}" for e in exc.errors())
        raise PlanError(f"the plan does not match the plan shape: {where}") from exc


def _duplicates(values: List[str]) -> List[str]:
    return sorted(v for v, n in Counter(values).items() if n > 1)


def _inside_block_folder(path: str) -> bool:
    """True for a path under vendor/blocks/<block>/, vendor/packs/<pack>/ or
    vendor/store/: a fetched block's or pack's own folder, or the Store files the
    blocks run on, whose source is never edited and whose files are not listed in
    the plan."""
    parts = PurePosixPath(path.replace("\\", "/")).parts
    return len(parts) >= 3 and parts[:2] in (VENDOR_RELPATH.parts, PACKS_VENDOR_RELPATH.parts, STORE_RELPATH.parts)


def _check_files(plan: WorkPlan) -> Iterator[str]:
    paths = [f.path for f in plan.files]
    twice = _duplicates(paths)
    if twice:
        yield f"these files are planned more than once: {', '.join(twice)}"
    outside = [p for p in paths if not inside_root(p)]
    if outside:
        yield f"these paths leave the product folder: {', '.join(outside)}"
    sourced = [p for p in paths if _inside_block_folder(p)]
    if sourced:
        yield (
            "these files are inside a pulled block's folder (a block's source is never edited "
            f"and its files are not listed in the plan): {', '.join(sourced)}"
        )


def _check_capabilities(plan: WorkPlan, order: ArchitectOrder) -> Iterator[str]:
    wanted = [c.id for c in order.capabilities]
    mapped = [c.capability_id for c in plan.capabilities]
    unknown = sorted(set(mapped) - set(wanted))
    if unknown:
        yield f"these capabilities are not in the brief: {', '.join(unknown)}"
    missing = [c for c in wanted if c not in mapped]
    if missing:
        yield f"these capabilities are not mapped: {', '.join(missing)}"
    twice = _duplicates(mapped)
    if twice:
        yield f"these capabilities are mapped more than once: {', '.join(twice)}"
    files = {f.path for f in plan.files}
    routes = {r.key() for r in plan.routes}
    unserved = [f"{r.key()} -> {r.file}" for r in plan.routes if r.file not in files]
    if unserved:
        yield f"these routes are served by a file the manifest does not hold: {', '.join(unserved)}"
    twice = _duplicates([r.key() for r in plan.routes])
    if twice:
        yield f"these routes are planned more than once: {', '.join(twice)}"
    for cap in plan.capabilities:
        stray = [p for p in cap.files if p not in files] + [r for r in cap.routes if r not in routes]
        if stray:
            yield (
                f"capability {cap.capability_id!r} names what the file manifest and route map "
                f"do not hold: {', '.join(stray)}"
            )


def _check_document_parts(plan: WorkPlan, order: ArchitectOrder) -> Iterator[str]:
    """Every part of the user's documents has its files in the plan, and no other is named."""
    known, files = {part.id for part in order.document_parts}, {f.path for f in plan.files}
    for part_id in sorted(known - set(plan.document_parts)):
        yield f"document_parts lacks {part_id!r}, a part of the user's documents in the brief"
    for part_id, paths in plan.document_parts.items():
        if part_id not in known:
            yield f"document_parts names {part_id!r}, which is no part of the user's documents in the brief"
        elif not paths:
            yield f"document_parts gives {part_id!r} no file"
        absent = [path for path in paths if path not in files]
        if absent:
            yield f"document_parts gives {part_id!r} file(s) that are not in files: {', '.join(absent)}"


def _check_records(plan: WorkPlan, order: ArchitectOrder) -> Iterator[str]:
    """No record is left with no way on: a state that is not an end has a move out, and what
    keeps another record waiting says how that ends, or that it never does and why. Whether
    the answer is a real one is judged in the plan review, which gets ``record_facts``."""
    routes = {r.key() for r in plan.routes}
    names = [_one_line(r.record) for r in plan.records]
    twice = _duplicates(names)
    if twice:
        yield f"these records are given more than once: {', '.join(twice)}"
    left = [r.record for r in order.records if _one_line(r.record) not in names]
    if left:
        yield f'these records of the brief have no states in "records", under the name the brief gives them: {", ".join(left)}'
    for record in plan.records:
        yield from _check_rules(record, routes)
        states = [s.name for s in record.states]
        twice = _duplicates(states)
        if twice:
            yield f"record {record.record!r} gives these states more than once: {', '.join(twice)}"
        for state in record.states:
            where = f"record {record.record!r}, state {state.name!r}"
            onward = {m.to for m in state.moves} - {state.name}
            unknown = sorted(onward - set(states))
            if unknown:
                yield f"{where} moves to a state the record does not have: {', '.join(unknown)}"
            if not state.end and not onward:
                yield f"{where} is no end and has no move out: a record that comes there stays there for good"
            named = [step.route for step in (*state.moves, *state.blocks) if step.route is not None]
            stray = sorted(set(named) - routes)
            if stray:
                yield f"{where} names a route the plan does not have: {', '.join(stray)}"
            for block in state.blocks:
                if _one_line(block.record) not in names:
                    yield f"{where} blocks {block.record!r}, which is no record of the plan"
                if block.never_lifted.strip():
                    if block.lifted_by.strip() or block.route is not None:
                        yield (
                            f"{where} blocks {block.record!r} ({block.what}) for good, by \"never_lifted\", and names what lifts it too: "
                            "give the one that is so"
                        )
                elif not block.lifted_by.strip():
                    yield (
                        f"{where} blocks {block.record!r} ({block.what}) and does not say how that is lifted; "
                        "where it is meant to last for good, say why in \"never_lifted\""
                    )
                elif not onward and block.route is None:
                    yield (
                        f"{where} is an end and blocks {block.record!r} ({block.what}): name the route that lifts it, "
                        "for the record itself moves no more; where it is meant to last for good, say why in \"never_lifted\""
                    )


def _reached(begin: Iterable[str], onward: Mapping[str, Iterable[str]]) -> Set[str]:
    """Every state that can be come to from ``begin``, those states with it."""
    seen: Set[str] = set()
    ahead = list(begin)
    while ahead:
        name = ahead.pop()
        if name not in seen:
            seen.add(name)
            ahead += onward.get(name, ())
    return seen


#: The questions of ``RecordRules`` that one text answers, as a reader of the plan is told them.
RULE_QUESTIONS = {
    "can_there_be_two": "Can there be two",
    "two_at_once": "Two at the same moment",
    "refused_then_raised_again": "Refused, then raised again",
}


def _check_rules(record: PlannedRecord, routes: Set[str]) -> Iterator[str]:
    """Each question about the second time has an answer. "Does not apply, because ..." is one;
    whether an answer is a real one is judged in the plan review."""
    where, rules = f"record {record.record!r}", record.rules
    if rules is None:
        return
    empty = [name for name in RULE_QUESTIONS if not getattr(rules, name).strip()]
    if not all(line.strip() for line in rules.must_never_happen):
        empty.append("must_never_happen")
    if empty:
        yield f"{where} gives no answer in \"rules\" to: {', '.join(empty)}"
    twice = _duplicates([_one_line(entry.field) for entry in rules.corrected])
    if twice:
        yield f"{where} gives these corrected fields more than once: {', '.join(twice)}"
    for entry in rules.corrected:
        said = [line for line in entry.changes if line.strip()]
        if len(said) != len(entry.changes) or bool(said) == bool(entry.nothing_because.strip()):
            yield (
                f"{where}, corrected field {entry.field!r}: say in \"changes\" what rests on it and what becomes of that, or in "
                "\"nothing_because\" why nothing does; one of the two, not both and not neither"
            )


    for door in rules.doors:
        if not door.rule.strip() or not all(action.strip() for action in door.page_actions):
            yield f"{where} has a rule or a page action in \"doors\" with no words"
        stray = sorted(set(door.routes) - routes)
        if stray:
            yield f"{where}, rule {_one_line(door.rule)!r}: these doors are no route of the plan: {', '.join(stray)}"


def second_time_answers(plan: WorkPlan) -> Dict[str, str]:
    """What the plan answers of the second time, one entry for each thing a story can try, under
    an id of its own: the three questions, each thing that rests on a field that can be
    corrected, the timestamp of the rules about time, and what must never happen. The doors are ``qa_story``'s."""
    return {key: line for key, (_corrected, line) in _answers(plan).items()}


def rule_doors(plan: WorkPlan) -> Dict[str, Tuple[str, RuleDoors]]:
    """Each rule for which the plan names every way in, under an id of its own, with its record."""
    said = [(_one_line(record.record), door) for record in plan.records if record.rules for door in record.rules.doors]
    return {f"r{n}": entry for n, entry in enumerate(said, 1)}


def corrected_answers(plan: WorkPlan) -> Dict[str, str]:
    """Those of ``second_time_answers`` that say what rests on a corrected field, under the same ids."""
    return {key: line for key, (corrected, line) in _answers(plan).items() if corrected}


def same_moment_answers(plan: WorkPlan) -> Dict[str, str]:
    """Those of ``second_time_answers`` that say what happens when two act at the same moment, under the same ids."""
    asked = f". {RULE_QUESTIONS['two_at_once']}: "
    named = {f"{_one_line(record.record)}{asked}{_one_line(record.rules.two_at_once)}" for record in plan.records if record.rules is not None}
    return {key: line for key, line in second_time_answers(plan).items() if line in named}


def _answers(plan: WorkPlan) -> Dict[str, Tuple[bool, str]]:
    said: List[Tuple[bool, str]] = []
    for record in plan.records:
        rules = record.rules
        if rules is None:
            continue
        named = _one_line(record.record)
        said += [(False, f"{named}. {asked}: {_one_line(getattr(rules, name))}") for name, asked in RULE_QUESTIONS.items()]
        said += [(True, f"{named}. When {_one_line(entry.field)} is corrected: {_one_line(change)}") for entry in rules.corrected for change in entry.changes]
        if rules.time_field.strip():
            said.append((False, f"{named}. A rule about time goes by {_one_line(rules.time_field)}: just before the time, at it and after it"))
    # After the others, so that these keep the ids they have in a build from before.
    said += [(False, f"{_one_line(record.record)}. Must never happen: {_one_line(line)}")
             for record in plan.records if record.rules is not None for line in record.rules.must_never_happen]
    return {f"a{n}": entry for n, entry in enumerate(said, 1)}


def _without_rules(plan: WorkPlan) -> Iterator[str]:
    left = [record.record for record in plan.records if record.rules is None]
    if left:
        yield f'these records have no "rules", which say what happens the second time: {", ".join(left)}'


def record_facts(plan: WorkPlan) -> List[str]:
    """What the states of the records come to, for whoever reviews the plan: a state nobody
    can reach, a way round with no end, a block that is never lifted. None of it is a fault
    by itself: a product may be meant so."""
    facts: List[str] = []
    for record in plan.records:
        named = f"record {record.record!r}"
        onward = {s.name: [m.to for m in s.moves if m.to != s.name] for s in record.states}
        back: Dict[str, List[str]] = {}
        for name, to in onward.items():
            for other in to:
                back.setdefault(other, []).append(name)
        begins = [name for name in onward if name not in back]
        if len(begins) > 1:
            facts.append(f"{named}: no move leads to {_quoted(begins)}: it begins in one of them, and nobody can reach the others unless it can begin there too")
        apart = set(onward) - _reached(begins or list(onward)[:1], onward)
        if apart:
            facts.append(f"{named}: no way leads to {_quoted(n for n in onward if n in apart)} from where it begins")
        endless = set(onward) - _reached([s.name for s in record.states if s.end], back)
        if endless:
            facts.append(f"{named}: from {_quoted(n for n in onward if n in endless)} no way leads to an end")
        facts += [
            f"{named}, state {state.name!r}: blocks {block.record!r} ({_one_line(block.what)}) and is never lifted, the Writer says: {_one_line(block.never_lifted)}"
            for state in record.states for block in state.blocks if block.never_lifted.strip()
        ]
    return facts


def record_writes(plan: WorkPlan) -> List[str]:
    """For each record the routes that write to it, and which of them no rule of it names as a
    door, so that whoever reviews the plan can see one that was left out. It is told from the
    plan's own links: a route works on what the last id in its path stands for, and else on
    what it makes. A route that no record is linked to is named too. Facts, no verdict."""
    made: Dict[str, str] = {}
    for route in plan.routes:
        ids = [route.id_sources[name].from_route for name in _path_params(route.path) if name in route.id_sources]
        if ids:
            made[route.key()] = ids[-1]
    names = {r.key(): {source.from_route for name, source in r.id_sources.items() if name not in _path_params(r.path)} for r in plan.routes}
    makers = set(made.values())
    works_on = {r.key(): r.key() if r.key() in makers else made.get(r.key(), r.key()) for r in plan.routes}
    writes = [r.key() for r in plan.routes if r.method.value != "GET"]
    facts, linked = [], set()
    for record in plan.records:
        doors = {key for door in record.rules.doors for key in door.routes} if record.rules else set()
        named = doors | {move.route for state in record.states for move in state.moves if move.route}
        on = {works_on[key] for key in named if key in works_on}
        found = [key for key in writes if key in named or works_on[key] in on or made.get(key) in on]
        linked |= set(found)
        sent = [key for key in writes if key not in found and names[key] & on]
        linked |= set(sent)
        no_door = [key for key in [*found, *sent] if key not in doors]
        facts.append(
            f"record {record.record!r} is written to by {', '.join(found) or 'no route the plan links to it'}"
            + (f", and named in what is sent to {', '.join(sent)}" if sent else "")
            + (f"; no rule of it names as a door: {', '.join(no_door)}" if no_door else "")
        )
    rest = [key for key in writes if key not in linked]
    if plan.records and rest:
        facts.append(f"these routes write and the plan links them to no record of the list: {', '.join(rest)}")
    return facts


def _quoted(names: Iterable[str]) -> str:
    return ", ".join(repr(name) for name in names)


def _listed(ids: set) -> str:
    return ", ".join(sorted(ids)) or "none"


def unknown_blocks_reason(unknown: List[str], order: ArchitectOrder, collection: Collection) -> str:
    """The return for block lines on ids that are neither pulled nor listed to
    build: what each id is, read from the order (a capability's own Scratch
    line, or a block the brief marks none), and the ids a block line is
    accepted for."""
    pulled, scratch = set(collection.pulled) | set(collection.packs), set(collection.from_scratch)
    capabilities = {c.id for c in order.capabilities}
    marked_none = {u.block_id for u in block_uses(order) if u.usage is Usage.none}
    by_capability = [i for i in unknown if i in capabilities]
    by_none = [i for i in unknown if i in marked_none and i not in capabilities]
    parts = [f"these blocks were neither pulled nor listed to build: {', '.join(unknown)}"]
    if by_capability:
        parts.append(
            f"{', '.join(by_capability)}: a Build from Scratch line named by a capability is product code "
            f'under that capability, not a block; plan its files and routes there and give it no line in "blocks"'
        )
    if by_none:
        parts.append(
            f'{", ".join(by_none)}: the brief marks it "Usage: none", so it was not pulled; '
            f'give it no line in "blocks"'
        )
    parts.append(
        f'"blocks" takes a line only for a pulled block ({_listed(pulled)}) or a Build from Scratch '
        f"line named by a block id ({_listed(scratch)})"
    )
    return ". ".join(parts)


def _check_blocks(plan: WorkPlan, collection: Collection, order: ArchitectOrder) -> Iterator[str]:
    pulled, scratch = set(collection.pulled) | set(collection.packs), set(collection.from_scratch)
    decided = [b.block_id for b in plan.blocks]
    unknown = sorted(set(decided) - pulled - scratch)
    if unknown:
        yield unknown_blocks_reason(unknown, order, collection)
    missing = sorted((pulled | scratch) - set(decided))
    if missing:
        yield f"these blocks have no decision: {', '.join(missing)}"
    twice = _duplicates(decided)
    if twice:
        yield f"these blocks have more than one decision: {', '.join(twice)}"
    for block in plan.blocks:
        if block.block_id in scratch and block.decision in (Decision.use_whole, Decision.use_part):
            yield f"block {block.block_id!r} is on the Build from Scratch list: build it new or leave it out"
        if block.block_id in pulled and block.decision is Decision.build_new:
            yield f"block {block.block_id!r} was pulled from the Store: use it, use part of it, or leave it out"
        yield from _check_adapter(plan, block)
        yield from _check_scratch_manifest(plan, block)
    yield from _check_no_invented_scratch(plan)


def scratch_manifest_path(block_id: str) -> str:
    return f"{SCRATCH_DIR}/{block_id}/block.json"


def _check_scratch_manifest(plan: WorkPlan, block: BlockPlan) -> Iterator[str]:
    if block.decision is not Decision.build_new:
        return
    wanted = scratch_manifest_path(block.block_id)
    if wanted not in {f.path for f in plan.files}:
        yield f"block {block.block_id!r} is built new but the file manifest does not list {wanted}"


def _scratch_owner(path: str) -> Optional[str]:
    """The block folder a path sits in under scratch_blocks/, "" for a path
    directly under it, or None when the path is not under scratch_blocks/."""
    parts = PurePosixPath(path.replace("\\", "/")).parts
    if not parts or parts[0] != SCRATCH_DIR:
        return None
    return parts[1] if len(parts) > 2 else ""


def _check_no_invented_scratch(plan: WorkPlan) -> Iterator[str]:
    """Only a block the plan builds new owns a folder under scratch_blocks/.
    A capability with no block is product code, so a block file for anything
    else is an invented block."""
    built = {b.block_id for b in plan.blocks if b.decision is Decision.build_new}
    invented = [f.path for f in plan.files if _scratch_owner(f.path) not in (None, *built)]
    if invented:
        yield f"these files sit under {SCRATCH_DIR}/ but no block is built new there: {', '.join(invented)}"


def _check_adapter(plan: WorkPlan, block: BlockPlan) -> Iterator[str]:
    if block.adapter is None:
        return
    if block.decision not in (Decision.use_whole, Decision.use_part):
        yield f"block {block.block_id!r} names an adapter but is not used"
    if block.adapter not in {f.path for f in plan.files}:
        yield f"block {block.block_id!r} names adapter {block.adapter} that the file manifest does not hold"
    folder = (VENDOR_RELPATH / block.block_id).as_posix()
    if block.adapter == folder or block.adapter.startswith(folder + "/"):
        yield f"block {block.block_id!r}'s adapter sits inside its block folder {folder}: put it outside"
    elif _inside_block_folder(block.adapter):
        yield (
            f"block {block.block_id!r}'s adapter sits inside a pulled block's folder "
            f"({block.adapter}): put it outside"
        )


def _check_routes(plan: WorkPlan) -> Iterator[str]:
    """Each route's two marks name only fields the route takes, with no empty
    fixed set and no repeat."""
    for route in plan.routes:
        fields = set(route.request)
        unknown = [name for name in route.required if name not in fields]
        if unknown:
            yield (
                f"route {route.key()!r} marks required field(s) the route does not take: "
                f"{', '.join(unknown)} (its request fields are {', '.join(route.request) or 'none'})"
            )
        twice = _duplicates(route.required)
        if twice:
            yield f"route {route.key()!r} marks a required field more than once: {', '.join(twice)}"
        for name, values in route.fixed_set.items():
            if name not in fields:
                yield (
                    f"route {route.key()!r} gives a fixed set for {name!r}, which the route does not take "
                    f"(its request fields are {', '.join(route.request) or 'none'})"
                )
            if not values:
                yield f"route {route.key()!r} gives an empty fixed set for {name!r}: list the values it accepts"
            repeated = _duplicates(values)
            if repeated:
                yield f"route {route.key()!r} repeats a value in the fixed set for {name!r}: {', '.join(repeated)}"


def readiness_faults(plan: WorkPlan) -> Iterator[str]:
    """Each readiness item is one the level kernel knows as a file or a route,
    and what it is mapped to is in this plan's own files or routes. Which
    items a level needs is the plan gate's count at step 5."""
    from app.factory.flow import level_checks  # level_checks reads this module's plan model

    declares = level_checks.load_declares()
    paths = {f.path for f in plan.files}
    keys = {r.key() for r in plan.routes}
    for item, provider in plan.readiness.items():
        declared = declares.get(item)
        if declared is None:
            yield f"readiness names {item!r}, which is not an item of the close declaration"
        elif declared.kind == "value":
            yield f"readiness names {item!r}, which is a value given when the product is closed: leave it out"
        elif declared.kind == "routes":
            if not isinstance(provider, list):
                yield f"readiness gives {item!r} one route: it takes a list of METHOD /path from routes"
            else:
                absent = [key for key in provider if key not in keys]
                if absent:
                    yield f"readiness gives {item!r} route(s) that are not in routes: {', '.join(absent)}"
        elif isinstance(provider, list):
            yield f"readiness gives {item!r} a list: it takes one {declared.kind}"
        elif declared.kind == "file" and provider not in paths:
            yield f"readiness gives {item!r} the file {provider!r}, which is not in files"
        elif declared.kind == "route" and provider not in keys:
            yield f"readiness gives {item!r} the route {provider!r}, which is not in routes"


def readiness_item_lines(level_id: str) -> List[str]:
    """The items a plan at *level_id* may have to provide, from the level
    kernel: each by its name, what kind of thing provides it and what it is.
    Nothing about the product is known yet, so every check of the level and
    the levels below it is read."""
    from app.factory.flow import level_checks  # level_checks reads this module's plan model

    lines = ["READINESS ITEMS (name each one your product has in \"readiness\", with what provides it):"]
    for name, declared in level_checks.plan_items(level_id, frozenset(level_checks.Fact)):
        lines.append(f"- {name} ({declared.kind}): {declared.what}")
    return lines


def numbered(faults: List[str]) -> str:
    """Every fault in one return: ``1) ... 2) ...``."""
    return " ".join(f"{n}) {fault}" for n, fault in enumerate(faults, 1))


def _check_field_facts(plan: WorkPlan) -> Iterator[str]:
    """The QA generator's facts are required (owner's 6:43 PM ruling) and
    consistent. A plan that declares routes names the data-folder setting and
    the app entry; every request and reply field a route takes carries a type
    from ``FIELD_TYPES``; and a reply id names a real earlier route and a reply
    field of it. The code-generated QA Tester (step 6) reads exactly these."""
    if plan.routes:
        if not plan.data_dir_setting:
            yield "the plan declares routes but names no data-folder setting (data_dir_setting)"
        if not plan.app_entry:
            yield "the plan declares routes but names no app entry (app_entry)"
        elif ":" not in plan.app_entry:
            yield f"the app entry {plan.app_entry!r} is not of the form 'module:attr'"
    keys = {r.key() for r in plan.routes}
    id_fields_of = {r.key(): {f for f, t in r.reply_types.items() if t == "id_ref"} for r in plan.routes}
    for route in plan.routes:
        request, reply = set(route.request), set(route.reply)
        params = _path_params(route.path)
        missing_request = [f for f in route.request if f not in route.request_types]
        missing_reply = [f for f in route.reply if f not in route.reply_types]
        if missing_request:
            yield f"route {route.key()!r} declares no type for request field(s): {', '.join(missing_request)}"
        if missing_reply:
            yield f"route {route.key()!r} declares no type for reply field(s): {', '.join(missing_reply)}"
        for side, types, names in (
            ("request", route.request_types, request),
            ("reply", route.reply_types, reply),
        ):
            for field, typ in types.items():
                if field not in names:
                    yield f"route {route.key()!r} gives a type for {side} field {field!r}, which it does not take"
                if typ not in FIELD_TYPES:
                    yield (
                        f"route {route.key()!r} field {field!r} has type {typ!r}, "
                        f"not one of {', '.join(sorted(FIELD_TYPES))}"
                    )
        for name in params:
            if name not in route.id_sources and name not in route.sent_to_person:
                yield (
                    f"route {route.key()!r} has path parameter {name!r} but names no id source for it "
                    "(a value that reaches the person in a message goes in sent_to_person)"
                )
        for name in route.sent_to_person:
            if name not in params and name not in request:
                yield f"route {route.key()!r} names {name!r} in sent_to_person, which is neither a path parameter nor a request field"
            if name in route.id_sources:
                yield f"route {route.key()!r} gives {name!r} both an id source and sent_to_person: a value sent in a message is in no reply"
        for name, ref in route.id_sources.items():
            if name not in params and name not in request:
                yield f"route {route.key()!r} names an id source for {name!r}, which is neither a path parameter nor a request field"
            if ref.from_route not in keys:
                yield f"route {route.key()!r} id source {name!r} comes from {ref.from_route!r}, which is not a route"
            elif ref.field not in id_fields_of[ref.from_route]:
                yield (
                    f"route {route.key()!r} id source {name!r} comes from {ref.from_route!r} field "
                    f"{ref.field!r}, which that route does not return as an id (id_ref); a value that reaches the "
                    "person in a message is returned by no route: name it in sent_to_person instead"
                )
        yield from _check_sample(route)
        for first in route.needs_first:
            if first not in keys:
                yield f"route {route.key()!r} needs {first!r} first, which is not a route"
    yield from _check_order(plan)
    yield from _check_credential(plan)
    yield from _check_refusals(plan)


def _check_sample(route: PlannedRoute) -> Iterator[str]:
    """A route that takes request fields gives one request it accepts whole."""
    request = set(route.request)
    carried = set(route.id_sources) & request
    own = [f for f in route.request if f not in carried]
    if own and not route.sample:
        yield f"route {route.key()!r} takes request fields but gives no sample request (sample)"
        return
    for field, value in route.sample.items():
        if field not in request:
            yield f"route {route.key()!r} sample gives {field!r}, which the route does not take"
            continue
        declared = route.request_types.get(field)
        if declared in FIELD_TYPES and field not in carried and not value_fits(value, declared):
            yield f"route {route.key()!r} sample value for {field!r} is not of its declared type {declared}"
        allowed = route.fixed_set.get(field)
        if allowed and value not in allowed:
            yield f"route {route.key()!r} sample value for {field!r} is not one of its fixed set"
    missing = [f for f in route.required if f not in carried and f not in route.sample]
    if route.sample and missing:
        yield f"route {route.key()!r} sample leaves out required field(s): {', '.join(missing)}"
    files = [f for f in route.request if route.request_types.get(f) == "file"]
    if files and route.sent_as != "multipart":
        yield f"route {route.key()!r} takes a file ({', '.join(files)}) but is not sent as multipart (sent_as)"


def _check_order(plan: WorkPlan) -> Iterator[str]:
    """No route waits, through ``needs_first`` and ``id_sources``, on itself."""
    keys = {r.key() for r in plan.routes}
    before = {
        r.key(): [k for k in (*r.needs_first, *(ref.from_route for ref in r.id_sources.values())) if k in keys]
        for r in plan.routes
    }
    for start in before:
        seen, stack = set(), list(before[start])
        while stack:
            key = stack.pop()
            if key == start:
                yield f"route {start!r} must come before itself (needs_first / id_sources go round in a circle)"
                break
            if key not in seen:
                seen.add(key)
                stack.extend(before[key])


def _check_refusals(plan: WorkPlan) -> Iterator[str]:
    """A route that refuses the sample person is one a signed-in person calls,
    and no other route waits on it: the tests make every record as that person."""
    sign_in = plan.readiness.get("sign_in_route")
    opened = plan.readiness.get("open_routes")
    open_routes = set(opened) if isinstance(opened, list) else set()
    waited_on = {k for r in plan.routes for k in (*r.needs_first, *(ref.from_route for ref in r.id_sources.values()))}
    for route in plan.routes:
        key = route.key()
        if route.sent_to_person and key in waited_on:
            yield (
                f"route {key!r} takes what reaches a person in a message (sent_to_person), which no test holds, "
                "but another route needs it first or takes an id from it"
            )
        if not route.refuses_sample_person:
            continue
        if not sign_in or key == sign_in or key in open_routes:
            yield (
                f"route {key!r} is marked refuses_sample_person, but nobody is signed in when it is called "
                "(the plan has no sign-in route, or the route is the sign-in or an open route)"
            )
        if key in waited_on:
            yield (
                f"route {key!r} is marked refuses_sample_person, but another route needs it first or takes an id "
                "from it: the tests make every record as the sample person, so choose a sample person who may call it"
            )


def _check_credential(plan: WorkPlan) -> Iterator[str]:
    """A declared credential names a reply field of the plan's sign-in route."""
    if plan.credential is None:
        return
    if plan.credential.scheme != "".join(plan.credential.scheme.split()):
        yield (
            f"the credential's scheme {plan.credential.scheme!r} is not one word: give the word alone "
            "(the header carries '<scheme> <token>')"
        )
    sign_in = plan.readiness.get("sign_in_route")
    route = next((r for r in plan.routes if r.key() == sign_in), None)
    if route is None:
        yield "the plan declares a credential but no sign_in_route in readiness"
    elif plan.credential.reply_field not in route.reply:
        yield (
            f"the credential's reply field {plan.credential.reply_field!r} is not a reply field of "
            f"the sign-in route {route.key()!r}"
        )


def check_plan(plan: WorkPlan, order: ArchitectOrder, collection: Collection, *, approved: bool = False) -> None:
    """Run every check; the plan comes back once with every fault found, numbered."""
    faults = [
        *_check_files(plan),
        *_check_routes(plan),
        *_check_field_facts(plan),
        *readiness_faults(plan),
        *_check_capabilities(plan, order),
        *_check_blocks(plan, collection, order),
        *_check_document_parts(plan, order),
        *_check_records(plan, order),
        *([] if approved else _without_rules(plan)),
    ]
    if faults:
        raise PlanError(numbered(faults))


def _source_faults(brief: str, blocks_collected: str, order: ArchitectOrder, collection: Collection) -> List[str]:
    """What the single source lacks: the user's words, the two block lists, or a
    BLOCKS_COLLECTED.json that does not match the collection."""
    faults: List[str] = []
    for cap in order.capabilities:
        for text in cap.requirements:
            if quoted(text) not in brief:
                faults.append(f"the brief lacks the user's words for capability {cap.id}: {text!r}")
    for text in order.unassigned_requirements:
        if quoted(text) not in brief:
            faults.append(f"the brief lacks the user's line no capability carries: {text!r}")
    for text in order.out_of_scope:
        if quoted(text) not in brief:
            faults.append(f"the brief lacks the user's out-of-scope line: {text!r}")
    if "\n".join(document_lines(order)) not in brief:
        faults.append("the brief lacks what the user's documents say")
    for bid, entry in sorted(collection.pulled.items()):
        if pulled_line(bid, entry) not in brief:
            faults.append(f"the brief lacks the Store blocks pulled line for the block {bid}")
    for pid, entry in sorted(collection.packs.items()):
        if pack_line(pid, entry) not in brief:
            faults.append(f"the brief lacks the Store blocks pulled line for the pack {pid}")
    for line in scratch_lines(order, collection):
        if line not in brief:
            faults.append(f"the brief's Build from Scratch list lacks: {line!r}")
    try:
        data = json.loads(blocks_collected)
    except ValueError as exc:
        faults.append(f"BLOCKS_COLLECTED.json is not JSON: {exc}")
    else:
        if not isinstance(data, dict):
            faults.append("BLOCKS_COLLECTED.json is not a JSON object")
        else:
            pulled, scratch = data.get("pulled"), data.get("from_scratch")
            if not isinstance(pulled, dict):
                faults.append('BLOCKS_COLLECTED.json has no "pulled" object')
            elif set(pulled) != set(collection.pulled):
                faults.append("BLOCKS_COLLECTED.json's pulled blocks do not match the collection")
            if not isinstance(scratch, list):
                faults.append('BLOCKS_COLLECTED.json has no "from_scratch" list')
            elif sorted(scratch) != sorted(collection.from_scratch):
                faults.append("BLOCKS_COLLECTED.json's from_scratch list does not match the collection")
            packs = data.get("packs")
            if packs is None:
                if collection.packs:
                    faults.append('BLOCKS_COLLECTED.json has no "packs" object')
            elif not isinstance(packs, dict):
                faults.append('BLOCKS_COLLECTED.json\'s "packs" is not an object')
            elif set(packs) != set(collection.packs):
                faults.append("BLOCKS_COLLECTED.json's packs do not match the collection")
    return faults


#: What the build pass is told of step 3's list in place of the list itself, which was
#: five sixths of a real brief: its line for each block stands in the brief above.
BLOCKS_IN_THE_FILE = (
    "This list is a file and is not repeated here. The line of each block stands above, under the blocks pulled. Its whole "
    "card, with every input, output and rule, is in that file: under \"pulled\" by the block's id, a pack's under \"packs\". "
    "Before you use a block, look its card up there by its id."
)


def plan_messages(
    brief: str,
    blocks_collected: str,
    order: ArchitectOrder,
    collection: Collection,
    level_id: str,
    *,
    factory_files: Sequence[str] = (),
    rules: str = RULES_BLOCK,
) -> Messages:
    """The one Writer prompt: the shared rules block, the Factory's stamped files,
    the level kernel and, for the plan pass, the readiness items (system), then the single source —
    ``docs/BUILD_BRIEF.md`` and ``docs/BLOCKS_COLLECTED.json`` (``shown``; user).
    ``rules`` is the whole block for the plan pass (the default), which is also told
    how large the plan is meant to be, and the build
    envelope (``rules.BUILD_RULES_BLOCK``) for step 7's handoff. The build pass works in
    the folder that holds step 3's list, so it is given the file's name and not the list."""
    if not isinstance(brief, str) or not brief.strip():
        raise PromptSourceError("the build brief is empty; the Writer cannot plan")
    if not isinstance(blocks_collected, str) or not blocks_collected.strip():
        raise PromptSourceError("BLOCKS_COLLECTED.json is empty; the Writer cannot plan")
    faults = _source_faults(brief, blocks_collected, order, collection)
    if faults:
        raise PromptSourceError(numbered(faults))
    parts = [rules, "", BLIND_SENTENCE]
    stamped = [text for text in factory_files if text.strip()]
    if stamped:
        parts += ["", FACTORY_FILES_HEADER, *(f"- {text}" for text in stamped)]
    planning = rules is RULES_BLOCK
    parts += ["", "\n".join(level_kernel_lines(level_id))]
    if planning:  # a plan's dates are right only beside the day
        parts += ["", moments.today_line()]
    if planning:  # they are answered in the plan's own form; the build pass closes on another
        parts += ["", "\n".join(readiness_item_lines(level_id))]
    aim = aim_lines(level_id, len(order.capabilities)) if planning else []
    if aim:
        parts += ["", *aim]
    user = (
        brief.rstrip("\n")
        + "\n\n## Blocks collected (docs/BLOCKS_COLLECTED.json)\n"
        + (shown(blocks_collected).rstrip("\n") if planning else BLOCKS_IN_THE_FILE)
        + "\n"
    )
    return [{"role": "system", "content": "\n".join(parts)}, {"role": "user", "content": user}]


def draft_plan(
    brief: str,
    blocks_collected: str,
    order: ArchitectOrder,
    collection: Collection,
    llm: LlmCall | None,
    on_reask: Optional[OnReask] = None,
    *,
    factory_files: Sequence[str] = (),
) -> WorkPlan:
    if llm is None:
        raise WriterUnavailable("no Writer LLM is configured; nothing was planned")
    messages = plan_messages(brief, blocks_collected, order, collection, order.level, factory_files=factory_files)
    return _kept_plan_loop(messages, order, collection, llm, on_reask)


def _kept_plan_loop(
    messages: Messages,
    order: ArchitectOrder,
    collection: Collection,
    llm: LlmCall,
    on_reask: Optional[OnReask],
) -> WorkPlan:
    """``_plan_loop`` with every re-ask kept here: on the plan it returns
    (``plan.reasks``) or on the error it raises (``err.reasks``). ``on_reask``
    is also told of each one as it happens."""
    asked: List[Tuple[int, str]] = []

    def keep(number: int, reason: str) -> None:
        asked.append((number, reason))
        if on_reask is not None:
            on_reask(number, reason)

    try:
        plan = _plan_loop(messages, order, collection, llm, keep)
    except Exception as err:
        setattr(err, "reasks", tuple(asked))
        raise
    plan._reasks = tuple(asked)
    return plan


def _plan_loop(
    messages: Messages,
    order: ArchitectOrder,
    collection: Collection,
    llm: LlmCall,
    on_reask: OnReask,
) -> WorkPlan:
    failed = 0
    while True:
        try:
            raw = llm(messages)
            plan = parse_plan(raw)
            check_plan(plan, order, collection)
        except NoJsonObject as err:
            failed += 1
            if failed > MAX_RETRIES:
                raise
            on_reask(failed, str(err))
            ask = f"Your reply could not be read: {err}. Send the whole plan again as one JSON object."
            messages = messages + [{"role": "user", "content": ask}]
            continue
        except PlanError as err:
            failed += 1
            if failed > MAX_RETRIES:
                raise PlanRefused(failed, err) from err
            on_reask(failed, str(err))
            reply = raw if isinstance(raw, str) else json.dumps(raw)
            messages = messages + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": f"Your plan was returned: {err}. Send the whole plan again, corrected."},
            ]
            continue
        return plan


_USAGE = {Decision.use_whole: "whole", Decision.use_part: "partial", Decision.not_used: "none"}


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _ticked(items: List[str]) -> str:
    return ", ".join(f"`{item}`" for item in items) or "none"


def called_before(plan: WorkPlan, key: str) -> List[str]:
    """The routes the test of ``key`` calls before it, in order, each once: the
    sign-in and what it needs, then what ``needs_first`` and ``id_sources`` name.
    It is the generated test's own order (``qa_gen``), so a plan's reader sees what
    the product will have been through when the call arrives, and nothing more."""
    routes = {r.key(): r for r in plan.routes}
    sign_in = plan.readiness.get("sign_in_route")
    opened = plan.readiness.get("open_routes")
    unsigned = {sign_in, *(opened if isinstance(opened, list) else ())}
    done: List[str] = []
    asked = {key}

    def before(current: str) -> None:
        route = routes[current]
        signed = [sign_in] if isinstance(sign_in, str) and current not in unsigned else []
        for first in (*signed, *route.needs_first, *(ref.from_route for ref in route.id_sources.values())):
            if first in routes and first not in asked:
                asked.add(first)
                before(first)
                done.append(first)

    before(key)
    return done


def _named_fields(names: List[str], types: Dict[str, str]) -> str:
    """The fields with the type the plan gives each: the tests check the type, so
    whoever builds from this text must be able to read it."""
    return ", ".join(f"{_one_line(n)} ({_one_line(types[n])})" if n in types else _one_line(n) for n in names)


def _fields(route: PlannedRoute) -> str:
    """The route's request and reply fields as the plan gives them, each with its
    type, then its marks; a side or mark the plan names none for is left off the line."""
    named = [("Request fields", route.request, route.request_types), ("Reply fields", route.reply, route.reply_types)]
    out = "".join(f" {label}: {_named_fields(names, types)}." for label, names, types in named if names)
    if route.required:
        out += f" Required: {', '.join(_one_line(n) for n in route.required)}."
    for name, values in route.fixed_set.items():
        out += f" Fixed set {_one_line(name)}: {', '.join(_one_line(v) for v in values)}."
    if route.sample:
        out += f" Sample request: {json.dumps(route.sample, sort_keys=True)}."
        if any(moments.fits(value, route.request_types.get(name)) for name, value in route.sample.items()):
            out += ' There {"day": n} is the day n days after the day of the call, before it when n is below nothing.'
    if route.sent_as:
        out += f" Sent as: {route.sent_as}."
    for name, ref in route.id_sources.items():
        out += f" Id {_one_line(name)}: from {_one_line(ref.from_route)}, field {_one_line(ref.field)}."
    if route.needs_first:
        out += f" Needs first: {', '.join(_one_line(k) for k in route.needs_first)}."
    if route.refuses_sample_person:
        out += " Refuses the sample person: the test checks the refusal only."
    if route.sent_to_person:
        out += (
            f" Sent to the person in a message, in no reply: {', '.join(_one_line(n) for n in route.sent_to_person)}; "
            "the test checks that a made-up one is refused."
        )
    return out


def _test_calls(plan: WorkPlan, key: str) -> str:
    calls = called_before(plan, key)
    return f" Its test calls only this before it: {', '.join(_one_line(k) for k in calls)}." if calls else ""


def _test_fact_lines(plan: WorkPlan) -> List[str]:
    """The plan's facts the tests are generated from that belong to no one
    route: the data-folder setting, the app entry and how a sign-in is carried."""
    lines = []
    if plan.data_dir_setting:
        lines.append(f"- Data folder setting: `{_one_line(plan.data_dir_setting)}`")
    if plan.app_entry:
        lines.append(f"- App entry: `{_one_line(plan.app_entry)}`")
    if plan.credential:
        lines.append(
            f"- Sign-in carried in header `{_one_line(plan.credential.header)}` as "
            f"`{(plan.credential.scheme + ' ') if plan.credential.scheme else ''}<token>`, "
            f"the token from the sign-in reply field "
            f"`{_one_line(plan.credential.reply_field)}`"
        )
    return lines


def _rules_lines(record: PlannedRecord) -> List[str]:
    """What the record does the second time, one line for each answer."""
    named, rules = _one_line(record.record), record.rules
    if rules is None:
        return []
    lines = [f"- {named}. {said}: {_one_line(getattr(rules, name))}" for name, said in RULE_QUESTIONS.items()]
    lines += [f"- {named}. Must never happen: {_one_line(line)}" for line in rules.must_never_happen]
    for entry in rules.corrected:
        rests = "; ".join(_one_line(line) for line in entry.changes) or f"nothing rests on it: {_one_line(entry.nothing_because)}"
        lines.append(f"- {named}. When `{_one_line(entry.field)}` is corrected: {rests}")
    for door in rules.doors:
        page = f"; on the page: {', '.join(_one_line(a) for a in door.page_actions)}" if door.page_actions else ""
        lines.append(f"- {named}. Rule: {_one_line(door.rule)}. Kept on: {', '.join(f'`{_one_line(key)}`' for key in door.routes)}{page}")
    if rules.time_field.strip():
        lines.append(f"- {named}. Every rule about time uses `{_one_line(rules.time_field)}`")
    return lines


def _state_line(record: PlannedRecord, state: PlannedState) -> str:
    def by_route(route: Optional[str]) -> str:
        return f" (`{route}`)" if route else ""

    out = f"- {_one_line(record.record)}, `{_one_line(state.name)}`{' (an end)' if state.end else ''}."
    if state.moves:
        out += " Moves: " + "; ".join(f"to `{_one_line(m.to)}` by {_one_line(m.by)}{by_route(m.route)}" for m in state.moves) + "."
    for b in state.blocks:
        ends = f"never lifted: {_one_line(b.never_lifted)}" if b.never_lifted.strip() else f"lifted by {_one_line(b.lifted_by)}{by_route(b.route)}"
        out += f" Blocks {_one_line(b.record)}: {_one_line(b.what)}; {ends}."
    return out


def render_plan(plan: WorkPlan, order: ArchitectOrder) -> str:
    """WORK_PLAN.md in the form step 5 reads: one line per file, route,
    capability and block, each naming the capability ids it serves."""
    by_file: Dict[str, List[str]] = {}
    by_route: Dict[str, List[str]] = {}
    for cap in plan.capabilities:
        for path in cap.files:
            by_file.setdefault(path, []).append(cap.capability_id)
        for key in cap.routes:
            by_route.setdefault(key, []).append(cap.capability_id)
    asked_by: Dict[str, List[str]] = {}
    for ocap in order.capabilities:
        for block in ocap.blocks:
            asked_by.setdefault(block.block_id, []).append(ocap.id)

    def rows(items: List[str]) -> List[str]:
        return items or ["- (none)"]

    def caps(ids: List[str]) -> str:
        return ", ".join(ids) or "none"

    lines = ["# WORK PLAN", "", "## File manifest"]
    lines += rows([
        f"- `{f.path}`: {_one_line(f.purpose)}. Capability: {caps(by_file.get(f.path, []))}" for f in plan.files
    ])
    lines += ["", "## Route map"]
    lines += rows([
        f"- `{r.key()}` -> `{r.file}`: {_one_line(r.purpose)}.{_fields(r)}{_test_calls(plan, r.key())} "
        f"Capability: {caps(by_route.get(r.key(), []))}"
        for r in plan.routes
    ])
    lines += ["", "## Capability mapping"]
    lines += rows([
        f"- {c.capability_id}: {_one_line(c.approach)}. Files: {_ticked(c.files)}. Routes: {_ticked(c.routes)}"
        for c in plan.capabilities
    ])
    lines += ["", "## Block execution"]
    blocks = []
    for b in plan.blocks:
        if b.decision is Decision.build_new:
            blocks.append(
                f"- Scratch: {b.block_id}. Capability: {caps(asked_by.get(b.block_id, []))}. Plan: {_one_line(b.how)}"
            )
        else:
            adapter = f"`{b.adapter}`" if b.adapter else "none"
            blocks.append(
                f"- Block: {b.block_id}. Usage: {_USAGE[b.decision]}. Plan: {_one_line(b.how)}. Adapter: {adapter}"
            )
    lines += rows(blocks)
    if plan.records:
        lines += ["", f"## {STATES_SECTION}"]
        for record in plan.records:
            lines += [_state_line(record, state) for state in record.states]
            lines += _rules_lines(record)
    lines += ["", "## Readiness"]
    lines += rows([
        f"- `{_one_line(item)}`: " + ", ".join(f"`{_one_line(p)}`" for p in (provider if isinstance(provider, list) else [provider]))
        for item, provider in plan.readiness.items()
    ])
    if plan.document_parts:
        kinds = {part.id: part.kind for part in order.document_parts}
        lines += ["", "## Parts of the user's documents"]
        lines += [f"- {part_id} ({kinds.get(part_id, 'unknown')}): {_ticked(paths)}" for part_id, paths in plan.document_parts.items()]
    lines += ["", "## Test facts"]
    lines += rows(_test_fact_lines(plan))
    return "\n".join(lines) + "\n"


def write_plan(workspace: Path, plan: WorkPlan, order: ArchitectOrder) -> Path:
    root = Path(workspace)
    (root / PLAN_JSON_RELPATH).parent.mkdir(parents=True, exist_ok=True)
    (root / PLAN_JSON_RELPATH).write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (root / PLAN_RELPATH).write_text(render_plan(plan, order), encoding="utf-8")
    return root / PLAN_RELPATH


# ---- revise: the Writer redoes its plan after a plan-review round ----------


class PlanMissing(RuntimeError):
    """Step 4 has not written a plan; there is nothing to revise."""


class FeedbackEmpty(ValueError):
    """The review feedback is empty; nothing to revise against."""


def revise_plan(
    workspace: Path,
    feedback: str,
    llm: LlmCall | None,
    on_reask: Optional[OnReask] = None,
) -> WorkPlan:
    """Send the Writer its last plan and the reviewer's feedback; the revised
    plan passes the same checks (at most ``MAX_RETRIES`` returns) and replaces
    ``docs/WORK_PLAN.json`` and ``docs/WORK_PLAN.md``. Nothing is written when
    the revision is refused."""
    if not isinstance(feedback, str) or not feedback.strip():
        raise FeedbackEmpty("the plan review sent no feedback; nothing was revised")
    if llm is None:
        raise WriterUnavailable("no Writer LLM is configured; nothing was revised")
    root = Path(workspace)
    brief_file = root / BRIEF_RELPATH
    if not brief_file.is_file():
        raise BriefMissing(f"step 3 has not written {BRIEF_RELPATH}; the Writer cannot revise")
    blocks_file = root / COLLECTION_RELPATH
    if not blocks_file.is_file():
        raise BriefMissing(f"step 3 has not written {COLLECTION_RELPATH}; the Writer cannot revise")
    plan_file = root / PLAN_JSON_RELPATH
    if not plan_file.is_file():
        raise PlanMissing(f"step 4 has not written {PLAN_JSON_RELPATH}; there is no plan to revise")
    previous = parse_plan(plan_file.read_text(encoding="utf-8"))
    order, collection = load_order(root), load_collection(root)
    messages = plan_messages(
        brief_file.read_text(encoding="utf-8"),
        blocks_file.read_text(encoding="utf-8"),
        order,
        collection,
        order.level,
        factory_files=writer_lines(root),
    ) + [
        {"role": "assistant", "content": previous.model_dump_json()},
        {
            "role": "user",
            "content": f"A plan review returned your plan with this feedback: {feedback.strip()}\n"
            "Send the whole plan again, revised.",
        },
    ]
    plan = _kept_plan_loop(messages, order, collection, llm, on_reask)
    write_plan(root, plan, order)
    return plan

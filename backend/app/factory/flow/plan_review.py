"""Step 5, plan review: the Architect reviews the Writer's work plan.

Input: ``docs/WORK_PLAN.md`` (step 4), ``docs/BUILD_BRIEF.md`` (step 3) and
``docs/ARCHITECT_ORDER.json`` (step 2). Output: ``docs/PLAN_REVIEW.json``
(``plan_review.v1``), the only approval gate: ``require_approved``.

The LLM leads. Code reads the two files, produces FACTS about the plan
(unmapped capabilities, unknown blocks, a count over the level's limit, a path
inside a fetched block's folder) and checks the SHAPE of the verdict. It never
decides what the plan means and never flips a decision. Two rounds are the
least: round 1 is feedback (``feedback`` or ``off_track``). Round 2 passes the
plan or sends it back once more, and only then is there a round 3, a real
``pass`` or ``fail`` (or ``off_track``). What a passing round still finds goes
to the Writer with the approved plan (``open_points``). A fail at round 3, or
an off-track plan at any round, is PLAN_BLOCKED with the LLM's restart
suggestion for the user. With no reviewer,
or no valid reply, nothing is written, and no review means not approved.

The reviewer has no tools. The coder's behaviour (the step ledger) reaches it
as text only, so its sight of the coder is read-only by construction.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Literal, Mapping, NamedTuple, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow import level_checks, levels, moments, own_files, work_plan
from app.factory.flow.architect_order import ORDER_RELPATH, RECORD_RULES, ArchitectOrder, load_order
from app.factory.flow.brief_compiler import KERNEL_RULE, level_kernel_lines
from app.factory.flow.collector import pulled_blocks
from app.factory.flow.ledger import Ledger
from app.factory.flow.llm import CallStopped, NoJsonObject, extract_json
from app.factory.flow.plan_size import PlanSize, measure, over_note
from app.factory.flow.rules import PLAN_TESTS

REVIEW_SCHEMA = "plan_review.v1"
REVIEW_RELPATH = "docs/PLAN_REVIEW.json"
ROUNDS_RELPATH = "docs/PLAN_REVIEW_ROUNDS.json"  # the finished rounds, until the review itself is written
PLAN_RELPATH = "docs/WORK_PLAN.md"
PLAN_JSON_RELPATH = "docs/WORK_PLAN.json"  # step 4 writes it beside WORK_PLAN.md; the build reads it
BRIEF_RELPATH = "docs/BUILD_BRIEF.md"
VENDOR_RELPATH = "vendor/blocks"
MAX_ROUNDS = 3

SECTIONS = ("File manifest", "Route map", "Capability mapping", "Block execution")
BRIEF_SECTIONS = ("Build from Scratch", "Block manifest")
NONE_ROW = "- (none)"

Messages = List[Dict[str, str]]
Reviewer = Callable[[Messages], Any]
Revise = Callable[[str], None]


class PlanMalformed(ValueError):
    """WORK_PLAN.md is not in the form step 5 reads; ``str(err)`` names section and line."""


class BriefMalformed(ValueError):
    """BUILD_BRIEF.md is not in the form step 5 reads."""


class VerdictError(ValueError):
    """The reviewer's reply is refused; ``str(err)`` is the reason sent back to it."""


class ReviewerUnavailable(RuntimeError):
    """No reviewer is configured; nothing was reviewed and nothing was written."""


class ReviewRefused(RuntimeError):
    """The reviewer never gave a valid reply; nothing was written."""


class PlanNotApproved(RuntimeError):
    """The sequential gate: the plan is not approved, so nothing may be coded."""


# ---- reading the two input files ------------------------------------------------


def _sections(text: str, wanted: tuple, error: type) -> Dict[str, List[tuple]]:
    found: Dict[str, List[tuple]] = {}
    current: Optional[str] = None
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            current = line[3:].strip()
            if current in found:
                raise error(f"the section '{current}' appears twice (line {number})")
            found[current] = []
        elif current is not None and line.strip():
            found[current].append((number, line.strip()))
    missing = [name for name in wanted if name not in found]
    if missing:
        raise error("missing section(s): " + ", ".join(f"'## {name}'" for name in missing))
    return found


def _names(text: str) -> List[str]:
    return [] if text.strip() == "none" else [part.strip() for part in text.split(", ") if part.strip()]


def _ticked(text: str) -> List[str]:
    return [] if text.strip() == "none" else re.findall(r"`([^`]+)`", text)


class PlannedFile(BaseModel):
    path: str
    purpose: str
    capabilities: List[str]


class PlannedRoute(BaseModel):
    key: str
    file: str
    purpose: str
    capabilities: List[str]


class MappedCapability(BaseModel):
    id: str
    approach: str
    files: List[str]
    routes: List[str]


class BlockStep(BaseModel):
    kind: Literal["block", "scratch"]
    name: str
    usage: Optional[str] = None
    plan: str
    adapter: Optional[str] = None
    capabilities: List[str] = Field(default_factory=list)


class WorkPlan(BaseModel):
    files: List[PlannedFile]
    routes: List[PlannedRoute]
    mapping: List[MappedCapability]
    blocks: List[BlockStep]


_FILE = re.compile(r"^- `(?P<path>[^`]+)`: (?P<purpose>.+)\. Capability: (?P<caps>.+)$")
_ROUTE = re.compile(
    r"^- `(?P<key>(?:GET|POST|PUT|PATCH|DELETE) /[^`]*)` -> `(?P<file>[^`]+)`: (?P<purpose>.+)\. Capability: (?P<caps>.+)$"
)
_MAPPING = re.compile(r"^- (?P<id>[^\s:]+): (?P<approach>.+)\. Files: (?P<files>.+)\. Routes: (?P<routes>.+)$")
_BLOCK = re.compile(
    r"^- Block: (?P<name>\S+?)\. Usage: (?P<usage>whole|partial|none)\. Plan: (?P<plan>.+)\. Adapter: (?P<adapter>`[^`]+`|none)$"
)
_SCRATCH = re.compile(r"^- Scratch: (?P<name>.+?)\. Capability: (?P<caps>.+?)\. Plan: (?P<plan>.+)$")


def _rows(section: str, rows: List[tuple], patterns: List[re.Pattern]) -> List[tuple]:
    out = []
    for number, line in rows:
        if line == NONE_ROW:
            continue
        for pattern in patterns:
            found = pattern.match(line)
            if found:
                out.append(found)
                break
        else:
            raise PlanMalformed(f"section '{section}', line {number}: not in the form of this section: {line}")
    return out


def read_work_plan(text: str) -> WorkPlan:
    """Parse the four sections of WORK_PLAN.md; a missing section or a line not in
    its section's form raises ``PlanMalformed`` naming the section and line."""
    found = _sections(text, SECTIONS, PlanMalformed)
    files = [
        PlannedFile(path=m["path"], purpose=m["purpose"], capabilities=_names(m["caps"]))
        for m in _rows("File manifest", found["File manifest"], [_FILE])
    ]
    routes = [
        PlannedRoute(key=m["key"], file=m["file"], purpose=m["purpose"], capabilities=_names(m["caps"]))
        for m in _rows("Route map", found["Route map"], [_ROUTE])
    ]
    mapping = [
        MappedCapability(id=m["id"], approach=m["approach"], files=_ticked(m["files"]), routes=_ticked(m["routes"]))
        for m in _rows("Capability mapping", found["Capability mapping"], [_MAPPING])
    ]
    blocks = []
    for m in _rows("Block execution", found["Block execution"], [_BLOCK, _SCRATCH]):
        if "usage" in m.groupdict():
            adapter = _ticked(m["adapter"])
            blocks.append(
                BlockStep(kind="block", name=m["name"], usage=m["usage"], plan=m["plan"], adapter=adapter[0] if adapter else None)
            )
        else:
            blocks.append(BlockStep(kind="scratch", name=m["name"], plan=m["plan"], capabilities=_names(m["caps"])))
    return WorkPlan(files=files, routes=routes, mapping=mapping, blocks=blocks)


class BriefManifest(BaseModel):
    blocks: Dict[str, str]  # block id -> the usage the Architect suggested
    scratch: List[str]


_MANIFEST_LINE = re.compile(r"^Block: (?P<id>\S+?)\. Usage: (?P<usage>whole|partial|none)\. Suggestion: (?P<how>.+)$")
_SCRATCH_LINE = re.compile(r"^Scratch: (?P<name>.+?)\. Capability: (?P<cap>.+?)\. Reason: (?P<why>.+)$")
NO_BLOCK_LINE = "(no block was suggested)"


def read_brief_manifest(text: str) -> BriefManifest:
    """Read ``Block: <id>. Usage: ... Suggestion: ...`` lines and the Build from
    Scratch list from BUILD_BRIEF.md; an unreadable line raises ``BriefMalformed``."""
    found = _sections(text, BRIEF_SECTIONS, BriefMalformed)
    blocks: Dict[str, str] = {}
    for number, line in found["Block manifest"]:
        if line == NO_BLOCK_LINE:
            continue
        m = _MANIFEST_LINE.match(line)
        if not m:
            raise BriefMalformed(f"section 'Block manifest', line {number}: not a manifest line: {line}")
        blocks.setdefault(m["id"], m["usage"])
    scratch: List[str] = []
    for number, line in found["Build from Scratch"]:
        if line == NONE_ROW:
            continue
        m = _SCRATCH_LINE.match(line)
        if not m:
            raise BriefMalformed(f"section 'Build from Scratch', line {number}: not a scratch line: {line}")
        scratch.append(m["name"])
    return BriefManifest(blocks=blocks, scratch=scratch)


# ---- facts: code produces them, the LLM judges ------------------------------------


class PlanFacts(BaseModel):
    capabilities_unmapped: List[str]
    mapping_unknown_capability: List[str]
    duplicate_work_items: List[str]
    blocks_unknown: List[str]
    blocks_unplanned: List[str]
    usage_differs: List[Dict[str, str]]
    files_without_capability: List[str]
    routes_without_capability: List[str]
    paths_inside_block_folder: List[str]
    capability_count: int
    max_capabilities: int
    unassigned_requirements: List[str]
    # The plan gate over the one kernel (level_checks): each file or route item
    # a level check that applies needs and this plan provides nothing for, and
    # each readiness entry that points at nothing the plan holds.
    readiness_gap: List[str] = Field(default_factory=list)
    # How large the plan is beside its level's aim, and the Writer's reason when it is over.
    size: Optional[PlanSize] = None
    # States nobody can reach, ways round with no end and blocks that are never lifted
    # (``work_plan.record_facts``). They return no plan: a product may be meant so.
    record_facts: List[str] = Field(default_factory=list)
    # The routes that write to each record, and which no rule of it names as a door
    # (``work_plan.record_writes``): what the plan left out can only be judged when it is seen.
    record_writes: List[str] = Field(default_factory=list)


def _inside_vendor(path: str) -> bool:
    parts, base = PurePosixPath(path).parts, PurePosixPath(VENDOR_RELPATH).parts
    return parts[: len(base)] == base and len(parts) > len(base) + 1


def plan_facts(plan: WorkPlan, manifest: BriefManifest, order: ArchitectOrder) -> PlanFacts:
    """Facts only, no verdict."""
    wanted = [cap.id for cap in order.capabilities]
    mapped = [m.id for m in plan.mapping]
    known = set(manifest.blocks) | set(manifest.scratch)
    # What the Writer's teaching calls a block: a manifest block it may use (usage
    # not none) and a Build from Scratch line named by a block id. A line named by
    # a capability is product code mapped under it, with no block decision.
    owed = {b for b, usage in manifest.blocks.items() if usage != "none"} | (set(manifest.scratch) - set(wanted))
    planned = [b.name for b in plan.blocks]
    planned_usage = {b.name: b.usage for b in plan.blocks if b.kind == "block"}
    adapters = [b.adapter for b in plan.blocks if b.adapter]
    return PlanFacts(
        capabilities_unmapped=[c for c in wanted if c not in mapped],
        mapping_unknown_capability=sorted(set(mapped) - set(wanted)),
        duplicate_work_items=sorted({m for m in mapped if mapped.count(m) > 1}),
        blocks_unknown=sorted(set(planned) - known),
        blocks_unplanned=sorted(owed - set(planned)),
        usage_differs=[
            {"block": name, "suggested": suggested, "planned": planned_usage[name]}
            for name, suggested in manifest.blocks.items()
            if name in planned_usage and planned_usage[name] != suggested
        ],
        files_without_capability=[f.path for f in plan.files if not f.capabilities],
        routes_without_capability=[r.key for r in plan.routes if not r.capabilities],
        paths_inside_block_folder=sorted({p for p in [f.path for f in plan.files] + adapters if _inside_vendor(p)}),
        capability_count=len(order.capabilities),
        max_capabilities=levels.max_capabilities(order.level),
        unassigned_requirements=list(order.unassigned_requirements),
    )


def _json_plan(base: Path, reviewed: WorkPlan) -> work_plan.WorkPlan:
    """The JSON plan step 4 wrote beside the reviewed file. A JSON plan that is absent, cannot be read, is not a plan, or does not
    name the same files and routes as the reviewed file is a plan that cannot
    be read: ``PlanMalformed``, the same as an unreadable WORK_PLAN.md."""
    name = PLAN_JSON_RELPATH
    try:
        plan = work_plan.parse_plan((base / PLAN_JSON_RELPATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as err:
        raise PlanMalformed(f"{name} cannot be read ({type(err).__name__}): step 4 writes it beside WORK_PLAN.md") from err
    except work_plan.PlanError as err:
        raise PlanMalformed(f"{name} is not a plan: {err}") from err
    if {f.path for f in plan.files} != {f.path for f in reviewed.files} or (
        {r.key() for r in plan.routes} != {r.key for r in reviewed.routes}
    ):
        raise PlanMalformed(f"{name} and WORK_PLAN.md do not name the same files and routes: write both from one plan")
    return plan


def _readiness_review(base: Path, order: ArchitectOrder, plan: work_plan.WorkPlan) -> List[str]:
    """The plan gate over the one kernel: for the build level, the level checks
    the plan's own facts bring in (this level and every level below). Returns
    the gap: each file or route item those checks need that the plan's readiness
    map gives nothing for, and each readiness entry that points at a file or
    route the plan does not hold."""
    # Documents and a stated size bring in only checks that need no item of
    # the plan, so the gap is the same whatever the intake says.
    intake = level_checks.ProductIntake(has_documents=False, stated_size=None)
    needed = level_checks.plan_items(order.level, level_checks.facts_of(plan, intake, pulled_blocks(base)))
    gap = [f"{item} ({declared.kind}: {declared.what})" for item, declared in needed if item not in plan.readiness]
    return gap + list(work_plan.readiness_faults(plan))


def hard_facts(facts: PlanFacts) -> List[str]:
    """The facts a ``pass`` may not contradict, each as a sentence for the LLM."""
    out = []
    if facts.capabilities_unmapped:
        out.append("capabilities with no Capability mapping line: " + ", ".join(facts.capabilities_unmapped))
    if facts.mapping_unknown_capability:
        out.append("mapping lines naming a capability the order lacks: " + ", ".join(facts.mapping_unknown_capability))
    if facts.duplicate_work_items:
        out.append("capabilities mapped more than once: " + ", ".join(facts.duplicate_work_items))
    if facts.blocks_unknown:
        out.append("blocks in the plan that the brief neither manifests nor lists to build: " + ", ".join(facts.blocks_unknown))
    if facts.capability_count > facts.max_capabilities:
        out.append(f"{facts.capability_count} capabilities against the level's limit of {facts.max_capabilities}")
    if facts.paths_inside_block_folder:
        out.append(
            "File manifest or adapter paths inside a fetched block's folder (a block's source is never edited): "
            + ", ".join(facts.paths_inside_block_folder)
        )
    if facts.readiness_gap:
        out.append(
            "level checks that apply to this plan need a file or a route the plan does not provide "
            "(plan it and map the item to it in readiness): " + "; ".join(facts.readiness_gap)
        )
    return out


# ---- the verdict ------------------------------------------------------------------

Decision = Literal["feedback", "pass", "fail", "off_track"]
ROUND_DECISIONS = {
    1: ("feedback", "off_track"),
    2: ("pass", "feedback", "off_track"),
    3: ("pass", "fail", "off_track"),
    # Only after a plan he passed in round 3 went back for its own faults (``ask_faults``).
    4: ("pass", "fail", "off_track"),
}
MALFORMED_DECISIONS = ("fail", "off_track")


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check: Literal["level", "blocks", "user_ask", "writer_rules"]
    section: Literal["File manifest", "Route map", "Capability mapping", "Block execution", "Records and their states"]
    says: str = Field(min_length=1)


class AgreedException(BaseModel):
    """Where the plan rightly does otherwise than a line of the level: the line, what the
    plan does instead, and the words of the user or of the order it rests on."""

    model_config = ConfigDict(extra="forbid")

    level_line: str = Field(min_length=1)
    instead: str = Field(min_length=1)
    words: str = Field(min_length=1)


class FallenException(AgreedException):
    """An exception whose quotes were not found, also after it was returned once: the
    level's line stands, and that the plan does otherwise is a fault of the plan."""

    why: str


class ReviewVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Decision
    findings: List[Finding] = Field(default_factory=list)
    exceptions: List[AgreedException] = Field(default_factory=list)
    feedback_to_writer: Optional[str] = None
    restart_suggestion: Optional[str] = None
    advice_on_coder: Optional[str] = None


def _filled(text: Optional[str]) -> bool:
    return isinstance(text, str) and bool(text.strip())


def _flat(text: str) -> str:
    """The words alone: line breaks, double spaces and the ticks around a name are layout."""
    return " ".join(text.replace("`", "").split())


def is_quoted(words: str, lines: Iterable[str]) -> bool:
    """The words stand in one of the lines, in that order."""
    return any(_flat(words) in _flat(line) for line in lines)


def quotable(order: ArchitectOrder) -> Dict[str, List[str]]:
    """What an exception may rest on, each kind under its own true name. The description of
    a capability is none of it: the Architect wrote it, and would be quoting himself."""
    said = [line for cap in order.capabilities for line in cap.requirements] + list(order.unassigned_requirements)
    rules = [line for record in order.records for rule in RECORD_RULES for line in getattr(record, rule)]
    return {
        "The user's lines": list(dict.fromkeys(said)),
        "The rules of the records": list(dict.fromkeys(rules)),
        "The words of the user's documents": [part.words for part in order.document_parts],
    }


QUOTABLE_HEADER = 'WHAT MAY BE QUOTED in the "words" of an exception, one line for each exception:'


def _quotable_lines(order: ArchitectOrder) -> List[str]:
    out = [QUOTABLE_HEADER]
    for name, lines in quotable(order).items():
        out += [f"{name}:", *([f'- "{line}"' for line in lines] or ["- (none)"])]
    return out


def _faults_of(entry: AgreedException, order: ArchitectOrder) -> List[str]:
    """What is wrong with the quotes of one agreed exception. Code finds the words where
    they are said to stand; whether they carry the exception is the Architect's to judge."""
    faults = []
    if not is_quoted(entry.level_line, (line for line in level_kernel_lines(order.level) if line != KERNEL_RULE)):
        faults.append("level_line is not the exact words of a line of WHAT THE PRODUCT MUST MEET")
    if not is_quoted(entry.words, (line for lines in quotable(order).values() for line in lines)):
        faults.append(
            "words are not the exact words of one line of what may be quoted; with no such words there is no "
            "exception, and the level's line stands whole"
        )
    return faults


def _exception_faults(exceptions: List[AgreedException], order: ArchitectOrder) -> List[str]:
    return [f"exception {number}: {fault}" for number, entry in enumerate(exceptions, 1) for fault in _faults_of(entry, order)]


def validate_verdict(
    raw: Any, round_no: int, facts: Optional[PlanFacts]
) -> ReviewVerdict:
    """Check the reply's shape; raise ``VerdictError`` with the reason for the LLM.
    The quotes of its exceptions are looked for by ``ask_reviewer``: a wrong one costs
    the exception, never the verdict.

    ``facts`` is None when the plan could not be read (the decision is then
    ``fail`` or ``off_track`` only). The decision itself is never changed here."""
    try:
        body = extract_json(raw) if isinstance(raw, str) else raw
    except NoJsonObject as exc:
        raise VerdictError(f"your reply holds no JSON verdict: {exc}") from exc
    try:
        verdict = ReviewVerdict.model_validate(body)
    except ValidationError as exc:
        where = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'verdict'}: {e['msg']}" for e in exc.errors())
        raise VerdictError(f"your verdict does not match the verdict shape: {where}") from exc
    allowed = ROUND_DECISIONS[round_no] if facts is not None else MALFORMED_DECISIONS
    if verdict.decision not in allowed:
        raise VerdictError(
            f"'{verdict.decision}' is not allowed in round {round_no}; the allowed decisions are: " + ", ".join(allowed)
        )
    if verdict.decision == "feedback" and not _filled(verdict.feedback_to_writer):
        raise VerdictError("'feedback' needs feedback_to_writer (it may say no change is needed)")
    if verdict.decision in ("fail", "off_track") and not _filled(verdict.restart_suggestion):
        raise VerdictError(f"'{verdict.decision}' needs restart_suggestion: what you advise the user to do next")
    if verdict.decision == "pass" and facts is not None and hard_facts(facts):
        raise VerdictError(
            "you passed a plan that contradicts these facts, counted by code: "
            + "; ".join(hard_facts(facts))
            + ". Decide again."
        )
    return verdict


# ---- the reviewer's prompt and the call --------------------------------------------

_TEACHING = """You are the Architect of a software Factory. The Writer has planned a build \
(WORK_PLAN.md) and no code may be written until you approve the plan. You review it on four checks:
1. level adherence: nothing from outside the build level (see the level's specs and its not-at-this-level list);
2. block usage: whole, partial or none per block. "Partial" means the Writer takes what this product \
needs from the block and changes it to suit, in the product's own files, or calls a part of it; the copy in the block's \
own folder stays as the Store gave it. Ask that the plan says what it takes or calls and what it changes. Where the plan \
starts from nothing on what a pulled block does, say which block does it and ask the Writer to build on it or to say \
what it cannot do; that alone fails no plan;
3. whether the plan solves what the user asked, in the user's own words (a plan for a monkey sanctuary is not \
a plan for a bakery). The rules of each record and the parts of the user's documents stand in the brief below, and they are the \
user's ask as much as the lines are. For each part ask where the plan holds it, whether that is how its kind is built, and \
which route or page uses it; a part that is kept and used by nothing is a finding. Then for each rule line ask which route of the plan refuses it when it is broken, and \
what the plan asks for before it can tell whether the rule applies. A rule with no such place is a finding;
4. the Writer's own rule: no placeholder, stub or "later" (every planned file does its job for real), and the plan \
has the files the level's Environment readiness list needs. The counted facts include, for the level checks that \
apply to this plan, each file or route they need that the plan does not provide (``readiness_gap``); a plan with a \
gap cannot pass. Under this check you also walk the plan against WHAT THE PRODUCT MUST MEET, given below: the Writer \
was told those lines and nobody but you sees whether the plan has a place for them. For each line that applies to this \
product ask where the plan keeps it: on which route, and by what the store itself refuses. Then live the product in \
your head as its people will: a button pressed twice at once, a side that goes silent, a file or a value changed after \
it was approved, a stranger who signs up, one person in two roles, an outside service that is gone. What the plan has no \
answer to is a finding, and your feedback says what to plan. The plan lists each record's states. Code has checked that \
each one that is no end has a move out and that what blocks another record names what lifts it, or says that it is meant \
never to end and why. The counted facts name each state nobody can reach, each way round with no end and each block that is \
never lifted (``record_facts``); any of them may be right; you judge whether each answer is a real one: whether a route that \
is said to lift a block really does, whether what never ends should, and whether a state or a block is missing from the list. \
Beside the states stands what each record does the second time: when there is another like it, when two act at the same moment, \
when what was refused is raised again, when a value is corrected after it was used, and what must never happen. Code has checked \
that each has an answer. You judge whether it is one: whether a route and the store really keep it so, whether a field that can be \
corrected is missing, whether something that rests on it is missing (an approval, a judgment, a total, a file, a button), and \
whether "does not apply" is true. A rule about time goes by one timestamp: where the user's own words give two for one rule, \
settle which it is in your feedback, before you approve the plan. \
Each rule names its doors, the routes and page actions by which it could be broken. The counted facts give for each record the \
routes that write to it and those that no rule names (``record_writes``); many of those are right. Take each rule and ask of each \
such route whether the rule could be broken there; where it could, the door is missing, and that is a finding. \
Never advise the Writer to drop what keeps a line (a \
setting, a check, a record) because nothing uses it yet: say how to use it. Sometimes one of the lines given below under WHAT MAY \
BE QUOTED rules out what a line of the level asks, and the plan is right to do otherwise. That is an agreed exception, \
and it goes in "exceptions": in level_line the words of the level's line, in instead what the plan does, and in words the one line \
it rests on. Copy both quotes exactly, each from one line; what rests on two lines is two exceptions. The description of a \
capability is what you wrote in the order, and no exception rests on it. What you say of it in a finding or to the Writer alone is not kept: the list the \
product is graded on is written afterwards from the level's lines and your exceptions. With no such words there is no exception, \
and a plan that departs from the line is a finding. In the last round a line that still has no good place is a finding, and \
alone no reason to fail a plan that does what the user asked.
The tests are written by code from this plan. Each starts on an empty product and calls, as one person, only what the \
route's line names after "Its test calls only this before it", then the route itself with its sample. So take the \
routes one by one and ask whether the product this plan describes would accept that call at that moment: does that \
person hold the role by then, is what the call works on there and in the state it needs? Where it would not, say which \
route has to come first (needs_first), or that the route refuses that person (refuses_sample_person). A role that \
is given only once a message has reached the person is one that person never holds in a test. That is no reason to let \
the first administrator in without a proof: ask for one a test can send, such as a one-time setup code that a deploy \
setting holds and the route's sample carries. A plan where knowing a name or an address is enough is a finding. A fact left wrong here \
cannot be put right while building: the product would be right and its test would fail.
Facts counted by code are given below; you judge what they mean. Under size stands how large the plan is beside the aim \
of its level; a plan over it is told so by code and is not held for it, so ask for what is missing, each thing once and in one place. A fact the plan contradicts (an unmapped \
capability, an unknown block, a count over the level's limit, a manifest path inside a fetched block's folder, a \
readiness gap) is a hard fact: your feedback from round 1 must name every hard fact and tell the Writer to fix it. \
You have no tools. The coder's behaviour is given \
as text, read-only, so you can advise.
Reply with ONLY a JSON object:
{"decision": "<one of the allowed decisions>",
 "findings": [{"check": "level | blocks | user_ask | writer_rules", "section": "File manifest | Route map | Capability mapping | Block execution | Records and their states", "says": "..."}],
 "exceptions": [{"level_line": "...", "instead": "...", "words": "..."}],
 "feedback_to_writer": "<what the Writer must change, or say no change is needed>" | null,
 "restart_suggestion": "<for the user: what to do next>" | null,
 "advice_on_coder": "<advice on the coder's behaviour>" | null}
Decisions: "feedback" (rounds 1 and 2: the Writer revises), "pass" (rounds 2 and 3: the plan is approved), "fail" (round 3 \
only: the plan is not good enough, the build is blocked), "off_track" (any round: the plan is not about what the user asked; \
the build is blocked). "fail" and "off_track" need restart_suggestion.
From round 2 on, go through your earlier findings one by one and look in the revised plan itself for the answer to each: the \
Writer saying it is done is not the answer, and a revision may have dropped what was there before. The Writer builds the \
approved plan's files, routes and fields and adds none. So where an open point needs one the plan does not have, round 2 is \
"feedback"; where every open point can be closed inside the files and routes the plan already has, it is "pass". The findings \
and the advice_on_coder of the round that passes the plan are handed to the Writer with it, to close while building: write \
them so that they can be acted on, and leave out what is settled. Only the exceptions of the round that passes the plan are in \
force: give there every one that the plan you pass still needs, those of the rounds before too."""


def coder_trace_text(root: Path) -> str:
    """The step ledger as read-only text for the reviewer, or ``coder_trace: absent``."""
    entries = Ledger(root).read()
    if not entries:
        return "coder_trace: absent"
    return "coder_trace: present\n" + "\n".join(json.dumps(entry, sort_keys=True) for entry in entries)


def tests_lines() -> List[str]:
    """What the Architect is given of the tests wherever he reads a plan: the Writer's own
    lines on them, and the day it is, for a date in a sample is right only on a day."""
    return [
        moments.today_line(),
        "How the tests are made from the plan, in the words the Writer was given. What they do by themselves is not missing in the plan:",
        PLAN_TESTS,
    ]


def review_messages(
    order: ArchitectOrder,
    round_no: int,
    plan_text: str,
    manifest_text: str,
    facts: Optional[PlanFacts],
    coder_trace: str,
    malformed: Optional[str] = None,
    earlier: Optional[ReviewVerdict] = None,
    fell: Sequence[FallenException] = (),
    went_back_for: Sequence[str] = (),
) -> Messages:
    """The Architect's prompt for one round; ``earlier`` is the previous round's
    verdict, shown back so the reviewer can check what the Writer did with it, and
    ``fell`` what fell away from it. ``went_back_for`` are the faults in the plan itself
    that he named after he passed it in that round, and for which it went back."""
    allowed = ROUND_DECISIONS[round_no] if malformed is None else MALFORMED_DECISIONS
    lines = [
        f"Round {round_no} of {max(round_no, MAX_ROUNDS)}. Allowed decisions: " + ", ".join(allowed),
        "",
        f"Build level: {order.level}",
        levels.specs_text(order.level),
        "Not at this level:",
        *[f"- {item}" for item in levels.not_at_this_level(order.level)],
        f"At most {levels.max_capabilities(order.level)} capabilities.",
        "Environment readiness (the plan must have the files these need):",
        *[f"- {item}" for item in levels.environment_for(order.level)],
        "",
        *[line for line in level_kernel_lines(order.level) if line != KERNEL_RULE],
        "",
        "The order's description of each capability. The Architect wrote it; it is not what the user said:",
    ]
    for cap in order.capabilities:
        lines.append(f"{cap.id}: {cap.description}")
        lines.extend(f'  carries the user\'s line: "{req}"' for req in cap.requirements)
    loose = [f'  "{r}"' for r in order.unassigned_requirements] or ["  (none)"]
    lines += ["The user's lines no capability carries:", *loose, "", *_quotable_lines(order)]
    lines += ["", *tests_lines()]
    lines += ["", "WORK_PLAN.md:", plan_text, "", "BUILD_BRIEF manifest:", manifest_text]
    if earlier is not None:
        lines += ["", f"Round {round_no - 1} feedback sent to the Writer: {earlier.feedback_to_writer or '(none)'}"]
        lines += [f"Your round {round_no - 1} findings:"]
        lines += [f"- [{f.check}] {f.section}: {f.says}" for f in earlier.findings] or ["- (none)"]
        lines += [f"Your round {round_no - 1} exceptions:"]
        lines += [f"- {json.dumps(entry.model_dump(), ensure_ascii=False)}" for entry in earlier.exceptions] or ["- (none)"]
        lines += [f"- fell away ({entry.why}): {entry.level_line!r}; the plan does instead: {entry.instead}" for entry in fell]
        if went_back_for:
            lines += [f"You passed the plan in round {round_no - 1} and then named these faults in the plan itself. The Writer was told to put each right:"]
            lines += [f"- {fault}" for fault in went_back_for]
            lines += ["Look for the answer to each in the revised plan itself before you pass it again."]
        lines += ["The WORK_PLAN.md above is the Writer's revision."]
    if malformed is not None:
        lines += ["", "The plan could not be read, so it cannot pass: " + malformed]
    if facts is not None:
        lines += ["", "Facts counted by code:", facts.model_dump_json(indent=2)]
    if round_no == 1 and facts is not None:
        hard = hard_facts(facts)
        if hard:
            lines += [
                "",
                "Hard facts the plan contradicts — your round-1 feedback_to_writer must tell the Writer to fix "
                "every one of them:",
                *[f"- {text}" for text in hard],
            ]
    lines += ["", coder_trace]
    return [{"role": "system", "content": _TEACHING}, {"role": "user", "content": "\n".join(lines)}]


_FAULTS_TEACHING = """You are the Architect of a software Factory. You have just passed this plan. The Writer builds exactly its \
files, routes, fields and states and adds none, so what the plan itself has wrong no care in building puts right, and the user \
finds it in the finished product. Before the plan is approved for good, go through it once more for faults in the plan itself: \
places where it speaks against itself, or against what was ordered.
- Each capability of the order, with every thing its description and the user's lines promise, also what they call optional: is \
there a route for it, with the fields it needs, and is it carried by the route that must carry it?
- Each rule of each record against who the plan lets call the routes the rule is kept on: does the plan let through the role the \
rule lets through, and no other?
- Each route the plan lists against the states of the record it works on: is there a move for it out of the state it is called in?
- Each answer on the second time and each thing that must never happen: is there a route that does it, and one that shows it?
Name only what is wrong as the plan stands, each with the place and with what the plan must add or change: a route, a field, a \
state's move, who may call. What is merely open and can be closed inside the files, routes and fields the plan already has is no \
fault. With none, the list is empty.
Reply with ONLY a JSON object: {"faults": ["<what speaks against what, where, and what the plan must add or change>"]}"""
FAULTS_LEAD = (
    "The Architect passed the plan and then went through it for faults in the plan itself. Put each of these right in the plan, "
    "by adding the route, the field or the state's move it names or by changing who may call; take nothing away that the user asked for:"
)


class _Faults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    faults: List[str] = Field(default_factory=list)


def ask_faults(messages: Messages, reviewer: Reviewer) -> List[str]:
    """The faults in the plan itself that he names of a plan he has just passed: asked once
    with all that the round was given. None when he gives no such list: the plan then stands
    as he passed it. (A plan is passed only by a reviewer, so there is one to ask.)"""
    try:
        raw = reviewer([{"role": "system", "content": _FAULTS_TEACHING}, *messages[1:]])
        reply = _Faults.model_validate(extract_json(raw) if isinstance(raw, str) else raw)
    except CallStopped:
        raise
    except Exception:  # noqa: BLE001 — with no answer the plan stands as he passed it
        return []
    return list(dict.fromkeys(" ".join(said.split()) for said in reply.faults if said.strip()))


class Taken(NamedTuple):
    """A verdict that is taken, with the exceptions that fell away from it."""

    verdict: ReviewVerdict
    fell: List[FallenException]


def _alike(one: AgreedException, other: AgreedException) -> bool:
    """Whether two exceptions share a part: the line, what is done instead or the words, whole or quoted shorter."""
    pairs = [(_flat(getattr(one, part)), _flat(getattr(other, part))) for part in ("level_line", "instead", "words")]
    return any(a in b or b in a for a, b in pairs)


def _left_out(before: Sequence[AgreedException], returned: Sequence[AgreedException], now: Sequence[AgreedException]) -> List[AgreedException]:
    """Those of ``returned`` that he did not give again. The quote he puts right may be the
    level's line itself, so one that is new in ``now`` and shares a part with a returned
    one is that one, put right; each stands for one only. One that never went back and is
    quoted shorter or longer now is that same one, and stands for no other."""
    lines = {_flat(entry.level_line) for entry in now}
    stood = {_flat(entry.level_line) for entry in before}
    kept = stood - {_flat(entry.level_line) for entry in returned}
    new = [
        entry for line, entry in ((_flat(entry.level_line), entry) for entry in now)
        if line not in stood and not any(line in other or other in line for other in kept)
    ]
    out: List[AgreedException] = []
    for entry in returned:
        if _flat(entry.level_line) in lines:
            continue
        again = next((one for one in new if _alike(entry, one)), None)
        if again is None:
            out.append(entry)
        else:
            new = [one for one in new if one is not again]
    return out


def _settled(
    verdict: ReviewVerdict, order: Optional[ArchitectOrder], returned: Sequence[AgreedException],
    before: Sequence[AgreedException] = (),
) -> Taken:
    """The verdict as it was given, without the exceptions whose quotes are not found.
    ``returned``: those of ``before``, his first reply, that went back once; one he then left out
    fell away as well, so that a plan which does otherwise than the level is never passed in silence."""
    if order is None:
        return Taken(verdict, [])
    why = {id(entry): "; ".join(_faults_of(entry, order)) for entry in verdict.exceptions}
    fell = [FallenException(**entry.model_dump(), why=why[id(entry)]) for entry in verdict.exceptions if why[id(entry)]]
    fell += [
        FallenException(**entry.model_dump(), why="it was left out after it was returned: " + "; ".join(_faults_of(entry, order)))
        for entry in _left_out(before, returned, verdict.exceptions)
    ]
    return Taken(verdict.model_copy(update={"exceptions": [entry for entry in verdict.exceptions if not why[id(entry)]]}), fell)


def ask_reviewer(
    messages: Messages,
    round_no: int,
    facts: Optional[PlanFacts],
    reviewer: Optional[Reviewer],
    reply_returns: int,
    order: Optional[ArchitectOrder] = None,
) -> Taken:
    """Call the injected reviewer. A refused reply goes back to it with the
    reason, at most ``reply_returns`` times; then ``ReviewRefused``. A reply that
    could not be read at all is asked for again the same way, and counts as one
    of the returns: the rounds before it stand.

    A verdict whose only fault is a quote of an exception (looked for in ``order``) goes back
    once. After that it is taken, and the exception alone falls away."""
    if reviewer is None:
        raise ReviewerUnavailable("no reviewer is configured; nothing was reviewed")
    last = ""
    held: Optional[ReviewVerdict] = None
    returned: List[AgreedException] = []
    for left in range(reply_returns, -1, -1):
        try:
            raw = reviewer(messages)
        except NoJsonObject as err:
            last = str(err)
            messages = messages + [
                {"role": "user", "content": f"Your reply could not be read: {err}. Send the whole verdict again."}
            ]
            continue
        try:
            verdict = validate_verdict(raw, round_no, facts)
            faults = _exception_faults(verdict.exceptions, order) if order is not None else []
            if not faults or held is not None or left == 0:
                return _settled(verdict, order, returned, held.exceptions if held is not None else ())
            held, returned = verdict, [entry for entry in verdict.exceptions if order is not None and _faults_of(entry, order)]
            last = "; ".join(faults) + ".\n" + "\n".join(_quotable_lines(order) if order is not None else []) + (
                "\nAn exception whose quotes are not found this time falls away, and the rest of your verdict is taken"
            )
        except VerdictError as err:
            last = str(err)
        reply = raw if isinstance(raw, str) else json.dumps(raw, default=str)
        messages = messages + [
            {"role": "assistant", "content": reply},
            {"role": "user", "content": f"Your reply was returned: {last}. Send the whole verdict again."},
        ]
    if held is not None:  # what came after it could not be taken; it could, but for a quote
        return _settled(held, order, [])
    raise ReviewRefused(f"the reviewer's reply failed its checks {reply_returns + 1} times; last reason: {last}")


# ---- the stored review and the gate -------------------------------------------------


class RoundRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    round: int
    plan_sha256: str
    facts: Optional[PlanFacts] = None
    malformed: Optional[str] = None
    verdict: ReviewVerdict
    # What code told the Writer of the plan's size beside the verdict's own feedback.
    size_note: Optional[str] = None
    # The exceptions of this round that fell away because their quotes were not found.
    fell_away: List[FallenException] = Field(default_factory=list)
    # The faults in the plan itself that he named after he passed it in this round (``ask_faults``).
    plan_faults: List[str] = Field(default_factory=list)
    # Why the plan the Writer made of those faults did not stand, where it did not: the plan in force is the one passed in this round.
    revision_fell: Optional[str] = None


class RoundsSoFar(BaseModel):
    """The finished rounds of a review that is not done, and what they were of."""

    model_config = ConfigDict(extra="forbid")

    build_id: str
    order_sha256: str
    brief_sha256: str
    rounds: List[RoundRecord]
    # The plan's files as he passed them, by their paths, while the plan is back with the Writer for its own faults (``_stands``).
    passed_plan: Dict[str, str] = Field(default_factory=dict)


class PlanReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_: str = Field(default=REVIEW_SCHEMA, alias="schema")
    build_id: str = Field(min_length=1)
    level: str = Field(min_length=1)
    decision: Literal["approved", "plan_blocked"]
    blocked_reason: Optional[Literal["round2_fail", "off_track"]] = None
    approved_plan_sha256: Optional[str] = None
    # The JSON plan step 4 wrote beside WORK_PLAN.md: the gate read it and the
    # build reads it, so an approval is of the two together.
    approved_plan_json_sha256: Optional[str] = None
    # The version the one technical audit left (``plan_audit``): it is in force from then on.
    locked_plan_sha256: Optional[str] = None
    locked_plan_json_sha256: Optional[str] = None
    approved_order_sha256: Optional[str] = None
    approved_brief_sha256: Optional[str] = None
    restart_suggestion: Optional[str] = None
    coder_trace: Literal["present", "absent"]
    rounds: List[RoundRecord]

    @property
    def plan_in_force(self) -> Optional[str]:
        """The sha256 of the WORK_PLAN.md that is built and tested."""
        return self.locked_plan_sha256 or self.approved_plan_sha256


def sha256_of(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_review(root: str | Path, review: PlanReview) -> Path:
    path = Path(root) / REVIEW_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(review.model_dump_json(indent=2, by_alias=True) + "\n", encoding="utf-8")
    return path


def load_review(root: str | Path) -> PlanReview:
    """Read ``docs/PLAN_REVIEW.json``; ``PlanNotApproved`` when it is missing or unreadable."""
    path = Path(root) / REVIEW_RELPATH
    if not path.is_file():
        raise PlanNotApproved(f"no plan review at {REVIEW_RELPATH}: the plan is not approved")
    try:
        return PlanReview.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise PlanNotApproved(f"{REVIEW_RELPATH} is not a {REVIEW_SCHEMA} file: {exc}") from exc


def require_approved(root: str | Path) -> PlanReview:
    """The only approval gate: the Writer cannot code before this returns."""
    review = load_review(root)
    if review.decision != "approved":
        raise PlanNotApproved(f"the plan review is {review.decision} ({review.blocked_reason}): nothing may be coded")
    for relpath, approved in (
        (PLAN_RELPATH, review.plan_in_force),
        (PLAN_JSON_RELPATH, review.locked_plan_json_sha256 or review.approved_plan_json_sha256),
        (ORDER_RELPATH, review.approved_order_sha256),
        (BRIEF_RELPATH, review.approved_brief_sha256),
    ):
        path = Path(root) / relpath
        if approved is None or not path.is_file() or sha256_of(path) != approved:
            raise PlanNotApproved(f"{relpath} is not the one that was approved: review it again")
    return review


# ---- the step-5 loop ------------------------------------------------------------------


def open_points(review: PlanReview) -> List[str]:
    """What the round that approved the plan still found, and its advice to the
    Writer: the plan is the Writer's to build, and these are closed with it."""
    if not review.rounds:
        return []
    last = review.rounds[-1].verdict
    points = [f"[{f.section}] {f.says}" for f in last.findings]
    return points + ([str(last.advice_on_coder)] if _filled(last.advice_on_coder) else [])


def agreed_exceptions(review: PlanReview) -> List[AgreedException]:
    """Where the approved plan rightly does otherwise than a line of the level."""
    return list(review.rounds[-1].verdict.exceptions) if review.decision == "approved" and review.rounds else []


def fallen_exceptions(review: PlanReview) -> List[FallenException]:
    """Where the approved plan does otherwise than a line of the level, and no quote bears it."""
    return list(review.rounds[-1].fell_away) if review.decision == "approved" and review.rounds else []


def fault_lines(review: PlanReview) -> List[str]:
    """The same, as the user reads it on the finished build."""
    named = review.rounds[-1].plan_faults if review.decision == "approved" and review.rounds else []
    return [
        f'A fault in the plan itself, seen when it was approved: the level says "{entry.level_line}"; the plan does instead: '
        f'"{entry.instead}" No words of the user or of a rule of a record were found for it.'
        for entry in fallen_exceptions(review)
    ] + [f"A fault in the plan itself, seen when it was approved and still there after it went back once: {fault}" for fault in named]


def _kept(base: Path, build_id: str) -> Optional[RoundsSoFar]:
    """What this review had kept when it was broken off: of this build, this order and this
    brief, or nothing."""
    try:
        kept = RoundsSoFar.model_validate_json((base / ROUNDS_RELPATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    same = (kept.build_id, kept.order_sha256, kept.brief_sha256) == (build_id, sha256_of(base / ORDER_RELPATH), sha256_of(base / BRIEF_RELPATH))
    return kept if same else None


def _keep_rounds(base: Path, build_id: str, rounds: List[RoundRecord], passed: Optional[Mapping[str, str]] = None) -> None:
    kept = RoundsSoFar(
        build_id=build_id, order_sha256=sha256_of(base / ORDER_RELPATH), brief_sha256=sha256_of(base / BRIEF_RELPATH), rounds=rounds,
        passed_plan=dict(passed or {}),
    )
    own_files.replace_text(base / ROUNDS_RELPATH, kept.model_dump_json(indent=2) + "\n")


def _faults_told(faults: Sequence[str]) -> str:
    """The faults in the plan itself as the Writer gets them."""
    return "\n".join([FAULTS_LEAD, *(f"- {fault}" for fault in faults)])


def _told_the_writer(done: RoundRecord) -> str:
    """The feedback of a round as the Writer gets it: the verdict's own, then the size. Of a
    round that passed the plan and sent it back for its own faults, those."""
    if done.verdict.decision == "pass":
        return _faults_told(done.plan_faults)
    return "\n\n".join([str(done.verdict.feedback_to_writer), *([done.size_note] if done.size_note else [])])


def _blocked(reason: str, verdict: ReviewVerdict) -> Dict[str, Any]:
    return {"decision": "plan_blocked", "blocked_reason": reason, "restart_suggestion": verdict.restart_suggestion}


def _approved(base: Path, done: RoundRecord) -> Dict[str, Any]:
    """The approval of the plan that was reviewed in ``done`` and is on disk."""
    return {
        "decision": "approved",
        "approved_plan_sha256": done.plan_sha256,
        "approved_plan_json_sha256": sha256_of(base / PLAN_JSON_RELPATH),
        "approved_order_sha256": sha256_of(base / ORDER_RELPATH),
        "approved_brief_sha256": sha256_of(base / BRIEF_RELPATH),
    }


def _plan_as_it_stands(base: Path) -> Dict[str, str]:
    """The plan's two files as they are on disk, by their paths, byte for byte."""
    return {relpath: (base / relpath).read_bytes().decode("utf-8") for relpath in (PLAN_RELPATH, PLAN_JSON_RELPATH)}


def _stands(base: Path, rounds: List[RoundRecord], passed: Mapping[str, str], why: str) -> Dict[str, Any]:
    """The plan he passed stands after all: the plan the Writer made of its faults did not. A
    plan that was passed is never lost to the question that was asked of it afterwards. Its
    files are put back as they were passed, the faults he named stay with the approval and are
    told on the finished build (``fault_lines``), and why is kept with the round."""
    for relpath, text in passed.items():
        own_files.replace_text(base / relpath, text)
    rounds[-1].revision_fell = why
    return _approved(base, rounds[-1])


def _revised(base: Path, rounds: List[RoundRecord], writer_revise: Revise, passed: Mapping[str, str]) -> Dict[str, Any]:
    """Give the last round to the Writer; nothing comes of it when he revised the plan. Where the
    round passed the plan and sent it back for its own faults (``passed`` is that plan) and his
    plan of them fails its checks, the passed plan stands and its approval comes back."""
    try:
        writer_revise(_told_the_writer(rounds[-1]))
    except work_plan.PlanRefused as err:
        if not passed:
            raise
        return _stands(base, rounds, passed, f"the Writer's plan of them failed its checks: {err.last}")
    return {}


def review_plan(
    root: str | Path,
    *,
    build_id: str,
    reviewer: Optional[Reviewer],
    writer_revise: Revise,
    reply_returns: int,
    plan_faults: bool = False,
) -> PlanReview:
    """Run step 5 and write ``docs/PLAN_REVIEW.json``.

    With ``plan_faults`` a plan he passes is gone through once more for faults in the plan
    itself (``ask_faults``). The first time he names any, the plan goes back to the Writer with
    them and is reviewed again, in a fourth round where the third passed it. What he still
    names after that is kept with the approval and told on the finished build (``fault_lines``).
    A plan he passed is never lost to that: where the Writer's plan of the faults fails its
    checks, or is failed in the round after, the passed plan stands with its faults told
    (``_stands``). A plan that left the user's ask in that round is blocked as in any round.

    ``feedback`` (rounds 1 and 2) goes to ``writer_revise`` and the revised file
    is reviewed in the next round; ``pass`` (rounds 2 and 3) approves; ``fail``
    (round 3) and ``off_track`` (any round) block; ``round2_fail`` is the stored
    name of a last round's fail. A WORK_PLAN.md that cannot be read counts
    as a round.

    No review is written when the reviewer is missing or refused. The rounds that were
    finished are kept (``ROUNDS_RELPATH``), and the next run goes on after them."""
    base = Path(root)
    (base / REVIEW_RELPATH).unlink(missing_ok=True)
    order = load_order(base)
    brief_text = (base / BRIEF_RELPATH).read_text(encoding="utf-8")
    manifest = read_brief_manifest(brief_text)
    trace = coder_trace_text(base)
    kept = _kept(base, build_id)
    rounds = kept.rounds if kept is not None else []
    passed: Dict[str, str] = dict(kept.passed_plan) if kept is not None else {}  # the plan he passed, while it is back for its own faults
    outcome: Dict[str, Any] = {}
    if rounds and sha256_of(base / PLAN_RELPATH) == rounds[-1].plan_sha256:
        outcome = _revised(base, rounds, writer_revise, passed)  # it was broken off before he had revised it
    went_back = any(done.plan_faults for done in rounds)  # a plan goes back for its own faults once
    round_no = len(rounds)
    while not outcome and round_no < MAX_ROUNDS + (1 if went_back and len(rounds) >= MAX_ROUNDS else 0):
        round_no += 1
        plan_bytes = (base / PLAN_RELPATH).read_bytes()
        plan_text = plan_bytes.decode("utf-8")
        facts: Optional[PlanFacts] = None
        malformed: Optional[str] = None
        fell: List[FallenException] = []
        try:
            reviewed = read_work_plan(plan_text)
            planned = _json_plan(base, reviewed)
            facts = plan_facts(reviewed, manifest, order)
            facts.readiness_gap = _readiness_review(base, order, planned)
            facts.record_facts = work_plan.record_facts(planned)
            facts.record_writes = work_plan.record_writes(planned)
            facts.size = measure(plan_text, reviewed, order.level, len(order.capabilities), planned.size_reason)
        except PlanMalformed as err:
            malformed = str(err)
        if malformed is not None and round_no < MAX_ROUNDS:
            verdict = ReviewVerdict(decision="feedback", feedback_to_writer=malformed)
        else:
            earlier = rounds[-1].verdict if rounds else None
            messages = review_messages(
                order, round_no, plan_text, brief_text, facts, trace, malformed, earlier, rounds[-1].fell_away if rounds else (),
                rounds[-1].plan_faults if rounds else (),
            )
            verdict, fell = ask_reviewer(messages, round_no, facts, reviewer, reply_returns, order)
        rounds.append(
            RoundRecord(
                round=round_no,
                plan_sha256=hashlib.sha256(plan_bytes).hexdigest(),
                facts=facts,
                malformed=malformed,
                verdict=verdict,
                fell_away=fell,
            )
        )
        if verdict.decision == "feedback":
            if round_no == 1 and facts is not None and facts.size is not None and facts.size.over:
                rounds[-1].size_note = over_note(plan_text, reviewed, facts.size)
            _keep_rounds(base, build_id, rounds)
            writer_revise(_told_the_writer(rounds[-1]))
            continue
        if verdict.decision == "pass" and plan_faults:
            rounds[-1].plan_faults = ask_faults(messages, reviewer)  # a verdict was taken, so a reviewer is there
            if rounds[-1].plan_faults and not went_back:
                went_back, passed = True, _plan_as_it_stands(base)
                _keep_rounds(base, build_id, rounds, passed)
                outcome = _revised(base, rounds, writer_revise, passed)
                continue
        if verdict.decision == "pass":
            outcome = _approved(base, rounds[-1])
        elif verdict.decision == "fail" and passed:
            rounds.pop()  # the round that failed the Writer's plan of the faults: the plan he passed stands
            said = " ".join(str(verdict.restart_suggestion or verdict.feedback_to_writer or "no reason was given").split())
            outcome = _stands(base, rounds, passed, f"the plan the Writer made of them was failed in round {round_no}: {said}")
        else:
            outcome = _blocked("off_track" if verdict.decision == "off_track" else "round2_fail", verdict)
        break
    review = PlanReview(
        build_id=build_id,
        level=order.level,
        coder_trace="absent" if trace == "coder_trace: absent" else "present",
        rounds=rounds,
        **outcome,
    )
    write_review(base, review)
    (base / ROUNDS_RELPATH).unlink(missing_ok=True)
    return review

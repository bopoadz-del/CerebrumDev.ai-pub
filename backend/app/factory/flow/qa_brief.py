"""Step 6 of the new flow: the QA brief.

The Architect LLM writes the Grading List, the start settings and the stories
(``qa_story``: a user's work across several routes, as data). Code writes the
Testing List from the approved plan and those stories (``qa_gen``), seals it
beside this brief, and gives the Architect the facts (the approved plan, the order,
the level's not-at-this-level items, the seed, the coverage targets, and which
targets the generated tests already cover) and checks the reply: every target
is covered by a generated test or a Grading item, as it was when the Architect
wrote both lists. A reply that
fails a check goes back to the LLM with the reason, at most ``reply_returns``
times. The Architect is shown what he ruled when he approved the plan, and reads his
list once against it before it is sealed. Code never picks, adds, cuts or fills a grading item; with no LLM
nothing is written.

Output: ``<qa_root>/QA_BRIEF.json`` (``qa_brief.v1``). ``qa_root`` lies outside
the product root, so the Writer cannot read it (the Blind Rule as access
control, ``sealed_root``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

import bcrypt
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.factory.flow import architect_order, collector, factory_stamp, levels, plan_review, qa_gen, qa_story, work_plan
from app.factory.flow.brief_compiler import BLIND_SENTENCE, KERNEL_HEADER
from app.factory.flow.build_selftest import PASSTHROUGH, SET_BY_START
from app.factory.flow.llm import NoJsonObject, extract_json

QA_BRIEF_SCHEMA = "qa_brief.v1"
QA_BRIEF_NAME = "QA_BRIEF.json"
WORK_PLAN_RELPATH = "docs/WORK_PLAN.md"
# The proof an environment item names when the boot receipt (BOOT_RECEIPT.json, ORDERS_ENGINE59
# 11.8) shows it as a fact. The level data says which item that is; no item id is named in code.
# Every other environment item is "present and valid", judged by the Grader, so it is a target.
BOOT_RECEIPT_PROOF = "boot_receipt"

Messages = list[dict[str, str]]
Llm = Callable[[Messages], Any]

log = logging.getLogger(__name__)


# ---- errors ---------------------------------------------------------------


class QaError(ValueError):
    """A QA brief or QA reply that fails a check; the text names the reason."""


class QaRootInsideProduct(QaError):
    pass


class QaInputMissing(QaError):
    pass


class UnknownBuildLevel(QaError):
    pass


class BuildIdMismatch(QaError):
    pass


class CoverageGap(QaError):
    pass


class QaRefused(QaError):
    def __init__(self, attempts: int, last_reason: str) -> None:
        super().__init__(f"the Architect's QA lists were refused {attempts} times; last reason: {last_reason}")
        self.attempts = attempts
        self.last_reason = last_reason


class QaBriefNotFound(QaError):
    pass


class QaUnavailable(RuntimeError):
    """No LLM is configured; nothing is picked in its place."""


# ---- models ---------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Cover(_Strict):
    """What an item covers: one requirement, one unassigned line, one level item, one
    environment item of the level or one part of the user's documents (each by its id)."""

    capability_id: str | None = None
    requirement: int | None = Field(default=None, ge=0)
    unassigned: int | None = Field(default=None, ge=0)
    level_item: int | None = Field(default=None, ge=0)
    environment: str | None = Field(default=None, min_length=1)
    document_part: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _one_form(self) -> "Cover":
        forms = [
            self.capability_id is not None and self.requirement is not None,
            self.unassigned is not None,
            self.level_item is not None,
            self.environment is not None,
            self.document_part is not None,
        ]
        stray = (self.capability_id is None) != (self.requirement is None)
        if stray or sum(forms) != 1:
            raise ValueError(
                "a cover is exactly one of {capability_id, requirement}, {unassigned}, {level_item},"
                " {environment} or {document_part}"
            )
        return self


class Target(_Strict):
    """One thing the QA brief must cover, as a fact with a stable key."""

    key: str
    text: str


# The Architect no longer writes a Testing List, so the probe-DSL models
# (TestingItem, HttpProbe, CommandProbe, Carry, Upload, Expect, JsonPathEquals)
# are gone with the probe path. Code generates the Testing List as a pytest
# module from the approved plan (``qa_gen``); step 8's Tester (``qa_tester``)
# runs it in-process.


class GradingItem(_Strict):
    id: str = Field(min_length=1)
    covers: list[Cover] = Field(min_length=1)
    criterion: str = Field(min_length=1)
    evidence: str = Field(min_length=1)


_SETTING_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Variables of the Tester's own start (``build_selftest.minimal_env``): what a
#: process needs to run at all. A start setting may not take one of their names.
STARTS_OWN_VARIABLES = frozenset(name.upper() for name in (*PASSTHROUGH, *SET_BY_START))


def _bcrypt(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


#: The methods by which the Tester computes a start setting's value from a plain
#: value the Architect states, for a value no seat can work out by hand (a salted
#: hash the product verifies the plain value against). Each runs in the Factory's
#: own image; ``bcrypt`` is how the Store's sign-in blocks verify a password.
COMPUTED_SETTING_METHODS: dict[str, Callable[[str], str]] = {"bcrypt": _bcrypt}


class StartSetting(_Strict):
    """One deploy setting the product is started with for the probes: a name
    the approved plan gives and either the value the Architect's probes stand on
    (``value``) or a plain value and the method the Tester computes the value
    from (``from_value``, ``method``)."""

    name: str = Field(min_length=1)
    value: str | None = None
    from_value: str | None = None
    method: str | None = None

    @model_validator(mode="after")
    def _a_variable_name_that_is_not_the_starts_own(self) -> "StartSetting":
        if not _SETTING_NAME.fullmatch(self.name):
            raise ValueError(f"setting name {self.name!r} is not an environment variable name")
        if self.name.upper() in STARTS_OWN_VARIABLES:
            raise ValueError(f"setting {self.name!r} is a variable of the Tester's own start; it cannot be set")
        return self

    @model_validator(mode="after")
    def _a_value_or_a_method_to_compute_it(self) -> "StartSetting":
        computed = (self.from_value, self.method) != (None, None)
        if self.value is None and not computed:
            raise ValueError(f"setting {self.name!r} gives no value: give a value, or a from_value and a method")
        if self.value is not None and computed:
            raise ValueError(f"setting {self.name!r} gives a value and a from_value or method: give one form")
        if computed and (self.from_value is None or self.method is None):
            raise ValueError(f"setting {self.name!r}: a computed value needs both a from_value and a method")
        if computed and self.method not in COMPUTED_SETTING_METHODS:
            raise ValueError(
                f"setting {self.name!r}: method {self.method!r} is not one the Tester computes"
                f" ({', '.join(sorted(COMPUTED_SETTING_METHODS))})"
            )
        return self

    def start_value(self) -> str:
        """The value the product is started with: the stated one, or the one the
        method computes from the plain value (a salted method gives a new value
        on each call; the product verifies the plain value against it)."""
        if self.value is not None:
            return self.value
        return COMPUTED_SETTING_METHODS[self.method](self.from_value)


#: Why no story can try an answer, in one word: it does not apply to this product; no route of the plan can
#: show it; the plan speaks against itself there; or there was no room for its story.
NOT_TRIED_KINDS = ("does_not_apply", "no_route", "plan_contradicts", "no_room")


class NotTried(_Strict):
    """An answer of the plan on the second time that no story tries, and why. ``kind``: the reason in
    one word (``NOT_TRIED_KINDS``); None only in a brief sealed before it was asked for."""

    answer: str = Field(min_length=1)
    why: str = Field(min_length=1)
    kind: Literal["does_not_apply", "no_route", "plan_contradicts", "no_room"] | None = None

    @field_validator("answer")
    @classmethod
    def _as_it_is_named(cls, value: str) -> str:
        return qa_story.named(value)


class QaReply(_Strict):
    """``qa_reply.v1``: what the Architect LLM writes — the Grading List, the
    start settings and the stories. The Testing List is written by code
    (``qa_gen``) from the approved plan and the stories, not by the LLM. The
    header is added by code."""

    grading: list[GradingItem] = Field(min_length=1)
    settings: list[StartSetting] = Field(default_factory=list)
    stories: list[qa_story.Story] = Field(default_factory=list)
    not_tried: list[NotTried] = Field(default_factory=list)
    #: The ids of the plan's answers and rules that guard people, money or somebody else's data. None: he did not say.
    safety: list[str] | None = None
    #: His answer on each fixed test (``qa_gen.FIXED``): the route and field it is run on, or why the product has nothing for it.
    fixed: list[qa_gen.FixedUse] = Field(default_factory=list)

    @field_validator("safety")
    @classmethod
    def _ids_as_named(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else [qa_story.named_id(one) for one in value]

    @model_validator(mode="after")
    def _each_setting_once(self) -> "QaReply":
        seen: set[str] = set()
        for setting in self.settings:
            if setting.name in seen:
                raise ValueError(f"setting {setting.name!r} is given twice")
            seen.add(setting.name)
        return self

    @model_validator(mode="after")
    def _unique_ids(self) -> "QaReply":
        seen: set[str] = set()
        for item in self.grading:
            if item.id in seen:
                raise ValueError(f"item id {item.id!r} is used twice")
            seen.add(item.id)
        return self


class Correction(_Strict):
    """An item a product built exactly to the approved plan would have failed, put right."""

    item_id: str = Field(min_length=1)
    plan_says: str = Field(min_length=1)
    criterion: str = Field(min_length=1)
    evidence: str = Field(min_length=1)


class PlanReading(_Strict):
    """The Architect's one reading of his list against the approved plan, before it is sealed."""

    corrections: list[Correction] = Field(default_factory=list)


class FallenCorrection(_Strict):
    """A correction that was not taken; its item stands as it was written."""

    item_id: str
    why: str


class QaBrief(QaReply):
    schema_: Literal["qa_brief.v1"] = Field(alias="schema")
    build_id: str = Field(min_length=1)
    level: str = Field(min_length=1)
    seed: str = Field(min_length=1)
    approved_plan_sha256: str = Field(min_length=1)
    #: The sha256 of the code-generated Testing List (``qa_gen`` module +
    #: manifest), sealed beside this brief. It is folded into ``fingerprint``.
    testing_sha256: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    #: What the reading of the list against the plan put right; None: the list was not read against it.
    plan_reading: PlanReading | None = None
    #: The corrections of that reading that fell away, each with the reason.
    plan_reading_fell: list[FallenCorrection] = Field(default_factory=list)
    #: The doors the plan names for its rules that no story tries (``qa_story.untried_doors``). A report; it holds nothing.
    doors_untried: list[str] = Field(default_factory=list)
    #: The plan's answers on the second time that no story tries, each with the Architect's reason. A report too.
    answers_untried: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# ---- facts ----------------------------------------------------------------


def sealed_root(product_root: str | Path, qa_root: str | Path) -> Path:
    """The Blind Rule as access control: ``qa_root`` may not be the product root or inside it."""
    product = Path(product_root).resolve()
    qa = Path(qa_root).resolve()
    if qa == product or product in qa.parents:
        raise QaRootInsideProduct(f"qa_root {qa} lies inside the product root {product}")
    return qa


def qa_seed(build_id: str, approved_plan_sha256: str) -> str:
    """``sha256(build_id + approved_plan_sha256)``: different every build, reproducible."""
    if not build_id or not approved_plan_sha256:
        raise QaInputMissing("the seed needs a build_id and the approved plan's sha256")
    return hashlib.sha256((build_id + approved_plan_sha256).encode("utf-8")).hexdigest()


def requirement_key(capability_id: str, index: int) -> str:
    return f"requirement:{capability_id}:{index}"


def unassigned_key(index: int) -> str:
    return f"unassigned:{index}"


def level_item_key(index: int) -> str:
    return f"level_item:{index}"


def environment_key(environment_id: str) -> str:
    return f"environment:{environment_id}"


def document_part_key(part_id: str) -> str:
    return f"document_part:{part_id}"


def cover_key(cover: Cover) -> str:
    if cover.document_part is not None:
        return document_part_key(cover.document_part)
    if cover.environment is not None:
        return environment_key(cover.environment)
    if cover.unassigned is not None:
        return unassigned_key(cover.unassigned)
    if cover.level_item is not None:
        return level_item_key(cover.level_item)
    return requirement_key(str(cover.capability_id), int(cover.requirement or 0))


def coverage_targets(order: architect_order.ArchitectOrder, level_id: str) -> list[Target]:
    """Every user requirement, every not-at-this-level item, every environment item of
    the level that the boot receipt does not prove and every part of the user's documents,
    each with its key and its own text.
    A capability that quotes no line of the user's (one the Architect added) is one
    target, its description: with none, no item could name the feature it judges."""
    if level_id not in levels.level_ids():
        raise UnknownBuildLevel(f"unknown build level {level_id!r}")
    targets: list[Target] = []
    for cap in order.capabilities:
        for index, text in enumerate(cap.requirements or [cap.description]):
            targets.append(Target(key=requirement_key(cap.id, index), text=text))
    for index, text in enumerate(order.unassigned_requirements):
        targets.append(Target(key=unassigned_key(index), text=text))
    for index, text in enumerate(levels.not_at_this_level(level_id)):
        targets.append(Target(key=level_item_key(index), text=text))
    for item in levels.environment_items(level_id):
        if item.get("proof") != BOOT_RECEIPT_PROOF:
            targets.append(Target(key=environment_key(item["id"]), text=item["text"]))
    for part in order.document_parts:
        targets.append(Target(
            key=document_part_key(part.id),
            text=(
                f"The {part.kind} {part.id!r} of the user's file {part.document} is in the product as they wrote it, and "
                f"{part.capability_id} uses it: {part.use}\nTheir words:\n{part.words}"
            ),
        ))
    return targets


def uncovered(reply: QaReply, targets: list[Target], covered_by_tests: frozenset[str] = frozenset()) -> list[Target]:
    """The targets that neither a Grading item's ``covers`` nor the generated
    tests (``covered_by_tests``) name: the rule the two lists always had, a
    target is covered by an item of either list."""
    named = {cover_key(c) for item in reply.grading for c in item.covers} | set(covered_by_tests)
    return [t for t in targets if t.key not in named]


def fingerprint(
    grading: list[GradingItem],
    settings: list[StartSetting] | tuple = (),
    testing_sha256: str = "",
) -> str:
    """sha256 of the canonical JSON of the Grading List (ids left out), the
    start settings when the brief has any, and the sha256 of the code-generated
    Testing List. The seal therefore covers the grading list, the settings and
    the generated tests together."""
    return _seal(
        [item.model_dump(mode="json") for item in grading],
        [setting.model_dump(mode="json") for setting in settings],
        testing_sha256,
    )


def _seal(grading: list[dict[str, Any]], settings: list[dict[str, Any]], testing_sha256: str) -> str:
    """``fingerprint`` of the lists as plain JSON. A brief that is loaded is checked by its own
    JSON: today's model writes every field it has, so a field it got after the brief
    was sealed would change the seal of a file nobody touched."""
    body: dict[str, Any] = {"grading": [{key: value for key, value in item.items() if key != "id"} for item in grading]}
    if settings:
        body["settings"] = [{key: value for key, value in setting.items() if value is not None} for setting in settings]
    if testing_sha256:
        body["testing_sha256"] = testing_sha256
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---- the prompt and the reply check ----------------------------------------

_TEACHING = """You are the Architect. The plan is approved. Write the Grading List, the stories and the start settings.

The Testing List is NOT yours to write: code generates it from the approved plan. Its tests run the built
product: each route is called with the sample request the plan gives for it, after the routes the plan says come
first and the sign-in, and is checked for its reply fields, for reading back what it stored, for refusing a
missing required field and a value outside a fixed set, and for refusing a request with no sign-in. The tests
sign in one person; a route the plan marks "Refuses the sample person" is tested for that refusal only, so that
it works for the people who may call it is yours to put on the Grading List. Each target below that those tests
already cover is marked. Do not write a test of one route: the stories below are for what those cannot show.

- Grading List: what a test cannot show (screens and pages, roles, a level breach, and that every manifest file
  does real work with no stubs or placeholders). Each item has a "criterion" and the "evidence" the Grader looks
  at.
- Every item carries "covers": the targets it covers, written as {"capability_id", "requirement"},
  {"unassigned"}, {"level_item"} with the index shown on the target's line, or {"environment"} with the id shown
  on the target's line (an environment item is judged from the product's files: a Grading item), or
  {"document_part"} with the id shown on the target's line.
- What the Grader is given: the product's own files, the lines of the level, your Grading List, and the words of each
  document_part target beside its item. He does not run the product, and he never sees the WORK_PLAN, the user's
  documents, your review or this message. So a criterion and its evidence name only what he can find in the product's
  files. Where what is right stands in the plan or in a document, write what it says into the criterion, in its own
  words and figures: "does what the plan says" and "follows the documents" are items he can never call met.
  In place of "every loan rule matches the WORK_PLAN": "a member with three open loans is refused a fourth", with the
  file that refuses it.
- How he judges: a rule the server keeps is kept, whatever the page still offers. A button or a form shown to somebody
  whom the server then refuses breaks nothing, so no item asks that it be hidden from them or left out.
- A document_part target is a part of the user's documents, with its words. Each has a Grading item of its own that
  asks two things: the product holds what those words say, with nothing changed or left out, and the product uses it
  where the target says. A part that lies in a file nothing reads is not used. Name in "evidence" the files the
  WORK_PLAN gives for that part and the place that uses it. The Grader is shown the words beside your item. A figure
  a formula or a worked chain leads to is also a good story.
- MANDATORY: every target listed below that the generated tests do not already cover is covered by at least one
  Grading item. A target the generated tests cover is graded too where a test cannot show the whole of it.
- An unassigned line that asks for nothing to build (a go-ahead, or who will try the product) is covered by one
  Grading item that says so.
- A block-unchanged check (a fetched block against the Store's copy) is the Store gate's, not a Grading item.
- A criterion says what the product does, as its requirement asks. Neither the criterion nor the evidence asks
  that a Store block, a package or one way of building be used: a product that does the thing with code of its
  own meets the requirement as much as one that does it with a block.
- A Grading item asks one thing: is the feature there, in real code, and does it work. A build is held only for
  that. The lines under WHAT THE PRODUCT MUST MEET are what the Writer was told; they are not targets, and no
  Grading item asks for one of them. What could be better about a feature that works is not a Grading item.
- Your plan review is shown below: the exceptions you agreed and what you last found. The approved plan is what the
  Writer builds, and no item asks for what it rightly does not do. Where an agreed exception stands, the level's line
  does not hold for what the exception names: write the item with the exception in it. Everything the exception does not
  name stays as the line says.
- Fixed tests. Code holds tests whose body is the same for every product; those this product is asked for stand under
  FIXED TESTS, each with its id. One is run only where you name what it is about, so answer each in "fixed": one entry
  {"id", "route", "field"} for every route of the plan it is about, "route" as "METHOD /path" and "field" the request
  field of that route, whose sample is the value you give the start setting that holds it; or, where the product has
  nothing it is about, one entry {"id", "not_here", "kind"} that says why, in the user's words or the line of the
  plan it follows from, and in one word in "kind": "does_not_apply" (the test is about nothing this product has) or
  "no_route" (the plan has no route for it). That reason is printed on the build's label for the owner to read, and
  so is a test you leave out; what does not apply is told as said by you.
  Never bend a test to a route it is not about.
- Stories. When one does not hold you are asked whose fault it is, and the product's holds the build, so be exact, and
  never expect what the user's words, the level or the plan do not say. Each generated test tries one route, once, as one person. A fault that shows only when work is undone
  and done again, when a total is changed from two sides, or when somebody else tries the step passes them all.
  A story is one user's piece of work from start to finish, and what must be true along the way. Code runs it on the
  built product. Write as many as the user's rules and the lines under WHAT THE PRODUCT MUST MEET need, one for each
  thing that must hold, and at most twelve in one reply: you are asked again for those that guard people, money or
  data and still have no story. Leave out what the level or the product does not have, and draw the rest
  from this product's own rules and from what the plan answers of the second time, below. Give them in the order of the
  harm a fault would do to the people who use the product, the most dangerous first. What stories are for:
  1. The main piece of work, with its figures worked out by you.
  2. A wrong value put right after it is locked. Take the value a person measures, counts or signs off for this one
     piece of work, not a price or a setting it is multiplied by: enter it wrong, take it through every step that
     locks it, then put that same value right the way the product allows, and expect the right value in every total
     that counted it.
  3. A limit when room is freed and taken. Fill part of the limit the product's work turns on, undo that work, let
     other work take the room, then bring the undone work itself back, not new work: it must be refused. Use the
     route whose purpose in the plan is to restore, reopen or issue again what was undone; with no such route, leave
     this story out.
  4. The same thing sent twice, where twice would count double. A right product refuses the second or answers it as
     already done, so the second step's "outcome" is "either". What must hold is that it counted once: read next the
     total, or the list, that it would have doubled, and expect it as after the first.
  5. A step only one role may take: refused to another role, then taken by the right one. Where two sides make a
     deal, also the side that proposed new terms: refused when it accepts them itself, then accepted by the other.
  6. One customer asking for another's record. Where a person may belong to several customers, close that person in one
     of them and check what they can still do in the other.
  7. THE PLAN'S ANSWERS ON THE SECOND TIME, listed below under that name, each with its id. The plan says there what the
     product does when there are two alike, when two act at the same moment, when what was refused is raised again, what
     becomes of each thing that rests on a corrected value, which moment a rule about time goes by, and what must never happen. Try what the
     answer says, not only that the call is taken: after a correction read again what rested on the old value, such as
     the approval, the judgment or the total, and expect what the plan says of it. One story may try several answers of
     one piece of work; put their ids in its "tries". Name every other answer in "not_tried" with the reason in
     "why" and in one word in "kind": "does_not_apply" (it does not apply to this product), "no_route" (no route of
     the plan shows it), "plan_contradicts" (the plan speaks against itself there: name the two lines in "why") or
     "no_room" (there was no room for its story). What has no route or no room is tried on the running product
     instead; what does not apply is told to the user as said by you. An answer without a story is told as not
     tried, never as good.
  8. Each door the plan names for a rule ("Kept on"): the call that would break the rule, sent there. Put the id of the
     rule in the story's "tries": a story that only uses that door for something else has not tried the rule.
- "safety" lists the ids of those answers and rules where a fault could hurt somebody, lose or take money, or show one
  person's data to another. Name each such id whether a story tries it or not: what guards people and was not tried is
  told to the user before anything else. With none, the list is empty.
- A story is {"id", "covers", "tries", "steps"}: "covers" as on a Grading item, "tries" the ids of the answers and rules it tries, and the steps in the order they are done.
  A step is {"name", "call", "person", "signs_in", "send", "ids", "outcome", "expect", "days_later", "keeps_sign_in",
  "at_once"}; give "name" and "call", and
  the others only where they are needed.
  - "call" is a route of the plan as "METHOD /path". Code sends the plan's sample request for it, with your "send"
    laid over it: name only the fields that differ. A second record of a kind needs its own values where two may not
    be alike. A date or a datetime is told from the day that step is done: {"day": -8} is eight days before it,
    and {"day": -8, "time": "10:30"} that hour in UTC, for a datetime only. "equals" takes the same form.
  - "days_later" is on which day after the start of the story, at 10:00 UTC, a step is done; the steps after it are done
    on that day too until one gives a later one. Use it where a rule waits for time to pass: the step refused before the
    time, and the same step done after it. Each person then signs in again by themselves. Where the plan says how long a
    sign-in lasts, "keeps_sign_in": true does a step with the sign-in from before the wait: it works before that time and
    is refused after it. To check a record later, read it; what is sent again is told from the new day.
  - "at_once" sends the same call that many times, 2 to 8, at the same moment, by the same person with one sign-in: a
    button pressed twice, or two people on one record. Its "outcome" is "either", for which of the calls is taken and what
    the others are answered is the product's own. In the next step read the list or the total once. Where the plan allows
    one only, expect it as after a single call. Where it allows several, and wherever a total, a balance or a count moves
    with each, expect "per_taken": what the product said it took must all be counted, and none twice. Use it where the
    plan says what happens when two act at the same moment, first of all where money or stock moves.
  - The story starts on an empty product with the plan's sample person made and signed in: do not make or sign in
    that person again. Another person is made by the route that makes users and signed in by a step on the sign-in
    route with "signs_in": a name you give them; later steps say "person": that name. Each step is done by the
    person who does it in real use: where the work has two sides, each is another person, never one for both.
  - An id is taken from the last reply of the route the plan says makes that record. Where a step means another
    record, "ids" says which: {"<the id's name>": {"step": "<an earlier step's name>", "field": "<its reply field>"}}.
    A route the plan says must come first and that no step has called is called once for you, by the sample person;
    write the step yourself when another person does it or when it is done for a second record.
  - "outcome" is "works" (the default), "refused", or "either" where a right product may do both. Say "refused" only
    where the user's words, the level or the plan's purpose of that route says it is refused. Before a step that is
    or may be refused, nothing is called for you but what makes the records it carries: write every other step that
    comes before it. It has no "expect", and no later step takes a value from it.
  - "expect" lists what the reply of a step that works must show, each {"field"} with one of "equals": a value;
    "same_as" or "differs_from": {"step", "field"} of an earlier step; "count": the number of records in a list;
    "per_taken": {"step", "each", "start"}: a number, or how many are in a list, that is "start" and "each" more for every
    call taken of the earlier step sent "at_once". Code counts how many were taken; calls answered with one and the same
    new record count once, and of calls sent to one record by its id each counts. With a part payment of 40 sent four times on a bill of 100, "each" is -40 and "start" 100 for what is left.
    Compare only a field the plan gives that route's reply. Expect a figure only when it follows from the user's
    words, the level and the values the story sends; never the product's own wording, numbering or dates.
- The tests have no AI model and no key for one, and no setting may hold one. Never expect an answer that only a
  model can give; expect what the plan says the product answers when none is connected.
- The product is started for the tests with the deploy settings you list in "settings", each {"name", "value"},
  and with no other. Where the WORK_PLAN says the product reads a setting from the deploy environment that a
  test stands on (what a sign-in checks a person against, who the first administrator is and what proves it, what it signs with, where the product keeps its
  store, the country, the currency or a rate a route works a figure out with), give that setting under the name
  the plan gives it, with the value the tests use: a country and a currency are the ones the user stated, in
  the form the plan gives for that setting. Where WHAT A SETTING MAY HOLD says how long a value must be, in what
  form or between which figures, the value keeps to it: with one that does not, nothing of the product starts. You cannot work out
  a salted hash or any other computed value by hand: where the plan's setting holds one (a password hash a
  sign-in checks the sent password against), give {"name", "from_value": <the plain value>, "method": <how the
  plan says it is made>} in place of "value", and the Tester computes it. The tests send each route's "sample"
  from the plan as it is written, so a setting a sign-in checks a person against is made from the values the
  plan's sign-in sample sends. The data-folder setting is set by the Tester to a fresh folder; do not list it. Leave out a setting no test stands on; when none does, the list is
  empty.
- Reply with one JSON object {"settings": [...], "stories": [...], "not_tried": [{"answer", "why", "kind"}], "safety": [...],
  "fixed": [{"id", "route", "field"} or {"id", "not_here", "kind"}], "grading": [...]} and nothing else. Each item and each story
  has a unique "id"."""


def qa_messages(
    order: architect_order.ArchitectOrder,
    work_plan_text: str,
    level_id: str,
    seed: str,
    targets: list[Target],
    covered_by_tests: frozenset[str] = frozenset(),
    must_meet: list[str] | tuple = (),
    review: plan_review.PlanReview | None = None,
    forms: list[str] | tuple = (),
    answers: Mapping[str, str] | None = None,
    doors: Mapping[str, str] | None = None,
    fixed: Mapping[str, str] | None = None,
) -> Messages:
    """The Architect's prompt. Code writes no grading item; it only states which
    targets the generated tests already cover, so the Architect grades the rest,
    and shows the level requirements the Writer builds to (``must_meet``) and what
    the Architect ruled when he approved the plan (``review``), and the form a start
    setting must have (``forms``), and what the plan answers of the second time (``answers``)
    and which of its rules have more than one way in (``doors``), and the tests that are the
    same for every product and that this one is asked for (``fixed``)."""
    system = "\n\n".join(
        [
            _TEACHING,
            "Golden rules:\n" + "\n".join(f"- {rule}" for rule in levels.golden_rules()),
            f"Build level: {level_id}\n{levels.specs_text(level_id)}",
            *(["\n".join([KERNEL_HEADER, *(f"- {line}" for line in must_meet)])] if must_meet else []),
        ]
    )
    statement = {
        requirement_key(cap.id, index): f"({cap.id}: {cap.description}) "
        for cap in order.capabilities
        for index in range(len(cap.requirements))
    }
    marks = {key: " [the generated tests already cover this]" for key in covered_by_tests}
    target_lines = "\n".join(f"- [{t.key}] {statement.get(t.key, '')}{t.text}{marks.get(t.key, '')}" for t in targets)
    schema = json.dumps(QaReply.model_json_schema(), sort_keys=True)
    user = (
        f"Product: {order.product_name}\n\nSeed: {seed}\n\n"
        f"Targets (cover every one the generated tests do not):\n{target_lines}\n\n"
        + (f"{_ruled(review)}\n\n{_fell_away(review)}" if review is not None else "")
        + ("\n".join([FORMS_HEADER, *(f"- {line}" for line in forms)]) + "\n\n" if forms else "")
        + ("\n".join([ANSWERS_HEADER, *(f"- [{key}] {line}" for key, line in answers.items())]) + "\n\n" if answers else "")
        + ("\n".join([DOORS_HEADER, *(f"- [{key}] {line}" for key, line in doors.items())]) + "\n\n" if doors else "")
        + ("\n".join([FIXED_HEADER, *(f"- [{key}] {line}" for key, line in fixed.items())]) + "\n\n" if fixed else "")
        + f"WORK_PLAN.md:\n{work_plan_text}\n\nReply schema:\n{schema}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


ANSWERS_HEADER = "THE PLAN'S ANSWERS ON THE SECOND TIME:"
DOORS_HEADER = "THE PLAN'S RULES THAT HAVE MORE THAN ONE WAY IN:"
FIXED_HEADER = "FIXED TESTS (answer each one in \"fixed\"):"

#: Over what the message says of the form a start setting must have.
FORMS_HEADER = "WHAT A SETTING MAY HOLD, in the words of the Factory and of the blocks that read it. Every value you give keeps to it:"


def setting_forms(product_root: str | Path, plan: work_plan.WorkPlan) -> list[str]:
    """What is known of the form of the settings: the Factory's own lines on money, and
    what the cards of the plan's blocks say where a card states that it reads a setting."""
    pulled = collector.pulled_blocks(Path(product_root))
    taken = (work_plan.Decision.use_whole, work_plan.Decision.use_part)
    used = [entry.block_id for entry in plan.blocks if entry.block_id in pulled and entry.decision in taken]
    said = [line for bid in used for line in collector.settings_said(bid, pulled[bid].get("block") or {})]
    return list(dict.fromkeys([*factory_stamp.money_lines(Path(product_root)), *said]))


def _ruled(review: plan_review.PlanReview) -> str:
    """What the Architect ruled when he approved the plan, as the seat that writes the lists is shown it."""
    agreed = [
        f'- The level says: "{entry.level_line}" The plan does instead: {entry.instead} It rests on: "{entry.words}"'
        for entry in plan_review.agreed_exceptions(review)
    ] or ["- (none: every line of the level holds whole)"]
    found = [f"- {point}" for point in plan_review.open_points(review)] or ["- (nothing)"]
    return "\n".join([
        "Exceptions you agreed when you approved the plan:", *agreed, "",
        "What you still found then; the Writer has it and closes it while he builds:", *found,
    ])


def _fell_away(review: plan_review.PlanReview) -> str:
    """The exceptions no quote was found for. The plan is approved as it is and the Writer
    builds it, so its own words still decide an item; the user is told of it on the finished build."""
    fell = plan_review.fallen_exceptions(review)
    if not fell:
        return ""
    return "\n".join([
        "Exceptions that fell away, because the words they rest on were not found. The level's line stands and is told to the "
        "user as a fault in the plan. The Writer builds the approved plan all the same: do not fail him for what it decides.",
        *(f'- The level says: "{entry.level_line}" The plan does instead: {entry.instead}' for entry in fell),
    ]) + "\n\n"


def names_setting(plan_text: str, name: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", plan_text) is not None


def check_qa_reply(
    raw: Any,
    targets: list[Target],
    plan_text: str | None = None,
    covered_by_tests: frozenset[str] = frozenset(),
    plan: work_plan.WorkPlan | None = None,
    money: bool = False,
    story_needed: bool = True,
) -> QaReply:
    """Facts only: the shape, each cover pointing at a real target, every target
    the generated tests do not cover covered by a Grading item, (given the
    approved plan's text) each start setting named as the plan names it, and
    (given the plan) at least one story, each one code can run on that plan, and (when
    the Factory stamped its money file: ``money``) each money setting in the form that
    file reads.

    Every fault the checks find is named in one refusal, numbered; a reply that is
    not in the shape is refused on its own, as nothing else can be read."""
    try:
        body = raw if isinstance(raw, dict) else extract_json(raw)
        no_list = [f"{name} must be a list" for name in ("stories", "fixed") if not isinstance(body.get(name, []), list)]
        if no_list:
            raise QaError("; ".join(no_list))
        reply = QaReply.model_validate(body)
    except NoJsonObject as exc:
        raise QaError(str(exc)) from exc
    except ValidationError as exc:
        raise QaError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc
    real = {t.key for t in targets}
    wrong = [
        f"item {item.id}: covers {cover_key(cover)}, which is not a target"
        for item in reply.grading
        for cover in item.covers
        if cover_key(cover) not in real
    ]
    if plan_text is not None:
        wrong += [
            f"setting {setting.name}: the WORK_PLAN names no such setting"
            for setting in reply.settings
            if not names_setting(plan_text, setting.name)
        ]
    if money:
        told = [(s.name, factory_stamp.money_fault(s.name, s.start_value())) for s in reply.settings]
        wrong += [f"setting {name}: {fault}" for name, fault in told if fault]
    for story in reply.stories:
        try:
            keys = [cover_key(Cover(**cover)) for cover in story.covers]
        except (TypeError, ValueError) as exc:
            wrong.append(f"story {story.id}: a cover is not in the form of a Grading item's cover ({exc})")
            continue
        wrong += [f"story {story.id}: covers {key}, which is not a target" for key in keys if key not in real]
    wrong += _kinds_missing(reply.not_tried)
    if plan is not None:
        if len(reply.stories) > qa_story.MAX_STORIES:
            wrong.append(f"{len(reply.stories)} stories in one reply; at most {qa_story.MAX_STORIES}")
        wrong += qa_story.story_faults(reply.stories, plan)
        known = {*work_plan.second_time_answers(plan), *work_plan.rule_doors(plan)}
        if reply.safety is None:
            wrong.append('"safety" is missing: list the ids that guard people, money or somebody else\'s data, or [] when none does')
        wrong += [f'"safety" names {n!r}, which is no answer or rule of the plan' for n in reply.safety or [] if n not in known]
        wrong += qa_gen.fixed_faults(reply.fixed, plan, {s.value if s.value is not None else s.from_value for s in reply.settings})
        if story_needed and not reply.stories:
            wrong.append("no story is given: the generated tests try one route at a time, so nothing tries the work whole")
    faults = list(wrong)
    gaps = uncovered(reply, targets, covered_by_tests)
    if gaps:
        faults.append("not covered: " + "; ".join(f"[{t.key}] {t.text}" for t in gaps))
    graded = {cover_key(c) for item in reply.grading for c in item.covers}
    ungraded = [t for t in targets if t.key.startswith(environment_key("")) and t.key not in graded]
    if ungraded:
        faults.append(
            "an environment item is judged by the Grader; no Grading item covers: "
            + "; ".join(f"[{t.key}] {t.text}" for t in ungraded)
        )
    if faults:
        raise (QaError if wrong else CoverageGap)(numbered(faults))
    return reply


def numbered(faults: list[str]) -> str:
    """Every fault in one return: ``1) ... 2) ...``."""
    return " ".join(f"{n}) {fault}" for n, fault in enumerate(faults, 1))


# ---- the list against the plan, once ----------------------------------------

_READING = """Your lists are in order. Before they are sealed, read the Grading List once against the approved plan. The
Writer builds that plan as it stands, with the exceptions and the findings above, and adds nothing to it. So think of a
product built exactly to it, with every part done well, and take your items one by one: would that product fail this item?
It would where the plan decides otherwise than the item asks: a field it says cannot be changed, a step it gives to another
role, a route it leaves out for a reason it states. Give each such item again, put right:
- "plan_says": the words that decide it, copied exactly from one line of WORK_PLAN.md or from one exception you agreed.
  The level's own lines, the targets and the order decide nothing here. Where no line of the plan decides it there is
  nothing to put right: leave the item out. It stays as it is, and the Writer can still meet it.
- "criterion" and "evidence": the whole item again, changed only in what the plan decides otherwise. It still asks for all
  that its target's own words ask; an item that asks only that stays as it is.
Reply with one JSON object {"corrections": [{"item_id", "plan_says", "criterion", "evidence"}]} and nothing else; with
nothing to put right the list is empty."""


def _read_reading(raw: Any) -> PlanReading:
    try:
        return PlanReading.model_validate(raw if isinstance(raw, dict) else extract_json(raw))
    except NoJsonObject as exc:
        raise QaError(str(exc)) from exc
    except ValidationError as exc:
        raise QaError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc


def _reading_faults(reading: PlanReading, grading: list[GradingItem], decided: str) -> dict[str, str]:
    """Facts only, by item: each correction is on an item of the list, once, and its words stand
    in ``decided`` (the plan and the agreed exceptions). Whether they decide it is not for code."""
    ids, named = [item.id for item in grading], [correction.item_id for correction in reading.corrections]
    faults: dict[str, str] = {}
    for correction in reading.corrections:
        name = correction.item_id
        if name not in ids:
            faults[name] = "no item of the Grading List has this id"
        elif named.count(name) > 1:
            faults[name] = "put right more than once"
        elif not plan_review.is_quoted(correction.plan_says, [decided]):
            faults[name] = "plan_says is not the exact words of the plan or of an agreed exception"
    return faults


def _without(reading: PlanReading, faults: dict[str, str], returned: dict[str, str]) -> tuple[PlanReading, list[FallenCorrection]]:
    """The reading without the items at fault. One that was ``returned`` and then left out is named as well."""
    kept = [correction for correction in reading.corrections if correction.item_id not in faults]
    named = {correction.item_id for correction in reading.corrections}
    left_out = {name: f"left out after it was returned: {why}" for name, why in returned.items() if name not in named}
    return PlanReading(corrections=kept), [FallenCorrection(item_id=name, why=why) for name, why in {**faults, **left_out}.items()]


def _read_against_plan(
    llm: Llm, messages: Messages, grading: list[GradingItem], decided: str, reply_returns: int
) -> tuple[PlanReading | None, list[FallenCorrection]]:
    """Ask once. A reply that cannot be read goes back like any other; when none can, the
    list stands as it was written and the brief says it was not read: a good list is not lost for it.
    A correction that cannot be taken goes back once; then it alone falls away."""
    held: PlanReading | None = None
    returned: dict[str, str] = {}
    for left in range(reply_returns, -1, -1):
        raw: Any = None
        try:
            raw = llm(list(messages))
            reading = _read_reading(raw)
            faults = _reading_faults(reading, grading, decided)
            if not faults or held is not None or left == 0:
                return _without(reading, faults, returned)
            held, returned = reading, faults
            reason = numbered([f"{name}: {why}" for name, why in faults.items()]) + (
                "\nCopy one line as it stands in WORK_PLAN.md or in an exception you agreed. Where none decides the item, leave it "
                "out. A correction that cannot be taken this time falls away, and the others are kept."
            )
        except (NoJsonObject, QaError) as exc:
            reason = str(exc)
        if raw is not None:
            messages = [*messages, {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)}]
        messages = [*messages, {"role": "user", "content": f"Your reply was returned: {reason}\nReply again with the whole JSON object."}]
    if held is not None:
        return _without(held, returned, {})
    log.warning("the grading list was not read against the plan: %s", reason)
    return None, []


def _put_right(grading: list[GradingItem], reading: PlanReading | None) -> list[GradingItem]:
    """The list with each corrected item in its place; what an item covers is not touched."""
    new = {c.item_id: {"criterion": c.criterion, "evidence": c.evidence} for c in (reading.corrections if reading else [])}
    return [item.model_copy(update=new.get(item.id, {})) for item in grading]


# ---- the chain ------------------------------------------------------------

def _kinds_missing(entries: list[NotTried]) -> list[str]:
    """Each entry of "not_tried" that does not say in one word why no story can try it."""
    return [f'not_tried {e.answer!r}: "kind" says in one word why no story can try it: {", ".join(NOT_TRIED_KINDS)}' for e in entries if e.kind is None]


def _reasons(given: Any) -> list[dict]:
    """Those of the reasons for an answer without a story that are in their form."""
    kept = []
    for one in given if isinstance(given, list) else []:
        try:
            kept.append(NotTried.model_validate(one).model_dump())
        except ValidationError:
            continue
    return kept


def _sound_fixed(given: Any, plan: work_plan.WorkPlan, settings: Any) -> list[dict]:
    """Those of his answers on the fixed tests that code can run or print: a wrong one alone falls away."""
    rows = [one for one in settings if isinstance(one, dict)] if isinstance(settings, list) else []
    held = {value for one in rows for value in [one.get("value"), one.get("from_value")] if isinstance(value, str)}
    kept: list[qa_gen.FixedUse] = []
    for one in given if isinstance(given, list) else []:
        try:
            use = qa_gen.FixedUse.model_validate(one)
        except ValidationError:
            continue
        if not qa_gen.fixed_faults([*kept, use], plan, held):
            kept.append(use)
    return [use.model_dump() for use in kept]


def _with_sound_stories(raw: Any, targets: list[Target], plan: work_plan.WorkPlan, *rest: Any) -> QaReply | None:
    """The last reply without the stories code cannot run, when all else in it is in order. A
    story is no test of a route, so a wrong one may not end the build either: it alone falls away."""
    try:
        body = raw if isinstance(raw, dict) else extract_json(raw)
    except NoJsonObject:
        return None
    real, given = {t.key for t in targets}, body.get("stories")
    given = given if isinstance(given, list) else []
    sound: list[qa_story.Story] = []
    for story in given:
        try:
            one = qa_story.Story.model_validate(story)
            covers = {cover_key(Cover(**cover)) for cover in one.covers}
        except (TypeError, ValueError):
            continue
        if len(sound) < qa_story.MAX_STORIES and covers <= real and not qa_story.story_faults([*sound, one], plan):
            sound.append(one)
    try:
        reply = check_qa_reply({**body, "stories": [s.model_dump() for s in sound], "not_tried": _reasons(body.get("not_tried")),
                                 "fixed": _sound_fixed(body.get("fixed"), plan, body.get("settings"))}, targets, *rest, story_needed=False)
    except QaError:
        return None
    log.warning("%d of the stories fell away: they cannot be run on this plan", len(given) - len(sound))
    return reply


_MORE = """No story tries these yet, and each guards people, money or somebody else's data:
{lines}
Write the stories that try them, in the same form as before, at most {most} in this reply, the most \
dangerous first. Put the ids each one tries in its "tries"; give no story again that you already gave. One \
story may try several of them where they are one piece of work. Where no call can try one, name it in \
"not_tried", say why in "why", and say which it is in "kind": "does_not_apply" (it does not apply to this \
product), "no_route" (no route of the plan can do it) or "plan_contradicts" (the plan speaks against itself \
there, and then name the two lines). That there was no room is no reason: you are asked again for what is left.
Reply with one JSON object {{"stories": [...], "not_tried": [{{"answer", "why", "kind"}}]}} and nothing else."""


def _left_untried(stories: list[qa_story.Story], plan: work_plan.WorkPlan, safety: list[str] | None) -> dict[str, str]:
    """The plan's answers and doors that he said guard people, money or data and that no story tries, by id."""
    guards = set(safety or ())
    tried = {key for story in stories for key in story.tries}
    left = {key: line for key, line in work_plan.second_time_answers(plan).items() if key in guards and key not in tried}
    for rule, (record, door) in work_plan.rule_doors(plan).items():
        if rule in guards:
            left.update({f"{rule} {route}": f"{record}. {' '.join(door.rule.split())} Kept on: {route}"
                         for route in dict.fromkeys(door.routes)
                         if not any(qa_story.tries_rule(story, rule, route) for story in stories)})
    return left


def _more_stories(
    llm: Llm, talk: Messages, left: dict[str, str], have: list[qa_story.Story], plan: work_plan.WorkPlan, real: set[str], reply_returns: int
) -> tuple[list[qa_story.Story], list[NotTried]]:
    """One more reply for what is left: its stories that can be run, and what he says no call can try."""
    lines = "\n".join(f"- [{key}] {line}" for key, line in left.items())
    messages = [*talk, {"role": "user", "content": _MORE.format(lines=lines, most=qa_story.MAX_STORIES)}]
    sound: list[qa_story.Story] = []
    cannot: list[NotTried] = []
    for _ in range(reply_returns + 1):
        try:
            raw = llm(list(messages))
            body = raw if isinstance(raw, dict) else extract_json(raw)
        except NoJsonObject as exc:
            messages = [*messages, {"role": "user", "content": f"Your reply could not be read: {exc}\nReply again with the whole JSON object."}]
            continue
        sound, wrong = [], []
        given = body.get("stories")
        for story in (given if isinstance(given, list) else [])[: qa_story.MAX_STORIES]:
            try:
                one = qa_story.Story.model_validate(story)
                covers = {cover_key(Cover(**cover)) for cover in one.covers}
            except (TypeError, ValueError) as exc:
                wrong.append(" ".join(str(exc).split()))
                continue
            faults = [] if covers <= real else [f"story {one.id}: covers what is not a target"]
            faults += qa_story.story_faults([*have, *sound, one], plan)
            wrong += faults
            if not faults:
                sound.append(one)
        cannot = [NotTried(**entry) for entry in _reasons(body.get("not_tried"))]
        wrong += _kinds_missing(cannot)
        if not wrong:
            break
        messages = [
            *messages,
            {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)},
            {"role": "user", "content": f"Your reply was returned: {numbered(wrong)}\nReply again with the whole corrected JSON object."},
        ]
    return sound, cannot


def _doors_said(plan: work_plan.WorkPlan) -> dict[str, str]:
    return {key: f"{record}. {' '.join(door.rule.split())} Kept on: {', '.join(door.routes)}" for key, (record, door) in work_plan.rule_doors(plan).items()}


def _answers_told(reply: QaReply, plan: work_plan.WorkPlan) -> list[str]:
    """Each answer of the plan that no story says it tries; the reason is the Architect's own."""
    tried = {key for story in reply.stories for key in story.tries}
    why = {entry.answer: " ".join(entry.why.split()) for entry in reply.not_tried}
    return [
        f"{line} Not tried: {why.get(key, 'no reason was given')}"
        for key, line in work_plan.second_time_answers(plan).items() if key not in tried
    ]


def write_qa_brief(
    product_root: str | Path,
    qa_root: str | Path,
    llm: Llm | None,
    *,
    build_id: str,
    reply_returns: int,
) -> Path:
    """Gate, order, plan, seed, targets; the code-generated Testing List; the
    Architect's Grading List, settings and stories; the checks; his one reading
    of the list against the plan; the Testing List again with those stories in
    it; then the sealed files.

    Code generates the Testing List from the approved plan first. When the plan
    cannot drive the generator, ``qa_gen`` refuses and this raises it (a QA
    fault, held): the Architect is never asked, and no file is written."""
    review = plan_review.require_approved(product_root)
    qa = sealed_root(product_root, qa_root)
    if review.build_id != build_id:
        raise BuildIdMismatch(f"the approval is for build {review.build_id!r}, not {build_id!r}")
    if llm is None:
        raise QaUnavailable("no LLM is configured; the QA brief is not picked by code")
    order = architect_order.load_order(product_root)
    plan_text = (Path(product_root) / WORK_PLAN_RELPATH).read_text(encoding="utf-8")
    plan = work_plan.parse_plan((Path(product_root) / work_plan.PLAN_JSON_RELPATH).read_bytes())
    seed = qa_seed(build_id, review.plan_in_force)
    generated = qa_gen.generate_testing(plan, order, order.level, seed)
    targets = coverage_targets(order, order.level)
    covered = frozenset(cover_key(Cover(**cover)) for entry in generated.manifest for cover in entry["covers"])
    # deferred: build_run reads this module through build_receipt
    from app.factory.flow.build_run import level_check_lines

    must_meet = level_check_lines(Path(product_root), order.level)
    messages = qa_messages(order, plan_text, order.level, seed, targets, covered, must_meet, review, setting_forms(product_root, plan),
                           work_plan.second_time_answers(plan), _doors_said(plan), qa_gen.fixed_asked(plan))
    money = bool(factory_stamp.money_lines(Path(product_root)))
    attempts = reply_returns + 1
    reason = ""
    raw: Any = None
    reply: QaReply | None = None
    for _ in range(attempts):
        try:
            raw = llm(list(messages))
        except NoJsonObject as exc:
            # The seat's own call reads the reply as JSON and raises when it
            # cannot; that reply is returned to the model like any other
            # refused reply, and counts as one of the returns.
            reason = str(exc)
            messages = [
                *messages,
                {"role": "user", "content": f"Your reply could not be read: {reason}\nReply again with the whole JSON object."},
            ]
            continue
        try:
            reply = check_qa_reply(raw, targets, plan_text, covered, plan, money)
            break
        except QaError as exc:
            reason = str(exc)
            messages = [
                *messages,
                {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)},
                {"role": "user", "content": f"Your reply was returned: {reason}\nReply again with the whole corrected JSON object."},
            ]
    if reply is None and raw is not None:
        reply = _with_sound_stories(raw, targets, plan, plan_text, covered, plan, money)
    if reply is None:
        raise QaRefused(attempts, reason)
    said = {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)}
    reading, fell = _read_against_plan(
        llm, [*messages, said, {"role": "user", "content": _READING}], reply.grading, f"{plan_text}\n{_ruled(review)}", reply_returns
    )
    grading = _put_right(reply.grading, reading)
    stories, why = list(reply.stories), {entry.answer: entry for entry in reply.not_tried}
    first, settled = _left_untried(stories, plan, reply.safety), set()
    for _ in range(-(-len(first) // qa_story.MAX_STORIES) + 1 if first else 0):
        left = {key: line for key, line in _left_untried(stories, plan, reply.safety).items() if key not in settled and key.split(" ")[0] not in settled}
        if not left:
            break
        more, cannot = _more_stories(llm, [*messages, said], left, stories, plan, {t.key for t in targets}, reply_returns)
        if not more and not cannot:
            break
        stories += more
        why.update({entry.answer: entry for entry in cannot})
        settled |= {entry.answer for entry in cannot}
    reply = reply.model_copy(update={"stories": stories, "not_tried": list(why.values())})
    generated = qa_gen.generate_testing(plan, order, order.level, seed, reply.stories, fixed=reply.fixed)
    testing_sha = qa_gen.generated_fingerprint(generated.module_text, generated.manifest)
    brief = QaBrief(
        schema=QA_BRIEF_SCHEMA,
        build_id=build_id,
        level=order.level,
        seed=seed,
        approved_plan_sha256=review.plan_in_force,
        testing_sha256=testing_sha,
        fingerprint=fingerprint(grading, reply.settings, testing_sha),
        plan_reading=reading,
        plan_reading_fell=fell,
        doors_untried=qa_story.untried_doors(reply.stories, plan),
        answers_untried=_answers_told(reply, plan),
        not_tried=reply.not_tried,
        safety=reply.safety,
        fixed=reply.fixed,
        grading=grading,
        settings=reply.settings,
        stories=reply.stories,
    )
    return _write_sealed(qa, brief, generated)


def _write_sealed(qa: Path, brief: QaBrief, generated: qa_gen.GeneratedTests) -> Path:
    """The sealed files: the tests, what each covers, and the brief that names them."""
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_gen.QA_TESTING_MODULE_NAME).write_text(generated.module_text, encoding="utf-8")
    (qa / qa_gen.QA_TESTING_MANIFEST_NAME).write_text(
        json.dumps(generated.manifest_document(build_id=brief.build_id, level=brief.level, seed=brief.seed), indent=2) + "\n",
        encoding="utf-8",
    )
    path = qa / QA_BRIEF_NAME
    path.write_text(brief.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8")
    return path


def seal_again(
    product_root: str | Path, qa_root: str | Path, settings: list[StartSetting],
    stories: list[qa_story.Story] | None = None, not_tried: list[NotTried] | None = None,
) -> Path:
    """The same Grading List and stories, sealed again with ``settings`` and with the tests of
    the plan that is in force now. ``stories`` are those that stand from now on, where some were
    written again (``story_again``), with what is ``not_tried`` of the plan's answers and rules."""
    review = plan_review.require_approved(product_root)
    order = architect_order.load_order(product_root)
    qa = sealed_root(product_root, qa_root)
    plan = work_plan.parse_plan((Path(product_root) / work_plan.PLAN_JSON_RELPATH).read_bytes())
    old = load_qa_brief(qa)
    if stories is not None:
        old = old.model_copy(update={"stories": list(stories), "not_tried": list(old.not_tried if not_tried is None else not_tried)})
        old = old.model_copy(update={"answers_untried": _answers_told(old, plan)})
    seed = qa_seed(old.build_id, review.plan_in_force)
    generated = qa_gen.generate_testing(plan, order, order.level, seed, old.stories, fixed=old.fixed)
    testing_sha = qa_gen.generated_fingerprint(generated.module_text, generated.manifest)
    brief = old.model_copy(update={
        "seed": seed, "approved_plan_sha256": review.plan_in_force, "testing_sha256": testing_sha, "settings": list(settings),
        "doors_untried": qa_story.untried_doors(old.stories, plan),
        "fingerprint": fingerprint(old.grading, settings, testing_sha),
    })
    return _write_sealed(qa, brief, generated)


def load_qa_brief(qa_root: str | Path) -> QaBrief:
    """Read and validate ``QA_BRIEF.json``; the fingerprint must match the
    grading list, the settings and the sealed generated tests."""
    path = Path(qa_root) / QA_BRIEF_NAME
    if not path.is_file():
        raise QaBriefNotFound(str(path))
    try:
        text = path.read_text(encoding="utf-8")
        brief = QaBrief.model_validate_json(text)
    except ValidationError as exc:
        # By field, never by content: the lists are sealed and this is read by others.
        wrong = "; ".join(f"{'.'.join(map(str, fault['loc'])) or 'the file'}: {fault['type']}" for fault in exc.errors())
        raise QaError(
            f"{path.name} is not in the form this Factory reads ({QA_BRIEF_SCHEMA}), so its seal cannot be checked: {wrong}"
        ) from None
    except UnicodeDecodeError as exc:
        raise QaError(f"{path.name} is not readable text: {exc.reason}") from None
    written = json.loads(text)
    if brief.fingerprint != _seal(written["grading"], written.get("settings", []), written["testing_sha256"]):
        raise QaError(f"{path.name}: the fingerprint does not match the grading list, settings and tests")
    return brief


def load_testing_module(qa_root: str | Path) -> str:
    """The code-generated Testing List (the pytest module), checked against the
    brief's ``testing_sha256`` so a changed module is caught."""
    qa = Path(qa_root)
    brief = load_qa_brief(qa)
    module_path = qa / qa_gen.QA_TESTING_MODULE_NAME
    manifest_path = qa / qa_gen.QA_TESTING_MANIFEST_NAME
    if not module_path.is_file() or not manifest_path.is_file():
        raise QaError(f"the sealed Testing List is missing from {qa}")
    module_text = module_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")).get("tests", [])
    if qa_gen.generated_fingerprint(module_text, manifest) != brief.testing_sha256:
        raise QaError(f"{qa_gen.QA_TESTING_MODULE_NAME}: the generated tests do not match the brief's seal")
    return module_text


def load_testing_manifest(qa_root: str | Path) -> list[dict]:
    """The coverage manifest of the sealed generated tests."""
    manifest_path = Path(qa_root) / qa_gen.QA_TESTING_MANIFEST_NAME
    if not manifest_path.is_file():
        raise QaError(f"the sealed testing manifest is missing from {qa_root}")
    return json.loads(manifest_path.read_text(encoding="utf-8")).get("tests", [])


def load_grading_list(qa_root: str | Path) -> list[GradingItem]:
    return load_qa_brief(qa_root).grading


def load_start_settings(qa_root: str | Path) -> dict[str, str]:
    """The deploy settings the sealed brief starts the product with, name to value;
    a computed setting's value is computed here, once for each call (each round)."""
    return {setting.name: setting.start_value() for setting in load_qa_brief(qa_root).settings}


def sealed_pieces(qa_root: str | Path) -> list[tuple[str, str]]:
    """Every text of the sealed brief that is the lists' own, each with where it
    is from: a grading item's criterion and evidence, a start setting's value."""
    brief = load_qa_brief(qa_root)
    pieces: list[tuple[str, str]] = []
    for graded in brief.grading:
        pieces.append((f"{graded.id}: criterion", graded.criterion))
        pieces.append((f"{graded.id}: evidence", graded.evidence))
    for setting in brief.settings:
        if setting.value is not None:
            pieces.append((f"setting {setting.name}: value", setting.value))
        else:
            pieces.append((f"setting {setting.name}: from_value", setting.from_value))
    return [(where, text) for where, text in pieces if text]


def blind_leaks(writer_prompt: str, qa_root: str | Path, order_text: str = "") -> list[str]:
    """Facts about a compiled Writer prompt: the blind sentence missing, or list text inside it.

    Text that is already in `order_text` (the user's own order, the Writer's input) is not a leak.
    """
    leaks: list[str] = []
    if BLIND_SENTENCE not in writer_prompt:
        leaks.append("the blind sentence is missing")
    leaks += [
        f"{where} appears in the Writer prompt"
        for where, text in sealed_pieces(qa_root)
        if text in writer_prompt and text not in order_text
    ]
    return leaks

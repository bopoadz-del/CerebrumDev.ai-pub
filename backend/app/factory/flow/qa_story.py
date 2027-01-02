"""Step 6's stories: a user's work from start to finish across several routes.

``qa_gen`` tests each route by itself, on one record, as one person. A fault
that only shows when work is undone and done again, when a total is changed from
two sides, or when another person tries a step stays unseen. The Architect
writes a few stories beside the Grading List; each is data: which planned route
is called, by whom, with which values, and what must be true of the reply.

This module holds the shape of a story and the facts code can check about one
against the approved plan before any product exists. It never says what a story
should ask: nothing here names a product, a route or a field. ``qa_gen`` puts
the checked stories in the sealed test module, where one general function runs
them, and the Writer never sees them.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.factory.flow import moments
from app.factory.flow.work_plan import PlannedRoute, WorkPlan, _path_params, rule_doors, second_time_answers

#: A story is a piece of one person's work, not a test plan; the bounds keep one
#: reply readable and one story runnable in a single process. Twelve is the most in one reply.
MAX_STORIES = 12
MAX_STEPS = 40
STORY_ID = r"^[a-z][a-z0-9_]*$"
_NUMBERS = ("number", "whole_number")
_WRITTEN = ("text", "date", "datetime")

Scalar = Union[bool, int, float, str]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FromStep(_Strict):
    """A value an earlier step's reply carries."""

    step: str = Field(pattern=STORY_ID)
    field: str = Field(min_length=1)


class PerTaken(_Strict):
    """A figure that must have grown by ``each`` for every call the product took of those that an
    earlier step sent at once, from ``start``. How many it took is counted while the story runs."""

    step: str = Field(pattern=STORY_ID)
    each: float = 1
    start: float = 0


class Expected(_Strict):
    """One thing that must be true of a step's reply: the field equals a value,
    is the same as or differs from a field of an earlier reply, is a list of
    so many records, or has grown with each call that was taken."""

    field: str = Field(min_length=1)
    equals: Optional[Union[Scalar, Dict[str, Any]]] = None  # a day told from the day of the test (``moments``)
    same_as: Optional[FromStep] = None
    differs_from: Optional[FromStep] = None
    count: Optional[int] = Field(default=None, ge=0)
    per_taken: Optional[PerTaken] = None

    @model_validator(mode="after")
    def _one_form(self) -> "Expected":
        given = [f for f in ("equals", "same_as", "differs_from", "count", "per_taken") if getattr(self, f) is not None]
        if len(given) != 1:
            raise ValueError("an expectation is exactly one of equals, same_as, differs_from, count or per_taken")
        return self


class StoryStep(_Strict):
    """One call. It sends the plan's sample request of the route with ``send``
    laid over it. An id the route carries comes from ``ids`` when named there,
    else from the last reply of the route the plan says makes that record.
    ``person`` is a name a step before it signed in (``signs_in``), or nobody
    named: the person of the plan's sample sign-in. ``outcome`` "either" is a
    step a right product may do or refuse: what must hold is shown by a later
    step."""

    name: str = Field(pattern=STORY_ID)
    call: str = Field(min_length=1)
    person: Optional[str] = Field(default=None, pattern=STORY_ID)
    signs_in: Optional[str] = Field(default=None, pattern=STORY_ID)
    send: Dict[str, Any] = Field(default_factory=dict)
    ids: Dict[str, FromStep] = Field(default_factory=dict)
    outcome: Literal["works", "refused", "either"] = "works"
    #: Days from the start of the story at which the step is done; the clock never goes back,
    #: so a step that says nothing is done on the day the story has reached.
    days_later: int = Field(default=0, ge=0, le=3660)
    #: After days have passed each person signs in again, but for a step that says this.
    keeps_sign_in: bool = False
    #: The same call, sent this many times at the same moment by the same person with one sign-in.
    at_once: int = Field(default=1, ge=1, le=8)
    expect: List[Expected] = Field(default_factory=list)


def named(value: str) -> str:
    """The id itself, however he wrote it: bare, in brackets as it was shown to him, or with the whole line it stood in.
    A door is its rule and its route. Where the brackets hold the rule alone and more is written after them, the one
    route written there says which door; where that is not one route, no door is named, and it is not read as the rule."""
    shown = re.match(r"[\s-]*\[([^\[\]]+)\](.*)", value, re.DOTALL)
    name, after = shown.groups() if shown else (value.strip("[] "), "")
    if len(name.split()) == 1 and re.search(r"\w", after):
        routes = {route.rstrip(".,;:)") for route in re.findall(r"[A-Z]+ /\S*", after)}
        name = f"{name} {routes.pop()}" if len(routes) == 1 else value.strip("[] ")
    return " ".join(name.split()) or value


def named_id(value: str) -> str:
    """The id of an answer or a rule, however he wrote it: bare, in brackets, quoted, after a list mark, or with
    the whole line it was shown to him in. Whatever is written after it (a route, several, the rule's words) is
    not part of it."""
    found = re.match(r"[\s\-*]*[\[(`'\"]*\s*([^\s\[\]()`'\",.;:]+)", value)
    return found.group(1) if found else value


class Story(_Strict):
    """A story, the coverage targets it stands on, and its steps in order."""

    id: str = Field(pattern=STORY_ID)
    covers: List[Dict[str, Any]] = Field(min_length=1)
    #: The plan's answers on the second time (``work_plan.second_time_answers``) and the rules of its
    #: doors (``work_plan.rule_doors``) that this story tries.
    tries: List[str] = Field(default_factory=list)
    steps: List[StoryStep] = Field(min_length=2, max_length=MAX_STEPS)

    @field_validator("tries")
    @classmethod
    def _ids_as_named(cls, value: List[str]) -> List[str]:
        return [named_id(one) for one in value]

    @model_validator(mode="after")
    def _each_step_name_once(self) -> "Story":
        names = [step.name for step in self.steps]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(f"step name(s) used twice: {', '.join(twice)}")
        return self


_TEST_LEAD = "test_story_"
#: How a story ends that held in all it expected while the calls it sent at once were taken one after
#: another: what two inside the product together would do was not shown, and nothing else is lost.
IN_TURN = "all it expected held; of the calls sent at once no two were inside the product together: "
#: The tests that code writes of one call sent several times at once. What they show is judged as a story's is.
TWICE_LEAD = "test_twice_"


def test_name(story_id: str) -> str:
    return f"{_TEST_LEAD}{story_id}"


def is_story_test(node_id: str) -> bool:
    """Whether a result of the generated module (``file::test``) is a story's, or is judged like one."""
    return node_id.rsplit("::", 1)[-1].startswith((_TEST_LEAD, TWICE_LEAD))


def is_twice(node_id: str) -> bool:
    """Whether a result is of a test that sends one call several times at once."""
    return node_id.rsplit("::", 1)[-1].startswith(TWICE_LEAD)


# ---- facts about a story against the approved plan --------------------------


def sent_as(route: PlannedRoute) -> str:
    """How the route's request fields are sent: as the plan says, else JSON for
    a route that writes and query values for any other."""
    if route.sent_as:
        return route.sent_as
    return "json" if route.method.value in ("POST", "PUT", "PATCH") else "query"


def _send_faults(step_call: str, name: str, value: Any, route: PlannedRoute) -> List[str]:
    """Why the tests cannot send ``value`` in ``name`` as it is written, or nothing. A file is its name
    and what it holds, or null for a call that sends none; what travels as text is no object."""
    kind = route.request_types.get(name)
    if kind == "file":
        whole = isinstance(value, dict) and set(value) == {"filename", "content"} and all(isinstance(part, str) for part in value.values())
        return [] if value is None or whole else [
            f"sends {value!r} for {name!r}, which the plan types as a file: send {{\"filename\", \"content\"}}, each as text, or null to send no file"
        ]
    if isinstance(value, dict) and sent_as(route) != "json" and not moments.fits(value, kind or ""):
        return [f"sends {value!r} for {name!r}, which {step_call} takes as text: send one plain value"]
    return []


def _reference_faults(ref: FromStep, before: Dict[str, PlannedRoute], refused: set) -> List[str]:
    """Why ``ref`` names nothing an earlier step's reply carries, or nothing."""
    if ref.step in refused:
        return [f"takes {ref.field!r} from step {ref.step!r}, which is or may be refused and so carries no record"]
    route = before.get(ref.step)
    if route is None:
        return [f"takes {ref.field!r} from {ref.step!r}, which is not an earlier step"]
    if ref.field not in route.reply:
        return [f"takes {ref.field!r} from step {ref.step!r}, whose route {route.key()} does not reply with it"]
    return []


def _expected_faults(want: Expected, route: PlannedRoute, before: Dict[str, PlannedRoute], refused: set) -> List[str]:
    """Why code cannot check ``want`` on a reply of ``route``, or nothing."""
    if want.field not in route.reply:
        return [f"expects {want.field!r}, which {route.key()} does not reply with"]
    kind = route.reply_types.get(want.field)
    faults: List[str] = []
    if want.count is not None and kind != "list":
        faults.append(f"counts {want.field!r}, which the plan does not type as a list")
    if want.per_taken is not None and kind not in (*_NUMBERS, "list"):
        faults.append(f"expects {want.field!r} to grow with each call taken, which the plan types as {kind}: take a number or a list")
    if want.count is None and want.per_taken is None and kind in ("list", "object", "file"):
        faults.append(f"compares {want.field!r}, which the plan types as {kind}: compare a plain value, or count a list")
    if want.equals is not None and kind in _NUMBERS and (
        isinstance(want.equals, bool) or not isinstance(want.equals, (int, float))
    ):
        faults.append(f"expects {want.equals!r} of {want.field!r}, which the plan types as {kind}")
    told = moments.fits(want.equals, kind)
    if isinstance(want.equals, dict) and not told and kind not in (*_NUMBERS, *_WRITTEN, "boolean"):
        faults.append(f"expects {want.equals!r} of {want.field!r}, which the plan types as {kind}: compare a plain value")
    if want.equals is not None and kind in _WRITTEN and not isinstance(want.equals, str) and not told:
        faults.append(f"expects {want.equals!r} of {want.field!r}, which the plan types as {kind}: write it as text")
    if want.equals is not None and kind == "boolean" and not isinstance(want.equals, bool):
        faults.append(f"expects {want.equals!r} of {want.field!r}, which the plan types as boolean")
    for ref in (want.same_as, want.differs_from):
        if ref is not None:
            faults += _reference_faults(ref, before, refused)
    return faults


def story_faults(stories: Sequence[Story], plan: WorkPlan) -> List[str]:
    """Every reason a story cannot be run on a product built to ``plan``, each
    naming its story and step. No reason says what a story should ask."""
    routes = {route.key(): route for route in plan.routes}
    sign_in = plan.readiness.get("sign_in_route")
    ids = [story.id for story in stories]
    faults = [f"story {i}: the id is used twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for story in stories:
        before: Dict[str, PlannedRoute] = {}
        refused: set = set()
        people: set = set()
        at_once: set = set()
        day = 0
        for step in story.steps:
            found: List[str] = []
            if 0 < step.days_later < day:
                found.append(f"is done {step.days_later} days after the start, and a step before it {day}: the clock does not go back")
            day = max(day, step.days_later)
            route = routes.get(step.call)
            if route is None:
                faults.append(f"story {story.id}, step {step.name}: calls {step.call!r}, which is not a route of the plan")
                continue
            params = _path_params(route.path)
            carried = set(params) | set(route.id_sources)
            found += [f"sends {name!r}, which {step.call} does not take" for name in step.send
                      if name not in route.request or name in params]
            found += [f"sends {value!r} for {name!r}, which is no {route.request_types[name]} the tests can send" for name, value in step.send.items()
                      if isinstance(value, dict) and route.request_types.get(name) in ("date", "datetime")
                      and not moments.fits(value, route.request_types[name])]
            found += [f"sends {value!r} for {name!r}, which the plan types as {route.request_types[name]}: a day is told so only in a date or a datetime"
                      for name, value in step.send.items()
                      if moments.fits(value, "datetime") and route.request_types.get(name) in ("text", "boolean", *_NUMBERS)]
            found += [fault for name, value in step.send.items() if name in route.request for fault in _send_faults(step.call, name, value, route)]
            found += [f"gives an id for {name!r}, which {step.call} does not carry" for name in step.ids
                      if name not in carried and name not in route.request]
            for ref in step.ids.values():
                found += _reference_faults(ref, before, refused)
            if step.person is not None and step.person not in people:
                found.append(f"is done by {step.person!r}, whom no earlier step signs in")
            if step.signs_in is not None:
                if step.call != sign_in:
                    found.append(f"signs in {step.signs_in!r} by {step.call}, which is not the plan's sign-in route")
                if step.outcome != "works":
                    found.append(f"signs in {step.signs_in!r} by a call that is or may be refused")
                people.add(step.signs_in)
            if step.at_once > 1 and step.outcome != "either":
                found.append(f"is sent {step.at_once} times at once: which of them a right product takes is its own, so the outcome is 'either'")
            if step.outcome != "works" and step.expect:
                found.append(f"has outcome {step.outcome!r} and still expects fields of the reply")
            for want in step.expect:
                found += _expected_faults(want, route, before, refused)
                if want.per_taken is not None and want.per_taken.step not in at_once:
                    found.append(f"counts the calls taken of {want.per_taken.step!r}, which is not an earlier step sent at once")
            faults += [f"story {story.id}, step {step.name}: {fault}" for fault in found]
            before[step.name] = route
            if step.at_once > 1:
                at_once.add(step.name)
            if step.outcome != "works":
                refused.add(step.name)
        open_ended = [n for n, step in enumerate(story.steps) if step.outcome == "either"]
        if open_ended and not any(step.expect for step in story.steps[open_ended[-1] + 1:]):
            name = story.steps[open_ended[-1]].name
            faults.append(f"story {story.id}, step {name}: may work or be refused, and no later step expects what must hold")
        if not any(step.expect or step.outcome == "refused" for step in story.steps):
            faults.append(f"story {story.id}: no step expects anything, so it shows nothing")
    known = {*second_time_answers(plan), *rule_doors(plan)}
    faults += [f"story {s.id}: tries {n!r}, which is no answer or rule of the plan" for s in stories for n in s.tries if n not in known]
    return faults


def doors_tried(stories: Sequence[Story]) -> set:
    """The routes on which these stories try a rule. A story
    tries a door where its call is or may be refused, or where something is checked of what the
    call did; one that only passes through it on the way tries nothing. A route's own test sends
    one good call and tries no rule."""
    tried = set()
    for story in stories:
        looked_at = {ref.step for step in story.steps for want in step.expect for ref in (want.same_as, want.differs_from) if ref}
        tried |= {step.call for step in story.steps if step.outcome != "works" or step.expect or step.name in looked_at}
    return tried


def tries_rule(story: Story, rule: str, route: str) -> bool:
    """Whether this story says it tries the rule (``work_plan.rule_doors``), and tries something on that route."""
    return rule in story.tries and route in doors_tried([story])


def untried_doors(stories: Sequence[Story], plan: WorkPlan) -> List[str]:
    """Each door the plan names for a rule (``work_plan.RuleDoors``) that no story tries."""
    doors = rule_doors(plan).items()
    return [
        f"record {record!r}, rule {' '.join(door.rule.split())!r}: no story tries it on {key}"
        for rule, (record, door) in doors for key in dict.fromkeys(door.routes) if not any(tries_rule(story, rule, key) for story in stories)
    ] + [
        f"record {record!r}, rule {' '.join(door.rule.split())!r}: no story presses {action!r}, which is on a page"
        for _rule, (record, door) in doors for action in dict.fromkeys(door.page_actions)
    ]


def story_specs(stories: Sequence[Story]) -> List[Dict[str, Any]]:
    """The stories as the sealed test module runs them."""
    return [story.model_dump(mode="json", exclude_none=True, exclude={"covers", "tries"}) for story in stories]

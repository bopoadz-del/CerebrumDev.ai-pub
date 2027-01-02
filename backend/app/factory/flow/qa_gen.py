"""Step 6's QA Tester generator: code writes the Testing List as a pytest
module and a coverage manifest from the approved plan and the level data.

General for every product the Factory will build, at all three levels. It reads
only the SHAPE of the approved plan — the routes and methods, each field's
declared type, which field is a record's id (``id_ref``), where each path
parameter and each foreign-id request field gets its id from (``id_sources``),
which routes are open, the sign-in route, and the capability mapping — together
with the level data. No product, route, field or setting name, and no figure,
decides anything here; every such value is read from the plan or the level
data.

The module also runs the Architect's stories (``qa_story``): a user's work across
several routes, each step checked against the plan before the module is sealed.
The stories are data in its SPEC; one general function runs them all.

The generated tests are chains, one per route: each makes what the route needs
first (the routes the plan says come first, the sign-in, the records whose ids
it carries, each id taken from the maker's reply and put in the address or the
request), then calls the route with the plan's sample request and checks it for
real: the route answers, its reply carries each declared field at the declared
type, a record it creates is read back with the values sent, a missing required
field and a value outside a fixed set are refused, and a protected route
refuses a request with no sign-in. A route whose prerequisite did not succeed
is recorded as not run, with the prerequisite named; the prerequisite's own
test is the one that fails.

Every fact comes from the approved plan, sealed at step 6: the sample request
of each route, how its fields are sent, and how a signed-in request carries the
sign-in (``WorkPlan.credential``; a cookie the sign-in sets is kept by the test
client on its own). Nothing is read from the Writer's product files.

If the plan lacks what the generator needs (no routes, a route whose fields
carry no declared type, a path parameter with no id source, no capability
mapping, no data-folder setting or no app entry) it refuses and holds
(``QaGenRefused``): a QA fault, never a Writer product fault, with no fall-back
to a probe language.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Collection, Dict, List, Literal, NamedTuple, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.factory.flow import architect_order, levels, moments, qa_story, rules
from app.factory.flow.work_plan import FIELD_TYPES, PlannedRoute, WorkPlan, _path_params

QA_TESTING_MODULE_NAME = "test_qa_generated.py"
QA_TESTING_MANIFEST_NAME = "TESTING_MANIFEST.json"
QA_TESTING_MANIFEST_SCHEMA = "qa_testing_manifest.v1"


class QaGenError(ValueError):
    """The generator cannot run; the text names what the plan lacks."""


class QaGenRefused(QaGenError):
    """A QA fault: the approved plan does not carry what the generator needs, so
    no testing list is written and the build holds. Never a Writer product
    fault."""


@dataclass(frozen=True)
class GeneratedTests:
    """The code-written Testing List: a pytest module (``module_text``) and the
    coverage manifest (``manifest``: one entry per test id, each with the
    targets it covers as ``qa_brief`` cover dicts)."""

    module_text: str
    manifest: List[Dict[str, Any]]

    def manifest_document(self, *, build_id: str, level: str, seed: str) -> Dict[str, Any]:
        return {
            "schema": QA_TESTING_MANIFEST_SCHEMA,
            "build_id": build_id,
            "level": level,
            "seed": seed,
            "tests": self.manifest,
        }


# ---- reading the plan's route facts (the readiness map) -------------------


def _route_item(plan: WorkPlan, name: str) -> Optional[str]:
    value = plan.readiness.get(name)
    return value if isinstance(value, str) else None


def _routes_item(plan: WorkPlan, name: str) -> List[str]:
    value = plan.readiness.get(name)
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _id_field(route: PlannedRoute) -> Optional[str]:
    """The reply field a route returns a record's id in (typed ``id_ref``), or None."""
    return next((f for f in route.reply if route.reply_types.get(f) == "id_ref"), None)


# ---- refusal: what the plan must carry ------------------------------------


def _missing(plan: WorkPlan) -> List[str]:
    """Every reason the plan cannot drive the generator, named once."""
    reasons: List[str] = []
    if not plan.routes:
        reasons.append("the plan declares no route to test")
    if not plan.capabilities:
        reasons.append("the plan maps no capability")
    if not plan.data_dir_setting:
        reasons.append("the plan names no data-folder setting (WorkPlan.data_dir_setting)")
    if not plan.app_entry:
        reasons.append("the plan names no app entry (WorkPlan.app_entry)")
    elif ":" not in plan.app_entry:
        reasons.append(f"the app entry {plan.app_entry!r} is not of the form 'module:attr'")
    keys = {r.key() for r in plan.routes}
    for route in plan.routes:
        untyped = [f for f in route.request if f not in route.request_types]
        untyped += [f for f in route.reply if f not in route.reply_types]
        if untyped:
            reasons.append(f"route {route.key()!r} declares no type for field(s): {', '.join(untyped)}")
        bad = sorted({t for t in (*route.request_types.values(), *route.reply_types.values()) if t not in FIELD_TYPES})
        if bad:
            reasons.append(f"route {route.key()!r} uses unknown field type(s): {', '.join(bad)}")
        for param in _path_params(route.path):
            if param not in route.id_sources and param not in route.sent_to_person:
                reasons.append(f"route {route.key()!r} has path parameter {param!r} with no id source")
        for name, ref in route.id_sources.items():
            if ref.from_route not in keys:
                reasons.append(f"route {route.key()!r} id source {name!r} comes from {ref.from_route!r}, not a route")
    return reasons


# ---- the spec the generated module runs on --------------------------------


def _read_of(plan: WorkPlan) -> Dict[str, Dict[str, str]]:
    """For each route that makes a record, the GET route that reads that one
    record back: the GET whose path ENDS in a parameter whose id comes from the
    making route, as ``{make_key: {"route": get_key, "param": name}}``. A GET
    that only passes through the record on its way to another (a record under a
    parent) is not its reader. A making route with no such reader gets none."""
    read_of: Dict[str, Dict[str, str]] = {}
    for route in plan.routes:
        if route.method.value != "GET":
            continue
        params = _path_params(route.path)
        last = params[-1] if params and route.path.rstrip("/").endswith("{" + params[-1] + "}") else None
        ref = route.id_sources.get(last) if last else None
        if ref is not None and ref.from_route not in read_of:
            read_of[ref.from_route] = {"route": route.key(), "param": last}
    return read_of


_sent_as = qa_story.sent_as


def _route_spec(route: PlannedRoute, open_routes: List[str], sign_in: Optional[str]) -> Dict[str, Any]:
    return {
        "key": route.key(),
        "method": route.method.value,
        "path": route.path,
        "request": list(route.request),
        "in_path": _path_params(route.path),
        "reply": list(route.reply),
        "request_types": dict(route.request_types),
        "reply_types": dict(route.reply_types),
        "file_fields": [f for f in route.request if route.request_types.get(f) == "file"],
        "fixed_set": {k: list(v) for k, v in route.fixed_set.items()},
        "required": list(route.required),
        "sample": dict(route.sample),
        "sent_as": _sent_as(route),
        "needs_first": list(route.needs_first),
        "refuses_sample_person": route.refuses_sample_person,
        "sent_to_person": list(route.sent_to_person),
        "open": route.key() in open_routes,
        "is_sign_in": route.key() == sign_in,
        "id_sources": {name: {"from_route": ref.from_route, "field": ref.field}
                       for name, ref in route.id_sources.items()},
        "id_field": _id_field(route),
    }


def _spec(
    plan: WorkPlan, order: architect_order.ArchitectOrder, level_id: str, seed: str, stories: Sequence[qa_story.Story],
    clock_start: Optional[str] = None, fixed: Sequence[FixedUse] = (),
) -> Dict[str, Any]:
    """``clock_start``: the day the tests begin on, as 2030-12-28; None is the day they run."""
    open_routes = _routes_item(plan, "open_routes")
    sign_in = _route_item(plan, "sign_in_route")
    credential = plan.credential
    return {
        "data_dir_setting": plan.data_dir_setting,
        "app_entry": plan.app_entry,
        "sign_in_route": sign_in,
        "credential": (
            {"reply_field": credential.reply_field, "header": credential.header, "scheme": credential.scheme}
            if credential
            else None
        ),
        "open_routes": open_routes,
        "routes": [_route_spec(r, open_routes, sign_in) for r in plan.routes],
        "read_of": _read_of(plan),
        "max_capabilities": levels.max_capabilities(level_id),
        "capability_count": len(plan.capabilities),
        "level": level_id,
        "refusal_statuses": list(rules.NO_SIGN_IN_REFUSALS),
        "person_refusal_statuses": list(rules.PERSON_REFUSALS),
        "seed": seed,
        "clock_start": clock_start,
        "stories": qa_story.story_specs(stories),
        "twice": _twice(plan),
        "fixed": _fixed_spec(fixed, plan),
        "odd": _takes_a_value(plan),
        "in_turn": qa_story.IN_TURN,
    }


# ---- the coverage manifest -------------------------------------------------


def _twice(plan: WorkPlan) -> List[str]:
    """The routes that make a record which can be read back by its id: each is also called
    several times at the same moment, on a product of its own."""
    read = _read_of(plan)
    return [r.key() for r in plan.routes if r.key() in read and _id_field(r) and not r.refuses_sample_person and not r.sent_to_person]


def _test_names(route_keys: Sequence[str], lead: str = "test_route_") -> Dict[str, str]:
    """A valid pytest function name for each route (``POST /a/{b}`` ->
    ``test_route_post_a_b``), so one route's failure names one test. Two routes that would
    share a name (``/a-b`` and ``/a/b``) are told apart by a number: with one name for both,
    the second test would stand in the place of the first and that route would go untried."""
    names: Dict[str, str] = {}
    for key in route_keys:
        plain = lead + re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
        name, n = plain, 1
        while name in names.values():
            n += 1
            name = f"{plain}__{n}"
        names[key] = name
    return names


# ---- the fixed tests --------------------------------------------------------
#
# A fixed test has one body for every product. It is run on a product only where its Architect,
# with the approved plan before him, names the route and the field it is about (step 6); code
# checks that against the plan. Where he names none, the label carries his reason.

#: The lead of a fixed test's name.
FIXED_LEAD = "test_fixed_"


class FixedTest(NamedTuple):
    """``what``: what the test shows, as the Architect and the label are told it. ``runs``: the
    function of the generated module that is its body. ``asked``: whether a product with this
    plan is asked for it at all, by a fact of the plan that code reads. ``of_a_setting``: the
    field it is run on holds what a deploy setting holds, so its sample is the value the tests
    start the product with: code takes no other field for it."""

    what: str
    runs: str
    asked: Callable[[WorkPlan], bool]
    of_a_setting: bool


FIXED: Dict[str, FixedTest] = {
    "made_up_proof": FixedTest(
        what=(
            "A route that takes a proof only whoever deploys the product holds (a setup code in a deploy setting, as "
            "the first administrator gives) refuses every other value in that field, an empty one too."
        ),
        runs="_made_up_proof",
        asked=lambda plan: bool(_route_item(plan, "sign_in_route")),
        of_a_setting=True,
    ),
}


class FixedUse(BaseModel):
    """One answer of the Architect on a fixed test: the route and its request field the test is
    run on, or why this product has nothing for it."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    route: str = ""
    field: str = ""
    not_here: str = ""
    #: What kind of reason ``not_here`` is: the test does not apply to this product, or the plan has no route for it.
    kind: Optional[Literal["does_not_apply", "no_route"]] = None


def fixed_faults(uses: Sequence[FixedUse], plan: WorkPlan, held: Optional[Collection[str]] = None) -> List[str]:
    """Why code cannot run a use on the plan, each named once. ``held``: the plain values of the
    start settings, where they are known: a test for what a deploy setting holds is run only on a
    field whose sample is one of them, so it cannot be bent to a field of another kind."""
    routes = {route.key(): route for route in plan.routes}
    faults: List[str] = []
    seen: set = set()
    for use in uses:
        name = f"fixed test {use.id}"
        if use.id not in FIXED:
            faults.append(f"{name}: there is no such test; they are: {', '.join(FIXED)}")
        elif use.not_here:
            if use.route or use.field:
                faults.append(f"{name}: names a route and says the product has nothing for it; give one of the two")
        elif use.route not in routes:
            faults.append(f"{name}: {use.route!r} is not a route of the plan")
        elif (use.id, use.route, use.field) in seen:
            faults.append(f"{name}: given twice for {use.field!r} of {use.route}")
        else:
            route, sample = routes[use.route], routes[use.route].sample.get(use.field)
            if route.refuses_sample_person or route.sent_to_person:
                faults.append(f"{name}: {use.route} refuses the person the tests sign in, so nothing can be shown on it")
            elif use.field in _path_params(route.path) or route.request_types.get(use.field) != "text" or not (isinstance(sample, str) and sample):
                faults.append(f"{name}: {use.field!r} is not a text field that {use.route} takes beside its path, with a value in its sample")
            elif held is not None and FIXED[use.id].of_a_setting and sample not in held:
                faults.append(f"{name}: no start setting holds the value the sample of {use.route} gives {use.field!r}; the test is for what a deploy setting holds")
        seen.add((use.id, use.route, use.field))
    both = sorted({use.id for use in uses if use.not_here} & {use.id for use in uses if not use.not_here})
    return faults + [f"fixed test {one}: run on a route and said to have nothing here; give one of the two" for one in both]


def fixed_run(uses: Sequence[FixedUse], plan: WorkPlan) -> List[FixedUse]:
    """The uses code runs: those on a route, each sound on the plan as it is now, each once."""
    run: List[FixedUse] = []
    for use in uses:
        if use.id in FIXED and not use.not_here and use not in run and not fixed_faults([use], plan):
            run.append(use)
    return run


def fixed_untried(uses: Sequence[FixedUse], plan: WorkPlan) -> List[Dict[str, str]]:
    """Each fixed test this plan is asked for that runs on no route: what it shows, and why not.
    The reason is the Architect's own; a use the plan no longer bears says so."""
    run = {use.id for use in fixed_run(uses, plan)}
    why = {use.id: " ".join(use.not_here.split()) for use in uses if use.not_here}
    gone = {use.id: fault for use in uses if not use.not_here for fault in fixed_faults([use], plan)[:1]}
    kinds = {use.id: {"kind": use.kind} for use in uses if use.kind}
    return [
        {"id": name, "what": test.what, "why": why.get(name) or gone.get(name) or "no reason was given", **kinds.get(name, {})}
        for name, test in FIXED.items() if test.asked(plan) and name not in run
    ]


def fixed_asked(plan: WorkPlan) -> Dict[str, str]:
    """The fixed tests a product with this plan is asked for, each with what it shows."""
    return {name: test.what for name, test in FIXED.items() if test.asked(plan)}


def _fixed_names(uses: Sequence[Dict[str, str]]) -> Dict[str, str]:
    return _test_names([f"{use['id']} {use['route']} {use['field']}" for use in uses], FIXED_LEAD)


def _fixed_spec(fixed: Sequence[FixedUse], plan: WorkPlan) -> List[Dict[str, str]]:
    return [{"id": use.id, "route": use.route, "field": use.field, "runs": FIXED[use.id].runs} for use in fixed_run(fixed, plan)]


#: The one test of what arrives in place of a value: code writes it for every product whose routes take one.
ODD_TEST_ID = "test_nothing_sent_breaks_it"


def _takes_a_value(plan: WorkPlan) -> bool:
    return any(route.request or _path_params(route.path) for route in plan.routes)


def _manifest(
    plan: WorkPlan, order: architect_order.ArchitectOrder, level_id: str, stories: Sequence[qa_story.Story],
    fixed: Sequence[FixedUse] = (),
) -> List[Dict[str, Any]]:
    """One manifest entry per generated test, each naming the targets it covers.
    A route test covers every requirement the order gives the capabilities the
    plan maps that route under; a capability the order gives no requirement is
    one target of its own, its description. The test of a route that refuses the
    sample person, or takes what only a message carries, shows a refusal only, so it covers none. A story
    covers what the Architect says it stands on."""
    asked = {cap.id: len(cap.requirements) or 1 for cap in order.capabilities}
    caps_of: Dict[str, List[str]] = {}
    for cap in plan.capabilities:
        for key in cap.routes:
            caps_of.setdefault(key, []).append(cap.capability_id)
    entries: List[Dict[str, Any]] = []
    names = _test_names([route.key() for route in plan.routes])
    for route in plan.routes:
        covers = [
            {"capability_id": c, "requirement": index}
            for c in ([] if route.refuses_sample_person or route.sent_to_person else caps_of.get(route.key(), []))
            for index in range(asked.get(c, 0))
        ]
        entries.append({"id": names[route.key()], "covers": covers})
    entries.append({"id": "test_capability_count_within_the_level_limit", "covers": []})
    entries.append({"id": "test_the_app_boots", "covers": []})
    entries += [{"id": name, "covers": []} for name in _fixed_names(_fixed_spec(fixed, plan)).values()]
    # Before the stories: it holds a build as a route's test does, so it may not be the one that time cuts off.
    entries += [{"id": ODD_TEST_ID, "covers": []}] if _takes_a_value(plan) else []
    entries += [{"id": qa_story.test_name(story.id), "covers": list(story.covers)} for story in stories]
    # Last, so that where time runs short every route and story had its turn.
    entries += [{"id": name, "covers": []} for name in _test_names(_twice(plan), qa_story.TWICE_LEAD).values()]
    return entries


# ---- the generated pytest module -------------------------------------------

_PREAMBLE = '''\
"""Generated by the Factory QA Tester generator (qa_gen). Do not edit.

Chains run in-process against the built product, whichever way its web app is
called (ASGI or WSGI). The SPEC below is the only
product-specific data; the test bodies are general. Each route test makes what
the route needs first (the routes the plan says come first, the sign-in, the
records whose ids it carries), calls the route with the plan's sample request
and checks it for real. A route the plan marks as refusing the sample person
is checked for that refusal only, and so is one that takes a value only a
message carries: a made-up value must be refused.
"""
import inspect
import json
import os
import sys
import threading
from datetime import date, datetime, time, timedelta, timezone

import httpx
import pytest
import time_machine
from starlette.testclient import TestClient

SPEC = json.loads(__SPEC__)
ROUTES = {route["key"]: route for route in SPEC["routes"]}
#: The hour, in UTC, at which each test begins: from UTC-10 to UTC+13 it is the same date everywhere.
START_HOUR = 10
#: ``start``: when this test began, on its own clock; ``travel``: what moves that clock; ``day``: how many days on it is.
CLOCK = {"day": 0}


__MOMENTS__

class _NotReady(Exception):
    """Something the route needs first did not succeed; the route was not run."""

    refused = False


def _now():
    """The time on this test's clock: a day told in a sample or a story is told from here."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def _first_moment():
    first = SPEC["clock_start"]
    day = date.fromisoformat(first) if first else datetime.now(timezone.utc).date()
    return datetime.combine(day, time(START_HOUR), tzinfo=timezone.utc)


def _wait_until(day):
    """Move the clock so that a step is ``day`` days after one of the start; it never goes back.
    Whether it moved. The seconds since the start stay: what was made then has waited the whole time."""
    if day <= CLOCK["day"]:
        return False
    CLOCK["travel"].shift(timedelta(days=day - CLOCK["day"]))
    CLOCK["day"] = day
    return True


def _clock_facts(route, payload):
    """After the clock was moved: the real time, the test's, and the reply's datetimes that lie
    nearer to the real one, as they do where a product takes its time from a clock of another
    program. Facts for whoever judges a story that did not hold; nothing is decided here."""
    if not CLOCK["day"]:
        return {}
    real, here = time_machine.escape_hatch.datetime.datetime.now(timezone.utc), datetime.now(timezone.utc)
    nearer = []
    for record in payload if isinstance(payload, list) else [payload]:
        for name, kind in route["reply_types"].items() if isinstance(record, dict) else ():
            said = moment(record.get(name)) if kind == "datetime" else None
            if said is not None and abs(said - real) < abs(said - here) and name not in nearer:
                nearer.append(name)
    return {"real_time": real.isoformat(), "test_time": here.isoformat(), "nearer_to_real": nearer}


class _Inside:
    """How many calls are inside the product at the same moment, counted where a call enters it
    and where it leaves. What the client measures from outside is no proof of that."""

    def __init__(self):
        self.lock, self.now, self.most = threading.Lock(), 0, 0

    def __enter__(self):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)

    def __exit__(self, *_exc):
        with self.lock:
            self.now -= 1


INSIDE = _Inside()


class _Away:
    """The client's part of a call: while it hands the request over or takes the answer the
    product is not at work, and a client that gives way there would look like two calls inside."""

    def __enter__(self):
        INSIDE.__exit__()

    def __exit__(self, *_exc):
        INSIDE.__enter__()


def _load_app(data_dir):
    os.environ[SPEC["data_dir_setting"]] = str(data_dir)
    module_name, _, attr = SPEC["app_entry"].partition(":")
    import importlib

    return getattr(importlib.import_module(module_name), attr)


def _client_for(app):
    """A client that calls the app in this process. How the app is called is
    read from the app itself: one whose call is a coroutine takes the ASGI
    client; any other is called the WSGI way. Both clients send and answer
    alike."""
    call = app if inspect.isfunction(app) else getattr(type(app), "__call__", None)
    if inspect.iscoroutinefunction(call):
        async def counted(scope, receive, send):
            if scope["type"] != "http":
                return await app(scope, receive, send)

            async def hear():
                with _Away():
                    return await receive()

            async def say(message):
                with _Away():
                    await send(message)

            with INSIDE:
                await app(scope, hear, say)

        return TestClient(counted, raise_server_exceptions=False)

    def counted_wsgi(environ, start_response):
        with INSIDE:
            answer = app(environ, start_response)
            try:
                return list(answer)
            finally:
                getattr(answer, "close", lambda: None)()

    return httpx.Client(
        transport=httpx.WSGITransport(app=counted_wsgi, raise_app_exceptions=False), base_url="http://testserver"
    )


@pytest.fixture()
def client(tmp_path):
    folder = tmp_path / "qa_data"
    folder.mkdir()
    start = _first_moment()
    with time_machine.travel(start, tick=True) as travel:
        CLOCK.update(start=start, travel=travel, day=0)
        with _client_for(_load_app(folder)) as running:
            yield running


def _payload(reply):
    try:
        return reply.json()
    except ValueError:
        return None


def _fill(path, ids):
    for name, value in ids.items():
        path = path.replace("{" + name + "}", str(value))
    return path


def _body(route, ids):
    """The plan's sample request, with each id the route carries filled in. A
    field that is a parameter of the route's own path travels in the path, so
    it is no part of what is sent beside it."""
    out = {name: value for name, value in route["sample"].items() if name not in route["in_path"]}
    for field in route["id_sources"]:
        if field in route["request"] and field not in route["in_path"]:
            out[field] = ids[field]
    return resolved(out, route["request_types"], _now())


#: What this test called, in order. ``as_planned``: with the plan's own sample and sign-in.
CALLS = []


def _send(client, route, ids, body, headers, as_planned=True):
    reply = _sent(client, route, ids, body, headers)
    _note(route, ids, body, reply, as_planned)
    return reply


def _note(route, ids, body, reply, as_planned, **more):
    CALLS.append({"call": route["key"], "address": _fill(route["path"], ids), "sent": body, "status": reply.status_code,
                  "answered": reply.text[:400], "as_planned": as_planned, **more, **_clock_facts(route, _payload(reply))})


def _send_at_once(client, route, ids, body, headers, times):
    """The same call ``times`` times, let go together: the replies, and how many of the calls
    were inside the product at the same moment. ``body`` may be a list with one for each."""
    bodies = body if isinstance(body, list) else [body] * times
    replies, broken, start = [None] * times, [], threading.Barrier(times)

    def one(n):
        try:
            start.wait()
            replies[n] = _sent(client, route, ids, bodies[n], headers)
        except BaseException as exc:
            broken.append(exc)

    INSIDE.most, turn = INSIDE.now, sys.getswitchinterval()
    threads = [threading.Thread(target=one, args=(n,), daemon=True) for n in range(times)]
    sys.setswitchinterval(1e-5)  # the calls take turns often, as many people on a busy machine do
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(turn)
    if broken:
        raise broken[0]
    for sent, reply in zip(bodies, replies):
        _note(route, ids, sent, reply, False, at_once=times, inside_together=INSIDE.most)
    return replies, INSIDE.most


def _taken(route, answers, sent):
    """How many of the calls the product took. Those it answered with one and the same new record
    are one. The record the call was sent to, by its id, says nothing of that: there each call counts."""
    took = [_payload(a) for a in answers if a.status_code < 400]
    ids = [said.get(route["id_field"]) if isinstance(said, dict) and route["id_field"] else None for said in took]
    ids = [None if str(one) in {str(value) for value in sent.values()} else one for one in ids]
    return len({str(one) for one in ids if one is not None}) + sum(one is None for one in ids)


def _words(reply):
    """The answer's words on one line. A cut is marked: what covers a sealed value looks for it there."""
    words = " ".join(reply.text.split())
    return words if len(words) <= 200 else words[:200] + "..."


def _sent(client, route, ids, body, headers):
    kwargs = {"headers": headers}
    if body:
        how = route["sent_as"]
        if how == "json":
            kwargs["json"] = body
        elif how == "query":
            kwargs["params"] = body
        elif how == "form":
            kwargs["data"] = body
        else:
            files = {
                f: (body[f]["filename"], body[f]["content"].encode("utf-8"))
                for f in route["file_fields"] if body.get(f) is not None  # a story sends null where the call carries no file
            }
            if files:
                kwargs["files"] = files
            data = {f: v for f, v in body.items() if f not in route["file_fields"]}
            if data:
                kwargs["data"] = data
    return client.request(route["method"], _fill(route["path"], ids), **kwargs)


def _headers_for(client, route, chain):
    """The headers a request to ``route`` carries: none for an open route or the
    sign-in itself; else the sign-in, made once per test. A sign-in that is a
    cookie is kept by the test client; a token is carried as the plan declares."""
    if route["open"] or route["is_sign_in"] or not SPEC["sign_in_route"]:
        return {}
    if "headers" not in chain:
        signed = _made(client, SPEC["sign_in_route"], chain)
        credential = SPEC["credential"]
        headers = {}
        if credential:
            token = signed.get(credential["reply_field"]) if isinstance(signed, dict) else None
            if not isinstance(token, str) or not token:
                raise _NotReady(
                    "the sign-in reply carries no " + repr(credential["reply_field"]) + " to sign requests with"
                )
            scheme = credential["scheme"]
            headers = {credential["header"]: (scheme + " " + token) if scheme else token}
        chain["headers"] = headers
    return chain["headers"]


def _ids_for(client, key, chain):
    """Call what ``key`` needs first, and return the ids it carries, each taken
    from the reply of the route the plan says makes that record."""
    route = ROUTES[key]
    for first in route["needs_first"]:
        _made(client, first, chain)
    ids = {name: "qa-made-up" for name in route["sent_to_person"] if name in route["in_path"]}
    for name, source in route["id_sources"].items():
        made = _made(client, source["from_route"], chain)
        value = made.get(source["field"]) if isinstance(made, dict) else None
        if value is None:
            raise _NotReady(source["from_route"] + " returned no " + repr(source["field"]) + " to carry")
        ids[name] = value
    return ids


def _made(client, key, chain):
    """Call ``key`` once in this test, after what it needs, and return its reply."""
    if key in chain["made"]:
        return chain["made"][key]
    route = ROUTES[key]
    headers = _headers_for(client, route, chain)
    ids = _ids_for(client, key, chain)
    reply = _send(client, route, ids, _body(route, ids), headers)
    if reply.status_code >= 400:
        not_ready = _NotReady(key + ", which must come first, answered " + str(reply.status_code) + ": " + _words(reply))
        not_ready.refused = reply.status_code < 500
        raise not_ready
    chain["made"][key] = _payload(reply)
    return chain["made"][key]


def _type_ok(value, type_name):
    if type_name == "whole_number":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name in ("text", "date", "datetime"):
        return isinstance(value, str)
    if type_name == "id_ref":
        return isinstance(value, (str, int)) and not isinstance(value, bool)
    if type_name == "list":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    return True


def _check_reply(key, route, payload):
    """Where the plan declares reply fields, the reply is an object or a list of objects, and each
    carries every declared field at its type. A field that is null, and a list with nothing in it,
    show nothing: what is not shown so is returned, to be told."""
    if not route["reply_types"]:
        return []
    records = payload if isinstance(payload, list) else [payload]
    assert all(isinstance(record, dict) for record in records), (
        f"{key} answered {_told(payload)}; its declared fields ({', '.join(sorted(route['reply_types']))}) come in an object or a list of objects"
    )
    if not records:
        return [f"{key} answered an empty list, which shows none of its declared fields"]
    unseen = []
    for record in records:
        for field, type_name in route["reply_types"].items():
            assert field in record, f"{key} reply does not carry the declared field {field!r}"
            if record[field] is None:
                unseen.append(f"{key} reply field {field!r} is null, which shows nothing of it")
                continue
            assert _type_ok(record[field], type_name), f"{key} reply field {field!r} is not {type_name}"
    return list(dict.fromkeys(unseen))


def _check_read_back(client, key, route, ids, body, payload, chain):
    read = SPEC["read_of"].get(key)
    if not read or not route["id_field"] or not isinstance(payload, dict):
        return
    new_id = payload.get(route["id_field"])
    assert new_id is not None, f"{key} returned no {route['id_field']!r} for the record it made"
    reader = ROUTES[read["route"]]
    chain["made"][key] = payload
    reader_ids = _ids_for(client, read["route"], chain)
    reply = _send(client, reader, reader_ids, {}, _headers_for(client, reader, chain))
    assert reply.status_code == 200, f"{key}'s record could not be read back ({reply.status_code})"
    stored = _payload(reply)
    assert isinstance(stored, dict), f"{key}'s record was read back as {_told(stored)}, not as a record"
    for field, value in body.items():
        if field in route["file_fields"] or field not in reader["reply"] or field not in stored:
            continue
        same = stored[field] == value or _same(stored[field], value, route["request_types"].get(field))
        assert same, f"{key}: the {field!r} that was sent was not read back"


def _not_refused(reply, codes, whom):
    """What is wrong with an answer that must refuse ``whom`` with one of ``codes``; "" when nothing is."""
    if reply.status_code in codes:
        return ""
    if 400 <= reply.status_code < 500:
        named = ", ".join(map(str, codes[:-1])) + " or " + str(codes[-1])
        return f"refused {whom} with {reply.status_code}; this refusal is answered with {named}"
    return f"did not refuse {whom} ({reply.status_code})"


def _exercise(client, key):
    """Make what the route needs, call it, and check it."""
    route = ROUTES[key]
    chain = {"made": {}}
    try:
        headers = _headers_for(client, route, chain)
        ids = _ids_for(client, key, chain)
    except _NotReady as exc:
        pytest.skip(f"not run: {exc}")
    body = _body(route, ids)
    reply = _send(client, route, ids, body, headers)
    if route["refuses_sample_person"]:
        fault = _not_refused(reply, SPEC["person_refusal_statuses"], "the signed-in sample person")
        assert not fault, f"{key} {fault}"
        client.cookies.clear()
        no_auth = _send(client, route, ids, body, {}, as_planned=False)
        fault = _not_refused(no_auth, SPEC["refusal_statuses"], "a request with no sign-in")
        assert not fault, f"{key} {fault}"
        return
    if route["sent_to_person"]:
        assert 400 <= reply.status_code < 500, (
            f"{key} answered {reply.status_code} to a made-up {', '.join(route['sent_to_person'])}; it must be refused"
        )
        return
    assert reply.status_code < 400, f"{key} answered {reply.status_code} to the plan's sample request: {_words(reply)}"
    payload = _payload(reply)
    unseen = _check_reply(key, route, payload)
    _check_read_back(client, key, route, ids, body, payload, chain)

    for required in route["required"]:
        if required not in body:
            continue
        short = {k: v for k, v in body.items() if k != required}
        refused = _send(client, route, ids, short, headers, as_planned=False)
        assert 400 <= refused.status_code < 500, (
            f"{key}: a request missing the required {required!r} was not refused ({refused.status_code})"
        )

    for field, allowed in route["fixed_set"].items():
        if field not in body:
            continue
        outside = "qa-not-in-the-set"
        while outside in allowed:
            outside += "-x"
        refused = _send(client, route, ids, {**body, field: outside}, headers, as_planned=False)
        assert 400 <= refused.status_code < 500, (
            f"{key}: a {field!r} outside its fixed set was not refused ({refused.status_code})"
        )

    if not route["open"] and not route["is_sign_in"]:
        client.cookies.clear()
        no_auth = _send(client, route, ids, body, {}, as_planned=False)
        fault = _not_refused(no_auth, SPEC["refusal_statuses"], "a request with no sign-in")
        assert not fault, f"{key} {fault}"
    if unseen:  # everything it was asked held; what its reply should show was not there to see
        pytest.skip("not run: " + "; ".join(unseen))


#: How often a call that makes a record is sent at the same moment.
AT_ONCE = 4


def _each_its_own(route, body):
    """The same request for several records: a text the user writes begins with another number in each."""
    free = [name for name, value in body.items() if isinstance(value, str) and route["request_types"].get(name) == "text"
            and name not in route["id_sources"] and name not in route["fixed_set"]]
    return [{**body, **{name: f"{n}{body[name]}" for name in free}} for n in range(1, AT_ONCE + 1)] if free else []


def _twice(client, key):
    """What the product says it took, it has. The call that makes a record is sent several times
    at the same moment; how many the product takes is its own affair, and each record it
    answered with must be there afterwards, as it was sent. Where it takes no two that are alike,
    or gives them one id, nothing is shown: then as many that differ are sent."""
    route, chain = ROUTES[key], {"made": {}}
    try:
        headers, ids = _headers_for(client, route, chain), _ids_for(client, key, chain)
    except _NotReady as exc:
        pytest.skip(f"not run: {exc}")
    body = {**_body(route, ids), **{n: v for n, v in ids.items() if n not in route["in_path"]}}
    apart = []
    for bodies in filter(None, ([body] * AT_ONCE, _each_its_own(route, body))):
        answers, together = _send_at_once(client, route, ids, bodies, headers, AT_ONCE)
        codes = ", ".join(str(code) for code in sorted(a.status_code for a in answers))
        done = f"{key}, sent {AT_ONCE} times at once{'' if bodies[0] == bodies[1] else ', each its own,'} and answered {codes}"
        for answer in answers:
            assert answer.status_code < 500, f"{done}: {_words(answer)}"
        took = [(sent, _payload(a)) for sent, a in zip(bodies, answers) if a.status_code < 400 and isinstance(_payload(a), dict)]
        for sent, payload in took:
            try:
                _check_read_back(client, key, route, ids, sent, payload, chain)
            except _NotReady as exc:
                pytest.skip(f"not run: {exc}")
            except AssertionError as exc:
                raise AssertionError(f"{done}. A record it said it took is not there: {exc}") from None
        if together > 1 and _taken(route, answers, ids) > 1:
            return
        apart.append(f"{done}; " + ("no two were taken as two" if together > 1 else "no two were inside the product together"))
    pytest.skip("not run: " + "; ".join(apart))


def _same(one, other, type_name):
    """Whether two values are the same as the plan types the field: figures by
    amount, a datetime by the moment it means, anything else (a reference, a
    name, a date) exactly as written."""
    if type_name in ("number", "whole_number"):
        figures = [v for v in (one, other) if isinstance(v, (int, float)) and not isinstance(v, bool)]
        return len(figures) == 2 and abs(one - other) < 0.005
    if type_name == "datetime" and moment(one) is not None:
        return moment(one) == moment(other)
    return type(one) is type(other) and one == other


#: Where the number of calls that a product took of those sent at once is kept, beside the replies.
TAKEN = " taken"


def _unmet(want, reply, replies, types):
    """What the reply shows in place of what the step expects, or None. A route
    that answers with a bare list of records shows it when one of them does."""
    if isinstance(reply, list):
        said = [_unmet(want, record, replies, types) for record in reply]
        return None if None in said else f"none of the {len(reply)} records shows it: " + "; ".join(said[:3])
    got = reply.get(want["field"]) if isinstance(reply, dict) else None
    field, kind = repr(want["field"]), types.get(want["field"])
    if "count" in want:
        held = len(got) if isinstance(got, list) else None
        return None if held == want["count"] else f"{field} holds {held} records, not {want['count']}"
    if "equals" in want:
        right = at(want["equals"], kind, _now())
        if kind == "datetime" and isinstance(want["equals"], dict) and "time" not in want["equals"]:
            # A day without its hour is that day: the second at which it is read here is nobody's rule.
            seen, meant = moment(got), moment(right)
            if seen is not None and seen.astimezone(timezone.utc).date() == meant.date():
                return None
        return None if _same(got, right, kind) else f"{field} is {got!r}, not {right!r}"
    if "per_taken" in want:
        ref = want["per_taken"]
        taken, held = replies[ref["step"]][TAKEN], len(got) if isinstance(got, list) else got
        right = ref["start"] + ref["each"] * taken
        return None if _same(held, right, "number") else f"{field} shows {held!r}, not {right!r}: the product took {taken} of the calls sent at once"
    ref = want.get("same_as") or want["differs_from"]
    was = replies[ref["step"]]
    gone = [] if isinstance(reply, dict) and want["field"] in reply else [f"{field} is not in the reply"]
    gone += [] if ref["field"] in was else [f"{ref['field']!r} was not in the reply of step {ref['step']!r}"]
    if gone:  # what is not there shows neither that it is the same nor that it changed
        return "; ".join(gone) + ", so nothing can be compared"
    before = was[ref["field"]]
    if "same_as" in want:
        return None if _same(got, before, kind) else f"{field} is {got!r} and was {before!r}; it must be the same"
    return f"{field} is still {got!r}; it must have changed" if _same(got, before, kind) else None


class _People:
    """Who does each step: the person of the plan's sample sign-in, signed in
    before the story starts, or one a step signed in by name. Each keeps their
    own token and cookies."""

    def __init__(self, client, chain):
        self.client, self.known, self.chain = client, {None: {"headers": {}, "cookies": httpx.Cookies()}}, chain
        self.guarded = next((r for r in SPEC["routes"] if not r["open"] and not r["is_sign_in"]), None)
        self.waited, self.sign_ins = set(), {}
        if self.guarded is not None:
            self._keep(None, _headers_for(client, self.guarded, chain))

    def _keep(self, name, headers):
        self.known[name] = {"headers": headers, "cookies": httpx.Cookies(self.client.cookies)}
        self.waited.discard(name)

    def time_passed(self):
        """Nobody sits before the page for days: who comes back signs in again."""
        self.waited = set(self.known)

    def come_back(self, name):
        """Sign ``name`` in again, the way they signed in first, when time has passed since. What
        the product said when it refused them; empty when they are in."""
        if name not in self.waited or not SPEC["sign_in_route"]:
            return ""
        self.client.cookies = httpx.Cookies()
        if name is None:
            self.chain.pop("headers", None)
            self.chain["made"].pop(SPEC["sign_in_route"], None)
            if self.guarded is not None:
                self._keep(None, _headers_for(self.client, self.guarded, self.chain))
            return ""
        route, ids, body = self.sign_ins[name]
        reply = _send(self.client, route, ids, body, {}, as_planned=False)
        said = f"{name} came back and could not sign in again ({reply.status_code}): {_words(reply)}"
        assert reply.status_code < 500, said
        if reply.status_code >= 400:
            return said
        self.signed_in(name, _payload(reply))
        return ""

    def headers(self, name, route):
        """The client carries this person's cookies from here on, and the
        request their token unless the route is open or the sign-in itself."""
        self.client.cookies = self.known[name]["cookies"]
        return {} if route["open"] or route["is_sign_in"] else self.known[name]["headers"]

    def signed_in(self, name, reply):
        headers, credential = {}, SPEC["credential"]
        if credential:
            token = reply.get(credential["reply_field"]) if isinstance(reply, dict) else None
            assert isinstance(token, str) and token, f"the sign-in of {name} carries no {credential['reply_field']!r}"
            headers = {credential["header"]: " ".join(p for p in (credential["scheme"], token) if p)}
        self._keep(name, headers)


def _story_ids(client, route, step, chain, replies, walked):
    """The ids a story's step carries: those it names, from an earlier reply;
    any other from the last reply of the route the plan says makes the record.
    A route the plan says must come first, or that makes such a record, and
    that no step has called yet, is called once by the sample person. Before a
    step that must or may be refused only the records it carries are made: what is
    missing may be the very reason it must be refused. A route that must come
    first and is refused stops nothing: the story's own steps may have done its
    work another way, and the step itself then shows whether they did."""
    for first in route["needs_first"] if step["outcome"] == "works" else ():
        try:
            _made(client, first, chain)
        except _NotReady as exc:
            if not exc.refused:
                raise
            walked.append(str(exc))
    ids = {name: "qa-made-up" for name in route["sent_to_person"] if name in route["in_path"]}
    ids.update({name: replies[ref["step"]].get(ref["field"]) for name, ref in step["ids"].items()})
    for name, source in route["id_sources"].items():
        if name not in ids:
            made = _made(client, source["from_route"], chain)
            ids[name] = made.get(source["field"]) if isinstance(made, dict) else None
    lost = sorted(name for name, value in ids.items() if value is None)
    if lost:
        raise _NotReady("no earlier reply carries an id for " + ", ".join(lost))
    return ids


def _not_its_refusal(step, reply):
    """What is wrong with the answer to a step that must be refused; "" when it is refused for a
    reason of its own. 404 says the record or the route was not found, so nothing was asked of the
    rule. 422 says the request was not taken as sent: the refusal of values the step sends of its
    own, and no refusal of a step that sends only the plan's sample, which the route's test sends."""
    code = reply.status_code
    if not 400 <= code < 500:
        return f"answered {code}; it must be refused: {_words(reply)}"
    if code != 404 and (code != 422 or step["send"]):
        return ""
    why = "the record or the route was not found" if code == 404 else "the plan's own sample was not taken"
    return f"answered {code}, which is no refusal of the step: {why}: {_words(reply)}"


def _is_made(chain, call, answers):
    """A record the product took of a call that it might have refused is made: what must come
    first of a later step is not made once more. One that was made before stays the one meant."""
    for answer in answers:
        if answer.status_code < 400:
            chain["made"].setdefault(call, _payload(answer))


def _tell(client, story):
    """Run a story's steps in order on one product and check what each expects.
    A step that is not in the story but that the plan says must come first is
    made once, by the sample person, as in a route test."""
    chain, replies, walked, apart = {"made": {}}, {}, [], []
    try:
        people = _People(client, chain)
    except _NotReady as exc:
        pytest.skip(f"not run: {exc}")
    for step in story["steps"]:
        route, who = ROUTES[step["call"]], step.get("person")
        if _wait_until(step["days_later"]):
            people.time_passed()
            walked.append(f"{CLOCK['day']} days after the start")
        try:
            if not step["keeps_sign_in"]:
                people.come_back(None)
                shut_out = people.come_back(who)
                if shut_out and step["outcome"] != "works":  # the step was never called: nothing of it is shown
                    pytest.skip(f"not run: {step['call']} was not called: {shut_out}")
                assert not shut_out, shut_out
            people.headers(None, route)
            ids = _story_ids(client, route, step, chain, replies, walked)
        except _NotReady as exc:
            pytest.skip(f"not run: {exc}")
        body = {**_body(route, ids), **{n: v for n, v in ids.items() if n not in route["in_path"]},
                **resolved(step["send"], route["request_types"], _now())}
        done = step["call"] + (f" as {who}" if who else "")
        after = f" (after {', '.join(walked)})" if walked else ""
        times = step["at_once"]
        if times > 1:
            answers, together = _send_at_once(client, route, ids, body, people.headers(who, route), times)
            codes = ", ".join(str(code) for code in sorted(answer.status_code for answer in answers))
            for answer in answers:
                assert answer.status_code < 500, f"{done}, {times} times at once, answered {answer.status_code}: {_words(answer)}{after}"
            replies[step["name"]] = {TAKEN: _taken(route, answers, ids)}
            _is_made(chain, step["call"], answers)
            walked.append(f"{done}, {times} times at once, {together} of them inside the product together, answered {codes}")
            if together < 2:
                apart.append(f"{done}: of {times} calls sent at once no two were inside the product together")
            continue
        reply = _send(client, route, ids, body, people.headers(who, route), as_planned=False)
        if step["outcome"] == "refused":
            fault = _not_its_refusal(step, reply)
            assert not fault, f"{done} {fault}{after}"
            walked.append(f"{done}, refused with {reply.status_code}")
            continue
        if step["outcome"] == "either":
            assert reply.status_code < 500, f"{done} answered {reply.status_code}: {_words(reply)}{after}"
            walked.append(f"{done}, answered {reply.status_code}")
            _is_made(chain, step["call"], [reply])
            continue
        assert reply.status_code < 400, f"{done} answered {reply.status_code}: {_words(reply)}{after}"
        payload = _payload(reply)
        replies[step["name"]] = payload if isinstance(payload, dict) else {}
        if step.get("signs_in"):
            people.signed_in(step["signs_in"], payload)
            people.sign_ins[step["signs_in"]] = (route, ids, body)
        else:
            chain["made"][step["call"]] = payload
        for want in step["expect"]:
            unmet = _unmet(want, payload, replies, route["reply_types"])
            assert unmet is None, f"{done}: {unmet}{after}"
        walked.append(done)
    if apart:  # nothing went wrong; what two inside the product together would do was not shown
        pytest.skip(SPEC["in_turn"] + "; ".join(apart))


#: What may arrive in place of a value of each type. None of it is right or wrong for a product:
#: it may take a value or refuse it. It may not break.
LONG = "x" * 5000
HUGE = ["9" * 30, "9" * 300]  # as text: a form sends a number so, and a plan may hold an amount as text
ODD = {
    "text": ["", " ", LONG, chr(0x0634) * 100, *HUGE, 7, None, ["x"]],
    "whole_number": [0, -1, 10 ** 30, *HUGE, 1.5, "seven", None],
    "number": [0, -1, 1e308, 10 ** 30, *HUGE, "seven", None],
    "boolean": ["seven", None],
    "date": ["0001-01-01", "9999-12-31", "seven", None],
    "datetime": ["0001-01-01T00:00:00+00:00", "9999-12-31T23:59:59+00:00", "seven", None],
    "list": [[], [None], "seven", None],
    "object": [{}, "seven", None],
    "id_ref": ["qa-made-up", 0, -1, LONG, None],
    "file": [{"filename": "empty.txt", "content": ""}, {"filename": "x" * 300 + ".txt", "content": "x"}],
}


def _odd_values(route, field, in_path):
    """The values tried in ``field``, by its declared type; an id where the plan types none. In a
    path, and where the fields travel as text, only what can be written as text. A file is tried
    under the name of the plan's own sample too: a product that takes files by their name or kind
    refuses any other name before it reads the file."""
    values = ODD[route["request_types"].get(field, "id_ref")]
    name = (route["sample"].get(field) or {}).get("filename", "") if field in route["file_fields"] else ""
    if name:
        kind = name[name.rfind("."):] if "." in name else ""
        values = [*values, {"filename": name, "content": ""}, {"filename": "x" * 300 + kind, "content": route["sample"][field]["content"]}]
    if in_path:
        return [str(value) for value in values if isinstance(value, (str, int, float)) and str(value).strip()]
    if route["sent_as"] != "json" and field not in route["file_fields"]:
        return [value for value in values if isinstance(value, (str, int, float))]
    return values


def _told(value):
    """What was sent, in short. A file is told by its name and by what it held: that it was empty is the point of it."""
    if isinstance(value, dict) and "filename" in value:
        name, held = value["filename"], value["content"]
        return f"a file of {len(held)} letters named {_told(name)}" if held else f"an empty file named {json.dumps(name, ensure_ascii=False)}"
    said = json.dumps(value, default=str, ensure_ascii=False)
    return said if len(said) <= 40 else f"{said[:40]}... ({len(value) if isinstance(value, str) else len(said)} letters)"


class _Raised:
    """What stands for the answer of a product that raised where a server answers 500."""

    def __init__(self, exc):
        self.status_code, self.text = 500, f"{type(exc).__name__}: {exc}"

    def json(self):
        raise ValueError(self.text)


def _odd_call(client, route, at, sent, headers):
    """The answer to one call; ``_Raised`` where the product raised; None where the call never
    reached the product, because the client could not send it."""
    INSIDE.most = INSIDE.now
    try:
        return _sent(client, route, at, sent, headers)
    except Exception as exc:
        return _Raised(exc) if INSIDE.most > INSIDE.now else None


def _own(route, body, field, n):
    """``body`` as a record of its own: each text the user writes, but ``field``, begins with ``n``."""
    free = [name for name, value in body.items() if isinstance(value, str) and route["request_types"].get(name) == "text"
            and name != field and name not in route["id_sources"] and name not in route["fixed_set"]]
    return {**body, **{name: f"{n}{body[name]}" for name in free}}


def _odd(client):
    """Whatever arrives in place of a value, the product answers: it takes it or it refuses it, and
    it never breaks (an answer of 500 or more, or a call that raises). One product for all the
    routes. First all that the routes need is made as the plan says, by the person the tests sign
    in, so that nothing sent afterwards takes that person's place. Then each field of each route
    gets each value of ``ODD`` in turn, the other fields as the plan's sample has them; where that
    is answered 409 the sample's own values are taken, and it is sent once more as a record of
    its own. The sign-in comes last: what it refuses may make the next try wait."""
    chain, ready, waited, broke, tried = {"made": {}}, {}, [], [], 0
    for key, route in ROUTES.items():
        if route["request"] or route["in_path"]:
            try:
                ready[key] = (_headers_for(client, route, chain), _ids_for(client, key, chain))
            except _NotReady as exc:
                waited.append(f"{key}: {exc}")
    for key in sorted(ready, key=lambda one: ROUTES[one]["is_sign_in"]):
        route, (headers, ids) = ROUTES[key], ready[key]
        body = _body(route, ids)
        fields = [(f, False) for f in route["request"] if f not in route["in_path"]] + [(f, True) for f in route["in_path"]]
        for field, in_path in fields:
            for value in _odd_values(route, field, in_path):
                at = {**ids, field: value} if in_path else ids
                for sent in [body] if in_path else [{**body, field: value}, {**_own(route, body, field, tried), field: value}]:
                    answer = _odd_call(client, route, at, sent, headers)
                    if answer is None:
                        break
                    tried += 1
                    if answer.status_code >= 500:
                        how = f"raised {answer.text} on" if isinstance(answer, _Raised) else f"answered {answer.status_code} to"
                        broke.append((route, at, {field: _told(value)}, answer, f"{key} {how} {field}={_told(value)}"))
                    if answer.status_code != 409:
                        break
    for route, at, sent, answer, _said in broke:  # last: the test ends on a call the plan did not ask for
        _note(route, at, sent, answer, False)
    assert not broke, f"{len(broke)} of {tried} calls broke the product: " + "; ".join(said for *_call, said in broke)
    if not tried:
        pytest.skip("not run: " + "; ".join(waited))


def _made_up_proof(client, key, field):
    """A proof only whoever deploys the product holds: the route refuses every other value, an
    empty one too. That it takes the right one is shown by the route's own test."""
    route, chain = ROUTES[key], {"made": {}}
    try:
        headers, ids = _headers_for(client, route, chain), _ids_for(client, key, chain)
    except _NotReady as exc:
        pytest.skip(f"not run: {exc}")
    body = _body(route, ids)
    for other in (str(body[field]) + "-x", ""):
        answer = _send(client, route, ids, {**body, field: other}, headers, as_planned=False)
        assert 400 <= answer.status_code < 500, (
            f"{key} was sent {other!r} as {field!r}, which is not what the deploy setting holds, and answered "
            f"{answer.status_code}; it must refuse"
        )


def test_capability_count_within_the_level_limit():
    assert SPEC["capability_count"] <= SPEC["max_capabilities"], (
        f"the plan maps {SPEC['capability_count']} capabilities, over the level limit of {SPEC['max_capabilities']}"
    )


def test_the_app_boots(client):
    assert client is not None
'''


def _module_text(spec: Dict[str, Any]) -> str:
    preamble = _PREAMBLE.replace("__MOMENTS__", moments.source()).replace("__SPEC__", repr(json.dumps(spec, sort_keys=True)))
    names = _test_names([route["key"] for route in spec["routes"]])
    tests = [
        f"\n\ndef {names[route['key']]}(client):\n    _exercise(client, {route['key']!r})\n"
        for route in spec["routes"]
    ]
    tests += [
        f"\n\ndef {qa_story.test_name(story['id'])}(client):\n    _tell(client, SPEC['stories'][{index}])\n"
        for index, story in enumerate(spec["stories"])
    ]
    tests += [
        f"\n\ndef {name}(client):\n    _twice(client, {key!r})\n"
        for key, name in _test_names(spec["twice"], qa_story.TWICE_LEAD).items()
    ]
    tests += [
        f"\n\ndef {name}(client):\n    {use['runs']}(client, {use['route']!r}, {use['field']!r})\n"
        for use, name in zip(spec["fixed"], _fixed_names(spec["fixed"]).values())
    ]
    tests += [f"\n\ndef {ODD_TEST_ID}(client):\n    _odd(client)\n"] if spec["odd"] else []
    return preamble + "".join(tests)


# ---- the entry -------------------------------------------------------------


def generate_testing(
    plan: WorkPlan,
    order: architect_order.ArchitectOrder,
    level_id: str,
    seed: str,
    stories: Sequence[qa_story.Story] = (),
    clock_start: Optional[str] = None,
    fixed: Sequence[FixedUse] = (),
) -> GeneratedTests:
    """The code-written Testing List for ``plan`` at ``level_id``, with the
    Architect's ``stories`` (already checked against the plan) and his answers on
    the fixed tests (``fixed``); ``clock_start`` as in ``_spec``. Refuses and
    holds (``QaGenRefused``) when the plan lacks what the generator needs."""
    if level_id not in levels.level_ids():
        raise QaGenError(f"unknown build level {level_id!r}")
    reasons = _missing(plan)
    if reasons:
        raise QaGenRefused("the approved plan cannot drive the QA generator: " + "; ".join(reasons))
    spec = _spec(plan, order, level_id, seed, stories, clock_start, fixed)
    return GeneratedTests(module_text=_module_text(spec), manifest=_manifest(plan, order, level_id, stories, fixed))


def generated_fingerprint(module_text: str, manifest: List[Dict[str, Any]]) -> str:
    """A stable sha256 of the generated module and manifest, folded into the QA
    brief's fingerprint so the seal covers the code-written tests too."""
    body = json.dumps({"module": module_text, "manifest": manifest}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()

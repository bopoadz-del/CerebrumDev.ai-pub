"""The level checks: what a product must pass at each build level.

The checks are data (``standards/level_checks.json``). This module loads and
validates that file, selects the checks that apply to a product at a level,
and runs the Prototype checks against a product that is already running. It
never starts the product, builds an image or calls a model.

A check reads only facts: the WorkPlan, the Writer's close declaration
(``CloseDeclaration``), the product folder and the running product's answers.
It never finds a route or a file by its name or by words in it: every route
and file it touches is one the plan lists or the declaration names.

Each check run gives one typed ``CheckResult``: passed or failed with the
measured fact, or not checked with the reason. A check with no runner yet is
"not checked, owed", never passed. A declaration field a check needs and the
Writer did not give is a failed check naming the field.
"""

from __future__ import annotations

import ast
import fnmatch
import http.client
import itertools
import json
import re
import shlex
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Callable, Dict, FrozenSet, Iterator, List, Literal, Optional, Tuple, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.factory.flow import levels, moments
from app.factory.flow.store import CONVERSATION, capability_class
from app.factory.flow.work_plan import Decision, Method, PlannedRoute, WorkPlan

SCHEMA = "level_checks.v1"
CHECKS_PATH = Path(__file__).resolve().parent / "standards" / "level_checks.json"
PATH_PARAMETER = re.compile(r"\{[^}]*\}")


class LevelChecksError(ValueError):
    """The level checks file is malformed, or a level is unknown."""


class Fact(str, Enum):
    """A fact about a product that decides whether a check applies."""

    ROUTES = "routes"
    WRITE_ROUTES = "write_routes"
    REQUEST_FIELDS = "request_fields"
    REQUIRED_FIELDS = "required_fields"
    FIXED_SET_FIELDS = "fixed_set_fields"
    CAPABILITIES = "capabilities"
    ASSISTANT = "assistant"
    FILES = "files"
    DOCUMENTS = "documents"
    STATED_SIZE = "stated_size"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StandsOn(_Strict):
    part: str = Field(min_length=1)
    words: str = Field(min_length=1)


class LevelCheck(_Strict):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    level: str = Field(min_length=1)
    applies_when: List[Fact] = Field(min_length=1)
    requirement: str = Field(min_length=1)
    measures: str = Field(min_length=1)
    stands_on: StandsOn
    needs: List[str]
    params: Dict[str, Union[int, str]]
    runner: Optional[str]


class Declared(_Strict):
    """What one close-declaration item is: a ``file`` or a ``route`` (or
    ``routes``) the plan itself provides, or a ``value`` known only at close."""

    kind: Literal["file", "route", "routes", "value"]
    what: str = Field(min_length=1)


class _ChecksFile(_Strict):
    schema_id: str = Field(alias="schema")
    note: str = Field(min_length=1)
    declares: Dict[str, Declared]
    checks: List[LevelCheck] = Field(min_length=1)


Text = Annotated[str, Field(min_length=1)]


class CloseDeclaration(_Strict):
    """What the Writer declares when it closes the product. A field left out
    (None) is a field the Writer did not declare; a declared text or command
    is never empty. Route fields hold a route key, ``"METHOD /path"``, as
    ``PlannedRoute.key()`` gives it; file fields hold a path relative to the
    product folder. ``credential_prefix`` alone may be empty (a bare token).

    The Pilot fields (``request_samples`` down) are the extra declarations the
    Pilot checks read. ``request_samples`` maps a route key to a request body
    the route accepts whole, so a check can change one thing and know the rest
    is valid. ``enum_values`` maps a route key to each of its fields that has a
    fixed set of values, each paired with one value outside the set.
    ``create_route`` and ``read_route`` are the routes that store a record and
    read it back (``read_route`` carries a path parameter for the id);
    ``id_field`` is the reply field that carries the stored record's id.
    ``notify_route`` is the route that sends one outbound notification.
    ``path_records`` maps the key of a route that carries path parameters to
    the key of the create route whose stored record's id fills them, so a
    route on one record is asked about a record of its own kind; where a route
    has parameters of different kinds (a record under a parent) it maps each
    parameter name to its own create route. A create route is paired the same
    way with its parent's. ``body_records`` does the same for a request FIELD
    that names another record (a task's ``project_id`` in its body): route key
    to field name to create route. ``sent_as`` says how a route's request
    fields are sent where that is not the usual way for its method: ``json``,
    ``form`` or ``query``.

    ``question_route`` is the route that takes a question for the assistant;
    ``no_model_reply`` is the field of its reply that says no AI model is
    connected and the value it then has, written ``field=value``."""

    sign_in_route: Optional[Text] = None
    credential_header: Optional[Text] = None
    credential_prefix: Optional[str] = None
    health_route: Optional[Text] = None
    page_route: Optional[Text] = None
    open_routes: Optional[List[Text]] = None
    start_command: Optional[List[Text]] = Field(default=None, min_length=1)
    store_setting: Optional[Text] = None
    ci_file: Optional[Text] = None
    test_command: Optional[List[Text]] = Field(default=None, min_length=1)
    dockerfile: Optional[Text] = None
    request_samples: Optional[Dict[Text, Dict[str, Any]]] = None
    enum_values: Optional[Dict[Text, Dict[str, Any]]] = None
    create_route: Optional[Text] = None
    read_route: Optional[Text] = None
    id_field: Optional[Text] = None
    notify_route: Optional[Text] = None
    path_records: Optional[Dict[Text, Union[Text, Dict[Text, Text]]]] = None
    body_records: Optional[Dict[Text, Dict[Text, Text]]] = None
    sent_as: Optional[Dict[Text, Literal["json", "form", "query"]]] = None
    question_route: Optional[Text] = None
    no_model_reply: Optional[Text] = None


class ProductIntake(_Strict):
    """What the user said about the product that a plan does not show."""

    has_documents: bool
    stated_size: Optional[int] = Field(ge=1)


class CheckResult(_Strict):
    check_id: str
    level: str
    status: Literal["passed", "failed", "not_checked"]
    measured: Optional[str] = None
    reason: Optional[str] = None

    @model_validator(mode="after")
    def _one_account(self) -> "CheckResult":
        if self.status == "not_checked":
            if not self.reason or self.measured is not None:
                raise ValueError("a check not checked carries a reason and no measured fact")
        elif not self.measured or self.reason is not None:
            raise ValueError("a passed or failed check carries the measured fact and no reason")
        return self


@dataclass(frozen=True)
class RunningProduct:
    """A product already running at ``base_url``. ``store_down_url`` is a
    second running copy started with its declared store setting pointing at a
    store that cannot be reached, or None when no such copy was started.

    Every check is given a product on an empty store: a check stores records,
    and a product that refuses a second record like the first would otherwise
    fail a later check for what an earlier one left behind. ``run_checks``
    asks its caller for a product per check for that reason.

    The Pilot checks need facts a static plan cannot carry, so the caller that
    started the product supplies them; a check whose fact is absent is not
    checked, owed, never a pass. ``callers`` are the credential values of
    distinct signed-in callers (``callers[0]`` the first, ``callers[1]`` a
    second customer kept apart from the first); each goes in the declared
    credential header. ``store_swapped_url`` is a second running copy started
    with its declared store setting pointing at a different reachable store;
    ``store_same_url`` is a second copy started with that setting pointing at
    the same store, so a check can show a stored record survives to another
    copy (and is not merely held in one process's memory).
    ``connector_receiver`` is the base URL of a receiver the check runs, which
    answers ``GET /received`` with ``{"count": <int>}`` deliveries seen."""

    plan: WorkPlan
    declaration: CloseDeclaration
    folder: Path
    base_url: str
    store_down_url: Optional[str]
    timeout: float
    callers: Tuple[str, ...] = ()
    store_swapped_url: Optional[str] = None
    store_same_url: Optional[str] = None
    connector_receiver: Optional[str] = None


@dataclass(frozen=True)
class Answer:
    status: int
    media_type: str
    size: int
    body: Optional[Any] = None


class ProbeFailed(RuntimeError):
    """The running product could not be reached."""


# ---------------------------------------------------------------- the file


def _level_rank(level_id: str) -> int:
    ids = levels.level_ids()
    if level_id not in ids:
        raise LevelChecksError(f"unknown level {level_id!r}; the levels are {', '.join(ids)}")
    return ids.index(level_id)


def _part_text(level_id: str, part: str) -> Optional[str]:
    for spec in levels.level(level_id)["specs"]:
        if spec["topic"] == part:
            return spec["text"]
    for item in levels.environment_items(level_id):
        if item["id"] == part:
            return item["text"]
    return None


def _check_entry(check: LevelCheck) -> Iterator[str]:
    _level_rank(check.level)
    text = _part_text(check.level, check.stands_on.part)
    if text is None:
        yield f"check {check.id!r} stands on {check.stands_on.part!r}, which level {check.level!r} does not have"
    elif check.stands_on.words not in text:
        yield f"check {check.id!r}: {check.stands_on.words!r} is not in {check.level} {check.stands_on.part!r}"
    for name in check.needs:
        if name not in CloseDeclaration.model_fields:
            yield f"check {check.id!r} needs {name!r}, which is not a field of the close declaration"
    if check.runner is not None and check.runner not in REGISTRY:
        yield f"check {check.id!r} names runner {check.runner!r}, which is not defined"
    for key in REGISTRY[check.runner][1] if check.runner in REGISTRY else ():
        if key not in check.params:
            yield f"check {check.id!r} has no param {key!r}, which its runner measures with"


def _parse_file(raw: Any) -> _ChecksFile:
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise LevelChecksError(f"level checks file is not schema {SCHEMA!r}")
    try:
        return _ChecksFile.model_validate(raw)
    except ValidationError as exc:
        raise LevelChecksError(f"level checks file is malformed: {exc}") from exc


def parse_checks(raw: Any) -> Tuple[LevelCheck, ...]:
    """Validate the parsed level checks file and return its checks in order."""
    parsed = _parse_file(raw)
    ids = [check.id for check in parsed.checks]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise LevelChecksError(f"level checks file repeats check id {', '.join(repeated)}")
    faults = [fault for check in parsed.checks for fault in _check_entry(check)]
    named = {check.runner for check in parsed.checks}
    faults += [f"runner {name!r} is named by no check" for name in sorted(set(REGISTRY) - named)]
    fields = set(CloseDeclaration.model_fields)
    faults += [f"declares lacks the close-declaration item {name!r}" for name in sorted(fields - set(parsed.declares))]
    faults += [f"declares names {name!r}, which is not a close-declaration item" for name in sorted(set(parsed.declares) - fields)]
    if faults:
        raise LevelChecksError("; ".join(faults))
    return tuple(parsed.checks)


@lru_cache(maxsize=1)
def load_checks() -> Tuple[LevelCheck, ...]:
    return parse_checks(json.loads(CHECKS_PATH.read_text(encoding="utf-8")))


def load_declares() -> Dict[str, Declared]:
    """What each close-declaration item is, from the same checked file."""
    raw = json.loads(CHECKS_PATH.read_text(encoding="utf-8"))
    parse_checks(raw)
    return dict(_parse_file(raw).declares)


def plan_items(level_id: str, facts: FrozenSet[Fact]) -> List[Tuple[str, Declared]]:
    """The items a plan itself must provide at this level: every item the
    checks that apply need that is a file or a route, once, in file order. An
    item that is only a value at close is not a plan's to provide."""
    declares = load_declares()
    found: Dict[str, Declared] = {}
    for check in checks_for(level_id, facts):
        for name in check.needs:
            if declares[name].kind != "value":
                found.setdefault(name, declares[name])
    return list(found.items())


def facts_of(plan: WorkPlan, intake: ProductIntake, pulled: Dict[str, Dict[str, Any]]) -> FrozenSet[Fact]:
    """The facts that hold for a product, from its plan, the user's intake and
    the blocks step 3 *pulled* for it (``collector.pulled_blocks``): what kind of
    block one is stands on its card, and the plan says whether it is used."""
    held = {
        Fact.ROUTES: bool(plan.routes),
        Fact.WRITE_ROUTES: any(route.method is not Method.get for route in plan.routes),
        Fact.REQUEST_FIELDS: any(route.request for route in plan.routes),
        Fact.REQUIRED_FIELDS: any(route.required for route in plan.routes),
        Fact.FIXED_SET_FIELDS: any(route.fixed_set for route in plan.routes),
        Fact.CAPABILITIES: bool(plan.capabilities),
        Fact.ASSISTANT: any(
            block.decision in (Decision.use_whole, Decision.use_part)
            and capability_class(pulled.get(block.block_id, {}).get("block")) == CONVERSATION
            for block in plan.blocks
        ),
        Fact.FILES: bool(plan.files),
        Fact.DOCUMENTS: intake.has_documents,
        Fact.STATED_SIZE: intake.stated_size is not None,
    }
    return frozenset(fact for fact, holds in held.items() if holds)


def checks_for(level_id: str, facts: FrozenSet[Fact]) -> List[LevelCheck]:
    """The checks at this level and every level below it that apply when
    these facts hold, in file order."""
    rank = _level_rank(level_id)
    return [
        check for check in load_checks()
        if _level_rank(check.level) <= rank and set(check.applies_when) <= facts
    ]


def requirement_lines(level_id: str, held: FrozenSet[Fact], unknown: FrozenSet[Fact]) -> List[Tuple[str, str]]:
    """The level kernel as text: ``(level, requirement)`` for every check at
    this level and each level below it, in file order. *held* are the facts
    known to hold; a check that turns on a fact in *unknown* is still listed,
    with that condition named, for the reader to judge."""
    lines = []
    for check in checks_for(level_id, held | unknown):
        open_facts = [fact.value.replace("_", " ") for fact in check.applies_when if fact in unknown]
        condition = f" (only if the product has: {', '.join(open_facts)})" if open_facts else ""
        lines.append((check.level, check.requirement + condition))
    return lines


# ---------------------------------------------------------------- results


def _result(check: LevelCheck, status: str, measured: Optional[str] = None, reason: Optional[str] = None) -> CheckResult:
    return CheckResult(check_id=check.id, level=check.level, status=status, measured=measured, reason=reason)


def run_checks(level_id: str, plan: WorkPlan, intake: ProductIntake, pulled: Dict[str, Dict[str, Any]],
               product_for: Callable[[LevelCheck], RunningProduct]) -> List[CheckResult]:
    """One result for each check that applies to the product at this level.
    ``product_for`` gives the running product a check is run against: the
    caller starts each one on an empty store."""
    return [run_check(check, product_for(check)) for check in checks_for(level_id, facts_of(plan, intake, pulled))]


def run_check(check: LevelCheck, product: RunningProduct) -> CheckResult:
    runner = REGISTRY.get(check.runner) if check.runner is not None else None
    if runner is None:
        return _result(check, "not_checked", reason="owed: this check has no runner yet")
    missing = [name for name in check.needs if getattr(product.declaration, name) is None]
    if missing:
        return _result(check, "failed", measured="the close declaration names no " + ", ".join(missing))
    try:
        return runner[0](check, product)
    except ProbeFailed as exc:
        return _result(check, "failed", measured=str(exc))


# ---------------------------------------------------------------- probing

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _json_body(raw: bytes) -> Optional[Any]:
    """The answer's decoded JSON body, or None when it is empty or does not
    decode. The declared media type is not read: a body is JSON when it parses
    as JSON, and a check that reads a field guards on the shape it needs."""
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def call(base_url: str, method: str, path: str, headers: Dict[str, str], body: Optional[dict], timeout: float,
         form: Optional[bytes] = None) -> Answer:
    """One request to the running product; any HTTP status is an answer. A JSON
    answer body is decoded onto ``Answer.body`` for the checks that read it.
    ``body`` is sent as JSON; ``form`` is an already encoded form body."""
    data = form if form is not None else None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base_url.rstrip("/") + path, data=data, method=method, headers=dict(headers))
    if data is not None:
        request.add_header("Content-Type", "application/json" if form is None else "application/x-www-form-urlencoded")
    try:
        with _OPENER.open(request, timeout=timeout) as reply:
            raw = reply.read()
            return Answer(reply.status, reply.headers.get_content_type(), len(raw), _json_body(raw))
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return Answer(exc.code, exc.headers.get_content_type(), len(raw), _json_body(raw))
    except (urllib.error.URLError, OSError) as exc:
        raise ProbeFailed(f"{method} {path} on {base_url} got no answer: {type(exc).__name__}") from exc
    except (http.client.HTTPException, ValueError) as exc:
        raise ProbeFailed(f"{method} {path} on {base_url} could not be sent or read: {type(exc).__name__}") from exc


#: Methods whose request usually carries no body: their fields go in the
#: query string unless the declaration says otherwise (``sent_as``).
BODILESS = frozenset({"GET", "DELETE"})


def _text(value: Any) -> Any:
    """A field value as a query string or a form carries it: text as it is,
    a list item by item, anything else as JSON writes it (true, null, 3)."""
    if isinstance(value, (list, tuple)):
        return [_text(item) for item in value]
    return value if isinstance(value, str) else json.dumps(value)


def send(product: RunningProduct, base_url: str, route: PlannedRoute, path: str, headers: Dict[str, str],
         fields: Optional[dict]) -> Answer:
    """One request on a planned route, its fields sent the way the route takes
    them: as the declaration says (``sent_as``), or else in the query string
    for a method that usually carries no body and as JSON for the others."""
    method = route.method.value
    if fields is None:
        return call(base_url, method, path, headers, None, product.timeout)
    how = (product.declaration.sent_as or {}).get(route.key()) or ("query" if method in BODILESS else "json")
    if how == "json":
        return call(base_url, method, path, headers, fields, product.timeout)
    encoded = urllib.parse.urlencode({name: _text(value) for name, value in fields.items()}, doseq=True)
    if how == "query":
        return call(base_url, method, path + ("?" + encoded if encoded else ""), headers, None, product.timeout)
    return call(base_url, method, path, headers, None, product.timeout, form=encoded.encode("utf-8"))


def fill_path(route: PlannedRoute, value: str) -> str:
    """The route's path with every path parameter set to ``value``."""
    return PATH_PARAMETER.sub(value, route.path)


def _route(plan: WorkPlan, key: str) -> Optional[PlannedRoute]:
    return next((route for route in plan.routes if route.key() == key), None)


def _unplanned(plan: WorkPlan, keys: List[str]) -> List[str]:
    return [key for key in keys if _route(plan, key) is None]


def _inside(product: RunningProduct, relative: str) -> Optional[Path]:
    """The file or folder at ``relative`` inside the product folder, or None
    when it is absent or the path leaves the folder (``..`` or a link)."""
    root = product.folder.resolve()
    path = (root / relative).resolve()
    return path if path.exists() and root in path.parents else None


def _file(product: RunningProduct, relative: str) -> Optional[Path]:
    path = _inside(product, relative)
    return path if path is not None and path.is_file() else None


def _healthy(answer: Answer) -> bool:
    return answer.status // 100 == 2


# ---------------------------------------------------------------- runners

Runner = Callable[[LevelCheck, RunningProduct], CheckResult]

#: The runner functions by name, with the params each one measures with. The
#: data file names a check's runner; a check that names none is "not checked,
#: owed". Filled by ``runner`` as the functions below are defined.
REGISTRY: Dict[str, Tuple[Runner, Tuple[str, ...]]] = {}


def runner(*params: str) -> Callable[[Runner], Runner]:
    """Register a runner under its function name, with the params it reads."""
    def register(function: Runner) -> Runner:
        REGISTRY[function.__name__] = (function, params)
        return function
    return register



@runner("refusal_status", "path_parameter_value")
def run_no_token_401(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    unknown = _unplanned(plan, decl.open_routes)
    if unknown:
        return _result(check, "failed", measured="declared open routes not in the plan: " + ", ".join(unknown))
    probed = [route for route in plan.routes if route.key() not in decl.open_routes]
    if not probed:
        return _result(check, "failed", measured=f"all {len(plan.routes)} planned routes are declared open")
    refusal = check.params["refusal_status"]
    wrong = []
    for route in probed:
        path = fill_path(route, str(check.params["path_parameter_value"]))
        answer = call(product.base_url, route.method.value, path, {}, None, product.timeout)
        if answer.status != refusal:
            wrong.append(f"{route.key()} answered {answer.status}")
    if wrong:
        return _result(check, "failed", measured=f"{len(wrong)} of {len(probed)} routes not refused: " + "; ".join(wrong))
    return _result(check, "passed", measured=f"{len(probed)} routes refused a request with no sign-in with {refusal}")


@runner("status", "media_type")
def run_ui_served_200(check: LevelCheck, product: RunningProduct) -> CheckResult:
    route = _route(product.plan, product.declaration.page_route)
    if route is None:
        return _result(check, "failed", measured=f"declared page route {product.declaration.page_route} is not in the plan")
    answer = call(product.base_url, route.method.value, route.path, {}, None, product.timeout)
    measured = f"{route.key()} answered {answer.status}, {answer.media_type}, {answer.size} bytes"
    good = answer.status == check.params["status"] and answer.media_type == check.params["media_type"] and answer.size > 0
    return _result(check, "passed" if good else "failed", measured=measured)


@runner()
def run_health_fail_closed(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl = product.declaration
    route = _route(product.plan, decl.health_route)
    if route is None:
        return _result(check, "failed", measured=f"declared health route {decl.health_route} is not in the plan")
    if product.store_down_url is None:
        return _result(check, "not_checked", reason=f"owed: no running copy with {decl.store_setting} unreachable was given")
    up = call(product.base_url, route.method.value, route.path, {}, None, product.timeout)
    down = call(product.store_down_url, route.method.value, route.path, {}, None, product.timeout)
    measured = f"{route.key()} answered {up.status} with the store up and {down.status} with {decl.store_setting} unreachable"
    good = _healthy(up) and not _healthy(down)
    return _result(check, "passed" if good else "failed", measured=measured)


def code_literals(product: RunningProduct, min_length: int) -> Tuple[Dict[str, str], List[str]]:
    """Every string constant of at least ``min_length`` that is a value (not a
    bare expression statement such as a docstring) in the planned files that
    parse as Python, with where it was first seen, and the planned files that
    did not parse or are absent."""
    found: Dict[str, str] = {}
    unread: List[str] = []
    for planned in product.plan.files:
        path = _file(product, planned.path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8")) if path else None
        except (SyntaxError, UnicodeDecodeError, ValueError):
            tree = None
        if tree is None:
            unread.append(planned.path)
            continue
        statements = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        for node in ast.walk(tree):
            value = getattr(node, "value", None)
            if isinstance(node, ast.Constant) and isinstance(value, str) and len(value) >= min_length \
                    and id(node) not in statements:
                found.setdefault(value, f"{planned.path}:{node.lineno}")
    return found, unread


@runner("refusal_status", "path_parameter_value", "min_literal_length", "max_sign_in_tries")
def run_no_token_literal(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    unknown = _unplanned(plan, decl.open_routes + [decl.sign_in_route])
    if unknown:
        return _result(check, "failed", measured="declared routes not in the plan: " + ", ".join(unknown))
    skip = set(decl.open_routes) | {decl.sign_in_route}
    target = next((route for route in plan.routes if route.key() not in skip), None)
    if target is None:
        return _result(check, "failed", measured="no planned route asks for a sign-in")
    sign_in = _route(plan, decl.sign_in_route)
    literals, unread = code_literals(product, int(check.params["min_literal_length"]))
    path = fill_path(target, str(check.params["path_parameter_value"]))
    accepted = []
    for literal, where in literals.items():
        if "\r" in literal or "\n" in literal:
            continue
        headers = {decl.credential_header: decl.credential_prefix + literal}
        answer = call(product.base_url, target.method.value, path, headers, None, product.timeout)
        if answer.status != check.params["refusal_status"]:
            accepted.append(f"{where} accepted as the credential on {target.key()} ({answer.status})")
    # The sign-in is tried with every assignment of the constants to its
    # request fields (a fixed user beside a fixed password included), up to
    # the declared bound; past it the sign-in side is not checked, owed.
    assignments = len(literals) ** len(sign_in.request) if sign_in.request else 0
    bound = int(check.params["max_sign_in_tries"])
    for chosen in itertools.product(list(literals), repeat=len(sign_in.request)) if assignments <= bound else ():
        answer = call(product.base_url, sign_in.method.value, sign_in.path, {},
                      dict(zip(sign_in.request, chosen)), product.timeout)
        if _healthy(answer):
            accepted.append(f"{', '.join(literals[value] for value in chosen)} accepted as the sign-in on "
                            f"{sign_in.key()} ({answer.status})")
    tried = (f"{len(literals)} constants tried as the credential, {assignments if assignments <= bound else 0} "
             f"sign-in assignments tried; {len(unread)} planned files not read as code")
    if accepted:
        return _result(check, "failed", measured="; ".join(accepted) + f" ({tried})")
    if assignments > bound:
        return _result(check, "not_checked", reason=f"owed: {assignments} sign-in assignments exceed the bound of "
                                                    f"{bound}; none of the credential tries was accepted ({tried})")
    return _result(check, "passed", measured=f"none accepted as a sign-in ({tried})")


def ci_commands(document: Any, step_key: str) -> List[List[str]]:
    """The command lines of every step value under ``step_key`` in a parsed
    CI file, each split into its arguments."""
    found: List[List[str]] = []
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            value = node.get(step_key)
            if isinstance(value, str):
                found.extend(shlex.split(line) for line in value.splitlines() if line.strip())
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found


@runner("step_key", "selection_options", "node_separator", "module_option",
        "runner_programs", "runner_modules", "value_options", "flag_options", "test_file_globs")
def run_ci_present_and_full_suite(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl = product.declaration
    path = _file(product, decl.ci_file)
    if path is None:
        return _result(check, "failed", measured=f"declared CI file {decl.ci_file} is not in the product folder")
    try:
        commands = ci_commands(yaml.safe_load(path.read_text(encoding="utf-8")), str(check.params["step_key"]))
    except (yaml.YAMLError, ValueError) as exc:
        return _result(check, "failed", measured=f"{decl.ci_file} does not parse: {type(exc).__name__}")
    if decl.test_command not in commands:
        return _result(check, "failed", measured=f"no run step of {decl.ci_file} is the declared test command")
    chosen, unread = suite_selections(product, decl.test_command, check.params)
    if chosen:
        return _result(check, "failed", measured="the test command selects part of the suite: " + ", ".join(chosen))
    if unread:
        return _result(check, "not_checked", reason="owed: " + "; ".join(unread))
    return _result(check, "passed", measured=f"{decl.ci_file} runs the declared test command with no selection")


def _listed(value: Union[int, str]) -> List[str]:
    return [item for item in str(value).split(",") if item]


def runner_arguments(command: List[str], params: Dict[str, Union[int, str]]) -> Optional[List[str]]:
    """The arguments the test runner itself reads: everything after a
    declared runner program, or after the module option that names a
    declared runner module when only the launcher's own options (and their
    values) come before it. None when the command runs no declared runner."""
    if PurePosixPath(command[0]).name in _listed(params["runner_programs"]):
        return command[1:]
    for index in range(1, len(command) - 1):
        arg = command[index]
        if arg == params["module_option"] and command[index + 1] in _listed(params["runner_modules"]):
            return command[index + 2:]
        if not arg.startswith("-") and not command[index - 1].startswith("-"):
            return None
    return None


def planned_tests(product: RunningProduct, params: Dict[str, Union[int, str]]) -> List[Path]:
    """The planned files the runner collects as tests (by its declared file
    globs), as paths inside the product folder."""
    root = product.folder.resolve()
    globs = _listed(params["test_file_globs"])
    return [(root / planned.path).resolve() for planned in product.plan.files
            if any(fnmatch.fnmatchcase(PurePosixPath(planned.path).name, glob) for glob in globs)]


def suite_selections(product: RunningProduct, command: List[str],
                     params: Dict[str, Union[int, str]]) -> Tuple[List[str], List[str]]:
    """The arguments of a test command that select part of the suite, and
    what could not be read. A selection is a declared selection option, a
    test id (it holds the declared node separator), or a path of the product
    that leaves a planned test file outside it. The value of an option
    declared as taking one is not a path. A path that leaves tests out right
    after an option declared neither as a flag nor as taking a value may be
    that option's value, so it is not read; nor is a command whose runner is
    not declared, a path that is not inside the product folder, or a path
    when the plan lists no test file to measure it against."""
    args = runner_arguments(command, params)
    if args is None:
        return [], [f"{command[0]} runs no declared test runner, so which tests it runs is not read"]
    options, takes = _listed(params["selection_options"]), set(_listed(params["value_options"]))
    flags, tests = set(_listed(params["flag_options"])), planned_tests(product, params)
    chosen: List[str] = []
    unread: List[str] = []
    previous: Optional[str] = None
    for arg in args:
        if previous in takes:
            previous = None
            continue
        if any(arg == opt or arg.startswith(opt + "=") or (not opt.startswith("--") and arg.startswith(opt))
               for opt in options):
            chosen.append(arg)
        elif not arg.startswith("-") and str(params["node_separator"]) in arg:
            chosen.append(arg)
        elif not arg.startswith("-"):
            path = _inside(product, arg)
            left_out = [test for test in tests if path is not None and test != path and path not in test.parents]
            if (product.folder / arg).resolve() == product.folder.resolve():
                pass  # the product folder itself: the whole suite
            elif path is None or not tests:
                unread.append(f"{arg} is not measured: " + ("it is not a path inside the product folder"
                                                            if path is None else "the plan lists no test file"))
            elif left_out and previous and previous.startswith("-") and "=" not in previous and previous not in flags:
                unread.append(f"{arg} follows {previous}, which is declared neither a flag nor an option with a value")
            elif left_out:
                chosen.append(f"{arg} (leaves {len(left_out)} planned test files out)")
        previous = arg
    return chosen, unread


@runner()
def run_docker_health_200(check: LevelCheck, product: RunningProduct) -> CheckResult:
    dockerfile = product.declaration.dockerfile
    if _file(product, dockerfile) is None:
        return _result(check, "failed", measured=f"declared Dockerfile {dockerfile} is not in the product folder")
    return _result(check, "not_checked", reason=f"Dockerfile present at {dockerfile}; image boot not checked, owed after the push")


# ------------------------------------------------------------ the Pilot checks
#
# A Pilot check reaches a route the caller is signed in for, so it needs a
# working credential; a static plan cannot carry one, so ``RunningProduct``
# supplies it (``callers``), as it supplies the second copies and the receiver.
# A check whose fact is absent is not checked, owed; it never passes on one it
# could not run. Every runner proves the positive before it judges the
# negative: it first sees the product do the thing that makes the negative
# meaningful (a valid request accepted, a caller reading its own record, a
# record surviving to a same-store copy, a swapped copy serving its own
# record). A product that answers nothing, answers one status to everything,
# or cannot be reached is failed or not checked with the reason, never passed;
# and what the check must cover it takes from the plan, not from what the
# declaration chose to sample.


def _auth(declaration: CloseDeclaration, caller: str) -> Dict[str, str]:
    """The credential header a signed-in caller sends."""
    return {declaration.credential_header: (declaration.credential_prefix or "") + caller}


def created_id(answer: Answer, id_field: str) -> Tuple[Optional[str], str]:
    """The id a create answer carries under ``id_field`` (as text), or None and
    why not: the create was refused, or it answered no such id."""
    if not _healthy(answer):
        return None, f"the create was refused ({answer.status})"
    body = answer.body
    if not isinstance(body, dict) or body.get(id_field) in (None, ""):
        return None, f"the create answered no {id_field}"
    return str(body[id_field]), ""


def _reads_back(answer: Answer, id_field: str, record_id: str) -> bool:
    """Whether a read answered healthy with the record carrying ``record_id``."""
    return _healthy(answer) and isinstance(answer.body, dict) and str(answer.body.get(id_field)) == record_id


def received_count(receiver: str, timeout: float) -> Tuple[Optional[int], str]:
    """How many deliveries the check's receiver has observed, from its
    ``GET /received`` answer, or None and why not: a receiver that answers no
    integer count is not read as zero."""
    body = call(receiver, "GET", "/received", {}, None, timeout).body
    if isinstance(body, dict) and isinstance(body.get("count"), int):
        return body["count"], ""
    return None, "the receiver answered no integer delivery count"


def _got_past_input(answer: Answer, refusal: int) -> bool:
    """Whether a complete request got past the product's input check: any
    answer but the refusal status or a server error. A sign-in that refuses
    credentials it does not know and a change that is not allowed both got
    past it, and a correct product gives such answers."""
    return answer.status != refusal and answer.status < 500


class Records:
    """The records one caller stores on one running copy during one check, and
    how each route is called. A path parameter, and a request field that names
    another record, is filled with the id of a record stored here through the
    create route the declaration pairs it with, so every route is asked about
    records of its own kind that exist; a record is stored once, because a
    product may refuse a second like it. ``refused`` says whether a create
    request was sent and did not store a record: a product's fault, where a
    missing pairing is a gap in the declaration."""

    def __init__(self, product: RunningProduct, base_url: str, headers: Dict[str, str]) -> None:
        self.product, self.base_url, self.headers = product, base_url, headers
        self.ids: Dict[str, Any] = {}
        self.refused = False

    def forget(self) -> None:
        """Drop every stored record: one of them may have been removed."""
        self.ids.clear()

    def _pairs(self, route: PlannedRoute, names: List[str]) -> Dict[str, str]:
        decl = self.product.declaration
        declared = (decl.path_records or {}).get(route.key()) or {}
        pairs = {name: declared for name in names} if isinstance(declared, str) else dict(declared)
        left = [name for name in names if name not in pairs]
        if route.key() == decl.read_route and len(left) == 1 and decl.create_route:
            pairs[left[0]] = decl.create_route   # the read route reads the create route's record back
        return pairs

    def record(self, source: str, trail: Tuple[str, ...] = ()) -> Tuple[Any, str]:
        """The id, as the product gave it, of a record stored through the
        create route ``source``; or None and why not."""
        if source in self.ids:
            return self.ids[source], ""
        decl = self.product.declaration
        create = _route(self.product.plan, source)
        sample = (decl.request_samples or {}).get(source)
        if create is None or sample is None or decl.id_field is None or source in trail:
            return None, f"{source} is not a planned create route with a sample and an id field"
        answer, why = self.ask(create, sample, trail + (source,))
        if answer is None:
            return None, why
        body = answer.body
        if created_id(answer, decl.id_field)[0] is None:
            self.refused = True
            return None, f"no record could be stored on {source}: {created_id(answer, decl.id_field)[1]}"
        self.ids[source] = body[decl.id_field]
        return self.ids[source], ""

    def path(self, route: PlannedRoute, trail: Tuple[str, ...] = ()) -> Tuple[Optional[str], str]:
        """The route's path with each parameter filled, or None and why not."""
        names = [found[1:-1] for found in PATH_PARAMETER.findall(route.path)]
        pairs, filled = self._pairs(route, names), {}
        for name in names:
            if name not in pairs:
                return None, (f"no planned create route with a sample and an id field is declared for its path "
                              f"parameter {name}")
            filled[name], why = self.record(pairs[name], trail)
            if filled[name] is None:
                return None, why
        return PATH_PARAMETER.sub(lambda found: urllib.parse.quote(str(filled[found.group(0)[1:-1]]), safe=""),
                                  route.path), ""

    def fields(self, route: PlannedRoute, fields: Optional[dict],
               trail: Tuple[str, ...] = ()) -> Tuple[Optional[dict], str]:
        """``fields`` with each one that names another record set to the id of
        a record stored here (``body_records``); a field left out stays out."""
        filled = dict(fields or {})
        for name, source in ((self.product.declaration.body_records or {}).get(route.key()) or {}).items():
            if name in filled:
                filled[name], why = self.record(source, trail)
                if filled[name] is None:
                    return None, why
        return (filled if fields is not None else None), ""

    def ask(self, route: PlannedRoute, fields: Optional[dict],
            trail: Tuple[str, ...] = ()) -> Tuple[Optional[Answer], str]:
        """The route's answer to ``fields``, on its filled path and with the
        fields that name records filled; or None and why it could not be
        called."""
        path, why = self.path(route, trail)
        if path is None:
            return None, why
        filled, why = self.fields(route, fields, trail)
        if why:
            return None, why
        return send(self.product, self.base_url, route, path, self.headers, filled), ""


Case = Tuple[PlannedRoute, dict, Dict[str, dict]]


def bad_then_whole(product: RunningProduct, headers: Dict[str, str],
                   cases: List[Case]) -> Tuple[Dict[str, Dict[str, Answer]], Dict[str, Answer], Dict[str, str]]:
    """Each case is a route, its complete sample, and its bad requests by
    label. EVERY route's bad requests are sent before ANY complete one: a
    refused request changes nothing, while a complete one may remove or close
    a record that a later route is asked about, whatever order the plan lists
    the routes in. A bad request that is ACCEPTED may have removed or changed
    a record too, however the route names it, so the records are stored
    afresh after any accepted one. Gives the bad answers and the complete
    answers by route key, and why a route could not be called (the bad
    answers it gave before that are still given)."""
    records = Records(product, product.base_url, headers)
    bad: Dict[str, Dict[str, Answer]] = {}
    whole: Dict[str, Answer] = {}
    unreached: Dict[str, str] = {}
    for route, _, variants in cases:
        bad[route.key()] = {}
        for label, fields in variants.items():
            answer, why = records.ask(route, fields)
            if answer is None:
                unreached[route.key()] = why
                break
            bad[route.key()][label] = answer
            if _healthy(answer):
                records.forget()
    for route, sample, _ in cases:
        if route.key() not in unreached:
            answer, why = records.ask(route, sample)
            if answer is None:
                unreached[route.key()] = why
            else:
                whole[route.key()] = answer
    return bad, whole, unreached


def settled_count(receiver: str, timeout: float, quiet: float) -> Tuple[Optional[int], str]:
    """The receiver's delivery count once it has stood still for ``quiet``
    seconds, or None and why not: a delivery still on its way from an earlier
    request must not be counted as the next request's."""
    deadline = time.monotonic() + timeout
    count, why = received_count(receiver, timeout)
    while count is not None:
        time.sleep(quiet)
        again, why = received_count(receiver, timeout)
        if again == count or again is None:
            return again, why
        if time.monotonic() >= deadline:
            return None, "the receiver's delivery count did not stand still"
        count = again
    return None, why


def count_after(receiver: str, before: int, timeout: float, pause: float = 0.1) -> Tuple[Optional[int], str]:
    """The receiver's delivery count once it has risen above ``before``, or its
    last count when ``timeout`` seconds pass without a rise: a notification
    sent after the route has answered is still a delivery."""
    deadline = time.monotonic() + timeout
    count, why = received_count(receiver, timeout)
    while count is not None and count <= before and time.monotonic() < deadline:
        time.sleep(pause)
        count, why = received_count(receiver, timeout)
    return count, why


@runner("refusal_status")
def run_missing_field_422(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    if not product.callers:
        return _result(check, "not_checked", reason="owed: no signed-in caller was given to send a request")
    unknown = _unplanned(plan, list(decl.request_samples))
    if unknown:
        return _result(check, "failed", measured="sample routes not in the plan: " + ", ".join(unknown))
    headers, refusal = _auth(decl, product.callers[0]), check.params["refusal_status"]
    # The plan says which fields a route refuses the call without: its
    # ``required`` mark. Only routes that mark a required field are probed.
    must_cover = [route for route in plan.routes if route.required]
    wrong: List[str] = []
    uncovered: List[str] = []
    checked = 0
    cases: List[Case] = []
    for route in must_cover:
        body = decl.request_samples.get(route.key())
        if body is None:
            uncovered.append(f"{route.key()} (plan marks required field(s), no request sample)")
            continue
        cases.append((route, body, {field: {name: value for name, value in body.items() if name != field}
                                    for field in route.required if field in body}))
    bad, whole, unreached = bad_then_whole(product, headers, cases)
    for route, body, _ in cases:
        key = route.key()
        # A route that could not be called (again) is owed and named, and the
        # answers it had already given are still judged: a fault seen is kept.
        if key in unreached:
            uncovered.append(f"{key} ({unreached[key]})")
        elif not _got_past_input(whole[key], refusal):
            wrong.append(f"{key} refused a complete request ({whole[key].status})")
            continue
        for field in route.required:
            if field not in body:
                uncovered.append(f"{key}.{field} (required field not in the sample)")
                continue
            answer = bad[key].get(field)
            if answer is None:
                continue
            checked += 1
            if _healthy(answer):
                # The plan marks this field required; accepting the call
                # without it is the product breaking its own plan.
                wrong.append(f"{key} accepted a call without required field {field} ({answer.status})")
            elif answer.status != refusal:
                wrong.append(f"{key} without required field {field} answered {answer.status}")
    if wrong:
        return _result(check, "failed", measured="; ".join(wrong))
    if uncovered:
        return _result(check, "not_checked",
                       reason="owed: routes that mark a required field, or those fields, not measured: " + "; ".join(uncovered))
    if checked == 0:
        return _result(check, "not_checked", reason="owed: no required field could be left out and checked")
    return _result(check, "passed", measured=f"each route's complete request got past the input check, then {checked} requests "
                                             f"each missing one required field were refused with {refusal}, across "
                                             f"{len(must_cover)} route(s) that mark a required field")


@runner("refusal_status")
def run_enum_422(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    if not product.callers:
        return _result(check, "not_checked", reason="owed: no signed-in caller was given to send a request")
    unknown = _unplanned(plan, list(decl.enum_values))
    if unknown:
        return _result(check, "failed", measured="enum routes not in the plan: " + ", ".join(unknown))
    headers, refusal = _auth(decl, product.callers[0]), check.params["refusal_status"]
    samples = decl.request_samples or {}
    enum = decl.enum_values or {}
    wrong: List[str] = []
    uncovered: List[str] = []
    checked = 0
    cases: List[Case] = []
    # The plan says which request fields take a closed set of values: its
    # ``fixed_set`` mark. The out-of-set value to send comes from the close
    # declaration, for the fields the plan marks.
    for route in [route for route in plan.routes if route.fixed_set]:
        key = route.key()
        sample = samples.get(key)
        if sample is None:
            uncovered.append(f"{key} (plan marks a fixed set, no request sample)")
            continue
        variants: Dict[str, dict] = {}
        for field in route.fixed_set:
            if field not in sample:
                uncovered.append(f"{key}.{field} (fixed-set field not in the sample)")
                continue
            outside = enum.get(key, {}).get(field)
            if outside is None:
                uncovered.append(f"{key}.{field} (plan marks a fixed set, the close declaration gives no out-of-set value)")
                continue
            variants[field] = {**sample, field: outside}
        cases.append((route, sample, variants))
    bad, whole, unreached = bad_then_whole(product, headers, cases)
    for route, sample, _ in cases:
        key = route.key()
        if key in unreached:
            uncovered.append(f"{key} ({unreached[key]})")
        elif not _got_past_input(whole[key], refusal):
            wrong.append(f"{key} refused a complete request ({whole[key].status})")
            continue
        for field in route.fixed_set:
            answer = bad[key].get(field)
            if answer is None:
                continue
            checked += 1
            if answer.status != refusal:
                wrong.append(f"{key}.{field}={enum[key][field]!r} answered {answer.status}")
    # A field the close declaration gives an out-of-set value for, that the
    # plan does not mark a fixed set, is named rather than passed over.
    marked = {(route.key(), field) for route in plan.routes for field in route.fixed_set}
    for key, fields in enum.items():
        for field in fields:
            if (key, field) not in marked:
                uncovered.append(f"{key}.{field} (the close declaration gives an out-of-set value, but the plan does not mark it a fixed set)")
    if wrong:
        return _result(check, "failed", measured="; ".join(wrong))
    if uncovered:
        return _result(check, "not_checked",
                       reason="owed: fixed-set routes or fields not measured: " + "; ".join(uncovered))
    if checked == 0:
        return _result(check, "not_checked", reason="owed: no fixed-set field had a request sample and an out-of-set value to send")
    return _result(check, "passed", measured=f"each route's complete request got past the input check, then {checked} out-of-set "
                                             f"values were refused with {refusal}")


@runner("isolation_status")
def run_cross_tenant_404(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    if len(product.callers) < 2:
        return _result(check, "not_checked", reason="owed: fewer than two signed-in callers were given to keep apart")
    unknown = _unplanned(plan, [decl.create_route, decl.read_route])
    if unknown:
        return _result(check, "failed", measured="declared routes not in the plan: " + ", ".join(unknown))
    sample = decl.request_samples.get(decl.create_route)
    if sample is None:
        return _result(check, "failed", measured=f"no request sample for the create route {decl.create_route}")
    read, asked = _route(plan, decl.read_route), decl.request_samples.get(decl.read_route)
    records = Records(product, product.base_url, _auth(decl, product.callers[0]))
    record_id, why = records.record(decl.create_route)
    if record_id is None and records.refused:
        return _result(check, "failed", measured=f"the first caller could not store a record on {decl.create_route}: {why}")
    own, why = records.ask(read, asked) if record_id is not None else (None, why)
    if own is None:
        return _result(check, "not_checked", reason=f"owed: {decl.read_route} could not be called on a stored "
                                                    f"record: {why}")
    record_id = str(record_id)
    if not _reads_back(own, decl.id_field, record_id):
        return _result(check, "not_checked", reason=f"owed: the first caller could not read its own {decl.read_route} "
                                                    f"record ({own.status}), so isolation could not be measured")
    # The second caller asks for the very same path and fields.
    where, filled = records.path(read)[0], records.fields(read, asked)[0]
    seen = send(product, product.base_url, read, where, _auth(decl, product.callers[1]), filled)
    isolation = check.params["isolation_status"]
    measured = (f"the first caller read its own {decl.read_route} record; the second caller reading it "
                f"answered {seen.status}")
    return _result(check, "passed" if seen.status == isolation else "failed", measured=measured)


@runner()
def run_postgres_boot_200(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    if product.store_swapped_url is None:
        return _result(check, "not_checked",
                       reason=f"owed: no running copy with {decl.store_setting} at a different store was given")
    if product.store_same_url is None:
        return _result(check, "not_checked",
                       reason=f"owed: no running copy with {decl.store_setting} at the same store was given")
    if not product.callers:
        return _result(check, "not_checked", reason="owed: no signed-in caller was given to store a record")
    unknown = _unplanned(plan, [decl.create_route, decl.read_route])
    if unknown:
        return _result(check, "failed", measured="declared routes not in the plan: " + ", ".join(unknown))
    sample = decl.request_samples.get(decl.create_route)
    if sample is None:
        return _result(check, "failed", measured=f"no request sample for the create route {decl.create_route}")
    read, headers = _route(plan, decl.read_route), _auth(decl, product.callers[0])
    asked = decl.request_samples.get(decl.read_route)
    records = Records(product, product.base_url, headers)
    record_id, why = records.record(decl.create_route)
    if record_id is None and records.refused:
        return _result(check, "failed", measured=f"a record could not be stored on the first store: {why}")
    own, why = records.ask(read, asked) if record_id is not None else (None, why)
    if own is None:
        return _result(check, "not_checked", reason=f"owed: {decl.read_route} could not be called on a stored "
                                                    f"record: {why}")
    record_id = str(record_id)
    if not _reads_back(own, decl.id_field, record_id):
        return _result(check, "not_checked", reason=f"owed: the first copy did not return its own record "
                                                    f"({own.status}), so the store setting could not be measured")
    # The other copies are asked for the very same path and fields.
    where, filled = records.path(read)[0], records.fields(read, asked)[0]
    same = send(product, product.store_same_url, read, where, headers, filled)
    if not _reads_back(same, decl.id_field, record_id):
        return _result(check, "failed", measured=f"a record stored with {decl.store_setting} at the first store did not "
                                                 f"survive to a copy with the same store ({same.status}); the store "
                                                 f"setting is not honored")
    # The first record is looked for on the swapped copy BEFORE anything is
    # stored there: a fresh store numbers its records from the start, so a
    # record stored there first could carry the same id.
    seen = send(product, product.store_swapped_url, read, where, headers, filled)
    if _reads_back(seen, decl.id_field, record_id):
        return _result(check, "failed", measured=f"a record stored with {decl.store_setting} at the first store was "
                                                 f"read on the store-swapped copy (answered {seen.status}) before "
                                                 f"anything was stored there; the store setting is read and ignored")
    others = Records(product, product.store_swapped_url, headers)
    other_id, why2 = others.record(decl.create_route)
    alive = others.ask(read, asked)[0] if other_id is not None else None
    if alive is None:
        return _result(check, "not_checked", reason=f"owed: the store-swapped copy could not store its own record "
                                                    f"({why2}), so isolation could not be measured")
    if not _reads_back(alive, decl.id_field, str(other_id)):
        return _result(check, "not_checked", reason="owed: the store-swapped copy did not return its own record, so "
                                                    "isolation could not be measured")
    measured = (f"a record stored with {decl.store_setting} at the first store survived to a same-store copy; reading "
                f"it on the store-swapped copy answered {seen.status} before anything was stored there; that copy then "
                f"stored and served a record of its own")
    return _result(check, "passed", measured=measured)


@runner("quiet_ms")
def run_one_live_connector(check: LevelCheck, product: RunningProduct) -> CheckResult:
    decl, plan = product.declaration, product.plan
    if product.connector_receiver is None:
        return _result(check, "not_checked", reason="owed: no receiver was given to observe a delivery")
    if not product.callers:
        return _result(check, "not_checked", reason="owed: no signed-in caller was given to send a notification")
    route = _route(plan, decl.notify_route)
    if route is None:
        return _result(check, "failed", measured=f"declared notify route {decl.notify_route} is not in the plan")
    headers = _auth(decl, product.callers[0])
    # The record the notify route is about is stored BEFORE the count is
    # read, and the count must stand still: a notification the create sends
    # is not the notify route's.
    records, body = Records(product, product.base_url, headers), (decl.request_samples or {}).get(decl.notify_route)
    path, why_path = records.path(route)
    filled, why_body = records.fields(route, body) if path is not None else (None, "")
    if path is None or why_body:
        return _result(check, "not_checked",
                       reason=f"owed: {decl.notify_route} could not be called: {why_path or why_body}")
    before, why = settled_count(product.connector_receiver, product.timeout, int(check.params["quiet_ms"]) / 1000)
    if before is None:
        return _result(check, "not_checked",
                       reason=f"owed: no delivery count from the receiver before the notification: {why}")
    fired = send(product, product.base_url, route, path, headers, filled)
    after, why2 = count_after(product.connector_receiver, before, product.timeout)
    if after is None:
        return _result(check, "not_checked",
                       reason=f"owed: no delivery count from the receiver after the notification: {why2}")
    measured = f"{decl.notify_route} answered {fired.status}; the receiver observed {after - before} new delivery(ies)"
    return _result(check, "passed" if after > before and _healthy(fired) else "failed", measured=measured)


@runner("status")
def run_question_answers_with_no_model(check: LevelCheck, product: RunningProduct) -> CheckResult:
    """The product under check has no AI model connected: its question route
    still answers, and the declared field of the reply says so."""
    decl = product.declaration
    if not product.callers:
        return _result(check, "not_checked", reason="owed: no signed-in caller was given to ask a question")
    route = _route(product.plan, decl.question_route)
    if route is None:
        return _result(check, "failed", measured=f"declared question route {decl.question_route} is not in the plan")
    headers = _auth(decl, product.callers[0])
    # A question may be asked in a conversation, or about a record: it is stored first.
    records = Records(product, product.base_url, headers)
    path, why_path = records.path(route)
    sample = moments.resolved(route.sample, route.request_types, datetime.now(timezone.utc))
    asked, why_asked = records.fields(route, sample) if path is not None else (None, "")
    if path is None or why_asked:
        return _result(check, "not_checked", reason=f"owed: {decl.question_route} could not be called: {why_path or why_asked}")
    answer = send(product, product.base_url, route, path, headers, asked)
    field, _, want = decl.no_model_reply.partition("=")
    body = answer.body if isinstance(answer.body, dict) else {}
    got = _text(body[field]) if field in body else None
    good = answer.status == check.params["status"] and got == want
    said = f"{field}={got}" if got is not None else f"no field {field}"
    return _result(check, "passed" if good else "failed",
                   measured=f"{route.key()} answered {answer.status} with {said}; declared {decl.no_model_reply}")

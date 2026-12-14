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
import json
import re
import shlex
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterator, List, Literal, Optional, Tuple, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.factory.flow import levels
from app.factory.flow.work_plan import Method, PlannedRoute, WorkPlan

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
    CAPABILITIES = "capabilities"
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


class _ChecksFile(_Strict):
    schema_id: str = Field(alias="schema")
    note: str = Field(min_length=1)
    checks: List[LevelCheck] = Field(min_length=1)


class CloseDeclaration(_Strict):
    """What the Writer declares when it closes the product. A field left out
    (None) is a field the Writer did not declare. Route fields hold a route
    key, ``"METHOD /path"``, as ``PlannedRoute.key()`` gives it; file fields
    hold a path relative to the product folder."""

    sign_in_route: Optional[str] = None
    credential_header: Optional[str] = None
    credential_prefix: Optional[str] = None
    health_route: Optional[str] = None
    page_route: Optional[str] = None
    open_routes: Optional[List[str]] = None
    start_command: Optional[List[str]] = None
    store_setting: Optional[str] = None
    ci_file: Optional[str] = None
    test_command: Optional[List[str]] = None
    dockerfile: Optional[str] = None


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
    store that cannot be reached, or None when no such copy was started."""

    plan: WorkPlan
    declaration: CloseDeclaration
    folder: Path
    base_url: str
    store_down_url: Optional[str]
    timeout: float


@dataclass(frozen=True)
class Answer:
    status: int
    media_type: str
    size: int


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
    runner = RUNNERS.get(check.id)
    for key in runner[1] if runner else ():
        if key not in check.params:
            yield f"check {check.id!r} has no param {key!r}, which its runner measures with"


def parse_checks(raw: Any) -> Tuple[LevelCheck, ...]:
    """Validate the parsed level checks file and return its checks in order."""
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise LevelChecksError(f"level checks file is not schema {SCHEMA!r}")
    try:
        parsed = _ChecksFile.model_validate(raw)
    except ValidationError as exc:
        raise LevelChecksError(f"level checks file is malformed: {exc}") from exc
    ids = [check.id for check in parsed.checks]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise LevelChecksError(f"level checks file repeats check id {', '.join(repeated)}")
    faults = [fault for check in parsed.checks for fault in _check_entry(check)]
    if faults:
        raise LevelChecksError("; ".join(faults))
    return tuple(parsed.checks)


@lru_cache(maxsize=1)
def load_checks() -> Tuple[LevelCheck, ...]:
    return parse_checks(json.loads(CHECKS_PATH.read_text(encoding="utf-8")))


def facts_of(plan: WorkPlan, intake: ProductIntake) -> FrozenSet[Fact]:
    """The facts that hold for a product, from its plan and the user's intake."""
    held = {
        Fact.ROUTES: bool(plan.routes),
        Fact.WRITE_ROUTES: any(route.method is not Method.get for route in plan.routes),
        Fact.REQUEST_FIELDS: any(route.request for route in plan.routes),
        Fact.CAPABILITIES: bool(plan.capabilities),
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


# ---------------------------------------------------------------- results


def _result(check: LevelCheck, status: str, measured: Optional[str] = None, reason: Optional[str] = None) -> CheckResult:
    return CheckResult(check_id=check.id, level=check.level, status=status, measured=measured, reason=reason)


def run_checks(level_id: str, product: RunningProduct, intake: ProductIntake) -> List[CheckResult]:
    """One result for each check that applies to the product at this level."""
    facts = facts_of(product.plan, intake)
    return [run_check(check, product) for check in checks_for(level_id, facts)]


def run_check(check: LevelCheck, product: RunningProduct) -> CheckResult:
    runner = RUNNERS.get(check.id)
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


def call(base_url: str, method: str, path: str, headers: Dict[str, str], body: Optional[dict], timeout: float) -> Answer:
    """One request to the running product; any HTTP status is an answer."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base_url.rstrip("/") + path, data=data, method=method, headers=dict(headers))
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with _OPENER.open(request, timeout=timeout) as reply:
            return Answer(reply.status, reply.headers.get_content_type(), len(reply.read()))
    except urllib.error.HTTPError as exc:
        return Answer(exc.code, exc.headers.get_content_type(), len(exc.read()))
    except (urllib.error.URLError, OSError) as exc:
        raise ProbeFailed(f"{method} {path} on {base_url} got no answer: {type(exc).__name__}") from exc


def fill_path(route: PlannedRoute, value: str) -> str:
    """The route's path with every path parameter set to ``value``."""
    return PATH_PARAMETER.sub(value, route.path)


def _route(plan: WorkPlan, key: str) -> Optional[PlannedRoute]:
    return next((route for route in plan.routes if route.key() == key), None)


def _unplanned(plan: WorkPlan, keys: List[str]) -> List[str]:
    return [key for key in keys if _route(plan, key) is None]


def _file(product: RunningProduct, relative: str) -> Optional[Path]:
    """The declared file inside the product folder, or None when it is absent
    or the path leaves the folder."""
    root = product.folder.resolve()
    path = (root / relative).resolve()
    return path if path.is_file() and root in path.parents else None


def _healthy(answer: Answer) -> bool:
    return answer.status // 100 == 2


# ---------------------------------------------------------------- runners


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


def run_ui_served_200(check: LevelCheck, product: RunningProduct) -> CheckResult:
    route = _route(product.plan, product.declaration.page_route)
    if route is None:
        return _result(check, "failed", measured=f"declared page route {product.declaration.page_route} is not in the plan")
    answer = call(product.base_url, route.method.value, route.path, {}, None, product.timeout)
    measured = f"{route.key()} answered {answer.status}, {answer.media_type}, {answer.size} bytes"
    good = answer.status == check.params["status"] and answer.media_type == check.params["media_type"] and answer.size > 0
    return _result(check, "passed" if good else "failed", measured=measured)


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
    """Every string constant of at least ``min_length`` with no whitespace in
    the planned files that parse as Python, with where it was first seen, and
    the planned files that did not parse or are absent."""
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
        for node in ast.walk(tree):
            value = getattr(node, "value", None)
            if isinstance(node, ast.Constant) and isinstance(value, str) and len(value) >= min_length and value.split() == [value]:
                found.setdefault(value, f"{planned.path}:{node.lineno}")
    return found, unread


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
        headers = {decl.credential_header: decl.credential_prefix + literal}
        answer = call(product.base_url, target.method.value, path, headers, None, product.timeout)
        if answer.status != check.params["refusal_status"]:
            accepted.append(f"{where} accepted as the credential on {target.key()} ({answer.status})")
        if sign_in.request:
            body = {field: literal for field in sign_in.request}
            answer = call(product.base_url, sign_in.method.value, sign_in.path, {}, body, product.timeout)
            if _healthy(answer):
                accepted.append(f"{where} accepted as the sign-in on {sign_in.key()} ({answer.status})")
    tried = f"{len(literals)} constants tried; {len(unread)} planned files not read as code"
    if accepted:
        return _result(check, "failed", measured="; ".join(accepted) + f" ({tried})")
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
    chosen = [arg for arg in decl.test_command if _file(product, arg) is not None]
    if chosen:
        return _result(check, "failed", measured="the test command runs chosen files: " + ", ".join(chosen))
    return _result(check, "passed", measured=f"{decl.ci_file} runs the declared test command over no chosen file")


def run_docker_health_200(check: LevelCheck, product: RunningProduct) -> CheckResult:
    dockerfile = product.declaration.dockerfile
    if _file(product, dockerfile) is None:
        return _result(check, "failed", measured=f"declared Dockerfile {dockerfile} is not in the product folder")
    return _result(check, "not_checked", reason=f"Dockerfile present at {dockerfile}; image boot not checked, owed after the push")


Runner = Callable[[LevelCheck, RunningProduct], CheckResult]

#: The checks that have a runner, with the params each runner measures with.
#: A check not listed here is "not checked, owed".
RUNNERS: Dict[str, Tuple[Runner, Tuple[str, ...]]] = {
    "no_token_401": (run_no_token_401, ("refusal_status", "path_parameter_value")),
    "ui_served_200": (run_ui_served_200, ("status", "media_type")),
    "health_fail_closed": (run_health_fail_closed, ()),
    "no_token_literal": (run_no_token_literal, ("refusal_status", "path_parameter_value", "min_literal_length")),
    "ci_present_and_full_suite": (run_ci_present_and_full_suite, ("step_key",)),
    "docker_health_200": (run_docker_health_200, ()),
}

"""Step 6 of the new flow: the QA brief.

The Architect LLM writes the Grading List and the start settings only. Code
writes the Testing List from the approved plan (``qa_gen``), seals it beside
this brief, and gives the Architect the facts (the approved plan, the order,
the level's not-at-this-level items, the seed, the coverage targets, and which
targets the generated tests already cover) and checks the reply. A reply that
fails a check goes back to the LLM with the reason, at most ``reply_returns``
times. Code never picks, adds, cuts or fills a grading item; with no LLM
nothing is written.

Output: ``<qa_root>/QA_BRIEF.json`` (``qa_brief.v1``). ``qa_root`` lies outside
the product root, so the Writer cannot read it (the Blind Rule as access
control, ``sealed_root``).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Union

import bcrypt
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
    model_validator,
)

from app.factory.flow import architect_order, levels, plan_review, qa_gen, work_plan
from app.factory.flow.brief_compiler import BLIND_SENTENCE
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
    """What an item covers: one requirement, one unassigned line, one level item or one
    environment item of the level (by its id)."""

    capability_id: str | None = None
    requirement: int | None = Field(default=None, ge=0)
    unassigned: int | None = Field(default=None, ge=0)
    level_item: int | None = Field(default=None, ge=0)
    environment: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _one_form(self) -> "Cover":
        forms = [
            self.capability_id is not None and self.requirement is not None,
            self.unassigned is not None,
            self.level_item is not None,
            self.environment is not None,
        ]
        stray = (self.capability_id is None) != (self.requirement is None)
        if stray or sum(forms) != 1:
            raise ValueError(
                "a cover is exactly one of {capability_id, requirement}, {unassigned}, {level_item}"
                " or {environment}"
            )
        return self


class Target(_Strict):
    """One thing the QA brief must cover, as a fact with a stable key."""

    key: str
    text: str


class JsonPathEquals(_Strict):
    path: list[str | int] = Field(min_length=1)
    value: Any


class Expect(_Strict):
    status: int | None = None
    body_contains: str | None = None
    json_path_equals: JsonPathEquals | None = None
    exit_code: int | None = None


class Carry(_Strict):
    """One value an http probe takes from the reply of an earlier probe, named by that
    probe's id: a reply JSON path or a reply header, sent as a header or a cookie whose
    name the probe gives. The Tester resolves only what is declared here."""

    from_probe: str = Field(min_length=1)
    reply_json_path: list[str | int] | None = Field(default=None, min_length=1)
    reply_header: str | None = Field(default=None, min_length=1)
    into: Literal["header", "cookie"]
    name: str = Field(min_length=1)
    prefix: str = ""

    @model_validator(mode="after")
    def _one_source(self) -> "Carry":
        if (self.reply_json_path is None) == (self.reply_header is None):
            raise ValueError("a carry takes exactly one of reply_json_path or reply_header")
        return self


class Upload(_Strict):
    """One file an http probe sends as a multipart/form-data request: the form field
    it goes in, the file name and content type the part states, and its text. The
    names and the type go into the part's headers, so they hold no quote and no line
    break."""

    field_name: str = Field(pattern=r'^[^"\r\n]+$')
    file_name: str = Field(pattern=r'^[^"\r\n]+$')
    content_type: str = Field(pattern=r"^[^\r\n]+$")
    content: str


class HttpProbe(_Strict):
    kind: Literal["http"]
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(pattern=r"^/")
    body: Any = None
    upload: Upload | None = None
    carry: list[Carry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _body_or_upload(self) -> "HttpProbe":
        if self.body is not None and self.upload is not None:
            raise ValueError("an http probe sends a body or an upload, not both")
        return self

    @model_serializer(mode="wrap")
    def _no_upload_no_key(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A probe without an upload dumps as it did before uploads existed, so a brief
        sealed then keeps its fingerprint."""
        dumped = handler(self)
        if self.upload is None:
            dumped.pop("upload", None)
        return dumped


class CommandProbe(_Strict):
    kind: Literal["command"]
    argv: list[str] = Field(min_length=1)
    timeout_s: int = Field(gt=0)


Probe = Annotated[Union[HttpProbe, CommandProbe], Field(discriminator="kind")]

_HTTP_EXPECTS = ("status", "body_contains", "json_path_equals")
_COMMAND_EXPECTS = ("exit_code",)


class TestingItem(_Strict):
    __test__ = False  # not a pytest class

    id: str = Field(min_length=1)
    covers: list[Cover] = Field(min_length=1)
    probe: Probe
    expect: Expect

    @model_validator(mode="after")
    def _expect_fits_probe(self) -> "TestingItem":
        given = {name for name, value in self.expect.model_dump().items() if value is not None}
        if not given:
            raise ValueError(f"item {self.id}: a probe needs at least one expectation")
        allowed = _HTTP_EXPECTS if self.probe.kind == "http" else _COMMAND_EXPECTS
        wrong = sorted(given - set(allowed))
        if wrong:
            raise ValueError(
                f"item {self.id}: a {self.probe.kind} probe takes {list(allowed)}, not {wrong}"
            )
        return self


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


class QaReply(_Strict):
    """``qa_reply.v1``: what the Architect LLM writes — the Grading List and the
    start settings only. The Testing List is written by code (``qa_gen``) from
    the approved plan, not by the LLM. The header is added by code."""

    grading: list[GradingItem] = Field(min_length=1)
    settings: list[StartSetting] = Field(default_factory=list)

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


def cover_key(cover: Cover) -> str:
    if cover.environment is not None:
        return environment_key(cover.environment)
    if cover.unassigned is not None:
        return unassigned_key(cover.unassigned)
    if cover.level_item is not None:
        return level_item_key(cover.level_item)
    return requirement_key(str(cover.capability_id), int(cover.requirement or 0))


def coverage_targets(order: architect_order.ArchitectOrder, level_id: str) -> list[Target]:
    """Every user requirement, every not-at-this-level item and every environment item of
    the level that the boot receipt does not prove, each with its key and its own text."""
    if level_id not in levels.level_ids():
        raise UnknownBuildLevel(f"unknown build level {level_id!r}")
    targets: list[Target] = []
    for cap in order.capabilities:
        for index, text in enumerate(cap.requirements):
            targets.append(Target(key=requirement_key(cap.id, index), text=text))
    for index, text in enumerate(order.unassigned_requirements):
        targets.append(Target(key=unassigned_key(index), text=text))
    for index, text in enumerate(levels.not_at_this_level(level_id)):
        targets.append(Target(key=level_item_key(index), text=text))
    for item in levels.environment_items(level_id):
        if item.get("proof") != BOOT_RECEIPT_PROOF:
            targets.append(Target(key=environment_key(item["id"]), text=item["text"]))
    return targets


def uncovered(reply: QaReply, targets: list[Target], covered_by_tests: frozenset[str] = frozenset()) -> list[Target]:
    """The targets that neither a Grading item's ``covers`` nor the generated
    tests (``covered_by_tests``) name."""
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
    body: dict[str, Any] = {
        "grading": [item.model_dump(mode="json", exclude={"id"}) for item in grading],
    }
    if settings:
        body["settings"] = [setting.model_dump(mode="json", exclude_none=True) for setting in settings]
    if testing_sha256:
        body["testing_sha256"] = testing_sha256
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---- the prompt and the reply check ----------------------------------------

_TEACHING = """You are the Architect. The plan is approved. Write the Grading List and the start settings.

The Testing List is NOT yours to write: code generates it from the approved plan — black-box tests that run the
built product and check that every declared route answers, that a route which is not open refuses a request with
no sign-in, that an open route's reply carries its declared fields, and that the level's limits hold. The targets
those generated tests already cover are named below; do not write probes.

- Grading List: what a test cannot show (screens and pages, roles, a level breach, and that every manifest file
  does real work with no stubs or placeholders). Each item has a "criterion" and the "evidence" the Grader looks
  at.
- Every item carries "covers": the targets it covers, written as {"capability_id", "requirement"},
  {"unassigned"}, {"level_item"} with the index shown on the target's line, or {"environment"} with the id shown
  on the target's line (an environment item is judged from the product's files: a Grading item).
- MANDATORY: every target listed below that the generated tests do NOT already cover is covered by at least one
  Grading item. A target the generated tests cover may also be graded where a test cannot show the whole of it.
- An unassigned line that asks for nothing to build (a go-ahead, or who will try the product) is covered by one
  Grading item that says so.
- A block-unchanged check (a fetched block against the Store's copy) is the Store gate's, not a Grading item.
- The product is started for the tests with the deploy settings you list in "settings", each {"name", "value"},
  and with no other. Where the WORK_PLAN says the product reads a setting from the deploy environment that a
  test stands on (what a sign-in checks a person against, what it signs with, where the product keeps its
  store), give that setting under the name the plan gives it, with the value the tests use. You cannot work out
  a salted hash or any other computed value by hand: where the plan's setting holds one (a password hash a
  sign-in checks the sent password against), give {"name", "from_value": <the plain value>, "method": <how the
  plan says it is made>} in place of "value", and the Tester computes it. The data-folder setting is set by the
  Tester to a fresh folder; do not list it. Leave out a setting no test stands on; when none does, the list is
  empty.
- Reply with one JSON object {"settings": [...], "grading": [...]} and nothing else. Each item has a unique
  "id"."""


def qa_messages(
    order: architect_order.ArchitectOrder,
    work_plan_text: str,
    level_id: str,
    seed: str,
    targets: list[Target],
    covered_by_tests: frozenset[str] = frozenset(),
) -> Messages:
    """The Architect's prompt. Code writes no grading item; it only states which
    targets the generated tests already cover, so the Architect grades the rest."""
    system = "\n\n".join(
        [
            _TEACHING,
            "Golden rules:\n" + "\n".join(f"- {rule}" for rule in levels.golden_rules()),
            f"Build level: {level_id}\n{levels.specs_text(level_id)}",
        ]
    )
    statement = {
        requirement_key(cap.id, index): f"({cap.id}: {cap.description}) "
        for cap in order.capabilities
        for index in range(len(cap.requirements))
    }

    def mark(key: str) -> str:
        return " [the generated tests already cover this]" if key in covered_by_tests else ""

    target_lines = "\n".join(f"- [{t.key}] {statement.get(t.key, '')}{t.text}{mark(t.key)}" for t in targets)
    schema = json.dumps(QaReply.model_json_schema(), sort_keys=True)
    user = (
        f"Product: {order.product_name}\n\nSeed: {seed}\n\n"
        f"Targets (cover every one the generated tests do not):\n{target_lines}\n\n"
        f"WORK_PLAN.md:\n{work_plan_text}\n\nReply schema:\n{schema}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def check_qa_reply(
    raw: Any,
    targets: list[Target],
    plan_text: str | None = None,
    covered_by_tests: frozenset[str] = frozenset(),
) -> QaReply:
    """Facts only: the shape, each cover pointing at a real target, every target
    the generated tests do not cover covered by a Grading item, and (given the
    approved plan's text) each start setting named as the plan names it.

    Every fault the checks find is named in one refusal, numbered; a reply that is
    not in the shape is refused on its own, as nothing else can be read."""
    try:
        body = raw if isinstance(raw, dict) else extract_json(raw)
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
            if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(setting.name)}(?![A-Za-z0-9_])", plan_text)
        ]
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


# ---- the chain ------------------------------------------------------------

Llm = Callable[[Messages], Any]


def _covered_by_tests(manifest: list[dict]) -> frozenset[str]:
    """The target keys the generated tests cover, read from the coverage manifest."""
    return frozenset(cover_key(Cover(**cover)) for entry in manifest for cover in entry.get("covers", []))


def write_qa_brief(
    product_root: str | Path,
    qa_root: str | Path,
    llm: Llm | None,
    *,
    build_id: str,
    reply_returns: int,
) -> Path:
    """Gate, order, plan, seed, targets; the code-generated Testing List; the
    Architect's Grading List and settings; the checks; then the sealed files.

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
    seed = qa_seed(build_id, review.approved_plan_sha256)
    generated = qa_gen.generate_testing(plan, order, order.level, seed)
    covered = _covered_by_tests(generated.manifest)
    targets = coverage_targets(order, order.level)
    messages = qa_messages(order, plan_text, order.level, seed, targets, covered)
    attempts = reply_returns + 1
    reason = ""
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
            reply = check_qa_reply(raw, targets, plan_text, covered)
            break
        except QaError as exc:
            reason = str(exc)
            messages = [
                *messages,
                {"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)},
                {"role": "user", "content": f"Your reply was returned: {reason}\nReply again with the whole corrected JSON object."},
            ]
    if reply is None:
        raise QaRefused(attempts, reason)
    testing_sha = qa_gen.generated_fingerprint(generated.module_text, generated.manifest)
    brief = QaBrief(
        schema=QA_BRIEF_SCHEMA,
        build_id=build_id,
        level=order.level,
        seed=seed,
        approved_plan_sha256=review.approved_plan_sha256,
        testing_sha256=testing_sha,
        fingerprint=fingerprint(reply.grading, reply.settings, testing_sha),
        grading=reply.grading,
        settings=reply.settings,
    )
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_gen.QA_TESTING_MODULE_NAME).write_text(generated.module_text, encoding="utf-8")
    (qa / qa_gen.QA_TESTING_MANIFEST_NAME).write_text(
        json.dumps(generated.manifest_document(build_id=build_id, level=order.level, seed=seed), indent=2) + "\n",
        encoding="utf-8",
    )
    path = qa / QA_BRIEF_NAME
    path.write_text(brief.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8")
    return path


def load_qa_brief(qa_root: str | Path) -> QaBrief:
    """Read and validate ``QA_BRIEF.json``; the fingerprint must match the
    grading list, the settings and the sealed generated tests."""
    path = Path(qa_root) / QA_BRIEF_NAME
    if not path.is_file():
        raise QaBriefNotFound(str(path))
    try:
        brief = QaBrief.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise QaError(f"{path.name} does not match {QA_BRIEF_SCHEMA}: {exc}") from exc
    if brief.fingerprint != fingerprint(brief.grading, brief.settings, brief.testing_sha256):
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


def blind_leaks(writer_prompt: str, qa_root: str | Path, order_text: str = "") -> list[str]:
    """Facts about a compiled Writer prompt: the blind sentence missing, or list text inside it.

    Text that is already in `order_text` (the user's own order, the Writer's input) is not a leak.
    """
    leaks: list[str] = []
    if BLIND_SENTENCE not in writer_prompt:
        leaks.append("the blind sentence is missing")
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
    leaks += [f"{where} appears in the Writer prompt" for where, text in pieces if text and text in writer_prompt and text not in order_text]
    return leaks

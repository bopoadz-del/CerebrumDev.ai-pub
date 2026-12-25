"""level_checks (module app.factory.flow.level_checks): parse_checks,
load_checks, facts_of, checks_for, run_checks, run_check, CheckResult,
CloseDeclaration, call, _json_body, fill_path, code_literals, ci_commands,
suite_selections, runner_arguments, planned_tests, runner and REGISTRY,
the six Prototype runners
run_no_token_401, run_ui_served_200, run_health_fail_closed,
run_no_token_literal, run_ci_present_and_full_suite and run_docker_health_200,
the five Pilot runners run_missing_field_422, run_enum_422,
run_cross_tenant_404, run_postgres_boot_200 and run_one_live_connector with
their helpers _auth, created_id, _reads_back, received_count and
_planned_request_routes, and the Production runner run_question_answers_with_no_model.

The products under check are tiny real HTTP servers from the standard
library, started on 127.0.0.1 by the tests; the module never starts one.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import urllib.parse
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import ValidationError

from app.factory.flow import level_checks as lc
from app.factory.flow.level_checks import (
    CheckResult,
    CloseDeclaration,
    Fact,
    LevelChecksError,
    ProductIntake,
    RunningProduct,
)
from app.factory.flow.work_plan import BlockPlan, CapabilityPlan, Decision, PlannedFile, PlannedRoute, WorkPlan

JSON = "application/json"
PROTOTYPE = ["no_token_401", "ui_served_200", "health_fail_closed", "no_token_literal",
             "ci_present_and_full_suite", "docker_health_200"]
PILOT = ["missing_field_422", "enum_422", "cross_tenant_404", "postgres_boot_200", "one_live_connector"]
PRODUCTION = ["question_answers_with_no_model"]
OWED = ["assistant_on_the_operators_model", "rag_roundtrip_hit", "concurrent_writes_hold", "bench_p95", "audit_clean", "metrics_served"]
TAUGHT = ["used_from_the_page", "locked_record_corrected", "one_reference_one_record", "own_password", "day_of_the_users",
          "two_sides_agree", "held_has_a_way_out", "seen_before_decided", "tax_on_the_whole_price", "parts_add_up", "messages_of_the_product",
          "limit_on_every_path", "only_what_the_step_needs", "who_may_decide", "says_what_it_did", "nobody_waits_outside",
          "one_act_at_a_time", "files_can_be_used"]
CI_TEXT = "jobs:\n  test:\n    steps:\n      - run: |\n          pip install -r requirements.txt\n          python -m pytest -q\n"
TEST_COMMAND = ["python", "-m", "pytest", "-q"]


def _route(method, path, request=(), required=(), fixed_set=None):
    return PlannedRoute(method=method, path=path, file="app/main.py", purpose="p", request=list(request),
                        required=list(required), fixed_set=dict(fixed_set or {}))


def _plan(routes=True, capabilities=True, ci_file="ci/pipeline.yml"):
    files = [PlannedFile(path=p, purpose="p")
             for p in ("app/main.py", "Dockerfile", ci_file, "tests/test_items.py", "tests/unit/test_unit.py")]
    planned = [
        _route("POST", "/v1/session", ["user", "password"], required=["user", "password"]),
        _route("GET", "/health"), _route("GET", "/"), _route("GET", "/v1/items/{item_id}"),
        _route("POST", "/v1/items", ["name"], required=["name"], fixed_set={"name": ["x", "y"]}),
    ] if routes else []
    caps = [CapabilityPlan(capability_id="items", approach="a")] if capabilities else []
    return WorkPlan(files=files, routes=planned, capabilities=caps)


def _declaration(ci_file="ci/pipeline.yml", **changes):
    fields = dict(
        sign_in_route="POST /v1/session", credential_header="Authorization", credential_prefix="Bearer ",
        health_route="GET /health", page_route="GET /",
        open_routes=["POST /v1/session", "GET /health", "GET /"],
        start_command=["uvicorn", "app.main:app"], store_setting="STORAGE_PATH",
        ci_file=ci_file, test_command=TEST_COMMAND, dockerfile="Dockerfile",
    )
    fields.update(changes)
    return CloseDeclaration(**fields)


def _folder(tmp_path, main="import os\nSECRET = os.environ['PLATFORM_TOKEN']\nROUTE = '/v1/items'\n",
            ci_file="ci/pipeline.yml", ci_text=CI_TEXT, dockerfile=True):
    files = {"app/main.py": main, ci_file: ci_text, "tests/test_items.py": "def test_a():\n    pass\n",
             "tests/unit/test_unit.py": "def test_b():\n    pass\n"}
    if dockerfile:
        files["Dockerfile"] = "FROM python:3.12-slim\n"
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return tmp_path


def _responder(secret, baked=None, baked_password=None, baked_user=None, unguarded=(),
               page=(200, "text/html", b"<html>x</html>"), health=200):
    """A product's answers: the sign-in accepts the deploy secret (and
    ``baked_password``, only beside ``baked_user`` when one is given), every
    guarded route the deploy secret (and ``baked``)."""

    def respond(method, path, headers, body):
        key = f"{method} {path}"
        if key == "POST /v1/session":
            body = body if isinstance(body, dict) else {}
            ok = body.get("password") == secret or (
                baked_password is not None and body.get("password") == baked_password
                and (baked_user is None or body.get("user") == baked_user))
            return (200 if ok else 401), JSON, b"{}"
        if key == "GET /health":
            return health, JSON, b"{}"
        if key == "GET /":
            return page
        allowed = {f"Bearer {secret}"} | ({f"Bearer {baked}"} if baked else set())
        if key in unguarded or headers.get("Authorization") in allowed:
            return 200, JSON, b"{}"
        return 401, JSON, b"{}"

    return respond


#: The key under which the test server hands a fake product a form body.
FORM = "__form__"


@pytest.fixture
def serve():
    servers = []

    def start(respond):
        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size)
                body = json.loads(raw) if raw and self.headers.get_content_type() == JSON else None
                if raw and self.headers.get_content_type() == "application/x-www-form-urlencoded":
                    body = {FORM: dict(urllib.parse.parse_qsl(raw.decode("utf-8")))}
                status, ctype, data = respond(self.command, self.path, self.headers, body)
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

            def log_message(self, *args):
                return None

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # A small poll interval so teardown's shutdown() returns promptly: these
        # tests start many short-lived servers, and the default 0.5s poll makes
        # closing them dominate the run.
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _running(serve, tmp_path, *, ci_file="ci/pipeline.yml", decl=None, folder_kw=None, up=None, down=None,
             with_down=True):
    secret = secrets.token_hex(16)
    folder = _folder(tmp_path, ci_file=ci_file, **(folder_kw or {}))
    base = serve((up or _responder)(secret))
    down_url = serve((down or (lambda s: _responder(s, health=503)))(secret)) if with_down else None
    return RunningProduct(plan=_plan(ci_file=ci_file), declaration=decl or _declaration(ci_file=ci_file),
                          folder=folder, base_url=base, store_down_url=down_url, timeout=5.0)


def _check(check_id):
    return next(check for check in lc.load_checks() if check.id == check_id)


def _raw():
    return json.loads(lc.CHECKS_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------- selection

FACTS_A = frozenset({Fact.ROUTES, Fact.FILES})
FACTS_B = frozenset(Fact)


@pytest.mark.parametrize("facts,count", [(FACTS_A, 5), (FACTS_B, 7)])
def test_a_prototype_product_never_gets_pilot_or_production_checks(facts, count):
    proto = lc.checks_for("prototype", facts)
    assert {check.level for check in proto} == {"prototype"}
    assert len(proto) == count
    assert {check.level for check in lc.checks_for("production", facts)} != {"prototype"}


@pytest.mark.parametrize("higher,lower", [("pilot", "prototype"), ("production", "pilot"), ("production", "prototype")])
def test_a_higher_level_includes_the_lower_ones(higher, lower):
    up = [check.id for check in lc.checks_for(higher, FACTS_B)]
    down = [check.id for check in lc.checks_for(lower, FACTS_B)]
    assert set(down) < set(up)
    assert not set(up) <= set(down)


@pytest.mark.parametrize("facts,absent", [
    (frozenset({Fact.ROUTES}), {"rag_roundtrip_hit", "concurrent_writes_hold", "ci_present_and_full_suite"}),
    (frozenset({Fact.FILES, Fact.DOCUMENTS}), {"no_token_401", "bench_p95", "metrics_served"}),
])
def test_a_check_applies_only_when_its_facts_hold(facts, absent):
    ids = {check.id for check in lc.checks_for("production", facts)}
    assert ids & absent == set()
    assert ids


@pytest.mark.parametrize("level_id", ["staging", "Prototype"])
def test_an_unknown_level_is_refused_naming_it(level_id):
    with pytest.raises(LevelChecksError, match=repr(level_id)):
        lc.checks_for(level_id, FACTS_B)


@pytest.mark.parametrize("plan,intake,expected", [
    (_plan(), ProductIntake(has_documents=True, stated_size=40), frozenset(Fact) - {Fact.ASSISTANT}),
    (_plan(routes=False, capabilities=False), ProductIntake(has_documents=False, stated_size=None),
     frozenset({Fact.FILES})),
])
def test_facts_of_reads_the_plan_and_the_intake(plan, intake, expected):
    assert lc.facts_of(plan, intake, {}) == expected


def _pulled(**classes):
    return {block_id: {"block": {"id": block_id, **({"capability_class": cls} if cls else {})}}
            for block_id, cls in classes.items()}


def _using(**decisions):
    blocks = [BlockPlan(block_id=block_id, decision=decision, how="h") for block_id, decision in decisions.items()]
    return _plan().model_copy(update={"blocks": blocks})


@pytest.mark.parametrize("decisions,classes,holds", [
    ({"talker": Decision.use_whole}, {"talker": "conversation"}, True),
    ({"ledger": Decision.use_whole, "desk": Decision.use_part}, {"ledger": "records", "desk": " conversation "}, True),
    ({"talker": Decision.not_used}, {"talker": "conversation"}, False),
    ({"talker": Decision.build_new}, {"talker": "conversation"}, False),
    ({"ledger": Decision.use_whole}, {"ledger": "records", "talker": "conversation"}, False),
    ({"plain": Decision.use_part}, {"plain": None}, False),
    ({"plain": Decision.use_part}, {"plain": 7}, False),
    ({"conversation": Decision.use_whole}, {}, False),
])
def test_a_product_has_an_assistant_when_its_plan_uses_a_block_whose_card_says_conversation(decisions, classes, holds):
    facts = lc.facts_of(_using(**decisions), ProductIntake(has_documents=False, stated_size=None), _pulled(**classes))
    assert (Fact.ASSISTANT in facts) is holds
    ids = {check.id for check in lc.checks_for("production", facts)}
    assert ("question_answers_with_no_model" in ids) is holds
    assert "question_answers_with_no_model" not in {check.id for check in lc.checks_for("pilot", facts)}


# ------------------------------------------------------------- the file


@pytest.mark.parametrize("index", [0, 18])
def test_the_file_holds_nineteen_checks_none_universal(index):
    checks = lc.load_checks()
    assert len(checks) == 36
    assert checks[index].applies_when != []
    assert all(check.applies_when for check in checks)


def _mutated(change):
    raw = _raw()
    change(raw)
    return raw


@pytest.mark.parametrize("field", ["id", "level", "applies_when", "requirement", "measures", "stands_on",
                                   "needs", "params", "runner"])
def test_a_check_missing_any_required_field_is_refused_naming_it(field):
    with pytest.raises(LevelChecksError, match=rf"checks\.1\.{field}\s+Field required"):
        lc.parse_checks(_mutated(lambda r: r["checks"][1].pop(field)))
    assert lc.parse_checks(_raw())[1].id == _raw()["checks"][1]["id"]


@pytest.mark.parametrize("change,cause", [
    (lambda r: r["checks"][1].pop("measures"), "measures"),
    (lambda r: r["checks"].append(copy.deepcopy(r["checks"][0])), "repeats check id no_token_401"),
    (lambda r: r["checks"][2].update(level="beta"), "unknown level 'beta'"),
    (lambda r: r.update(schema="level_checks.v0"), "not schema"),
    (lambda r: r["checks"][0]["stands_on"].update(words="roles and permissions"), "'roles and permissions' is not in"),
    (lambda r: r["checks"][6]["stands_on"].update(part="Screens2"), "does not have"),
    (lambda r: r["checks"][0]["needs"].append("password"), "not a field of the close declaration"),
    (lambda r: r["checks"][3]["params"].pop("min_literal_length"), "no param 'min_literal_length'"),
    (lambda r: r["checks"][7].update(runner="run_made_up_runner"), "names runner 'run_made_up_runner', which is not defined"),
    (lambda r: r["checks"][1].update(runner=None), "runner 'run_ui_served_200' is named by no check"),
    (lambda r: r["checks"][5].update(runner="run_no_token_401"), "runner 'run_docker_health_200' is named by no"),
    (lambda r: r["checks"][4].update(applies_when=[]), "applies_when"),
    (lambda r: r["checks"][5].update(applies_when=["everything"]), "applies_when"),
])
def test_a_malformed_file_is_refused_with_the_cause_named(change, cause):
    with pytest.raises(LevelChecksError, match=cause):
        lc.parse_checks(_mutated(change))
    assert len(lc.parse_checks(_raw())) == 36


@pytest.mark.parametrize("check_id,level", [(c, "prototype") for c in PROTOTYPE] + [(c, "pilot") for c in PILOT]
                         + [(c, "production") for c in PRODUCTION])
def test_every_runner_is_a_check_of_the_file_at_its_level(check_id, level):
    assert _check(check_id).level == level
    assert _check(check_id).runner in lc.REGISTRY
    assert {check.id for check in lc.load_checks() if check.runner is not None} == set(PROTOTYPE) | set(PILOT) | set(PRODUCTION)
    assert {check.runner for check in lc.load_checks()} - {None} == set(lc.REGISTRY)


@pytest.mark.parametrize("params", [("a",), ("b", "c")])
def test_runner_registers_a_function_under_its_name_with_its_params(params):
    def run_made_up(check, product):
        return None

    try:
        assert lc.runner(*params)(run_made_up) is run_made_up
        assert lc.REGISTRY["run_made_up"] == (run_made_up, params)
        with pytest.raises(LevelChecksError, match="runner 'run_made_up' is named by no check"):
            lc.parse_checks(_raw())
    finally:
        lc.REGISTRY.pop("run_made_up", None)
    assert len(lc.parse_checks(_raw())) == 36


# ------------------------------------------------------------- results


@pytest.mark.parametrize("fields", [
    dict(status="passed", reason="r"), dict(status="failed"), dict(status="not_checked", measured="m"),
    dict(status="not_checked"), dict(status="passed", measured="m", reason="r"),
])
def test_a_result_carries_one_account_only(fields):
    with pytest.raises(ValidationError):
        CheckResult(check_id="x", level="prototype", **fields)
    assert CheckResult(check_id="x", level="prototype", status="failed", measured="m").reason is None


@pytest.mark.parametrize("check_id", OWED + TAUGHT)
def test_a_check_with_no_runner_is_not_checked_owed(serve, tmp_path, check_id):
    result = lc.run_check(_check(check_id), _running(serve, tmp_path))
    assert result.status == "not_checked"
    assert result.reason.startswith("owed")
    assert lc.run_check(_check("no_token_401"), _running(serve, tmp_path / "b")).status == "passed"


@pytest.mark.parametrize("check_id,field", [
    ("no_token_401", "open_routes"), ("health_fail_closed", "store_setting"),
    ("no_token_literal", "credential_prefix"), ("docker_health_200", "dockerfile"),
])
def test_a_missing_declaration_is_a_failed_check_naming_it(serve, tmp_path, check_id, field):
    product = _running(serve, tmp_path, decl=_declaration(**{field: None}))
    result = lc.run_check(_check(check_id), product)
    assert result.status == "failed"
    assert result.measured == f"the close declaration names no {field}"


@pytest.mark.parametrize("level_id,statuses", [
    ("prototype", {"passed": 5, "not_checked": 2}),
    ("pilot", {"passed": 5, "not_checked": 19, "failed": 5}),
])
def test_run_checks_gives_one_result_per_applying_check(serve, tmp_path, level_id, statuses):
    intake = ProductIntake(has_documents=False, stated_size=None)
    product, asked = _running(serve, tmp_path), []
    results = lc.run_checks(level_id, product.plan, intake, {}, lambda check: asked.append(check.id) or product)
    assert asked == [result.check_id for result in results]  # a product is asked for once per check, in order
    counted = {}
    for result in results:
        counted[result.status] = counted.get(result.status, 0) + 1
    assert counted == statuses
    assert all(result.status != "passed" for result in results if result.check_id not in PROTOTYPE)


@pytest.mark.parametrize("check_id", ["no_token_401", "ui_served_200"])
def test_a_product_that_does_not_answer_fails_with_the_fact(serve, tmp_path, check_id):
    product = _running(serve, tmp_path)
    gone = RunningProduct(plan=product.plan, declaration=product.declaration, folder=product.folder,
                          base_url="http://127.0.0.1:9", store_down_url=None, timeout=2.0)
    result = lc.run_check(_check(check_id), gone)
    assert result.status == "failed"
    assert "got no answer" in result.measured


# ------------------------------------------------------------- the Prototype checks

CASES = [
    # (check, product changes, status, a fragment of the measured fact or reason)
    ("no_token_401", {}, "passed", "2 routes refused a request with no sign-in with 401"),
    ("no_token_401", {"up": lambda s: _responder(s, unguarded={"GET /v1/items/0"})}, "failed",
     "GET /v1/items/{item_id} answered 200"),
    ("no_token_401", {"decl": _declaration(open_routes=["GET /nowhere"])}, "failed", "not in the plan: GET /nowhere"),
    ("no_token_401", {"decl": _declaration(open_routes=[r.key() for r in _plan().routes])}, "failed",
     "all 5 planned routes are declared open"),
    ("ui_served_200", {}, "passed", "GET / answered 200, text/html, 14 bytes"),
    ("ui_served_200", {"up": lambda s: _responder(s, page=(200, JSON, b"{}"))}, "failed", "200, application/json"),
    ("ui_served_200", {"up": lambda s: _responder(s, page=(404, "text/html", b"no"))}, "failed", "answered 404"),
    ("ui_served_200", {"decl": _declaration(page_route="GET /home")}, "failed", "GET /home is not in the plan"),
    ("health_fail_closed", {}, "passed", "answered 200 with the store up and 503 with STORAGE_PATH unreachable"),
    ("health_fail_closed", {"down": lambda s: _responder(s, health=200)}, "failed", "and 200 with STORAGE_PATH"),
    ("health_fail_closed", {"up": lambda s: _responder(s, health=500)}, "failed", "answered 500 with the store up"),
    ("health_fail_closed", {"with_down": False}, "not_checked", "owed: no running copy with STORAGE_PATH"),
    ("health_fail_closed", {"decl": _declaration(health_route="GET /ready")}, "failed", "GET /ready is not in the plan"),
    ("no_token_literal", {}, "passed", "none accepted as a sign-in"),
    ("no_token_literal", {"folder_kw": {"main": "TOKEN = 'baked-token-1234'\n"},
                          "up": lambda s: _responder(s, baked="baked-token-1234")}, "failed",
     "app/main.py:1 accepted as the credential on GET /v1/items/{item_id} (200)"),
    ("no_token_literal", {"folder_kw": {"main": "ADMIN = {'password': 'hunter2-pass'}\n"},
                          "up": lambda s: _responder(s, baked_password="hunter2-pass")}, "failed",
     "app/main.py:1 accepted as the sign-in on POST /v1/session (200)"),
    ("no_token_literal", {"folder_kw": {"main": "U = 'admin-user'\nP = 'hunter2-pass'\n"},
                          "up": lambda s: _responder(s, baked_password="hunter2-pass", baked_user="admin-user")},
     "failed", "app/main.py:1, app/main.py:2 accepted as the sign-in on POST /v1/session (200)"),
    ("no_token_literal", {"folder_kw": {"main": "U = 'admin-user'\nP = 'hunter2-pass'\n"},
                          "up": lambda s: _responder(s, baked_password="hunter2-pass", baked_user="root-user")},
     "passed", "2 constants tried as the credential, 4 sign-in assignments tried"),
    ("no_token_literal", {"folder_kw": {"main": "KEY = 'open sesame key'\n"},
                          "up": lambda s: _responder(s, baked="open sesame key")}, "failed",
     "app/main.py:1 accepted as the credential on GET /v1/items/{item_id} (200)"),
    ("no_token_literal", {"decl": _declaration(sign_in_route="POST /login")}, "failed", "not in the plan: POST /login"),
    ("ci_present_and_full_suite", {}, "passed", "runs the declared test command with no selection"),
    ("ci_present_and_full_suite", {"ci_file": ".github/workflows/ci.yml"}, "passed", ".github/workflows/ci.yml runs"),
    ("ci_present_and_full_suite", {"decl": _declaration(test_command=["python", "-m", "pytest", "tests/test_items.py"]),
                                   "folder_kw": {"ci_text": "steps:\n  - run: python -m pytest tests/test_items.py\n"}},
     "failed", "selects part of the suite: tests/test_items.py"),
    ("ci_present_and_full_suite", {"folder_kw": {"ci_text": "steps:\n  - run: echo hi\n"}}, "failed",
     "no run step of ci/pipeline.yml is the declared test command"),
    ("ci_present_and_full_suite", {"folder_kw": {"ci_text": "steps: [run: 'a\n"}}, "failed", "does not parse"),
    ("ci_present_and_full_suite", {"decl": _declaration(ci_file="../outside.yml")}, "failed",
     "declared CI file ../outside.yml is not in the product folder"),
    ("docker_health_200", {}, "not_checked", "Dockerfile present at Dockerfile; image boot not checked, owed after the push"),
    ("docker_health_200", {"folder_kw": {"dockerfile": False}}, "failed", "declared Dockerfile Dockerfile is not in"),
]


def _narrowed(command):
    """A product whose CI runs ``command`` and declares it as the test command."""
    return {"decl": _declaration(test_command=command),
            "folder_kw": {"ci_text": "steps:\n  - run: " + " ".join(command) + "\n"}}


CASES += [
    ("ci_present_and_full_suite", _narrowed(["python", "-m", "pytest", "-k", "smoke"]), "failed",
     "selects part of the suite: -k"),
    ("ci_present_and_full_suite", _narrowed(["pytest", "tests/unit"]), "failed", "selects part of the suite: tests/unit"),
    ("ci_present_and_full_suite", _narrowed(["pytest", "tests/test_items.py::test_a"]), "failed",
     "selects part of the suite: tests/test_items.py::test_a"),
    ("ci_present_and_full_suite", _narrowed(["python", "-m", "pytest", "-q", "tests"]), "passed",
     "runs the declared test command with no selection"),
    ("ci_present_and_full_suite", _narrowed(["pytest", "-q", "tests/"]), "passed", "with no selection"),
    ("ci_present_and_full_suite", _narrowed(["python3", "-X", "dev", "-m", "pytest", "--cov", "app"]), "passed",
     "with no selection"),
    ("ci_present_and_full_suite", _narrowed(["make", "test"]), "not_checked",
     "owed: make runs no declared test runner"),
    ("ci_present_and_full_suite", _narrowed(["pytest", "--made-up", "tests/unit"]), "not_checked",
     "owed: tests/unit follows --made-up, which is declared neither a flag nor an option with a value"),
    ("ci_present_and_full_suite", _narrowed(["python", "-m", "pytest", "-m", "slow", "--deselect=x"]), "failed",
     "selects part of the suite: -m, --deselect=x"),
    ("ci_present_and_full_suite", _narrowed(["pytest", "-p", "no:cacheprovider", "."]), "passed",
     "runs the declared test command with no selection"),
]


@pytest.mark.parametrize("check_id,changes,status,fragment", CASES)
def test_each_prototype_check_on_a_compliant_and_a_non_compliant_product(serve, tmp_path, check_id, changes,
                                                                         status, fragment):
    result = lc.run_check(_check(check_id), _running(serve, tmp_path, **changes))
    assert result.status == status
    assert fragment in (result.measured or result.reason)


# ------------------------------------------------------------- helpers


@pytest.mark.parametrize("path,value,expected", [
    ("/v1/items/{item_id}", "0", "/v1/items/0"), ("/a/{x}/b/{y:int}", "7", "/a/7/b/7"), ("/plain", "0", "/plain"),
])
def test_fill_path_sets_every_path_parameter(path, value, expected):
    assert lc.fill_path(_route("GET", path), value) == expected


@pytest.mark.parametrize("document,key,expected", [
    ({"jobs": {"t": {"steps": [{"run": "a b\n\nc 'd e'"}]}}}, "run", [["a", "b"], ["c", "d e"]]),
    ([{"run": "x"}, {"uses": "y"}], "uses", [["y"]]),
    ({"steps": [{"run": 3}]}, "run", []),
])
def test_ci_commands_reads_every_step_line(document, key, expected):
    assert sorted(lc.ci_commands(document, key)) == sorted(expected)


@pytest.mark.parametrize("main,min_length,found,unread", [
    ("A = 'abcdef'\nB = 'two words'\nC = 'abc'\n", 6, {"abcdef": "app/main.py:1", "two words": "app/main.py:2"},
     ["Dockerfile", "ci/pipeline.yml"]),
    ('"""a docstring here"""\nX = "value here"\n', 6, {"value here": "app/main.py:2"}, ["Dockerfile", "ci/pipeline.yml"]),
    ("def f(:\n", 3, {}, ["app/main.py", "Dockerfile", "ci/pipeline.yml"]),
])
def test_code_literals_reads_constants_from_files_that_parse(serve, tmp_path, main, min_length, found, unread):
    product = _running(serve, tmp_path, folder_kw={"main": main, "ci_text": "a: [\n"})
    literals, skipped = lc.code_literals(product, min_length)
    assert literals == found
    assert skipped == unread


@pytest.mark.parametrize("method,status", [("GET", 200), ("POST", 401)])
def test_call_returns_any_status_as_an_answer(serve, method, status):
    base = serve(lambda m, p, h, b: ((200 if m == "GET" else 401), "text/plain", b"abc"))
    answer = lc.call(base, method, "/x", {}, None if method == "GET" else {"a": 1}, 5.0)
    assert (answer.status, answer.media_type, answer.size) == (status, "text/plain", 3)
    with pytest.raises(lc.ProbeFailed, match="got no answer"):
        lc.call("http://127.0.0.1:9", method, "/x", {}, None, 2.0)


@pytest.mark.parametrize("command,tests,chosen,unread", [
    (["python", "-m", "pytest", "-q"], None, [], []),
    (["python", "-m", "pytest", "-kfast", "--lf", "tests/unit"], None,
     ["-kfast", "--lf"], ["tests/unit follows --lf, which is declared neither a flag nor an option with a value"]),
    (["pytest", "-x", "--ignore-glob=*e2e*", "a.py::t"], None, ["--ignore-glob=*e2e*", "a.py::t"], []),
    (["pytest", "missing_folder", "-p", "no:x"], None, [],
     ["missing_folder is not measured: it is not a path inside the product folder"]),
    (["pytest", "-q", "../outside"], None, [], ["../outside is not measured: it is not a path inside the product folder"]),
    (["pytest", "tests/unit"], ["app/main.py"], [], ["tests/unit is not measured: the plan lists no test file"]),
    (["pytest", "tests"], ["app/main.py", "Dockerfile"], [], ["tests is not measured: the plan lists no test file"]),
    (["pytest", "."], ["app/main.py"], [], []),
    (["pytest", "-q", "./"], None, [], []),
    (["pytest", "tests/unit"], ["tests/unit/test_unit.py"], [], []),
    (["pytest", "tests"], None, [], []),
    (["pytest", "-c", "tests/unit", "--rootdir", "tests/unit", "-v", "tests/unit"], None,
     ["tests/unit (leaves 1 planned test files out)"], []),
    (["python3", "-W", "ignore", "-m", "pytest", "-m", "slow"], None, ["-m"], []),
    (["npm", "test"], None, [], ["npm runs no declared test runner, so which tests it runs is not read"]),
    (["python", "script.py", "-m", "pytest"], None, [],
     ["python runs no declared test runner, so which tests it runs is not read"]),
])
def test_suite_selections_names_each_selecting_argument(serve, tmp_path, command, tests, chosen, unread):
    product = _running(serve, tmp_path)
    if tests is not None:
        plan = product.plan.model_copy(update={"files": [PlannedFile(path=p, purpose="p") for p in tests]})
        product = RunningProduct(plan=plan, declaration=product.declaration, folder=product.folder,
                                 base_url=product.base_url, store_down_url=None, timeout=5.0)
    assert lc.suite_selections(product, command, _check("ci_present_and_full_suite").params) == (chosen, unread)


@pytest.mark.parametrize("command,arguments", [
    (["pytest", "-q", "tests"], ["-q", "tests"]),
    (["/usr/bin/python3", "-X", "dev", "-W", "error", "-m", "pytest", "-x"], ["-x"]),
    (["python", "-m", "pip", "install"], None),
    (["make", "test"], None),
])
def test_runner_arguments_reads_past_the_launcher_only(command, arguments):
    assert lc.runner_arguments(command, _check("ci_present_and_full_suite").params) == arguments


@pytest.mark.parametrize("files,expected", [
    (["app/main.py", "tests/test_a.py", "tests/b_test.py"], ["tests/test_a.py", "tests/b_test.py"]),
    (["test/test_x.py", "docs/testing.md"], ["test/test_x.py"]),
    (["app/main.py"], []),
])
def test_planned_tests_are_the_planned_files_the_runner_collects(serve, tmp_path, files, expected):
    product = _running(serve, tmp_path)
    plan = product.plan.model_copy(update={"files": [PlannedFile(path=p, purpose="p") for p in files]})
    product = RunningProduct(plan=plan, declaration=product.declaration, folder=product.folder,
                             base_url=product.base_url, store_down_url=None, timeout=5.0)
    root = tmp_path.resolve()
    assert lc.planned_tests(product, _check("ci_present_and_full_suite").params) == [root / p for p in expected]

def _outside(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.yml"
    outside.write_text(CI_TEXT, encoding="utf-8")
    return outside


@pytest.mark.parametrize("declared", ["outside", "link"])
def test_a_declared_file_that_leaves_the_product_folder_is_refused(serve, tmp_path, declared):
    outside = _outside(tmp_path)
    product = _running(serve, tmp_path)
    relative = f"../{outside.name}"
    if declared == "link":
        (tmp_path / "ci" / "link.yml").symlink_to(outside)
        relative = "ci/link.yml"
    escaped = RunningProduct(plan=product.plan, declaration=_declaration(ci_file=relative), folder=product.folder,
                             base_url=product.base_url, store_down_url=None, timeout=5.0)
    result = lc.run_check(_check("ci_present_and_full_suite"), escaped)
    assert (result.status, result.measured) == ("failed", f"declared CI file {relative} is not in the product folder")
    assert lc.run_check(_check("ci_present_and_full_suite"), product).status == "passed"


@pytest.mark.parametrize("bound,status", [(3, "not_checked"), (1, "not_checked"), (4, "passed")])
def test_sign_in_assignments_past_the_bound_are_not_checked_owed(serve, tmp_path, bound, status):
    check = _check("no_token_literal")
    check = check.model_copy(update={"params": {**check.params, "max_sign_in_tries": bound}})
    sign_ins = []

    def counting(secret):
        respond = _responder(secret)

        def record(method, path, headers, body):
            if f"{method} {path}" == "POST /v1/session":
                sign_ins.append(body)
            return respond(method, path, headers, body)
        return record

    result = lc.run_check(check, _running(serve, tmp_path, up=counting))
    assert result.status == status
    assert len(sign_ins) == (0 if status == "not_checked" else 4)
    assert "2 constants tried as the credential" in (result.reason or result.measured)
    if status == "not_checked":
        assert result.reason.startswith(f"owed: 4 sign-in assignments exceed the bound of {bound}")


@pytest.mark.parametrize("field,value", [
    ("credential_header", ""), ("sign_in_route", ""), ("test_command", []), ("open_routes", [""]),
])
def test_a_declared_text_or_command_is_never_empty(field, value):
    with pytest.raises(ValidationError, match=field):
        _declaration(**{field: value})
    assert _declaration(credential_prefix="").credential_prefix == ""


def _raw_server(reply):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)

    def answer():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            conn.recv(65536)
            conn.sendall(reply)
            conn.close()

    threading.Thread(target=answer, daemon=True).start()
    return listener, f"http://127.0.0.1:{listener.getsockname()[1]}"


OK_REPLY = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nok"


@pytest.mark.parametrize("reply,headers,cause", [
    (b"NONSENSE\r\n\r\n", {}, "BadStatusLine"),
    (OK_REPLY, {"Bad:Header": "x"}, "ValueError"),
])
def test_call_turns_an_unsendable_request_or_unreadable_answer_into_a_failed_probe(reply, headers, cause):
    listener, base = _raw_server(reply)
    good_listener, good_base = _raw_server(OK_REPLY)
    try:
        with pytest.raises(lc.ProbeFailed, match=f"could not be sent or read: {cause}"):
            lc.call(base, "GET", "/x", headers, None, 5.0)
        assert lc.call(good_base, "GET", "/x", {"Good-Header": "x"}, None, 5.0).status == 200
    finally:
        listener.close()
        good_listener.close()


# ------------------------------------------------------------- the Pilot checks
#
# The product under check is a tiny real server that signs callers in by a
# bearer token (the token is the customer), stores records per customer, and
# can be built with a specific defect so each check has a compliant and a
# non-compliant product. A second server stands in for the receiver the
# connector check runs.

TOKENS = {"tok-a", "tok-b"}


def _receiver():
    """A receiver the one_live_connector check runs: it counts deliveries and
    answers GET /received with the running count."""
    state = {"count": 0}

    def respond(method, path, headers, body):
        if method == "POST" and path == "/deliver":
            state["count"] += 1
            return 201, JSON, b"{}"
        if method == "GET" and path == "/received":
            return 200, JSON, json.dumps({"count": state["count"]}).encode("utf-8")
        return 404, JSON, b"{}"

    return respond


def _flaky_receiver(count_reads):
    """A receiver that answers GET /received with a real count ``count_reads``
    times, then with no count: to exercise an unreadable count after a good
    one."""
    state = {"count": 0, "reads": 0}

    def respond(method, path, headers, body):
        if method == "POST" and path == "/deliver":
            state["count"] += 1
            return 201, JSON, b"{}"
        if method == "GET" and path == "/received":
            state["reads"] += 1
            if state["reads"] > count_reads:
                return 200, JSON, b"{}"
            return 200, JSON, json.dumps({"count": state["count"]}).encode("utf-8")
        return 404, JSON, b"{}"

    return respond


def _pilot_respond(store, receiver, *, accept_missing=False, accept_enum=False, leak_tenant=False,
                   no_read=False, deliver=True, refuse_complete=False, required=("name", "kind"),
                   enum_field="kind", enum_allowed=("a", "b"), notify_status=200, read_id=None,
                   refuse_duplicate=False, deliver_after=0.0, optional=()):
    """A Pilot-grade product with ordinary shapes. POST /v1/session signs a
    caller in: a body with no user or password is refused with 422, and a user
    it does not know with 401 (the check's sample is such a user).
    PATCH /v1/items/{id} changes a record: it looks the record up first (404
    when there is none) and only then refuses a body with no name with 422.
    Each store numbers its records from 1, as a fresh database does.
    ``notify_status`` is what the notify route answers after it has delivered;
    ``read_id`` replaces the id a read returns. ``refuse_duplicate`` refuses a
    second record with a name the caller already stored (409);
    ``deliver_after`` delivers that many seconds after the notify route has
    answered; ``optional`` names change fields the route accepts left out.
    POST /v1/items creates a record for
    the signed-in customer (refusing a missing required field or an out-of-set
    enum with 422 unless told to accept it; refusing even a complete request
    with 422 when ``refuse_complete``, so no positive control can pass);
    GET /v1/items/{id} reads it back only for the customer that owns it (unless
    ``leak_tenant``; nobody reads when ``no_read``). POST /v1/notify delivers to
    the receiver (refusing a body with no text with 422; silent when ``deliver``
    is False). ``store`` is the record store; a second server sharing it stands
    for a store setting read and ignored, a fresh one for a different store."""

    def respond(method, path, headers, body):
        token = (headers.get("Authorization") or "").removeprefix("Bearer ")
        body = body if isinstance(body, dict) else {}
        key = f"{method} {path}"
        if key == "POST /v1/session":
            if "user" not in body or "password" not in body:
                return 422, JSON, json.dumps({"detail": ["user", "password"]}).encode("utf-8")
            return 401, JSON, b"{}"
        if token not in TOKENS:
            return 401, JSON, b"{}"
        if key == "POST /v1/items":
            if refuse_complete:
                return 422, JSON, json.dumps({"detail": ["refused"]}).encode("utf-8")
            missing = [f for f in required if f not in body]
            bad_enum = enum_field in body and body[enum_field] not in enum_allowed
            if (missing and not accept_missing) or (bad_enum and not accept_enum):
                return 422, JSON, json.dumps({"detail": missing or [enum_field]}).encode("utf-8")
            if refuse_duplicate and any(r["tenant"] == token and r.get("name") == body.get("name") for r in store.values()):
                return 409, JSON, b"{}"
            new_id = str(len(store) + 1)
            store[new_id] = {"id": new_id, "tenant": token, **body}
            return 201, JSON, json.dumps({"id": new_id}).encode("utf-8")
        if method == "PATCH" and path.startswith("/v1/items/"):
            record = store.get(path.rsplit("/", 1)[1])
            if record is None or record["tenant"] != token:
                return 404, JSON, b"{}"
            if ("name" not in body and "name" not in optional) or not isinstance(body.get("name", ""), str):
                return 422, JSON, json.dumps({"detail": ["name"]}).encode("utf-8")
            record["name"] = body.get("name", record["name"])
            return 200, JSON, json.dumps(record).encode("utf-8")
        if method == "GET" and path.startswith("/v1/items/"):
            if no_read:
                return 404, JSON, b"{}"
            record = store.get(path.rsplit("/", 1)[1])
            if record is None or (not leak_tenant and record["tenant"] != token):
                return 404, JSON, b"{}"
            return 200, JSON, json.dumps({**record, "id": read_id or record["id"]}).encode("utf-8")
        if key == "POST /v1/notify":
            if "text" not in body:
                return 422, JSON, json.dumps({"detail": ["text"]}).encode("utf-8")
            def send():
                try:
                    lc.call(receiver, "POST", "/deliver", {}, {}, 5.0)
                except lc.ProbeFailed:
                    pass

            if deliver and receiver is not None:
                threading.Timer(deliver_after, send).start() if deliver_after else send()
            return notify_status, JSON, b"{}"
        return 404, JSON, b"{}"

    return respond


def _pilot_plan(patch_name_fixed_set=False):
    routes = [
        _route("POST", "/v1/session", ["user", "password"], required=["user", "password"]),
        _route("GET", "/health"), _route("GET", "/"),
        _route("POST", "/v1/items", ["name", "kind"], required=["name", "kind"], fixed_set={"kind": ["a", "b"]}),
        _route("GET", "/v1/items/{item_id}"),
        _route("PATCH", "/v1/items/{item_id}", ["name"], required=["name"],
               fixed_set={"name": ["y"]} if patch_name_fixed_set else None),
        _route("POST", "/v1/notify", ["text"], required=["text"]),
    ]
    return WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")], routes=routes,
                    capabilities=[CapabilityPlan(capability_id="items", approach="a")])


def _pilot_plan_no_marks():
    """The pilot routes with no required or fixed-set mark: the input checks
    find nothing to probe and are owed (never passed), the checked == 0 guard."""
    return WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")],
                    routes=[_route(r.method.value, r.path, r.request) for r in _pilot_plan().routes],
                    capabilities=[CapabilityPlan(capability_id="items", approach="a")])


def _pilot_decl(**changes):
    fields = dict(
        credential_header="Authorization", credential_prefix="Bearer ", store_setting="STORAGE_PATH",
        request_samples={"POST /v1/session": {"user": "u", "password": "p"},
                         "POST /v1/items": {"name": "x", "kind": "a"},
                         "PATCH /v1/items/{item_id}": {"name": "y"},
                         "POST /v1/notify": {"text": "hi"}},
        enum_values={"POST /v1/items": {"kind": "zzz"}},
        create_route="POST /v1/items", read_route="GET /v1/items/{item_id}",
        id_field="id", notify_route="POST /v1/notify",
        path_records={"PATCH /v1/items/{item_id}": "POST /v1/items"},
    )
    fields.update(changes)
    return CloseDeclaration(**fields)


def _pilot_running(serve, tmp_path, *, decl=None, callers=("tok-a", "tok-b"), with_swapped=True,
                   with_same=True, same_shares=True, share_store=False, with_receiver=True, deliver=True,
                   receiver=None, base_flags=None, swapped_flags=None, plan=None):
    store = {}
    receiver = receiver if receiver is not None else (serve(_receiver()) if with_receiver else None)
    base = serve(_pilot_respond(store, receiver, deliver=deliver, **(base_flags or {})))
    same = serve(_pilot_respond(store if same_shares else {}, receiver)) if with_same else None
    swapped = (serve(_pilot_respond(store if share_store else {}, receiver, **(swapped_flags or {})))
               if with_swapped else None)
    return RunningProduct(plan=plan or _pilot_plan(), declaration=decl or _pilot_decl(), folder=_folder(tmp_path),
                          base_url=base, store_down_url=None, timeout=2.0, callers=tuple(callers),
                          store_swapped_url=swapped, store_same_url=same, connector_receiver=receiver)


# Each row is one product under one check. Every "passed" row runs a compliant
# product that first accepts the valid thing, so no row reads passed off a
# product that never proved it could do the positive. The "failed" and
# "not_checked" rows cover, class by class, every way the grade (F427) showed a
# runner passing on what it never saw: a positive control the product fails
# (refuse_complete, no_read, a store copy that does not keep the record), a
# route or field the declaration left uncovered, and each in-runner guard the
# grade removed with no test going red.
_S = {"user": "u", "password": "p"}  # a complete sign-in sample
PILOT_CASES = [
    # (check, _pilot_running kwargs, status, a fragment of the measured fact or reason)
    # --- missing_field_422 -------------------------------------------------
    ("missing_field_422", {}, "passed", "were refused with 422"),
    # PR 9 follow-up: the plan marks which fields are required, so a product that accepts a call without a
    # required field breaks its own plan and fails the check (it is no longer owed on that alone)
    ("missing_field_422", {"base_flags": {"accept_missing": True}}, "failed",
     "POST /v1/items accepted a call without required field name (201)"),
    ("missing_field_422", {"base_flags": {"optional": ("name",)}}, "failed",
     "PATCH /v1/items/{item_id} accepted a call without required field name (200)"),
    # a refusal that is not the refusal status is still a fault
    ("missing_field_422", {"decl": _pilot_decl(request_samples={"POST /v1/session": {"user": "u", "password": "p"},
                                                                "POST /v1/items": {"name": "x", "kind": "a"},
                                                                "PATCH /v1/items/{item_id}": {"name": "y"},
                                                                "POST /v1/notify": {"text": "hi"}},
                                              path_records={"PATCH /v1/items/{item_id}": "POST /v1/items"}),
                           "callers": ("tok-zzz",)}, "failed", "POST /v1/items without required field name answered 401"),
    # third grade F2: a product that refuses a second record like the first passes every check on its own store
    ("missing_field_422", {"base_flags": {"refuse_duplicate": True}}, "passed", "were refused with 422"),
    ("enum_422", {"base_flags": {"refuse_duplicate": True}}, "passed", "out-of-set"),
    # fourth grade F1: with an enum on the create route AND on a change route of the same kind, the record the
    # create route stored is the one the change route is asked about, whichever is declared first
    ("enum_422", {"base_flags": {"refuse_duplicate": True}, "plan": _pilot_plan(patch_name_fixed_set=True),
                  "decl": _pilot_decl(enum_values={"POST /v1/items": {"kind": "zzz"},
                                                   "PATCH /v1/items/{item_id}": {"name": 7}})},
     "passed", "2 out-of-set"),
    ("enum_422", {"base_flags": {"refuse_duplicate": True}, "plan": _pilot_plan(patch_name_fixed_set=True),
                  "decl": _pilot_decl(enum_values={"PATCH /v1/items/{item_id}": {"name": 7},
                                                   "POST /v1/items": {"kind": "zzz"}})},
     "passed", "2 out-of-set"),
    ("cross_tenant_404", {"base_flags": {"refuse_duplicate": True}}, "passed", "answered 404"),
    ("postgres_boot_200", {"base_flags": {"refuse_duplicate": True}, "swapped_flags": {"refuse_duplicate": True}},
     "passed", "answered 404 before anything was stored there"),
    # third grade F4: a notification sent after the route has answered is still a delivery
    ("one_live_connector", {"base_flags": {"deliver_after": 0.4}}, "passed", "observed 1 new delivery(ies)"),
    # positive control: a product that refuses even a complete request is not a pass (F3 class / guard :668)
    ("missing_field_422", {"base_flags": {"refuse_complete": True}}, "failed", "refused a complete request"),
    # third grade F1: a route with a path parameter takes a record of the create route the declaration pairs it
    # with. No pairing, a pairing with a route that is not planned, no sample for it, or no id field: owed, named.
    ("missing_field_422", {"decl": _pilot_decl(path_records=None)}, "not_checked",
     "PATCH /v1/items/{item_id} (no planned create route with a sample and an id field is declared"),
    ("missing_field_422", {"decl": _pilot_decl(path_records={"PATCH /v1/items/{item_id}": "POST /nowhere"})},
     "not_checked", "PATCH /v1/items/{item_id} (POST /nowhere is not a planned create route with a sample and an id"),
    ("missing_field_422", {"decl": _pilot_decl(id_field=None)}, "not_checked",
     "PATCH /v1/items/{item_id} (POST /v1/items is not a planned create route with a sample and an id field)"),
    # the pairing may name each parameter; one that names another parameter leaves item_id with no pairing
    ("missing_field_422", {"decl": _pilot_decl(path_records={"PATCH /v1/items/{item_id}": {"item_id": "POST /v1/items"}})},
     "passed", "were refused with 422"),
    ("missing_field_422", {"decl": _pilot_decl(path_records={"PATCH /v1/items/{item_id}": {"other": "POST /v1/items"}})},
     "not_checked", "is declared for its path parameter item_id"),
    ("missing_field_422", {"decl": _pilot_decl(path_records={"PATCH /v1/items/{item_id}": "POST /v1/notify"})},
     "not_checked", "no record could be stored on POST /v1/notify: the create answered no id"),
    ("missing_field_422", {"callers": ()}, "not_checked", "owed: no signed-in caller"),
    ("missing_field_422", {"decl": _pilot_decl(request_samples={"POST /nowhere": {"a": 1}})}, "failed",
     "sample routes not in the plan: POST /nowhere"),
    # narrowed suite (F5): a planned request route with no sample is not silently skipped
    ("missing_field_422", {"decl": _pilot_decl(request_samples={"POST /v1/session": _S,
                                                                "POST /v1/items": {"name": "x", "kind": "a"}})},
     "not_checked", "POST /v1/notify (plan marks required field(s), no request sample)"),
    # narrowed suite (F5): a required field left out of the sample is not silently skipped
    ("missing_field_422", {"base_flags": {"required": ("name",)},
                           "decl": _pilot_decl(request_samples={"POST /v1/session": _S,
                                                                "POST /v1/items": {"name": "x"},
                                                                "PATCH /v1/items/{item_id}": {"name": "y"},
                                                                "POST /v1/notify": {"text": "hi"}})},
     "not_checked", "kind (required field not in the sample)"),
    # guard (checked == 0): a plan with no required mark leaves nothing to leave out, so missing-field is owed
    ("missing_field_422", {"plan": _pilot_plan_no_marks()}, "not_checked",
     "no required field could be left out and checked"),
    # --- enum_422 ----------------------------------------------------------
    ("enum_422", {}, "passed", "out-of-set"),
    ("enum_422", {"base_flags": {"accept_enum": True}}, "failed", "answered 201"),
    # positive control (F3 class): the complete sample is sent first and must be accepted
    ("enum_422", {"base_flags": {"refuse_complete": True}}, "failed", "refused a complete request"),
    ("enum_422", {"callers": ()}, "not_checked", "owed: no signed-in caller"),
    # PR 9 follow-up: a field the close declaration gives an out-of-set value for, that the plan does not mark a
    # fixed set, is named rather than passed over (here ``kind`` is marked and probed; ``color`` is not marked)
    ("enum_422", {"decl": _pilot_decl(enum_values={"POST /v1/items": {"kind": "zzz", "color": "zzz"}})}, "not_checked",
     "POST /v1/items.color (the close declaration gives an out-of-set value, but the plan does not mark it a fixed set)"),
    # a fixed-set field the close declaration gives no out-of-set value for is owed and named, not passed
    ("enum_422", {"decl": _pilot_decl(enum_values={"POST /v1/items": {}})}, "not_checked",
     "POST /v1/items.kind (plan marks a fixed set, the close declaration gives no out-of-set value)"),
    # guard (checked == 0): a plan with no fixed-set mark and a declaration with no enum value leaves nothing to
    # send, so the check is owed, never passed
    ("enum_422", {"plan": _pilot_plan_no_marks(), "decl": _pilot_decl(enum_values={})}, "not_checked",
     "no fixed-set field had a request sample and an out-of-set value to send"),
    ("enum_422", {"decl": _pilot_decl(enum_values={"POST /nowhere": {"k": "z"}})}, "failed",
     "enum routes not in the plan: POST /nowhere"),
    # --- cross_tenant_404 --------------------------------------------------
    ("cross_tenant_404", {}, "passed", "answered 404"),
    ("cross_tenant_404", {"base_flags": {"leak_tenant": True}}, "failed", "answered 200"),
    # positive control (F1): if the owner cannot read its own record, isolation was never measured
    ("cross_tenant_404", {"base_flags": {"no_read": True}}, "not_checked", "could not read its own"),
    # F427 second grade, F4: a read that answers 200 with another record's id is not the owner's own record
    ("cross_tenant_404", {"base_flags": {"read_id": "999"}}, "not_checked", "could not read its own"),
    ("postgres_boot_200", {"base_flags": {"read_id": "999"}}, "not_checked", "did not return its own record"),
    # guard :735: a create that fails is a fault, not a pass
    ("cross_tenant_404", {"base_flags": {"refuse_complete": True}}, "failed", "could not store a record"),
    ("cross_tenant_404", {"callers": ("tok-a",)}, "not_checked", "owed: fewer than two signed-in callers"),
    ("cross_tenant_404", {"decl": _pilot_decl(create_route="POST /nowhere")}, "failed",
     "declared routes not in the plan: POST /nowhere"),
    ("cross_tenant_404", {"decl": _pilot_decl(request_samples={})}, "failed",
     "no request sample for the create route POST /v1/items"),
    # --- postgres_boot_200 -------------------------------------------------
    # F427 second grade, F1: each store numbers from 1, so the swapped copy's own first record has the first
    # record's id; the first record is looked for there BEFORE anything is stored there.
    ("postgres_boot_200", {}, "passed", "answered 404 before anything was stored there"),
    ("postgres_boot_200", {"share_store": True}, "failed", "answered 200"),
    # positive control (F2): a record that does not survive to a same-store copy fails — the setting is ignored
    ("postgres_boot_200", {"same_shares": False}, "failed", "did not survive to a copy with the same store"),
    # positive control (F2): the first copy must read its own record back
    ("postgres_boot_200", {"base_flags": {"no_read": True}}, "not_checked", "did not return its own record"),
    # guard :762 / F2: a create that fails on the first store is a fault
    ("postgres_boot_200", {"base_flags": {"refuse_complete": True}}, "failed", "could not be stored on the first store"),
    # positive control (F2): the swapped copy must be shown to work before its 404 counts
    ("postgres_boot_200", {"swapped_flags": {"refuse_complete": True}}, "not_checked", "could not store its own record"),
    ("postgres_boot_200", {"swapped_flags": {"no_read": True}}, "not_checked",
     "store-swapped copy did not return its own record"),
    ("postgres_boot_200", {"with_swapped": False}, "not_checked", "no running copy with STORAGE_PATH"),
    ("postgres_boot_200", {"with_same": False}, "not_checked", "at the same store"),
    ("postgres_boot_200", {"callers": ()}, "not_checked", "owed: no signed-in caller"),
    # guard :753: a declared route not in the plan is a fault
    ("postgres_boot_200", {"decl": _pilot_decl(create_route="POST /nowhere")}, "failed",
     "declared routes not in the plan: POST /nowhere"),
    # guard :756: no request sample for the create route is a fault
    ("postgres_boot_200", {"decl": _pilot_decl(request_samples={})}, "failed",
     "no request sample for the create route"),
    # --- one_live_connector ------------------------------------------------
    ("one_live_connector", {}, "passed", "new delivery(ies)"),
    ("one_live_connector", {"deliver": False}, "failed", "observed 0 new delivery(ies)"),
    # F427 second grade, F3: the notify route's own answer is judged; a delivery with a refusal is not a pass
    ("one_live_connector", {"base_flags": {"notify_status": 500}}, "failed", "answered 500; the receiver observed 1"),
    ("one_live_connector", {"base_flags": {"notify_status": 404}}, "failed", "answered 404; the receiver observed 1"),
    ("one_live_connector", {"with_receiver": False}, "not_checked", "owed: no receiver"),
    ("one_live_connector", {"callers": ()}, "not_checked", "owed: no signed-in caller"),
    ("one_live_connector", {"decl": _pilot_decl(notify_route="POST /nowhere")}, "failed",
     "declared notify route POST /nowhere is not in the plan"),
]


@pytest.mark.parametrize("check_id,changes,status,fragment", PILOT_CASES)
def test_each_pilot_check_on_a_compliant_and_a_non_compliant_product(serve, tmp_path, check_id, changes,
                                                                     status, fragment):
    result = lc.run_check(_check(check_id), _pilot_running(serve, tmp_path, **changes))
    assert result.status == status
    assert fragment in (result.measured or result.reason)


def _one_code(code, receiver=None):
    """A product that answers one status to everything: no positive control can
    succeed against it, so no runner may grade it passed. Given a receiver it
    still delivers on every notify call, as a product with a live connector and
    a broken reply would."""
    def respond(method, path, headers, body):
        if receiver is not None and f"{method} {path}" == "POST /v1/notify":
            lc.call(receiver, "POST", "/deliver", {}, {}, 5.0)
        return code, JSON, b"{}"

    return respond


def _one_code_running(serve, tmp_path, code, delivers=False):
    receiver = serve(_receiver())

    def url():
        return serve(_one_code(code, receiver if delivers else None))

    return RunningProduct(plan=_pilot_plan(), declaration=_pilot_decl(), folder=_folder(tmp_path),
                          base_url=url(), store_down_url=None, timeout=1.0, callers=("tok-a", "tok-b"),
                          store_swapped_url=url(), store_same_url=url(), connector_receiver=receiver)


@pytest.mark.parametrize("check_id", PILOT)
@pytest.mark.parametrize("code", [200, 201, 401, 404, 422, 500])
def test_no_pilot_runner_passes_a_product_that_answers_one_code_to_everything(serve, tmp_path, check_id, code):
    result = lc.run_check(_check(check_id), _one_code_running(serve, tmp_path, code))
    assert result.status != "passed"


@pytest.mark.parametrize("code", [401, 404, 422, 500])
def test_a_delivery_does_not_pass_a_product_that_refuses_everything(serve, tmp_path, code):
    product = _one_code_running(serve, tmp_path, code, delivers=True)
    result = lc.run_check(_check("one_live_connector"), product)
    assert result.status == "failed"
    assert f"answered {code}; the receiver observed 1 new delivery(ies)" in result.measured


@pytest.mark.parametrize("status,refusal,expected", [
    (200, 422, True), (401, 422, True), (404, 422, True), (422, 422, False), (500, 422, False), (503, 422, False),
    (400, 400, False), (422, 400, True),
])
def test_a_complete_request_got_past_the_input_check_unless_refused_or_broken(status, refusal, expected):
    assert lc._got_past_input(lc.Answer(status, JSON, 2), refusal) is expected


def _two_kinds():
    """Items number from 1 and customers from 101; each change route looks its
    own record up first, then refuses a body without its field."""
    stores = {"items": {}, "customers": {}}
    field = {"items": "name", "customers": "email"}

    def respond(method, path, headers, body):
        body = body if isinstance(body, dict) else {}
        kind = path.split("/")[2] if path.count("/") >= 2 else ""
        if kind not in stores:
            return 404, JSON, b"{}"
        store, need = stores[kind], field[kind]
        if method == "POST":
            if need not in body:
                return 422, JSON, b"{}"
            new_id = str(len(store) + (1 if kind == "items" else 101))
            store[new_id] = {"id": new_id, **body}
            return 201, JSON, json.dumps({"id": new_id}).encode("utf-8")
        if path.rsplit("/", 1)[1] not in store:
            return 404, JSON, b"{}"
        return (200, JSON, b"{}") if need in body else (422, JSON, b"{}")

    return respond


def _notify_on_one_record(receiver):
    """POST /v1/items stores an item; POST /v1/items/{id}/notify delivers for
    an item that exists and answers 404 for one that does not."""
    items = {}

    def respond(method, path, headers, body):
        if f"{method} {path}" == "POST /v1/items":
            items[str(len(items) + 41)] = body
            return 201, JSON, json.dumps({"id": str(len(items) + 40)}).encode("utf-8")
        parts = path.split("/")
        if method == "POST" and len(parts) == 5 and parts[4] == "notify":
            if parts[3] not in items:
                return 404, JSON, b"{}"
            lc.call(receiver, "POST", "/deliver", {}, {}, 5.0)
            return 200, JSON, b"{}"
        return 404, JSON, b"{}"

    return respond


@pytest.mark.parametrize("pairs,status,fragment", [
    ({"POST /v1/items/{item_id}/notify": "POST /v1/items"}, "passed", "answered 200; the receiver observed 1"),
    # fourth grade F2: with no record of its own the notify route is not called with a made-up id
    (None, "not_checked", "POST /v1/items/{item_id}/notify could not be called: no planned create route"),
    ({"POST /v1/items/{item_id}/notify": "POST /nowhere"}, "not_checked", "could not be called"),
])
def test_a_notify_route_on_one_record_is_called_for_a_record_stored_in_this_run(serve, tmp_path, pairs, status, fragment):
    receiver = serve(_receiver())
    routes = [_route("POST", "/v1/items", ["name"]), _route("POST", "/v1/items/{item_id}/notify", ["text"])]
    plan = WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")], routes=routes,
                    capabilities=[CapabilityPlan(capability_id="items", approach="a")])
    decl = _pilot_decl(request_samples={"POST /v1/items": {"name": "x"}, "POST /v1/items/{item_id}/notify": {"text": "t"}},
                       notify_route="POST /v1/items/{item_id}/notify", path_records=pairs)
    product = RunningProduct(plan=plan, declaration=decl, folder=_folder(tmp_path),
                             base_url=serve(_notify_on_one_record(receiver)), store_down_url=None, timeout=2.0,
                             callers=("tok-a",), connector_receiver=receiver)
    result = lc.run_check(_check("one_live_connector"), product)
    assert result.status == status
    assert fragment in (result.measured or result.reason)


def _two_kinds_product(serve, tmp_path, path_records):
    routes = [_route("PATCH", "/v1/customers/{customer_id}", ["email"], required=["email"]),
              _route("POST", "/v1/items", ["name"], required=["name"]),
              _route("PATCH", "/v1/items/{item_id}", ["name"], required=["name"]),
              _route("POST", "/v1/customers", ["email"], required=["email"])]
    plan = WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")], routes=routes,
                    capabilities=[CapabilityPlan(capability_id="items", approach="a")])
    samples = {"POST /v1/items": {"name": "x"}, "PATCH /v1/items/{item_id}": {"name": "y"},
               "POST /v1/customers": {"email": "e"}, "PATCH /v1/customers/{customer_id}": {"email": "f"}}
    decl = _pilot_decl(request_samples=samples, path_records=path_records)
    return RunningProduct(plan=plan, declaration=decl, folder=_folder(tmp_path), base_url=serve(_two_kinds()),
                          store_down_url=None, timeout=2.0, callers=("tok-a",))


@pytest.mark.parametrize("pairs,status,fragment", [
    ({"PATCH /v1/items/{item_id}": "POST /v1/items", "PATCH /v1/customers/{customer_id}": "POST /v1/customers"},
     "passed", "across 4 route(s) that mark a required field"),
    # paired with the other kind's create route, the change route is asked about a record that is not its own
    ({"PATCH /v1/items/{item_id}": "POST /v1/items", "PATCH /v1/customers/{customer_id}": "POST /v1/items"},
     "failed", "PATCH /v1/customers/{customer_id} without required field email answered 404"),
    ({"PATCH /v1/items/{item_id}": "POST /v1/items"}, "not_checked", "PATCH /v1/customers/{customer_id} (no planned"),
])
def test_each_route_on_one_record_takes_a_record_of_its_own_declared_kind(serve, tmp_path, pairs, status, fragment):
    result = lc.run_check(_check("missing_field_422"), _two_kinds_product(serve, tmp_path, pairs))
    assert result.status == status
    assert fragment in (result.measured or result.reason)


def _shaped(receiver=None, stores=None, *, create_notifies=False, notify_sends=True, create_delay=0.0):
    """A product with a record under a parent (tasks under projects, ids from 31
    and from 7), a form sign-in, a search with a required query field, a list
    with a fixed-set filter, and a notify route on one project. Each caller
    sees only its own records."""
    projects, tasks = stores if stores is not None else ({}, {})

    def deliver():
        lc.call(receiver, "POST", "/deliver", {}, {}, 5.0)

    def respond(method, path, headers, body):
        url = urllib.parse.urlsplit(path)
        query, parts = dict(urllib.parse.parse_qsl(url.query)), url.path.strip("/").split("/")
        body = body if isinstance(body, dict) else {}
        token = headers.get("Authorization", "")
        if (method, url.path) == ("POST", "/v1/session"):
            form = body.get(FORM, {})
            return (401 if "user" in form and "password" in form else 422), JSON, b"{}"
        if (method, url.path) == ("POST", "/v1/projects"):
            if "name" not in body:
                return 422, JSON, b"{}"
            new = str(len(projects) + 7)
            projects[new] = token
            if create_notifies:
                threading.Timer(create_delay, deliver).start() if create_delay else deliver()
            return 201, JSON, json.dumps({"id": new}).encode("utf-8")
        if (method, url.path) == ("GET", "/v1/projects"):
            return (200 if query.get("kind", "a") in ("a", "b") else 422), JSON, b"[]"
        if (method, url.path) == ("GET", "/v1/projects/search"):
            return (200 if "q" in query else 422), JSON, b"[]"
        if len(parts) < 4 or projects.get(parts[2]) != token:
            return 404, JSON, b"{}"
        if method == "POST" and parts[3:] == ["notify"]:
            if "text" not in body:
                return 422, JSON, b"{}"
            if notify_sends:
                deliver()
            return 200, JSON, b"{}"
        if method == "POST" and parts[3:] == ["tasks"]:
            if "title" not in body:
                return 422, JSON, b"{}"
            new = str(len(tasks) + 31)
            tasks[new] = parts[2]
            return 201, JSON, json.dumps({"id": new}).encode("utf-8")
        if method == "GET" and len(parts) == 5 and parts[3] == "tasks" and tasks.get(parts[4]) == parts[2]:
            return 200, JSON, json.dumps({"id": parts[4]}).encode("utf-8")
        return 404, JSON, b"{}"

    return respond


_TASKS, _TASK = "POST /v1/projects/{project_id}/tasks", "GET /v1/projects/{project_id}/tasks/{task_id}"
_PROJECT_NOTIFY = "POST /v1/projects/{project_id}/notify"
_SHAPED_ROUTES = {
    "POST /v1/session": dict(request=["user", "password"], required=["user", "password"]),
    "POST /v1/projects": dict(request=["name"], required=["name"]),
    "GET /v1/projects": dict(request=["kind"], fixed_set={"kind": ["a", "b"]}),  # a filter: fixed-set, not required
    "GET /v1/projects/search": dict(request=["q"], required=["q"]),
    _TASKS: dict(request=["title"], required=["title"]), _TASK: dict(request=[]),
    _PROJECT_NOTIFY: dict(request=["text"], required=["text"]),
}
_SHAPED_PAIRS = {_TASKS: "POST /v1/projects", _TASK: {"project_id": "POST /v1/projects"},
                 _PROJECT_NOTIFY: "POST /v1/projects"}


def _shaped_product(serve, tmp_path, *, leave_out=(), flags=None, **decl_changes):
    receiver = serve(_receiver())
    routes = [_route(*key.split(" "), **spec) for key, spec in _SHAPED_ROUTES.items() if key not in leave_out]
    plan = WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")], routes=routes,
                    capabilities=[CapabilityPlan(capability_id="tasks", approach="a")])
    samples = {"POST /v1/session": {"user": "u", "password": "p"}, "POST /v1/projects": {"name": "n"},
               "GET /v1/projects": {"kind": "a"}, "GET /v1/projects/search": {"q": "x"}, _TASKS: {"title": "t"},
               _PROJECT_NOTIFY: {"text": "hi"}}
    samples = {key: sample for key, sample in samples.items() if key not in leave_out}
    fields = {"request_samples": samples, "enum_values": {"GET /v1/projects": {"kind": "zzz"}}, "create_route": _TASKS,
              "read_route": _TASK, "notify_route": _PROJECT_NOTIFY, "path_records": _SHAPED_PAIRS,
              "sent_as": {"POST /v1/session": "form"}, **decl_changes}
    first, other = ({}, {}), ({}, {})
    url = lambda stores: serve(_shaped(receiver, stores, **(flags or {})))  # noqa: E731
    return RunningProduct(plan=plan, declaration=_pilot_decl(**fields), folder=_folder(tmp_path), base_url=url(first),
                          store_down_url=None, timeout=2.0, callers=("tok-a", "tok-b"), store_swapped_url=url(other),
                          store_same_url=url(first), connector_receiver=receiver)


@pytest.mark.parametrize("check_id,changes,status,fragment", [
    # fifth grade F2: a GET's fields go in the query string and a form sign-in gets a form
    ("missing_field_422", {"leave_out": ("GET /v1/projects",)}, "passed", "across 5 route(s) that mark a required field"),
    ("missing_field_422", {"leave_out": ("GET /v1/projects",), "sent_as": None}, "failed",
     "POST /v1/session refused a complete request (422)"),
    # GET /v1/projects' kind is a fixed-set filter, not required, so missing-field does not probe it: the
    # product accepting the omission is no fault here, and the check passes on the routes that do mark a required field
    ("missing_field_422", {}, "passed", "across 5 route(s) that mark a required field"),
    ("enum_422", {}, "passed", "1 out-of-set values were refused with 422"),
    # fifth grade F3: a record under a parent, on the two checks that store and read one
    ("cross_tenant_404", {}, "passed", "the second caller reading it answered 404"),
    ("postgres_boot_200", {}, "passed", "answered 404 before anything was stored there"),
    # sixth grade, note 4: a parameter with no pairing is a gap in the declaration, owed and named on every
    # check alike; only a create the product refused is the product's fault
    ("cross_tenant_404", {"path_records": {_TASK: {"project_id": "POST /v1/projects"}}}, "not_checked",
     "could not be called on a stored record: no planned create route with a sample and an id field is declared"),
    ("postgres_boot_200", {"path_records": {_TASK: {"project_id": "POST /v1/projects"}}}, "not_checked",
     "is declared for its path parameter project_id"),
    ("cross_tenant_404", {"path_records": {_TASKS: "POST /v1/projects"}}, "not_checked",
     "could not be called on a stored record: no planned create route with a sample and an id field is declared"),
    ("postgres_boot_200", {"path_records": {_TASKS: "POST /v1/projects"}}, "not_checked", "could not be called"),
    # a create route paired with itself is not a way to store a record
    ("cross_tenant_404", {"path_records": {_TASKS: _TASKS}}, "not_checked", "is not a planned create route with a sample"),
    # a create the product refuses is its fault: the parent's sample is not one it accepts
    ("cross_tenant_404", {"request_samples": {"POST /v1/projects": {"nome": "n"}, _TASKS: {"title": "t"}}}, "failed",
     "could not store a record on POST /v1/projects/{project_id}/tasks: no record could be stored on POST /v1/projects"),
    ("postgres_boot_200", {"request_samples": {"POST /v1/projects": {"nome": "n"}, _TASKS: {"title": "t"}}}, "failed",
     "a record could not be stored on the first store: no record could be stored on POST /v1/projects"),
    # fifth grade F1: a notification the create sends is not the notify route's
    ("one_live_connector", {"flags": {"create_notifies": True}}, "passed", "observed 1 new delivery(ies)"),
    ("one_live_connector", {"flags": {"create_notifies": True, "notify_sends": False}}, "failed", "observed 0 new"),
    ("one_live_connector", {"flags": {"create_notifies": True, "notify_sends": False, "create_delay": 0.15}}, "failed",
     "observed 0 new"),
    ("one_live_connector", {"flags": {"notify_sends": False}}, "failed", "observed 0 new"),
])
def test_the_pilot_checks_on_a_product_with_parents_forms_and_query_fields(serve, tmp_path, check_id, changes, status,
                                                                         fragment):
    result = lc.run_check(_check(check_id), _shaped_product(serve, tmp_path, **changes))
    assert (result.status, fragment in (result.measured or result.reason)) == (status, True), result


def _closing(accept_bare_delete=False, unique=False, any_title=False, keep_on_cancel=False, no_title=422):
    """POST /v1/items stores an item (ids from 0; ``unique`` refuses a second
    with the same name); PATCH and DELETE on one item look it up first (404
    when gone). PATCH needs a ``title`` (from a fixed set unless
    ``any_title``); DELETE needs a ``reason`` and removes the item; POST
    /v1/cancel names its item in the body, takes an optional ``note``, and
    removes the item (``keep_on_cancel``: it only marks it and keeps it).
    ``no_title`` is what PATCH answers a body with no title."""
    items, made = {}, []

    def respond(method, path, headers, body):
        url = urllib.parse.urlsplit(path)
        body = body if isinstance(body, dict) else {}
        if (method, url.path) == ("POST", "/v1/items"):
            if "name" not in body:
                return 422, JSON, b"{}"
            if unique and any(item.get("name") == body["name"] for item in items.values()):
                return 409, JSON, b"{}"
            made.append(body)
            items[len(made) - 1] = body
            return 201, JSON, json.dumps({"id": len(made) - 1}).encode("utf-8")
        if (method, url.path) == ("POST", "/v1/cancel"):
            if "item_id" not in body:
                return 422, JSON, b"{}"
            if body["item_id"] not in items:
                return 404, JSON, b"{}"
            if not keep_on_cancel:
                del items[body["item_id"]]
            return 204, JSON, b""
        found = url.path.rsplit("/", 1)[1]
        if not found.isdigit() or int(found) not in items:
            return 404, JSON, b"{}"
        if method == "PATCH":
            if "title" not in body:
                return no_title, JSON, b"{}"
            return (200 if any_title or body["title"] in ("a", "b") else 422), JSON, b"{}"
        if method == "DELETE":
            given = dict(urllib.parse.parse_qsl(url.query)).get("reason")
            if given not in ("done", "wrong") and not (accept_bare_delete and given is None):
                return 422, JSON, b"{}"
            del items[int(found)]
            return 204, JSON, b""
        return 404, JSON, b"{}"

    return respond


_CHANGE, _REMOVE = "PATCH /v1/items/{item_id}", "DELETE /v1/items/{item_id}"


_CANCEL = "POST /v1/cancel"


def _closing_product(serve, tmp_path, order, pairs=None, **flags):
    specs = {"POST /v1/items": dict(request=["name"], required=["name"]),
             _CHANGE: dict(request=["title"], required=["title"], fixed_set={"title": ["a", "b"]}),
             _REMOVE: dict(request=["reason"], required=["reason"], fixed_set={"reason": ["done", "wrong"]}),
             _CANCEL: dict(request=["item_id", "note"], required=["item_id"])}  # note is optional, not marked
    plan = WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")],
                    routes=[_route(*key.split(" "), **specs[key]) for key in order],
                    capabilities=[CapabilityPlan(capability_id="items", approach="a")])
    samples = {"POST /v1/items": {"name": "x"}, _CHANGE: {"title": "a"}, _REMOVE: {"reason": "done"},
               _CANCEL: {"item_id": -1, "note": "n"}}
    decl = _pilot_decl(request_samples={key: samples[key] for key in order},
                       enum_values={key: value for key, value in {_REMOVE: {"reason": "zzz"}, _CHANGE: {"title": "zzz"}}.items()
                                    if key in order},
                       path_records={_REMOVE: "POST /v1/items", _CHANGE: "POST /v1/items"} if pairs is None else pairs,
                       body_records={_CANCEL: {"item_id": "POST /v1/items"}})
    return RunningProduct(plan=plan, declaration=decl, folder=_folder(tmp_path), base_url=serve(_closing(**flags)),
                          store_down_url=None, timeout=2.0, callers=("tok-a",))


@pytest.mark.parametrize("order", [
    ("POST /v1/items", _CHANGE, _REMOVE), ("POST /v1/items", _REMOVE, _CHANGE), (_REMOVE, _CHANGE, "POST /v1/items"),
    ("POST /v1/items", _REMOVE),
])
@pytest.mark.parametrize("check_id,fragment", [
    ("missing_field_422", "requests each missing one required field were refused with 422"),
    ("enum_422", "out-of-set values were refused with 422"),
])
def test_the_verdict_does_not_depend_on_the_order_the_plan_lists_the_routes_in(serve, tmp_path, order, check_id, fragment):
    # sixth grade F1: a route that removes its record, listed before or after another route on the same record
    result = lc.run_check(_check(check_id), _closing_product(serve, tmp_path, order))
    assert (result.status, fragment in (result.measured or "")) == ("passed", True), result


@pytest.mark.parametrize("order", [("POST /v1/items", _CHANGE, _REMOVE), ("POST /v1/items", _REMOVE, _CHANGE)])
def test_a_bad_request_that_removed_the_record_does_not_fail_the_next_route(serve, tmp_path, order):
    # the remove route accepts a call without its required reason: that acceptance is the fault. The record it
    # removed is stored afresh, so the change route still gets one and is not itself failed, whatever the plan order
    result = lc.run_check(_check("missing_field_422"), _closing_product(serve, tmp_path, order, accept_bare_delete=True))
    assert result.status == "failed"
    assert result.measured == "DELETE /v1/items/{item_id} accepted a call without required field reason (204)"
    assert "PATCH" not in result.measured


@pytest.mark.parametrize("order", [("POST /v1/items", _CHANGE, _CANCEL), ("POST /v1/items", _CANCEL, _CHANGE),
                                   (_CANCEL, _CHANGE, "POST /v1/items")])
def test_a_remove_route_that_names_its_record_in_the_body_does_not_fail_the_next_route(serve, tmp_path, order):
    # seventh grade F1: the cancel route's note is optional (unmarked, not probed); its required item_id is
    # refused when left out. The change route is still measured whatever the plan order, so the check passes.
    result = lc.run_check(_check("missing_field_422"), _closing_product(serve, tmp_path, order))
    assert result.status == "passed"
    assert "requests each missing one required field were refused with 422" in result.measured


@pytest.mark.parametrize("unique,fragment", [
    (False, "PATCH /v1/items/{item_id}.title='zzz' answered 200"),
    # seventh grade F2: the records cannot be stored afresh on a product that refuses a second like the first;
    # the out-of-set value it accepted is still a fault, not "not measured"
    (True, "PATCH /v1/items/{item_id}.title='zzz' answered 200"),
])
def test_an_accepted_out_of_set_value_is_a_fault_whether_or_not_a_record_can_be_stored_again(serve, tmp_path, unique,
                                                                                             fragment):
    product = _closing_product(serve, tmp_path, ("POST /v1/items", _CHANGE, _REMOVE), unique=unique, any_title=True)
    result = lc.run_check(_check("enum_422"), product)
    assert (result.status, fragment in (result.measured or "")) == ("failed", True), result


@pytest.mark.parametrize("unique", [False, True])
def test_an_accepted_bad_request_is_a_fault_whether_or_not_a_record_can_be_stored_again(serve, tmp_path, unique):
    # the remove route accepts a call without its required reason: that is the fault whether or not the removed
    # record's name frees up for a fresh store; the change route is measured too and is not itself failed
    product = _closing_product(serve, tmp_path, ("POST /v1/items", _REMOVE, _CHANGE), unique=unique, accept_bare_delete=True)
    result = lc.run_check(_check("missing_field_422"), product)
    assert result.status == "failed"
    assert "DELETE /v1/items/{item_id} accepted a call without required field reason (204)" in result.measured
    assert "PATCH" not in result.measured


@pytest.mark.parametrize("no_title,status,fragment", [
    # a required-field probe answered with a non-refusal status is a fault; the change route's complete request
    # still gets past the input check, so what the bad probe answered is judged
    (400, "failed", "PATCH /v1/items/{item_id} without required field title answered 400"),
    # a clean refusal of the missing required field passes the probe
    (422, "passed", "requests each missing one required field were refused with 422"),
])
def test_what_a_required_field_probe_answered_is_judged(serve, tmp_path, no_title, status, fragment):
    product = _closing_product(serve, tmp_path, ("POST /v1/items", _CHANGE, _CANCEL), unique=True, keep_on_cancel=True,
                               no_title=no_title)
    result = lc.run_check(_check("missing_field_422"), product)
    assert (result.status, fragment in (result.measured or result.reason)) == (status, True), result


@pytest.mark.parametrize("pairs,fragment", [
    ({_REMOVE: "POST /v1/items"}, "PATCH /v1/items/{item_id} (no planned create route with a sample and an id field"),
    ({_CHANGE: "POST /v1/items"}, "DELETE /v1/items/{item_id} (no planned create route with a sample and an id field"),
])
def test_an_enum_route_that_cannot_be_called_is_owed_and_named(serve, tmp_path, pairs, fragment):
    result = lc.run_check(_check("enum_422"), _closing_product(serve, tmp_path, ("POST /v1/items", _CHANGE, _REMOVE), pairs))
    assert (result.status, fragment in (result.reason or "")) == ("not_checked", True), result


def _by_body(stores=None):
    """Tasks name their project in the BODY; a task is read with a required
    ``view`` query field. Each caller sees only its own records."""
    projects, tasks = stores if stores is not None else ({}, {})

    def respond(method, path, headers, body):
        url = urllib.parse.urlsplit(path)
        body, token = (body if isinstance(body, dict) else {}), headers.get("Authorization", "")
        if (method, url.path) == ("POST", "/v1/projects"):
            projects[len(projects) + 3] = token
            return 201, JSON, json.dumps({"id": len(projects) + 2}).encode("utf-8")
        if (method, url.path) == ("POST", "/v1/tasks"):
            if "title" not in body or "project_id" not in body:
                return 422, JSON, b"{}"
            if projects.get(body["project_id"]) != token:
                return 404, JSON, b"{}"
            tasks[str(len(tasks) + 50)] = token
            return 201, JSON, json.dumps({"id": str(len(tasks) + 49)}).encode("utf-8")
        if method == "GET" and url.path.startswith("/v1/tasks/"):
            if dict(urllib.parse.parse_qsl(url.query)).get("view") not in ("short", "full"):
                return 422, JSON, b"{}"
            found = url.path.rsplit("/", 1)[1]
            return (200, JSON, json.dumps({"id": found}).encode("utf-8")) if tasks.get(found) == token else (404, JSON, b"{}")
        return 404, JSON, b"{}"

    return respond


def _by_body_product(serve, tmp_path, **decl_changes):
    read = "GET /v1/tasks/{task_id}"
    plan = WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")],
                    routes=[_route("POST", "/v1/projects", ["name"], required=["name"]),
                            _route("POST", "/v1/tasks", ["title", "project_id"], required=["title", "project_id"]),
                            _route("GET", "/v1/tasks/{task_id}", ["view"], required=["view"],
                                   fixed_set={"view": ["short", "full"]})],
                    capabilities=[CapabilityPlan(capability_id="tasks", approach="a")])
    fields = {"request_samples": {"POST /v1/projects": {"name": "n"}, "POST /v1/tasks": {"title": "t", "project_id": 0},
                                  read: {"view": "short"}},
              "enum_values": {read: {"view": "zzz"}}, "create_route": "POST /v1/tasks", "read_route": read,
              "body_records": {"POST /v1/tasks": {"project_id": "POST /v1/projects"}}, "path_records": None, **decl_changes}
    first, other = ({}, {}), ({}, {})
    return RunningProduct(plan=plan, declaration=_pilot_decl(**fields), folder=_folder(tmp_path),
                          base_url=serve(_by_body(first)), store_down_url=None, timeout=2.0, callers=("tok-a", "tok-b"),
                          store_swapped_url=serve(_by_body(other)), store_same_url=serve(_by_body(first)))


@pytest.mark.parametrize("check_id,changes,status,fragment", [
    # sixth grade F2: the read route is sent its declared fields; note 1: a parent named in the body
    ("cross_tenant_404", {}, "passed", "the second caller reading it answered 404"),
    ("postgres_boot_200", {}, "passed", "answered 404 before anything was stored there"),
    ("enum_422", {}, "passed", "1 out-of-set values were refused with 422"),
    # the plan marks POST /v1/projects' name required, but the product stores a project without it: it breaks its plan
    ("missing_field_422", {}, "failed", "POST /v1/projects accepted a call without required field name (201)"),
    # without the body pairing the sample's made-up project is not there: the product refuses, and it is named
    ("cross_tenant_404", {"body_records": None}, "failed",
     "could not store a record on POST /v1/tasks: no record could be stored on POST /v1/tasks: the create was refused (404)"),
    ("postgres_boot_200", {"body_records": None}, "failed", "the create was refused (404)"),
    # a body pairing with a route that is not a create route: a gap in the declaration
    ("cross_tenant_404", {"body_records": {"POST /v1/tasks": {"project_id": "POST /nowhere"}}}, "not_checked",
     "POST /nowhere is not a planned create route with a sample and an id field"),
    # without the read route's sample its required field is not sent: owed, as before
    ("cross_tenant_404", {"request_samples": {"POST /v1/projects": {"name": "n"},
                                              "POST /v1/tasks": {"title": "t", "project_id": 0}}}, "not_checked",
     "could not read its own GET /v1/tasks/{task_id} record (422)"),
])
def test_the_pilot_checks_on_a_parent_named_in_the_body_and_a_read_with_fields(serve, tmp_path, check_id, changes, status,
                                                                             fragment):
    result = lc.run_check(_check(check_id), _by_body_product(serve, tmp_path, **changes))
    assert (result.status, fragment in (result.measured or result.reason)) == (status, True), result


@pytest.mark.parametrize("body,expected", [
    ({"id": 0}, ("0", "")), ({"id": "a b"}, ("a b", "")), ({"id": 7}, ("7", "")),
    ({"id": None}, (None, "the create answered no id")), ({"id": ""}, (None, "the create answered no id")),
    ({}, (None, "the create answered no id")), ([1], (None, "the create answered no id")),
])
def test_an_id_of_zero_is_an_id(body, expected):
    assert lc.created_id(lc.Answer(201, JSON, 1, body), "id") == expected


@pytest.mark.parametrize("status", [404, 409, 422, 500])
def test_a_refused_create_gives_no_id_even_when_its_answer_carries_one(status):
    assert lc.created_id(lc.Answer(status, JSON, 1, {"id": 5}), "id") == (None, f"the create was refused ({status})")


@pytest.mark.parametrize("fields,expected", [
    ({"title": "t", "project_id": 0}, {"title": "t", "project_id": 3}),   # the made-up parent becomes a stored one
    ({"title": "t"}, {"title": "t"}),                                     # a field left out stays out
    ({}, {}),
    (None, None),
])
def test_a_field_that_names_a_record_is_filled_only_where_it_is_sent(serve, tmp_path, fields, expected):
    product = _by_body_product(serve, tmp_path)
    records = lc.Records(product, product.base_url, lc._auth(product.declaration, "tok-a"))
    route = next(r for r in product.plan.routes if r.key() == "POST /v1/tasks")
    assert records.fields(route, fields) == (expected, "")
    assert len(records.ids) == (1 if fields and "project_id" in fields else 0)


def _echo():
    def respond(method, path, headers, body):
        seen = {"method": method, "path": path, "type": headers.get_content_type() if headers.get("Content-Type") else None,
                "body": body}
        return 200, JSON, json.dumps(seen).encode("utf-8")
    return respond


@pytest.mark.parametrize("key,fields,forms,expected", [
    ("POST /x", {"a": 1, "b": "t"}, None, {"method": "POST", "path": "/x", "type": JSON, "body": {"a": 1, "b": "t"}}),
    ("GET /x", {"a": 1, "b": "t u"}, None, {"method": "GET", "path": "/x?a=1&b=t+u", "type": None, "body": None}),
    ("DELETE /x", {"a": ["p", "q"]}, None, {"method": "DELETE", "path": "/x?a=p&a=q", "type": None, "body": None}),
    ("GET /x", {}, None, {"method": "GET", "path": "/x", "type": None, "body": None}),
    ("GET /x", None, None, {"method": "GET", "path": "/x", "type": None, "body": None}),
    ("POST /x", None, {"POST /x": "form"}, {"method": "POST", "path": "/x", "type": None, "body": None}),
    ("POST /x", {"a": 1, "b": "t u"}, {"POST /x": "form"},
     {"method": "POST", "path": "/x", "type": "application/x-www-form-urlencoded", "body": {FORM: {"a": "1", "b": "t u"}}}),
    ("PUT /x", {"a": 1}, {"POST /x": "form"}, {"method": "PUT", "path": "/x", "type": JSON, "body": {"a": 1}}),
    # sixth grade, note 2: the declaration can say a DELETE takes a JSON body or a POST takes query fields,
    # and a value that is not text is written as JSON writes it
    ("DELETE /x", {"a": 1}, {"DELETE /x": "json"}, {"method": "DELETE", "path": "/x", "type": JSON, "body": {"a": 1}}),
    ("POST /x", {"a": 1}, {"POST /x": "query"}, {"method": "POST", "path": "/x?a=1", "type": None, "body": None}),
    ("GET /x", {"a": True, "b": None, "c": [False, 2]}, None,
     {"method": "GET", "path": "/x?a=true&b=null&c=false&c=2", "type": None, "body": None}),
])
def test_a_routes_fields_are_sent_the_way_the_route_takes_them(serve, tmp_path, key, fields, forms, expected):
    product = _pilot_running(serve, tmp_path)
    product = dataclasses.replace(product, declaration=_pilot_decl(sent_as=forms))
    route = _route(*key.split(" "), list(fields or {}))
    assert lc.send(product, serve(_echo()), route, "/x", {}, fields).body == expected


@pytest.mark.parametrize("route,expected", [
    (_route("POST", "/v1/items", ["name"]), "/v1/items"),                       # no path parameter: the path as planned
    (_route("PATCH", "/v1/items/{item_id}", ["name"]), "/v1/items/1"),          # a record is stored, its id is used
    (_route("GET", "/v1/items/{item_id}"), "/v1/items/1"),                      # the read route reads the create's record
    (_route("GET", "/v1/other/{a}/{b}"), None),                                 # no pairing: no path
])
def test_a_path_parameter_takes_the_id_of_a_record_stored_in_this_run(serve, tmp_path, route, expected):
    product = _pilot_running(serve, tmp_path)
    records = lc.Records(product, product.base_url, lc._auth(product.declaration, "tok-a"))
    assert records.path(route)[0] == expected
    # asked again, the same record is used: nothing more is stored
    assert (records.path(route)[0], len(records.ids)) == (expected, 1 if expected and expected.endswith("1") else 0)
    # forgotten, a fresh record is stored and the route is asked about that one
    records.forget()
    assert records.path(route)[0] == (expected.replace("/1", "/2") if expected else None)


def _moving_receiver(moves):
    """A receiver whose count rises by one on each of its first ``moves`` reads."""
    state = {"reads": 0}

    def respond(method, path, headers, body):
        state["reads"] += 1
        return 200, JSON, json.dumps({"count": min(state["reads"], moves + 1)}).encode("utf-8")

    return respond


@pytest.mark.parametrize("moves,timeout,expected", [
    (0, 2.0, (1, "")),                                                        # still from the start
    (3, 2.0, (4, "")),                                                        # moves three times, then stands still
    (40, 0.2, (None, "the receiver's delivery count did not stand still")),   # still moving when the time allowed ends
])
def test_the_count_before_a_notification_must_stand_still(serve, moves, timeout, expected):
    assert lc.settled_count(serve(_moving_receiver(moves)), timeout, 0.02) == expected


def _rising_receiver(rise_on_read, value=1):
    """A receiver whose count is 0 until its ``rise_on_read``-th read."""
    state = {"reads": 0}

    def respond(method, path, headers, body):
        state["reads"] += 1
        return 200, JSON, json.dumps({"count": value if state["reads"] >= rise_on_read else 0}).encode("utf-8")

    return respond


@pytest.mark.parametrize("rise_on_read,timeout,expected", [
    (1, 2.0, 1),      # already risen: read once
    (3, 2.0, 1),      # rises on the third read, inside the time allowed
    (50, 0.3, 0),     # never rises in the time allowed: the last count, not a wait for ever
])
def test_the_delivery_count_is_read_until_it_rises_or_time_is_up(serve, rise_on_read, timeout, expected):
    import time

    url, started = serve(_rising_receiver(rise_on_read)), time.monotonic()
    assert lc.count_after(url, 0, timeout, pause=0.02) == (expected, "")
    took = time.monotonic() - started
    # a rise ends the wait at once; without one the wait lasts the time allowed, no longer by much
    assert took < timeout / 2 if expected else timeout <= took < timeout + 1.5


@pytest.mark.parametrize("value", ["3", 2.5, None])
def test_a_count_that_is_not_an_integer_is_no_count(serve, value):
    def respond(method, path, headers, body):
        return 200, JSON, json.dumps({"count": value}).encode("utf-8")

    url = serve(respond)
    assert lc.received_count(url, 2.0) == (None, "the receiver answered no integer delivery count")
    assert lc.count_after(url, 0, 2.0)[0] is None
    assert lc.settled_count(url, 2.0, 0.02)[0] is None


# ------------------------------------------------------------- the assistant

ASK = {"question": "which jobs are late"}
TOKEN = "tok-a"


def _asking(shape, status=200, reply=None):
    """One of two products with an assistant and no AI model connected. ``flat``
    takes a question as JSON on one address and says so in a word; ``desk`` takes
    it as a form, on a desk that has to be opened first, and says so in true or
    false. ``status`` and ``reply`` change what the question is answered with."""
    desks = []

    def respond(method, path, headers, body):
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, JSON, b"{}"
        if (method, path) == ("POST", "/desks"):
            if body != {"name": "front"}:
                return 422, JSON, b"{}"
            desks.append(f"d{len(desks) + 1}")
            return 201, JSON, json.dumps({"id": desks[-1]}).encode()
        wanted = ("/v1/ask", ASK) if shape == "flat" else (f"/desks/{desks[-1] if desks else None}/questions", {FORM: ASK})
        if (method, path, body) != ("POST", *wanted):
            return 422, JSON, b"{}"
        usual = {"status": "unavailable"} if shape == "flat" else {"connected": False}
        return status, JSON, json.dumps(usual if reply is None else reply).encode()

    return respond


def _asking_product(serve, tmp_path, shape, callers=(TOKEN,), status=200, reply=None, sample=None, **decl_changes):
    path = "/v1/ask" if shape == "flat" else "/desks/{desk_id}/questions"
    ask = _route("POST", path, ["question"], required=["question"]).model_copy(update={"sample": ASK if sample is None else sample})
    plan = WorkPlan(files=[PlannedFile(path="app/main.py", purpose="p")], routes=[ask, _route("POST", "/desks", ["name"])],
                    capabilities=[CapabilityPlan(capability_id="items", approach="a")])
    fields = dict(credential_header="Authorization", credential_prefix="Bearer ", question_route=f"POST {path}",
                  no_model_reply="status=unavailable" if shape == "flat" else "connected=false")
    if shape == "desk":
        fields.update(id_field="id", request_samples={"POST /desks": {"name": "front"}},
                      path_records={f"POST {path}": "POST /desks"}, sent_as={f"POST {path}": "form"})
    fields.update(decl_changes)
    return RunningProduct(plan=plan, declaration=CloseDeclaration(**fields), folder=_folder(tmp_path),
                          base_url=serve(_asking(shape, status, reply)), store_down_url=None, timeout=2.0, callers=callers)


@pytest.mark.parametrize("shape", ["flat", "desk"])
@pytest.mark.parametrize("changes,status,fragment", [
    ({}, "passed", "answered 200 with "),
    ({"status": 500}, "failed", "answered 500 with "),
    ({"status": 503}, "failed", "answered 503 with "),
    ({"reply": {"status": "done", "connected": True}}, "failed", "answered 200 with "),
    ({"reply": {"other": "unavailable"}}, "failed", "with no field "),
    ({"reply": ["unavailable"]}, "failed", "with no field "),
    ({"sample": {}}, "failed", "answered 422 with no field "),
    ({"question_route": "POST /v1/nowhere"}, "failed", "declared question route POST /v1/nowhere is not in the plan"),
    ({"no_model_reply": "status"}, "failed", "declared status"),
    ({"no_model_reply": None}, "failed", "the close declaration names no no_model_reply"),
    ({"callers": ()}, "not_checked", "owed: no signed-in caller"),
])
def test_an_assistant_answers_and_says_that_no_model_is_connected(serve, tmp_path, shape, changes, status, fragment):
    result = lc.run_check(_check("question_answers_with_no_model"), _asking_product(serve, tmp_path, shape, **changes))
    assert result.status == status
    assert fragment in (result.measured or result.reason)
    if not changes:
        assert ("status=unavailable" if shape == "flat" else "connected=false") in result.measured


@pytest.mark.parametrize("changes,why", [
    ({"path_records": None}, "path parameter desk_id"),
    ({"request_samples": {"POST /desks": {"name": "back"}}}, "no record could be stored on POST /desks"),
    ({"body_records": {"POST /desks/{desk_id}/questions": {"question": "POST /v1/nowhere"}}}, "POST /v1/nowhere is not a planned"),
])
def test_a_question_that_cannot_be_asked_is_owed_and_never_a_pass(serve, tmp_path, changes, why):
    result = lc.run_check(_check("question_answers_with_no_model"), _asking_product(serve, tmp_path, "desk", **changes))
    assert result.status == "not_checked"
    assert result.reason.startswith("owed: POST /desks/{desk_id}/questions could not be called: ") and why in result.reason

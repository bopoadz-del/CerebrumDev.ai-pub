"""Step 6's QA Tester generator: code writes the Testing List as a pytest
module and a coverage manifest from the approved plan and the level data.

This is general for every product the Factory will ever build, at all three
levels. It reads only the SHAPE of the approved plan — its routes and methods,
the declared type of each request and reply field, which routes answer without
a sign-in, the sign-in route, the create and read routes, and the capability
mapping — together with the level data. No product, route, field or setting
name, and no figure, decides anything here; every such value is read from the
plan or the level data at generation time.

The route facts (the sign-in route, the open routes, the create and read
routes, the health and page routes) are the approved plan's ``readiness`` map,
which already carries them at step 4. The field types, the data-folder setting
and the app entry are the three facts the Writer declares on the plan for this
generator (``work_plan`` ``request_types`` / ``reply_types`` / ``reply_ids``,
``data_dir_setting``, ``app_entry``).

If the plan lacks what the generator needs — no routes, a route it must test
whose fields carry no declared type, no capability mapping, no data-folder
setting or no app entry — it refuses and holds (``QaGenRefused``). That is a QA
fault: the plan is sent back as incomplete, never the Writer's product as
faulty, and there is no fall-back to a hand-written probe language.

The generated tests run in-process against the built product (step 8 imports
the app entry with a test client); they never read the Writer's product files
at generation time (the Blind Rule). What the generated tests can and cannot
hold is stated where the tests are built, not worked around:

- Can: every declared route answers; a route that is not open refuses a request
  with no sign-in; signed-in routes are reached with the sign-in carried (the
  test client keeps any cookie the sign-in sets; a token reply field is sent as
  a bearer token); an open route's reply carries its declared reply fields; the
  capability count does not pass the level's limit; the app boots in-process.
- Cannot: a figure's value (code cannot know the right number — that stays with
  the Grader's list); and a signed-in route carrying a record id in its path,
  which is left to its create-and-read coverage. No expected value is invented.
  The one assumption of the signed-in check is that the sign-in accepts a sample
  sign-in (cookie or token); a product needing a separate registration the plan
  does not declare is the residual gap, stated in the PR body.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from app.factory.flow import architect_order, levels
from app.factory.flow.work_plan import FIELD_TYPES, PlannedRoute, WorkPlan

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
    """A single route key the plan's readiness names for ``name`` (a route-kind
    close-declaration item), or None when the plan does not declare it."""
    value = plan.readiness.get(name)
    return value if isinstance(value, str) else None


def _routes_item(plan: WorkPlan, name: str) -> List[str]:
    """The list of route keys the plan's readiness names for ``name`` (a
    routes-kind item such as ``open_routes``), or an empty list."""
    value = plan.readiness.get(name)
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _by_key(plan: WorkPlan) -> Dict[str, PlannedRoute]:
    return {route.key(): route for route in plan.routes}


# ---- refusal: what the plan must carry ------------------------------------


def _missing(plan: WorkPlan) -> List[str]:
    """Every reason the plan cannot drive the generator, named once. An empty
    list means the generator can write the tests."""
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
    for route in plan.routes:
        untyped_request = [f for f in route.request if f not in route.request_types]
        untyped_reply = [f for f in route.reply if f not in route.reply_types]
        if untyped_request:
            reasons.append(f"route {route.key()!r} declares no type for request field(s): {', '.join(untyped_request)}")
        if untyped_reply:
            reasons.append(f"route {route.key()!r} declares no type for reply field(s): {', '.join(untyped_reply)}")
        bad = sorted({t for t in (*route.request_types.values(), *route.reply_types.values()) if t not in FIELD_TYPES})
        if bad:
            reasons.append(f"route {route.key()!r} uses unknown field type(s): {', '.join(bad)}")
    return reasons


# ---- sample request bodies from declared types ----------------------------

#: One sample value per declared type. The value is a fact of the type, not of
#: the field: the same type always gives the same shape, so no field name
#: decides a value. ``id_ref`` is filled at run time from a created record, so
#: its placeholder is replaced in the generated test, never sent as-is.
_SAMPLES: Dict[str, Any] = {
    "text": "qa-value",
    "whole_number": 1,
    "number": 1.5,
    "boolean": True,
    "date": "2025-01-01",
    "datetime": "2025-01-01T00:00:00",
    "list": [],
    "object": {},
    "id_ref": "__id_ref__",
}


def _sample_body(route: PlannedRoute) -> Dict[str, Any]:
    """A request body for ``route`` built from its declared field types, one
    value per field. A field with a fixed set takes the first value of that
    set (a value the route accepts), read from the plan."""
    body: Dict[str, Any] = {}
    for field in route.request:
        if field in route.fixed_set and route.fixed_set[field]:
            body[field] = route.fixed_set[field][0]
        else:
            body[field] = _SAMPLES[route.request_types[field]]
    return body


# ---- the spec the generated module loops over -----------------------------


def _spec(plan: WorkPlan, order: architect_order.ArchitectOrder, level_id: str, seed: str) -> Dict[str, Any]:
    """The data the generated module runs on: everything read from the plan and
    the level data, so the module itself holds no product fact in its code."""
    by_key = _by_key(plan)
    open_routes = _routes_item(plan, "open_routes")
    sign_in = _route_item(plan, "sign_in_route")
    sign_in_route = by_key.get(sign_in) if sign_in else None
    # The sign-in reply field a test carries as a bearer token: the first reply
    # field typed text or id_ref. Cookies the sign-in sets are carried by the
    # test client on their own, so a cookie sign-in needs no token field.
    token_field = next(
        (f for f in (sign_in_route.reply if sign_in_route else [])
         if sign_in_route.reply_types.get(f) in ("text", "id_ref")),
        None,
    )
    routes = []
    for route in plan.routes:
        routes.append(
            {
                "key": route.key(),
                "method": route.method.value,
                "path": route.path,
                "request": list(route.request),
                "reply": list(route.reply),
                "sample_body": _sample_body(route),
                "has_body": bool(route.request) and route.method.value in ("POST", "PUT", "PATCH"),
                "open": route.key() in open_routes,
                "is_sign_in": route.key() == sign_in,
                "reply_ids": {field: {"from_route": ref.from_route, "field": ref.field}
                              for field, ref in route.reply_ids.items()},
            }
        )
    return {
        "data_dir_setting": plan.data_dir_setting,
        "app_entry": plan.app_entry,
        "sign_in_route": sign_in,
        "sign_in_token_field": token_field,
        "open_routes": open_routes,
        "create_route": _route_item(plan, "create_route"),
        "read_route": _route_item(plan, "read_route"),
        "health_route": _route_item(plan, "health_route"),
        "page_route": _route_item(plan, "page_route"),
        "routes": routes,
        "max_capabilities": levels.max_capabilities(level_id),
        "capability_count": len(plan.capabilities),
        "refusal_statuses": [401, 403],
        "seed": seed,
    }


# ---- the coverage manifest -------------------------------------------------


def _manifest(plan: WorkPlan, order: architect_order.ArchitectOrder, level_id: str) -> List[Dict[str, Any]]:
    """One manifest entry per generated test id, each naming the targets it
    covers as ``qa_brief`` cover dicts. A route is tied to the capabilities the
    plan maps it under; a capability with at least one tested route is covered
    for its first requirement (the behaviour a probe can show)."""
    cap_routes: Dict[str, List[str]] = {}
    for cap in plan.capabilities:
        for key in cap.routes:
            cap_routes.setdefault(key, []).append(cap.capability_id)
    tested = {route.key() for route in plan.routes}
    covered_caps = sorted({cid for key, cids in cap_routes.items() if key in tested for cid in cids})
    entries: List[Dict[str, Any]] = [
        {"id": "test_every_declared_route_answers", "covers": [{"capability_id": c, "requirement": 0} for c in covered_caps]},
        {"id": "test_protected_routes_refuse_without_sign_in",
         "covers": [{"capability_id": c, "requirement": 0} for c in covered_caps]},
        {"id": "test_open_routes_reply_with_their_declared_fields",
         "covers": [{"capability_id": c, "requirement": 0} for c in covered_caps]},
        {"id": "test_signed_in_routes_are_reachable",
         "covers": [{"capability_id": c, "requirement": 0} for c in covered_caps]},
        {"id": "test_capability_count_within_the_level_limit", "covers": []},
        {"id": "test_the_app_boots", "covers": []},
    ]
    return entries


# ---- the generated pytest module -------------------------------------------

_MODULE_TEMPLATE = '''\
"""Generated by the Factory QA Tester generator (qa_gen). Do not edit.

Black-box tests run in-process against the built product. The spec below is the
only product-specific data; the test bodies are general. The product app is
imported by its declared entry after the data-folder setting points at a fresh
empty folder, so every run starts on clean ground.
"""
import json
import os
import sys

import pytest
from starlette.testclient import TestClient

SPEC = json.loads(r\'\'\'__SPEC__\'\'\')


def _load_app(data_dir):
    os.environ[SPEC["data_dir_setting"]] = str(data_dir)
    module_name, _, attr = SPEC["app_entry"].partition(":")
    for name in [n for n in list(sys.modules) if n == module_name or n.startswith(module_name + ".")]:
        del sys.modules[name]
    import importlib

    module = importlib.import_module(module_name)
    return getattr(module, attr)


@pytest.fixture()
def data_dir(tmp_path):
    folder = tmp_path / "qa_data"
    folder.mkdir()
    return folder


@pytest.fixture()
def client(data_dir):
    with TestClient(_load_app(data_dir)) as running:
        yield running


def _call(running, route, body=None):
    kwargs = {}
    if route["has_body"]:
        kwargs["json"] = body if body is not None else route["sample_body"]
    return running.request(route["method"], route["path"], **kwargs)


def test_the_app_boots(client):
    """The product's declared app imports and serves in-process on a fresh data
    folder. The Tester reads this test's result as the round's boot fact."""
    assert client is not None


def _sign_in_headers(running):
    """Sign in through the sign-in route and return the headers a signed-in
    request carries. Cookies the sign-in sets are kept by the test client on its
    own; a token reply field is sent as a bearer token. None when the sign-in
    route did not accept the sample sign-in."""
    route = next((r for r in SPEC["routes"] if r["is_sign_in"]), None)
    if route is None:
        return None
    reply = _call(running, route)
    if reply.status_code >= 400:
        return None
    headers = {}
    field = SPEC.get("sign_in_token_field")
    if field:
        try:
            value = reply.json().get(field)
        except ValueError:
            value = None
        if isinstance(value, str) and value:
            headers["Authorization"] = "Bearer " + value
    return headers


def test_signed_in_routes_are_reachable(client):
    """Sign in through the sign-in route and reach every protected route (one
    without a path parameter) with the sign-in carried: each answers, not a
    refusal. A record-by-id route is left to its create-and-read coverage."""
    protected = [r for r in SPEC["routes"] if not r["open"] and not r["is_sign_in"] and "{" not in r["path"]]
    if SPEC["sign_in_route"] is None or not protected:
        pytest.skip("the plan declares no sign-in route or no protected route without a path parameter")
    headers = _sign_in_headers(client)
    assert headers is not None, "the sign-in route did not accept the sample sign-in"
    for route in protected:
        kwargs = {"headers": headers}
        if route["has_body"]:
            kwargs["json"] = route["sample_body"]
        reply = client.request(route["method"], route["path"], **kwargs)
        assert reply.status_code < 500, f"{route['key']} returned a server error when signed in"
        assert reply.status_code not in SPEC["refusal_statuses"], (
            f"{route['key']} refused the signed-in request ({reply.status_code})"
        )


def test_every_declared_route_answers(client):
    """Every declared route answers the Tester (no server error, no missing
    route). An open route and the sign-in route are called without a sign-in; a
    protected route answering 401/403 here still counts as answering."""
    for route in SPEC["routes"]:
        reply = _call(client, route)
        assert reply.status_code < 500, f"{route['key']} returned a server error {reply.status_code}"
        assert reply.status_code != 404, f"{route['key']} is declared but answered 404"


def test_protected_routes_refuse_without_sign_in(client):
    """Every route that is not open and is not the sign-in route refuses a
    request that carries no sign-in."""
    checked = 0
    for route in SPEC["routes"]:
        if route["open"] or route["is_sign_in"]:
            continue
        checked += 1
        reply = _call(client, route)
        assert reply.status_code in SPEC["refusal_statuses"], (
            f"{route['key']} answered {reply.status_code} with no sign-in, not a refusal"
        )
    if checked == 0:
        pytest.skip("the plan marks every route open or as the sign-in")


def test_open_routes_reply_with_their_declared_fields(client):
    """An open route that replies JSON carries the reply field names the plan
    declares. A route whose reply the plan does not name is passed over."""
    checked = 0
    for route in SPEC["routes"]:
        if not route["open"] or not route["reply"]:
            continue
        reply = _call(client, route)
        if reply.status_code >= 400:
            continue
        try:
            body = reply.json()
        except ValueError:
            continue
        flat = json.dumps(body)
        for field in route["reply"]:
            assert field in flat, f"{route['key']} reply does not carry the declared field {field!r}"
        checked += 1
    if checked == 0:
        pytest.skip("no open route both replies JSON and declares reply fields")


def test_capability_count_within_the_level_limit():
    """The plan maps no more capabilities than the level allows."""
    assert SPEC["capability_count"] <= SPEC["max_capabilities"], (
        f"the plan maps {SPEC['capability_count']} capabilities, over the level limit of {SPEC['max_capabilities']}"
    )
'''


def _module_text(spec: Dict[str, Any]) -> str:
    return _MODULE_TEMPLATE.replace("__SPEC__", json.dumps(spec, sort_keys=True))


# ---- the entry -------------------------------------------------------------


def generate_testing(
    plan: WorkPlan,
    order: architect_order.ArchitectOrder,
    level_id: str,
    seed: str,
) -> GeneratedTests:
    """The code-written Testing List for ``plan`` at ``level_id``. Refuses and
    holds (``QaGenRefused``) when the plan lacks what the generator needs."""
    if level_id not in levels.level_ids():
        raise QaGenError(f"unknown build level {level_id!r}")
    reasons = _missing(plan)
    if reasons:
        raise QaGenRefused("the approved plan cannot drive the QA generator: " + "; ".join(reasons))
    spec = _spec(plan, order, level_id, seed)
    return GeneratedTests(module_text=_module_text(spec), manifest=_manifest(plan, order, level_id))


def generated_fingerprint(module_text: str, manifest: List[Dict[str, Any]]) -> str:
    """A stable sha256 of the generated module and manifest, folded into the QA
    brief's fingerprint so the seal covers the code-written tests too."""
    body = json.dumps({"module": module_text, "manifest": manifest}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()

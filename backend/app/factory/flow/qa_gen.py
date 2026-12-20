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

The generated tests are chains, one per route: each signs in, makes the records
the route needs (taking each id from the maker's reply and putting it in the
address or the body), then calls the route and checks it for real — the route
answers, its reply fields have the declared type, a record it creates is read
back with the values sent, a missing required field is refused, and a protected
route refuses a request with no sign-in. Nothing is skipped: a prerequisite the
plan does not give is a generator refusal, not a skipped test.

How the sign-in credential is carried is NOT baked in: the generated module runs
at step 8, after step 7, so it reads ``docs/CLOSE_DECLARATION.json`` at run time
for the credential header and prefix the Writer declared, and attaches the
sign-in that way (cookies the sign-in sets are kept by the test client on their
own).

If the plan lacks what the generator needs — no routes, a route whose fields
carry no declared type, a path parameter with no id source, no capability
mapping, no data-folder setting or no app entry — it refuses and holds
(``QaGenRefused``): a QA fault, never a Writer product fault, with no fall-back
to a probe language.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from app.factory.flow import architect_order, levels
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


def _by_key(plan: WorkPlan) -> Dict[str, PlannedRoute]:
    return {route.key(): route for route in plan.routes}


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
            if param not in route.id_sources:
                reasons.append(f"route {route.key()!r} has path parameter {param!r} with no id source")
        for name, ref in route.id_sources.items():
            if ref.from_route not in keys:
                reasons.append(f"route {route.key()!r} id source {name!r} comes from {ref.from_route!r}, not a route")
    return reasons


# ---- the spec the generated module runs on --------------------------------


def _read_of(plan: WorkPlan) -> Dict[str, Dict[str, str]]:
    """For each create route (one that returns an id), a GET route that reads
    that record back by id — the GET whose path parameter's id comes from the
    create route — as ``{create_key: {"route": get_key, "param": name}}``. Used
    for the read-back check; a create route with no such reader gets none."""
    read_of: Dict[str, Dict[str, str]] = {}
    for route in plan.routes:
        if route.method.value != "GET":
            continue
        for name, ref in route.id_sources.items():
            if name in _path_params(route.path) and ref.from_route not in read_of:
                read_of[ref.from_route] = {"route": route.key(), "param": name}
    return read_of


def _route_spec(route: PlannedRoute, open_routes: List[str], sign_in: Optional[str]) -> Dict[str, Any]:
    id_field = _id_field(route)
    return {
        "key": route.key(),
        "method": route.method.value,
        "path": route.path,
        "request": list(route.request),
        "reply": list(route.reply),
        "request_types": dict(route.request_types),
        "reply_types": dict(route.reply_types),
        "fixed_set": {k: list(v) for k, v in route.fixed_set.items()},
        "required": list(route.required),
        "has_body": bool(route.request) and route.method.value in ("POST", "PUT", "PATCH"),
        "open": route.key() in open_routes,
        "is_sign_in": route.key() == sign_in,
        "id_sources": {name: {"from_route": ref.from_route, "field": ref.field}
                       for name, ref in route.id_sources.items()},
        "id_field": id_field,
        "is_create": id_field is not None and route.method.value in ("POST", "PUT"),
    }


def _spec(plan: WorkPlan, order: architect_order.ArchitectOrder, level_id: str, seed: str) -> Dict[str, Any]:
    open_routes = _routes_item(plan, "open_routes")
    sign_in = _route_item(plan, "sign_in_route")
    sign_in_route = _by_key(plan).get(sign_in) if sign_in else None
    token_field = next(
        (f for f in (sign_in_route.reply if sign_in_route else [])
         if sign_in_route.reply_types.get(f) in ("text", "id_ref")),
        None,
    )
    return {
        "data_dir_setting": plan.data_dir_setting,
        "app_entry": plan.app_entry,
        "sign_in_route": sign_in,
        "sign_in_token_field": token_field,
        "open_routes": open_routes,
        "routes": [_route_spec(r, open_routes, sign_in) for r in plan.routes],
        "read_of": _read_of(plan),
        "max_capabilities": levels.max_capabilities(level_id),
        "capability_count": len(plan.capabilities),
        "level": level_id,
        "refusal_statuses": [401, 403],
        "seed": seed,
    }


# ---- the coverage manifest -------------------------------------------------


def _test_name(route_key: str) -> str:
    """A unique, valid pytest function name for a route (``POST /a/{b}`` ->
    ``test_route_post_a_b``), so one route's failure names one test."""
    slug = re.sub(r"[^a-z0-9]+", "_", route_key.lower()).strip("_")
    return f"test_route_{slug}"


def _manifest(plan: WorkPlan, order: architect_order.ArchitectOrder, level_id: str) -> List[Dict[str, Any]]:
    """One manifest entry per generated test, each naming the targets it covers.
    A route test covers the capabilities the plan maps that route under."""
    caps_of: Dict[str, List[str]] = {}
    for cap in plan.capabilities:
        for key in cap.routes:
            caps_of.setdefault(key, []).append(cap.capability_id)
    entries: List[Dict[str, Any]] = []
    for route in plan.routes:
        covers = [{"capability_id": c, "requirement": 0} for c in caps_of.get(route.key(), [])]
        entries.append({"id": _test_name(route.key()), "covers": covers})
    entries.append({"id": "test_capability_count_within_the_level_limit", "covers": []})
    entries.append({"id": "test_the_app_boots", "covers": []})
    return entries


# ---- the generated pytest module -------------------------------------------

_PREAMBLE = '''\
"""Generated by the Factory QA Tester generator (qa_gen). Do not edit.

Chains run in-process against the built product. The SPEC below is the only
product-specific data; the test bodies are general. Each route test signs in,
makes the records the route needs (carrying each id from the maker's reply into
the address or the body), calls the route and checks it for real.
"""
import json
import os
import sys

import pytest
from starlette.testclient import TestClient

SPEC = json.loads(r\'\'\'__SPEC__\'\'\')
ROUTES = {route["key"]: route for route in SPEC["routes"]}

_SAMPLES = {
    "text": "qa-value",
    "whole_number": 1,
    "number": 1.5,
    "boolean": True,
    "date": "2025-01-01",
    "datetime": "2025-01-01T00:00:00",
    "list": [],
    "object": {},
    "id_ref": "qa-id",
}


def _load_app(data_dir):
    os.environ[SPEC["data_dir_setting"]] = str(data_dir)
    module_name, _, attr = SPEC["app_entry"].partition(":")
    for name in [n for n in list(sys.modules) if n == module_name or n.startswith(module_name + ".")]:
        del sys.modules[name]
    import importlib

    return getattr(importlib.import_module(module_name), attr)


@pytest.fixture()
def client(tmp_path):
    folder = tmp_path / "qa_data"
    folder.mkdir()
    with TestClient(_load_app(folder)) as running:
        yield running


def _close_declaration():
    try:
        with open(os.path.join("docs", "CLOSE_DECLARATION.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _sign_in_headers(client):
    """Sign in and return the headers a signed-in request carries. The credential
    header and prefix are read from the Writer's close declaration at run time;
    cookies the sign-in sets are kept by the test client. {} when there is no
    sign-in route or it did not accept the sample sign-in."""
    key = SPEC["sign_in_route"]
    if not key:
        return {}
    route = ROUTES[key]
    kwargs = {}
    if route["has_body"]:
        kwargs["json"] = _body(route, {})
    reply = client.request(route["method"], route["path"], **kwargs)
    if reply.status_code >= 400:
        return {}
    decl = _close_declaration()
    header = decl.get("credential_header")
    if not header:
        return {}
    prefix = decl.get("credential_prefix") or ""
    field = SPEC.get("sign_in_token_field")
    try:
        body = reply.json()
    except ValueError:
        body = {}
    token = body.get(field) if (field and isinstance(body, dict)) else None
    return {header: prefix + token} if isinstance(token, str) and token else {}


def _sample(type_name):
    return _SAMPLES.get(type_name, "qa-value")


def _body(route, ids):
    out = {}
    for field in route["request"]:
        if field in route["id_sources"]:
            out[field] = ids.get(field)
        elif route["fixed_set"].get(field):
            out[field] = route["fixed_set"][field][0]
        else:
            out[field] = _sample(route["request_types"].get(field, "text"))
    return out


def _fill(path, ids):
    for name, value in ids.items():
        path = path.replace("{" + name + "}", str(value))
    return path


def _ensure(client, key, headers, cache):
    """Make the record route ``key`` stores (recursively making the records it
    needs first) and return its id from the reply."""
    if key in cache:
        return cache[key]
    route = ROUTES[key]
    ids = {name: _ensure(client, src["from_route"], headers, cache) for name, src in route["id_sources"].items()}
    kwargs = {"headers": headers}
    if route["has_body"]:
        kwargs["json"] = _body(route, ids)
    reply = client.request(route["method"], _fill(route["path"], ids), **kwargs)
    assert reply.status_code < 400, f"making the record for {key} answered {reply.status_code}"
    record_id = None
    if route["id_field"]:
        try:
            record_id = reply.json().get(route["id_field"])
        except (ValueError, AttributeError):
            record_id = None
    cache[key] = record_id
    return record_id


def _type_ok(value, type_name):
    if value is None:
        return True
    if type_name == "whole_number":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name in ("text", "date", "datetime", "id_ref"):
        return isinstance(value, str)
    if type_name == "list":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    return True


def _exercise(client, key):
    """Sign in, make the records the route needs, call it, and check it."""
    route = ROUTES[key]
    headers = {} if route["open"] else _sign_in_headers(client)
    cache = {}
    ids = {name: _ensure(client, src["from_route"], headers, cache) for name, src in route["id_sources"].items()}
    body = _body(route, ids)
    url = _fill(route["path"], ids)
    kwargs = {"headers": headers}
    if route["has_body"]:
        kwargs["json"] = body
    reply = client.request(route["method"], url, **kwargs)
    assert reply.status_code < 500, f"{key} answered a server error {reply.status_code}"
    assert reply.status_code != 404, f"{key} answered 404 for a record it should reach"
    assert reply.status_code not in SPEC["refusal_statuses"], f"{key} refused the signed-in request ({reply.status_code})"

    try:
        payload = reply.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        for field, type_name in route["reply_types"].items():
            if field in payload:
                assert _type_ok(payload[field], type_name), f"{key} reply field {field!r} is not {type_name}"

    read = SPEC["read_of"].get(key)
    if read and route["id_field"] and isinstance(payload, dict) and payload.get(route["id_field"]) is not None:
        reader = ROUTES[read["route"]]
        read_reply = client.request(reader["method"], _fill(reader["path"], {read["param"]: payload[route["id_field"]]}), headers=headers)
        assert read_reply.status_code == 200, f"{key}'s record could not be read back ({read_reply.status_code})"
        blob = json.dumps(read_reply.json())
        for field, value in body.items():
            if isinstance(value, str) or (isinstance(value, (int, float)) and not isinstance(value, bool)):
                assert str(value) in blob, f"{key}: the {field!r} that was sent was not read back"

    for required in route["required"]:
        short = {k: v for k, v in body.items() if k != required}
        kw = {"headers": headers, "json": short}
        refused = client.request(route["method"], url, **kw)
        assert 400 <= refused.status_code < 500, f"{key}: a request missing the required {required!r} was not refused ({refused.status_code})"

    if not route["open"] and not route["is_sign_in"]:
        kw = {"json": body} if route["has_body"] else {}
        no_auth = client.request(route["method"], url, **kw)
        assert no_auth.status_code in SPEC["refusal_statuses"], f"{key} did not refuse a request with no sign-in ({no_auth.status_code})"


def test_capability_count_within_the_level_limit():
    assert SPEC["capability_count"] <= SPEC["max_capabilities"], (
        f"the plan maps {SPEC['capability_count']} capabilities, over the level limit of {SPEC['max_capabilities']}"
    )


def test_the_app_boots(client):
    assert client is not None
'''


def _module_text(spec: Dict[str, Any]) -> str:
    preamble = _PREAMBLE.replace("__SPEC__", json.dumps(spec, sort_keys=True))
    tests = [
        f"\n\ndef {_test_name(route['key'])}(client):\n    _exercise(client, {route['key']!r})\n"
        for route in spec["routes"]
    ]
    return preamble + "".join(tests)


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

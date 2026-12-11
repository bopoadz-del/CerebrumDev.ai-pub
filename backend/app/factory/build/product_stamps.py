"""The product files the Factory stamps that a shipped product runs or serves.

Moved verbatim out of ``store_acceptance`` (the old Store gate) so the gate can
be replaced without touching what every product carries: the token auth module,
the tenancy module, the OpenAPI document and the console page. No behaviour
change; ``store_acceptance`` and every other caller import from here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Sequence

from app.factory.build.rejection_contract import (
    ALLOWED_VALUES_HEADER,
    MISSING_REQUIRED,
    NOT_ALLOWED,
    REJECTED_FIELD_HEADER,
    REJECTION_REASON_HEADER,
)

OPENAPI_REL = Path("docs") / "openapi.json"
UI_INDEX_REL = Path("app") / "static" / "index.html"
AUTH_REL = Path("app") / "auth.py"


def render_auth_module() -> str:
    """Emit app/auth.py: tenancy-resolving token auth + payload validator."""
    lines = [
        '"""Capability write routes require a platform token.',
        '',
        'POST /v1/<capability> without a bearer / X-Platform-Token is HTTP 401.',
        'Missing required fields and invalid enums are HTTP 422. JSON ``ok: false``',
        'with HTTP 200 is not an auth or validation pass.',
        '"""',
        '',
        'from __future__ import annotations',
        '',
        'import os',
        'from typing import Any, Dict',
        '',
        'from fastapi import HTTPException, Request',
        '',
        'PLATFORM_TOKEN_ENV = "PLATFORM_TOKEN"',
        '# No baked default: RUNTIME reads the token from the environment only.',
        '',
        '',
        'def platform_token() -> str:',
        '    token = (os.environ.get(PLATFORM_TOKEN_ENV) or "").strip()',
        '    return "" if token == "set-at-deploy" else token',
        '',
        '',
        'def require_platform_token(request: Request) -> Any:',
        '    """Resolve the caller\'s tenant from the presented bearer token.',
        '',
        '    Delegates to app.tenancy.resolve_tenant — the single resolution path',
        '    shared with rag_routes and kernel_bridge. A missing, unknown, or',
        '    client-named tenant is refused with 401 by name',
        '    (authentication_required), never silently mapped to a default.',
        '    """',
        '    import app.tenancy as tenancy',
        '',
        '    try:',
        '        return tenancy.resolve_tenant(request.headers)',
        '    except tenancy.TenantRefused:',
        '        raise HTTPException(status_code=401, detail="authentication_required")',
        '',
        '',
        'def reject_invalid_payload(capability_id: str, payload: Dict[str, Any] | None) -> None:',
        '    from app.models import MODELS',
        '',
        '    cls = MODELS.get(capability_id)',
        '    if cls is None:',
        '        raise HTTPException(status_code=422, detail="unknown capability")',
        '    if not isinstance(payload, dict):',
        '        raise HTTPException(status_code=422, detail="payload must be an object")',
        '    fields = list(getattr(cls, "FIELDS", []) or [])',
        '    constraints = getattr(cls, "CONSTRAINTS", {}) or {}',
        '    required = [',
        '        name',
        '        for name in fields',
        '        if (constraints.get(name) or {}).get("required")',
        '        or name in getattr(cls, "REQUIRED", ())',
        '    ]',
        '    if not required:',
        '        # Models stamp required on the field spec; fall back to every field',
        '        # that has no default in CONSTRAINTS.required=False only.',
        '        required = [',
        '            name',
        '            for name in fields',
        '            if (constraints.get(name) or {}).get("required") is not False',
        '            and name in constraints',
        '            and constraints[name].get("required")',
        '        ]',
        '    for name in required:',
        '        if name not in payload or payload[name] in (None, ""):',
        '            raise HTTPException(',
        '                status_code=422,',
        '                detail="Missing required field: " + name,',
        f'                headers=_rejection(name, {MISSING_REQUIRED!r}),',
        '            )',
        '    # A create must set at least one DECLARED field to a real value.',
        '    # A payload that sets none -- empty, or only undeclared/blank keys',
        '    # -- stores nothing, so it is refused: the negative_floor',
        '    # empty-payload case for a capability that declares no required',
        '    # field (otherwise that floor is unwinnable by construction). Read',
        '    # from the model FIELDS; no capability id or vertical is named.',
        '    if fields and not any(',
        '        name in payload and payload[name] not in (None, "")',
        '        for name in fields',
        '    ):',
        '        raise HTTPException(',
        '            status_code=422, detail="payload sets no declared field"',
        '        )',
        '    for name, rules in constraints.items():',
        '        if name not in payload:',
        '            continue',
        '        allowed = rules.get("allowed_values")',
        '        if allowed is not None and payload[name] not in allowed:',
        '            raise HTTPException(',
        '                status_code=422,',
        '                detail=name + " must be one of: " + ", ".join(str(v) for v in allowed),',
        f'                headers=_rejection(name, {NOT_ALLOWED!r}, allowed),',
        '            )',
        '',
        '',
        'def _rejection(field: str, reason: str, allowed: Any = None) -> Dict[str, str]:',
        '    """The rejection as data: which field, why, and the accepted values.',
        '',
        '    Callers (the route suite included) read these headers; the prose',
        '    detail is for humans only."""',
        '    import json',
        '',
        '    out = {',
        f'        {REJECTED_FIELD_HEADER!r}: json.dumps(field),',
        f'        {REJECTION_REASON_HEADER!r}: reason,',
        '    }',
        '    if allowed is not None:',
        f'        out[{ALLOWED_VALUES_HEADER!r}] = json.dumps(list(allowed))',
        '    return out',
    ]
    return "\n".join(lines)


#: The tenant a single-tenant product's rows live under: the default the
#: rendered app/tenancy.py declares. One definition, read by every renderer.
DEFAULT_TENANT_ID = "local"

TENANCY_REL = "app/tenancy.py"


def render_tenancy_module() -> str:
    """Emit the deterministic tenancy module (single resolution path)."""
    lines = [
        '"""Tenancy for this platform: one tenant per request, always.',
        '',
        'The tenant is resolved from the authenticated principal — the bearer',
        'token the caller presented — and never from a client-supplied name. A',
        'payload that tries to name its own tenant is refused rather than trusted.',
        '',
        'Token → tenant mapping comes from the environment:',
        '',
        '    PLATFORM_TOKEN      the platform token (required; no baked default)',
        '    TENANT_TOKENS       "token:tenant,token:tenant" for extra tenants',
        '    TENANT_NAMES        "tenant:display name" for readable names',
        '',
        'Every capability read and write goes through the tenant resolved here —',
        'app/store.py scopes every row by tenant_id.',
        '"""',
        '',
        'from __future__ import annotations',
        '',
        'import os',
        'from dataclasses import dataclass',
        'from typing import Dict, List, Mapping, Tuple',
        '',
        '#: Reserved keys a capability payload may never carry: tenancy is',
        '#: server-side, resolved from the token, never from the payload.',
        'RESERVED_TENANT_KEYS = ("tenant", "tenant_id", "tenant_name", "org_id", "organisation_id")',
        '',
        'DEFAULT_TENANT = %r' % (DEFAULT_TENANT_ID,),
        '',
        '',
        'class TenantRefused(PermissionError):',
        '    """A caller presented no token, an unbound token, or tried to name',
        '    their own tenant."""',
        '',
        '',
        '@dataclass(frozen=True)',
        'class Tenant:',
        '    tenant_id: str',
        '    name: str',
        '    roles: Tuple[str, ...] = ("admin",)',
        '',
        '    def to_dict(self) -> Dict[str, object]:',
        '        return {"tenant_id": self.tenant_id, "name": self.name, "roles": list(self.roles)}',
        '',
        '',
        'def _pairs(raw: str) -> List[Tuple[str, str]]:',
        '    out: List[Tuple[str, str]] = []',
        '    for chunk in str(raw or "").split(","):',
        '        chunk = chunk.strip()',
        '        if not chunk or ":" not in chunk:',
        '            continue',
        '        left, right = chunk.split(":", 1)',
        '        left, right = left.strip(), right.strip()',
        '        if left and right:',
        '            out.append((left, right))',
        '    return out',
        '',
        '',
        'def token_map() -> Dict[str, str]:',
        '    """token → tenant_id. The platform token owns the default tenant."""',
        '    out: Dict[str, str] = {}',
        '    # No baked fallback: a deploy that sets no token has NO platform',
        '    # token (fail closed). The deploy env carries a per-package random',
        '    # value; the TEST bootstrap (conftest) provides the dev value.',
        '    platform = (os.environ.get("PLATFORM_TOKEN") or "").strip()',
        '    if platform == "set-at-deploy":',
        '        platform = ""  # the shipped placeholder is not a credential',
        '    if platform:',
        '        out[platform] = DEFAULT_TENANT',
        '    for token, tenant in _pairs(os.environ.get("TENANT_TOKENS", "")):',
        '        out[token] = tenant',
        '    return out',
        '',
        '',
        'def name_map() -> Dict[str, str]:',
        '    return dict(_pairs(os.environ.get("TENANT_NAMES", "")))',
        '',
        '',
        'def resolve_tenant(headers: Mapping[str, str]) -> Tenant:',
        '    """Resolve the caller\'s tenant from the request headers.',
        '',
        '    Refuses by name: no token, an unknown token, or a payload-supplied',
        '    tenant identity all raise TenantRefused — the caller is never mapped',
        '    to a default tenant.',
        '    """',
        '    header = str(headers.get("authorization") or headers.get("Authorization") or "")',
        '    token = str(headers.get("x-platform-token") or "").strip()',
        '    if header.lower().startswith("bearer "):',
        '        token = header[7:].strip()',
        '    if not token:',
        '        raise TenantRefused("no token presented")',
        '    tenant_id = token_map().get(token)',
        '    if not tenant_id:',
        '        raise TenantRefused("token is not bound to a tenant")',
        '    return Tenant(tenant_id=tenant_id, name=name_map().get(tenant_id, tenant_id))',
    ]
    return "\n".join(lines)


def render_openapi(product_name: str, cap_ids: Sequence[str]) -> str:
    paths: Dict[str, Any] = {
        "/": {"get": {"responses": {"200": {"description": "served UI"}}}},
        "/health": {"get": {"responses": {"200": {"description": "fail-closed health"}}}},
    }
    for cap in cap_ids:
        name = str(cap).replace("-", "_")
        paths[f"/v1/{name}"] = {
            "post": {
                "security": [{"bearerAuth": []}],
                "responses": {
                    "200": {"description": "accepted"},
                    "401": {"description": "no token"},
                    "422": {"description": "validation"},
                },
            },
            "get": {"responses": {"200": {"description": "list"}}},
        }
    doc = {
        "openapi": "3.0.3",
        "info": {"title": product_name or "platform", "version": "1.0.0"},
        "paths": paths,
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer"}
            }
        },
    }
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def render_ui_index(product_name: str) -> str:
    """The console the platform serves. It drives the product, not a banner.

    This used to emit a one-line page ("Generated platform UI.") whose only
    job was to make ui_served_200 go green -- a facade the factory itself
    wrote, so no writer could start above it. A pilot is handed to a DevOps
    team to deploy and test, so what it serves has to reach the platform.

    Written against no product in particular: it discovers capabilities from
    GET /v1/capabilities and builds every route from what it finds, so it
    drives whatever the product has. The agent may replace it -- the
    ui_end_to_end gate judges the result, not the authorship.
    """
    title = product_name or "Platform"
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
 :root { color-scheme: light dark; --line:#8883; }
 body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 24px; max-width: 980px; }
 h1 { font-size: 20px; margin: 0 0 4px; }
 .dim { opacity: .7; font-size: 13px; }
 .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
 .card { border: 1px solid var(--line); border-radius: 8px; padding: 12px; margin: 12px 0; }
 button { padding: 6px 12px; border-radius: 6px; border: 1px solid var(--line); cursor: pointer; }
 input, select, textarea { padding: 6px 8px; border-radius: 6px; border: 1px solid var(--line); font: inherit; }
 pre { background: #8881; padding: 8px; border-radius: 6px; overflow: auto; max-height: 260px; font-size: 12px; }
 .label { display: inline-block; font-size: 11px; text-transform: uppercase; letter-spacing: .06em;
          border: 1px solid var(--line); border-radius: 999px; padding: 1px 8px; margin-left: 6px; }
 .err { color: #c33; }
</style>
</head>
<body>
<h1>__TITLE__</h1>
<p class="dim">Operator console. Paste a platform token, then drive the capabilities this build ships.</p>

<div class="card row">
  <label for="tok">Bearer token</label>
  <input id="tok" type="password" size="28" placeholder="platform token">
  <button onclick="boot()">Connect</button>
  <span id="who" class="dim"></span>
</div>

<div id="caps"></div>

<div class="card" id="ask" hidden>
  <strong>Ask the documents</strong>
  <p class="dim">Answers carry the authority layer they came from.</p>
  <div class="row">
    <input id="q" size="52" placeholder="question">
    <button onclick="ask()">Ask</button>
  </div>
  <div id="answer"></div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const token = () => $("tok").value.trim();
const auth = () => ({ "Authorization": "Bearer " + token(), "Content-Type": "application/json" });
let SCHEMA = {};
let RAG = "";

async function call(path, init) {
  const res = await fetch(path, Object.assign({ headers: auth() }, init || {}));
  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch (e) { body = text; }
  return { status: res.status, body, text };
}

// Every label an answer may carry its authority under.
const LABEL_KEYS = ["label", "labels", "authority", "precedence", "basis", "layer"];
function labelsIn(value, found) {
  found = found || [];
  if (!value || typeof value !== "object") return found;
  for (const [k, v] of Object.entries(value)) {
    if (LABEL_KEYS.includes(k) && v) found.push(typeof v === "string" ? v : JSON.stringify(v));
    else if (typeof v === "object") labelsIn(v, found);
  }
  return found;
}

async function boot() {
  $("caps").innerHTML = "";
  const caps = await call("/v1/capabilities");
  if (caps.status !== 200) {
    $("who").innerHTML = '<span class="err">' + caps.status + " — check the token</span>";
    return;
  }
  let listed = caps.body;
  try { listed = parseExact(caps.text); } catch (e) { /* keep the plain parse */ }
  const items = ((listed && (listed.items || listed.capabilities)) || []).filter(capIdOf);
  $("who").textContent = items.length + " capability(ies)";
  try {
    const doc = parseExact(await (await fetch("/openapi.json")).text());
    SCHEMA = doc || {};
  } catch (e) { SCHEMA = {}; }
  items.forEach(renderCapability);
  // Only offer what this product actually declares.
  const paths = (SCHEMA && SCHEMA.paths) || {};
  RAG = Object.keys(paths).find((p) => p.indexOf("/rag/") !== -1 && p.indexOf("query") !== -1) || "";
  $("ask").hidden = !RAG;
}

// <<declared-inputs>>

// The product's JSON parsed so that every value keeps the exact text it was
// written as. JSON numbers are doubles here, so 12345678901234567890 parses
// to a rounded number; where the browser gives a value's source text (the
// third reviver argument) that text is kept, and a list's or object's text is
// built from its members' kept texts, so a big integer nested inside a
// default keeps its digits too. The kept texts live only in KEPT, beside the
// parsed objects: nothing is added to the product's own objects, so a property
// named default, min or max never brings a second, invented field. A value
// whose digits the browser did not give has no kept text (null), and neither
// has anything that holds it.
const KEPT = new WeakMap();
function keptText(holder, key) {
  const texts = holder && typeof holder === "object" ? KEPT.get(holder) : undefined;
  return texts && Object.prototype.hasOwnProperty.call(texts, key) ? texts[key] : undefined;
}
// Object.assign that also carries each source's kept texts to the target, so
// a schema merged from several nodes keeps the exact text of every value.
function assignKept(target, ...sources) {
  let texts = KEPT.get(target);
  for (const src of sources) {
    if (!src || typeof src !== "object") continue;
    Object.assign(target, src);
    const from = KEPT.get(src);
    for (const k of Object.keys(src)) {
      if (!texts) { texts = Object.create(null); KEPT.set(target, texts); }
      if (from && Object.prototype.hasOwnProperty.call(from, k)) texts[k] = from[k];
      else delete texts[k];
    }
  }
  return target;
}
function textFrom(value, ctx) {
  if (value !== null && typeof value === "object") {
    // An object's own keys as written (not a *_text key added beside them).
    const kept = KEPT.get(value);
    const keys = Array.isArray(value) ? value.map((v, i) => String(i)) : Object.keys(kept || value);
    const parts = [];
    for (const k of keys) {
      const t = keptText(value, k);
      if (typeof t !== "string") return null;
      parts.push(Array.isArray(value) ? t : JSON.stringify(k) + ":" + t);
    }
    return Array.isArray(value) ? "[" + parts.join(",") + "]" : "{" + parts.join(",") + "}";
  }
  if (ctx && typeof ctx.source === "string") return ctx.source;
  return Number.isInteger(value) && !Number.isSafeInteger(value) ? null : JSON.stringify(value);
}
function parseExact(text) {
  return JSON.parse(text, function (key, value, ctx) {
    const exact = textFrom(value, ctx);
    let texts = KEPT.get(this);
    if (!texts) { texts = Object.create(null); KEPT.set(this, texts); }
    texts[key] = exact;
    return value;
  });
}
// A capability's form comes from what the product itself declares: first its
// own entry in GET /v1/capabilities (fields, or an input_schema), then the
// request body of the matching POST in openapi.json, where a templated path
// such as /v1/{id} matches and $ref is followed. Nothing is invented: a
// capability that declares no inputs gets a raw JSON body, not guessed fields.
function capIdOf(item) {
  if (typeof item === "string") return item;
  return (item && typeof item === "object" && (item.id || item.capability_id)) || "";
}

// A $ref node stands for its target, with the node's own other keys (a
// default, a description) laid over it: pydantic writes an enum or a nested
// model's default beside the $ref, never inside the target.
function resolveRef(doc, node, depth) {
  depth = depth || 0;
  if (!node || typeof node !== "object") return null;
  const ref = node["$ref"];
  if (typeof ref !== "string") return node;
  if (ref.indexOf("#/") !== 0 || depth > 8) return null;
  let cur = doc;
  for (const part of ref.slice(2).split("/")) {
    if (!cur || typeof cur !== "object") return null;
    cur = cur[part.replace(/~1/g, "/").replace(/~0/g, "~")];
  }
  const target = resolveRef(doc, cur, depth + 1);
  const siblings = Object.keys(node).filter((k) => k !== "$ref");
  if (!target || typeof target !== "object" || !siblings.length) return target;
  const over = assignKept({}, node);
  delete over["$ref"];
  return assignKept({}, target, over);
}

function pathMatches(template, path) {
  const a = template.split("/");
  const b = path.split("/");
  if (a.length !== b.length) return false;
  return a.every((seg, i) => seg === b[i]
    || (seg.length > 2 && seg.charAt(0) === "{" && seg.charAt(seg.length - 1) === "}" && b[i] !== ""));
}

// The one schema a node stands for: $ref followed, an Optional's null branch
// (anyOf / oneOf beside {type: "null"}, or a type list holding "null")
// dropped, and allOf members merged. Two real alternatives stay unresolved.
function unwrap(doc, node, depth) {
  depth = depth || 0;
  node = resolveRef(doc, node);
  if (!node || typeof node !== "object" || depth > 8) return node;
  for (const key of ["anyOf", "oneOf"]) {
    if (!Array.isArray(node[key])) continue;
    const real = node[key].map((n) => resolveRef(doc, n)).filter((n) => n && n.type !== "null");
    if (real.length !== 1) continue;
    const rest = assignKept({}, node);
    delete rest[key];
    return unwrap(doc, assignKept(rest, real[0]), depth + 1);
  }
  if (Array.isArray(node.allOf)) {
    const merged = assignKept({}, node, { properties: Object.assign({}, node.properties || {}) });
    merged.required = Array.isArray(node.required) ? node.required.slice() : [];
    delete merged.allOf;
    node.allOf.forEach((part) => {
      const p = unwrap(doc, part, depth + 1) || {};
      Object.keys(p).forEach((k) => {
        if (k !== "properties" && k !== "required" && merged[k] === undefined) {
          merged[k] = p[k];
          if (keptText(p, k) !== undefined) KEPT.get(merged)[k] = keptText(p, k);
        }
      });
      Object.assign(merged.properties, p.properties || {});
      if (Array.isArray(p.required)) merged.required = merged.required.concat(p.required);
    });
    return merged;
  }
  if (Array.isArray(node.type)) {
    const types = node.type.filter((t) => t !== "null");
    return assignKept({}, node, { type: types.length === 1 ? types[0] : undefined });
  }
  return node;
}

// A property with no single declared type keeps no type: it is not a string.
function fieldsFromSchema(doc, schema) {
  schema = unwrap(doc, schema);
  const props = (schema && schema.properties && typeof schema.properties === "object") ? schema.properties : {};
  const required = Array.isArray(schema && schema.required) ? schema.required : [];
  return Object.keys(props).map((name) => {
    const p = unwrap(doc, props[name]) || {};
    return { name: name, type: p.type, required: required.indexOf(name) !== -1,
             allowed_values: p.enum, min: p.minimum, max: p.maximum, default: p.default,
             default_text: keptText(p, "default"), min_text: keptText(p, "minimum"),
             max_text: keptText(p, "maximum") };
  });
}

function declaredFields(item, doc, cap) {
  if (item && typeof item === "object") {
    if (Array.isArray(item.fields)) {
      return item.fields.map((f) => (typeof f === "string" ? { name: f } : f))
        .filter((f) => f && typeof f.name === "string" && f.name !== "")
        .map((f) => Object.assign({}, f, { default_text: keptText(f, "default"),
                                           min_text: keptText(f, "min"), max_text: keptText(f, "max") }));
    }
    if (item.input_schema && typeof item.input_schema === "object") {
      return fieldsFromSchema(doc, item.input_schema);
    }
  }
  const paths = (doc && doc.paths) || {};
  const path = "/v1/" + cap;
  const key = (paths[path] && paths[path].post) ? path
    : Object.keys(paths).find((t) => paths[t] && paths[t].post && pathMatches(t, path));
  const body = key ? resolveRef(doc, paths[key].post.requestBody) : null;
  const json = body && body.content && body.content["application/json"];
  return json && json.schema ? fieldsFromSchema(doc, json.schema) : [];
}

// The form has exactly three kinds of control:
//  - "text": a plain text box, for a declared string;
//  - "choice": not set / each allowed value, for a boolean or a declared list
//    of allowed values (enum);
//  - "json": a box holding JSON text, for everything else -- numbers,
//    integers, lists, objects, unions, a field with no single type.
const STRING = ["string", "str"];
const BOOLEAN = ["bool", "boolean"];

function choicesOf(field) {
  for (const key of ["allowed_values", "enum", "options"]) {
    if (Array.isArray(field[key]) && field[key].length) return field[key];
  }
  return BOOLEAN.indexOf(String(field.type || "").toLowerCase()) !== -1 ? [true, false] : [];
}

function kindOf(field) {
  if (choicesOf(field).length) return "choice";
  return STRING.indexOf(String(field.type || "").toLowerCase()) !== -1 ? "text" : "json";
}

// The JSON text of each choice, as the product wrote it: an option's value is
// that text, so picking it sends exactly the declared value.
function choiceTexts(field) {
  const list = choicesOf(field);
  return list.map((v, i) => {
    const kept = keptText(list, String(i));
    return typeof kept === "string" ? kept : JSON.stringify(v);
  });
}

// The schema's own text of a value: what parseExact kept, else the value
// written as JSON, unless it holds an integer beyond 2^53 (whose digits were
// not kept): then nothing, never a rounded number.
function holdsUnsafe(v) {
  if (typeof v === "number") return Number.isInteger(v) && !Number.isSafeInteger(v);
  if (v === null || typeof v !== "object") return false;
  return Object.keys(v).some((k) => holdsUnsafe(v[k]));
}
function schemaText(value, kept) {
  if (typeof kept === "string") return kept;
  return value === undefined || holdsUnsafe(value) ? "" : JSON.stringify(value);
}

// The hint a JSON box shows: the declared bounds in their own text, or "JSON".
function rangeOf(field) {
  const has = (v) => v !== undefined && v !== null && v !== "";
  const min = has(field.min_text) ? field.min_text : field.min;
  const max = has(field.max_text) ? field.max_text : field.max;
  if (has(min) && has(max)) return min + " to " + max;
  if (has(min)) return "at least " + min;
  if (has(max)) return "at most " + max;
  return "JSON";
}

// What a control shows before anyone touches it. A text box shows a string
// default (another declared default in its own text; null shows empty). A
// choice starts at "not set". A JSON box shows the declared default in the
// schema's own text (null included), or is empty when there is none.
function shownOf(field) {
  const kind = kindOf(field);
  const d = field.default;
  if (kind === "choice") return "";
  if (kind === "text") {
    if (d === undefined || d === null) return "";
    return typeof d === "string" ? d : schemaText(d, field.default_text);
  }
  return schemaText(d, field.default_text);
}

// The label of a choice's "not set" option: the declared default, if any.
function notSetLabel(field) {
  const d = schemaText(field.default, field.default_text);
  return d === "" ? "not set" : "not set (default " + d + ")";
}

// The JSON text one control sends, or undefined for no key. Nothing is
// parsed into a JavaScript value and written again, so nothing is rounded or
// turned into a string:
//  - untouched (still showing what it started with) or empty sends nothing,
//    so the product applies its own default; a text box the user cleared
//    from a shown default sends "";
//  - a text box sends what was typed, as a JSON string;
//  - a choice sends the picked value's own JSON text;
//  - a JSON box sends the typed text itself, spliced into the body, once it
//    is valid JSON; text that is not valid JSON is refused (an Error naming
//    the field and the reason), and nothing is sent.
function valueOf(field, raw) {
  if (raw === undefined || raw === null) return undefined;
  const kind = kindOf(field);
  const typed = String(raw);
  const shown = shownOf(field);
  if (kind === "choice") {
    if (typed === "") return undefined;
    if (choiceTexts(field).indexOf(typed) === -1) throw new Error(field.name + ": not one of the allowed values");
    return typed;
  }
  if (kind === "text") {
    if (typed === shown) return undefined;
    return JSON.stringify(typed);
  }
  const text = typed.trim();
  if (text === "" || text === shown.trim()) return undefined;
  try { JSON.parse(text); } catch (e) {
    throw new Error(field.name + " is not valid JSON: " + e.message);
  }
  return text;
}

// The body one Create sends: each declared field read from its control by
// read(field) and passed through valueOf, joined as the JSON text of one
// object; a field valued undefined is left out. A refused field throws.
function bodyFrom(fields, read) {
  const parts = [];
  fields.forEach((f) => {
    const value = valueOf(f, read(f));
    if (value !== undefined) parts.push(JSON.stringify(f.name) + ":" + value);
  });
  return "{" + parts.join(",") + "}";
}
// <</declared-inputs>>

function controlFor(field) {
  const kind = kindOf(field);
  let el;
  if (kind === "choice") {
    el = document.createElement("select");
    // Always "not set" first, required or not: an untouched choice sends
    // nothing, so no record gets a value nobody picked.
    el.appendChild(new Option(notSetLabel(field), ""));
    const texts = choiceTexts(field);
    choicesOf(field).forEach((v, i) => {
      el.appendChild(new Option(typeof v === "string" ? v : texts[i], texts[i]));
    });
  } else if (kind === "json") {
    el = document.createElement("textarea");
    el.rows = 1;
    el.cols = 30;
    el.placeholder = rangeOf(field);
  } else {
    el = document.createElement("input");
    el.type = "text";
  }
  el.dataset.f = field.name;
  el.value = shownOf(field);
  if (field.required) el.required = true;
  return el;
}

function renderCapability(item) {
  const cap = capIdOf(item);
  const fields = declaredFields(typeof item === "string" ? null : item, SCHEMA, cap);
  const card = document.createElement("div");
  card.className = "card";
  const title = document.createElement("strong");
  title.textContent = cap;
  card.appendChild(title);
  const form = document.createElement("div");
  form.className = "row";
  form.style.margin = "8px 0";
  fields.forEach((f) => {
    const label = document.createElement("label");
    label.className = "row";
    label.appendChild(document.createTextNode(f.name + (f.required ? " *" : "")));
    label.appendChild(controlFor(f));
    form.appendChild(label);
  });
  let raw = null;
  if (!fields.length) {
    const note = document.createElement("span");
    note.className = "dim";
    note.textContent = "No inputs declared for this capability; send a JSON body.";
    raw = document.createElement("textarea");
    raw.rows = 3;
    raw.cols = 40;
    raw.placeholder = "{}";
    form.appendChild(note);
    form.appendChild(raw);
  }
  form.insertAdjacentHTML("beforeend",
    ' <button data-act="create">Create</button> <button data-act="list">List</button>');
  card.appendChild(form);
  card.insertAdjacentHTML("beforeend", "<pre data-out>—</pre>");
  const out = card.querySelector("[data-out]");
  card.querySelector('[data-act="create"]').onclick = async () => {
    let body = "{}";
    if (raw) {
      // The raw box is sent as typed once it parses, so its numbers stay exact.
      try { if (raw.value.trim()) { JSON.parse(raw.value); body = raw.value; } }
      catch (e) { out.textContent = "The body is not valid JSON: " + e.message; return; }
    } else {
      // A box whose text is not valid JSON is refused here, with the reason.
      try {
        body = bodyFrom(fields, (f) => {
          const input = form.querySelector('[data-f="' + CSS.escape(f.name) + '"]');
          return input ? input.value : undefined;
        });
      } catch (e) { out.textContent = "Not sent. " + e.message; return; }
    }
    const res = await call("/v1/" + encodeURIComponent(cap), { method: "POST", body: body });
    show(out, res);
  };
  card.querySelector('[data-act="list"]').onclick = async () => show(out, await call("/v1/" + encodeURIComponent(cap)));
  $("caps").appendChild(card);
}

// A record answer is shown as the product sent it: re-serialising the parsed
// body would round any integer above 2^53 on screen.
function show(node, res) {
  const labels = labelsIn(res.body);
  node.textContent = res.status + "  " + res.text;
  if (labels.length) {
    const tag = document.createElement("span");
    tag.className = "label";
    tag.textContent = labels[0];
    node.prepend(tag);
  }
}

async function ask() {
  if (!RAG) return;
  const res = await call(RAG, {
    method: "POST",
    body: JSON.stringify({ question: $("q").value, q: $("q").value }),
  });
  const labels = labelsIn(res.body);
  $("answer").innerHTML =
    "<pre>" + res.status + "  " + JSON.stringify(res.body, null, 2) + "</pre>" +
    (labels.length ? '<span class="label">' + labels[0] + "</span>" : "");
}
</script>
</body>
</html>
""".replace("__TITLE__", title)

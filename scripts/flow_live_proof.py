#!/usr/bin/env python3
"""Live flow-engine proof: drive steps 1-9 through the public API and print the evidence.

    python scripts/flow_live_proof.py [base_url] [--brief TEXT] [--level prototype]
                                      [--wait-s 5400] [--poll-s 10]

Auth is the post-deploy smoke's: ``SMOKE_GATE_TOKEN`` (POST
/v1/auth/smoke-login) or ``SMOKE_EMAIL`` + ``SMOKE_PASSWORD``.

It creates a session, runs the level-first Floor intake (brief -> typed
set_build_level -> answers until the chat drafts and offers Approve -> typed
approve), then polls ``GET /v1/sessions/{id}/product/flow-status`` and prints
the run record's evidence (build_id, outcome, step, QA round, gate, receipts,
error).

Exit 0 only when the run reaches ``store_green``. A flow build is NOT proven by
the old engine's templates: this is the new engine's own vocabulary.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "https://api.cerebrum-dev.com"
TERMINAL = {"store_green", "not_ready", "plan_blocked", "held_qa", "not_built"}


def _req(base, method, path, body=None, token=None, raw=False, extra=None, retries=3):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    last = None
    for attempt in range(retries + 1):
        r = urllib.request.Request(
            base.rstrip("/") + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(r, timeout=300) as resp:
                data = resp.read()
                return resp.status, (data if raw else json.loads(data or b"null"))
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                parsed = json.loads(b or b"null")
            except Exception:  # noqa: BLE001
                parsed = {"raw": b[:300].decode(errors="replace")}
            last = (e.code, b if raw else parsed)
            if e.code in (502, 503, 504) and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            return last
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = (0, {"error": type(e).__name__})
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            return last
    return last


def _sse(raw, name):
    """The decoded payloads of every ``name`` SSE event in a chat reply."""
    out, lines = [], raw.splitlines()
    for i, line in enumerate(lines):
        if line != f"event: {name}" or i + 1 >= len(lines) or not lines[i + 1].startswith("data: "):
            continue
        try:
            payload = json.loads(lines[i + 1][6:])
            if isinstance(payload, str):
                payload = json.loads(payload)
        except ValueError:
            continue
        if isinstance(payload, dict):
            out.append(payload)
    return out


def _token(base):
    gate = os.environ.get("SMOKE_GATE_TOKEN", "").strip()
    if gate:
        s, body = _req(base, "POST", "/v1/auth/smoke-login", {}, extra={"X-Smoke-Gate": gate})
        tok = (body or {}).get("login_token") if isinstance(body, dict) else None
        if s == 200 and tok:
            return tok
        raise RuntimeError(f"smoke-login http={s} (need SMOKE_GATE_TOKEN matching the deploy secret)")
    email = os.environ.get("SMOKE_EMAIL", "").strip()
    password = os.environ.get("SMOKE_PASSWORD", "").strip()
    if email and password:
        s, body = _req(base, "POST", "/v1/auth/login", {"email": email, "password": password})
        tok = (body or {}).get("login_token") if isinstance(body, dict) else None
        if s == 200 and tok and (body or {}).get("email_verified"):
            return tok
        raise RuntimeError(f"login http={s} verified={(body or {}).get('email_verified')}")
    raise RuntimeError("set SMOKE_GATE_TOKEN or SMOKE_EMAIL+SMOKE_PASSWORD")


def _chat(base, sid, tok, message="", action=None, value=None):
    body = {"message": message}
    if action:
        body["action"] = action
    if value:
        body["value"] = value
    r = urllib.request.Request(
        base.rstrip("/") + f"/v1/sessions/{sid}/chat",
        method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"},
    )
    try:
        with urllib.request.urlopen(r, timeout=300) as resp:
            return resp.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return f"event: error\ndata: {e.code} {e.reason}\n\n"


def _controls(raw):
    infos = _sse(raw, "info")
    return list(infos[-1].get("controls") or []) if infos else []


def _summary(raw):
    infos = _sse(raw, "info")
    return str(infos[-1].get("summary") or "") if infos else ""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", nargs="?", default=os.environ.get("SMOKE_BASE_URL", DEFAULT_BASE))
    parser.add_argument("--brief", default="Build me an app to track my bakery orders and stock.")
    parser.add_argument("--level", default="prototype")
    parser.add_argument("--wait-s", type=int, default=int(os.environ.get("FLOW_PROOF_WAIT_S", "5400")))
    parser.add_argument("--poll-s", type=float, default=10.0)
    args = parser.parse_args(argv)
    base = args.base_url.rstrip("/")

    tok = _token(base)
    s, body = _req(base, "POST", "/v1/sessions/", {}, token=tok)
    sid = (body or {}).get("session_id") or (body or {}).get("id") if isinstance(body, dict) else None
    if s not in (200, 201) or not sid:
        print(f"could not create a session: http={s} {body}")
        return 1
    print(f"session: {sid}")

    # 1. The brief, then the typed level (level-first: no draft before a level).
    print("brief reply:", _summary(_chat(base, sid, tok, args.brief)))
    print("save level:", _summary(_chat(base, sid, tok, action="set_build_level", value=args.level)))
    controls = []
    for _ in range(10):
        raw = _chat(base, sid, tok, "Build it now with sensible defaults.")
        print("chat:", _summary(raw))
        controls = _controls(raw)
        if "approve" in controls:
            break
    print("approve offered:", "approve" in controls)
    if "approve" not in controls:
        print("the flow chat never offered the Approve control; the build was not started")
        return 2

    # 2. Typed approve starts steps 2-9 under the flow build.
    print("approve:", _summary(_chat(base, sid, tok, action="approve")))

    # 3. Poll the flow run record; print the evidence.
    deadline = time.time() + args.wait_s
    status = {}
    while time.time() < deadline:
        s, body = _req(base, "GET", f"/v1/sessions/{sid}/product/flow-status", token=tok)
        status = body if isinstance(body, dict) else {"http": s}
        print(f"flow-status http={s} outcome={status.get('outcome')} step={status.get('current_step')}")
        if status.get("outcome") in TERMINAL:
            break
        time.sleep(args.poll_s)

    evidence = {k: status.get(k) for k in (
        "build_id", "outcome", "level", "current_step", "blocked_reason",
        "restart_suggestion", "qa_round", "gate", "receipts", "error", "artifact_link",
    )}
    print("evidence:", json.dumps(evidence, indent=2, default=str))
    print(f"status_url: {base}/v1/sessions/{sid}/product/flow-status")
    ok = status.get("outcome") == "store_green"
    print("FLOW PROOF:", "[LIVE] store_green" if ok else "[DEAD] not store_green")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Seat chains: what a seat is taught reaches its prompt and the step it feeds comes right.

One test for each teaching or wording fix made from the seat, two inputs each.
"""
from __future__ import annotations

import json

import bcrypt
import pytest

import app.factory.flow.qa_brief as qa_brief
from tests.factory.flow.test_qa_brief_chain import _full_reply, _make
from tests.factory.flow.test_step6_to_8_start_settings_chain import BUILD_ID, _plan


@pytest.mark.parametrize("level,plain", [("prototype", "first-plain-word"), ("pilot", "another plain value 2")])
def test_the_architect_is_told_the_body_is_json_and_a_hash_is_computed_and_step_6_seals_both(tmp_path, level, plain):
    """Step 6, from whole run 17: the Architect wrote a request body as text in
    quotes and sealed a password hash it could not compute. Its prompt now says
    both; a reply written that way is sealed, and the start setting the Tester
    computes verifies the plain value the probe sends."""
    product, qa, order, _ = _make(tmp_path, level, 2, 3, BUILD_ID, plan=_plan(["APP_PASSWORD_HASH"]))
    reply = _full_reply(order, level)
    reply["testing"].append({
        "id": "sign-in", "covers": reply["testing"][0]["covers"],
        "probe": {"kind": "http", "method": "POST", "path": "/sign-in", "body": {"password": plain}},
        "expect": {"status": 200},
    })
    reply["settings"] = [{"name": "APP_PASSWORD_HASH", "from_value": plain, "method": "bcrypt"}]
    seen = []

    def architect(messages):
        seen.append(messages[0]["content"])
        return json.dumps(reply)

    qa_brief.write_qa_brief(product, qa, architect, build_id=BUILD_ID, reply_returns=0)
    taught = " ".join(seen[0].split())
    assert "\"body\" is the request's JSON itself, written as a JSON object or list and never as text inside quotes" in taught
    assert "\"from_value\": <the plain value your probe sends>, \"method\": <how the plan says it is made>" in taught
    sealed = {item.id: item for item in qa_brief.load_testing_list(qa)}["sign-in"]
    assert sealed.probe.body == {"password": plain}
    started = qa_brief.load_start_settings(qa)["APP_PASSWORD_HASH"]
    assert started != plain and bcrypt.checkpw(plain.encode("utf-8"), started.encode("ascii"))

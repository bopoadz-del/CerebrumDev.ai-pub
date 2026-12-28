"""The first administrator proves who they are with something a test can send.

Two products that really run through the Tester, with the code in a deploy setting and in the route's
sample: with the setting the administrator is made and signs in; with none, an empty one or another one
there is no administrator, and nothing behind the sign-in can be reached.
"""

from __future__ import annotations

import json

import pytest

from app.factory.flow import level_checks, plan_review, qa_brief, rules
from app.factory.flow.qa_gen import generate_testing
from app.factory.flow.qa_tester import run_generated_round
from tests.factory.flow.test_qa_gen import PRODUCTS, SEED, _Build, _by_key, _failed, _not_run, _order, _Start

CODE = "made-up-code-for-the-tests"

_REFUSE = '''    import os, secrets
    held = os.environ.get("%s", "")
    if not held or not secrets.compare_digest(held.encode(), %s.encode()):
        raise HTTPException(status_code=403, detail="no first administrator without the setup code")
'''

#: product: the route that makes the first administrator, its setting, its field, and how its code asks for it.
PROOFS = {
    "sites": ("POST /users", "SITES_SETUP", "setup_code", "main.py", [
        ("class Who(BaseModel):\n    email: str\n", "class Who(BaseModel):\n    setup_code: str = ''\n    email: str\n"),
        ("def make_user(b: Who):\n", "def make_user(b: Who):\n    if not b.setup_code:\n        raise HTTPException(status_code=422, detail='setup_code')\n" + _REFUSE % ("SITES_SETUP", "b.setup_code")),
    ]),
    "shelf": ("POST /session", "SHELF_OPENING", "opening", "shelf.py", [
        ("def session(response: Response, name: str = Form(...)):\n",
         "def session(response: Response, name: str = Form(...), opening: str = Form(...)):\n" + _REFUSE % ("SHELF_OPENING", "opening")),
    ]),
}


def _round(tmp_path, name, settings):
    product = PRODUCTS[name]
    key, _setting, field, file, edits = PROOFS[name]
    plan = product.plan()
    route = _by_key(plan, key)
    route.request.append(field)
    route.required.append(field)
    route.request_types[field] = "text"
    route.sample[field] = CODE
    root = tmp_path / "product"
    root.mkdir()
    for path, text in product.files.items():
        for old, new in edits if path == file else []:
            assert text.count(old) == 1
            text = text.replace(old, new)
        (root / path).write_text(text, encoding="utf-8")
    qa = tmp_path / "qa"
    qa.mkdir()
    gen = generate_testing(plan, _order(name, product.caps), product.level, SEED)
    build = _Build(build_id="b" * 32, round=1, status="BUILT", start=_Start(argv=["x"], port=8000, health="/health"))
    done = run_generated_round(build, 1, root, qa, gen.module_text, [e["id"] for e in gen.manifest],
                               fingerprint="f" * 64, settings=settings, tests_timeout_s=300)
    assert done.could_not_run is False, done.receipt.reason
    return done.receipt


@pytest.mark.parametrize("name", list(PROOFS))
def test_the_tests_can_send_the_proof(tmp_path, name):
    receipt = _round(tmp_path, name, {PROOFS[name][1]: CODE})
    assert receipt.status == "PASS" and not _failed(receipt) and not _not_run(receipt)


@pytest.mark.parametrize("held", [None, "", "another code"])
@pytest.mark.parametrize("name", list(PROOFS))
def test_with_no_right_code_there_is_no_administrator(tmp_path, name, held):
    receipt = _round(tmp_path, name, {} if held is None else {PROOFS[name][1]: held})
    assert receipt.status != "PASS" and _not_run(receipt)


def test_every_seat_is_told_of_the_proof():
    lines = {c["id"]: c["requirement"] for c in json.loads(level_checks.CHECKS_PATH.read_text(encoding="utf-8"))["checks"]}
    assert "setup code in a deploy setting" in lines["who_may_decide"]
    assert "never counts as proof" in lines["who_may_decide"]
    assert "never from its name or from what the sender says it is" in lines["seen_before_decided"]
    assert "whether or not the name or address has an account" in lines["own_password"]
    for told in (rules.PLAN_RULES, plan_review._TEACHING):
        assert "one-time setup" in told
    assert "what proves it" in qa_brief._TEACHING

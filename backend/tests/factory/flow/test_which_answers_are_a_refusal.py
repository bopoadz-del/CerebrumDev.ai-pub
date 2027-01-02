"""Which status codes the tests take as a refusal is said to the Writer, and a refusal with another code is called that.

A real product refused a person with 422 and was told that it "did not refuse": its Writer
had never been told the codes. Two products here: building sites and a paper shelf.
"""

from __future__ import annotations

import pytest

from app.factory.flow import qa_gen, rules
from app.factory.flow.qa_gen import ODD_TEST_ID

from .test_qa_gen import PRODUCTS, SEED, _failed, _order, _run

#: The product, its file, the answer that keeps another person out, and the route that gives it.
SITES = ("sites", "main.py", 'status_code=403, detail="the chief only"', "test_route_post_sites_site_id_seal")
SHELF = ("shelf", "shelf.py", '    if seat != "seat-of-Keeper":\n        raise HTTPException(status_code=403', "test_route_post_papers_paper_id_shred")


def _said(receipt, test):
    return " ".join(said for r in receipt.results if r.item_id.endswith("::" + test) for said in r.unmet)


@pytest.mark.parametrize("row", [SITES, SHELF], ids=["sites", "shelf"])
@pytest.mark.parametrize("code, told", [
    (422, "refused the signed-in sample person with 422; this refusal is answered with 401, 403 or 409"),
    (404, "refused the signed-in sample person with 404; this refusal is answered with 401, 403 or 409"),
    (500, "did not refuse the signed-in sample person (500)"),
    (409, ""),
])
def test_a_person_kept_out_with_another_code_is_told_so(tmp_path, row, code, told):
    name, file, old, test = row
    product = PRODUCTS[name]
    assert product.files[file].count(old) == 1
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, old.replace("403", str(code)))})
    assert _failed(receipt) - {ODD_TEST_ID} == ({test} if told else set())
    assert told in _said(receipt, test)


@pytest.mark.parametrize("name, file, old, test", [
    ("sites", "main.py", 'status_code=401, detail="sign in"', "test_route_get_sites"), ("shelf", "shelf.py", 'status_code=403, detail="no session"', "test_route_get_papers_paper_id"),
])
def test_a_request_with_no_sign_in_refused_with_another_code_is_told_so(tmp_path, name, file, old, test):
    product = PRODUCTS[name]
    assert old in product.files[file]
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, 'status_code=418, detail="no"')})
    assert "refused a request with no sign-in with 418; this refusal is answered with 401 or 403" in _said(receipt, test)


@pytest.mark.parametrize("name", ["sites", "shelf"])
def test_the_writer_is_told_the_very_codes_the_tests_take(name):
    product = PRODUCTS[name]
    module = qa_gen.generate_testing(product.plan(), _order(product.name, product.caps), product.level, SEED, []).module_text
    told = " ".join(rules.BUILD_RULES_BLOCK.split())
    assert "no sign-in is refused with 401 or 403." in told and "refused with 401, 403 or 409." in told and "from 400 to 499" in told
    # The story test fails a 404 on a step that must be refused, and a 422 on one that sends only the sample: the Writer is told so.
    assert "A step the record does not allow now is refused with a code from 400 to 499 that says so: never 404" in told
    assert "never 422 for a request the route takes at other times" in told
    spec: dict = {}
    exec("import json\n" + next(line for line in module.splitlines() if line.startswith("SPEC = ")), spec)
    assert (spec["SPEC"]["refusal_statuses"], spec["SPEC"]["person_refusal_statuses"]) == ([401, 403], [401, 403, 409])


@pytest.mark.parametrize("codes, said", [((401, 403), "401 or 403"), ((401, 403, 409), "401, 403 or 409")])
def test_the_answers_are_said_as_a_person_says_them(codes, said):
    assert rules.one_of(codes) == said and said in rules.REFUSAL_RULES

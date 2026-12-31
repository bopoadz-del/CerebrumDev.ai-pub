"""The fixed tests: one body for every product, each run only where the product has what it is about.

The first: whatever is sent in place of a value, the product answers. It takes it or it
refuses it, and it never breaks. Three right products pass it (``test_qa_gen``); here each is
broken in one place and only that test says so.
"""

from __future__ import annotations

import pytest

from app.factory.flow.qa_gen import ODD_TEST_ID, generate_testing
from tests.factory.flow.test_qa_gen import PRODUCTS, SEED, _failed, _not_run, _order, _run

#: A fault planted in a right product: the file, what stands there, what is put in its place, and what the test says.
BREAKS = {
    "a secret longer than what hashes it takes": (
        "sites", "main.py", '    users = store.load("users")\n    if b.email in users:',
        '    if len(b.password.encode()) > 72:\n        raise ValueError("the hash takes 72 bytes")\n    users = store.load("users")\n    if b.email in users:',
        "POST /users answered 500 to password="),
    "a figure too large to round": (
        "tides", "app.py", 'float(sent["metres"])', 'round(float(sent["metres"]) * 1000) / 1000',
        "POST /readings raised OverflowError: cannot convert float infinity to integer on metres=1e+308"),
    "an id nobody made": (
        "sites", "main.py", '    if site_id not in sites:\n        raise HTTPException(status_code=404, detail="no site")\n    return sites[site_id]',
        "    return sites[site_id]", "GET /sites/{site_id} answered 500 to site_id="),
    "a name in letters a cookie cannot hold": (
        "shelf", "shelf.py", '"seat-of-" + quote(name))', '"seat-of-" + name)', "POST /session answered 500 to name="),
}


@pytest.mark.parametrize("fault", list(BREAKS))
def test_what_breaks_a_product_is_caught_by_the_one_test_of_it(tmp_path, fault):
    name, file, old, new, said = BREAKS[fault]
    product = PRODUCTS[name]
    assert product.files[file].count(old) == 1, f"the anchor of {fault!r} is not in the product once"
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert receipt.status == "FAIL" and _failed(receipt) == {ODD_TEST_ID} and not _not_run(receipt)
    told = next(r for r in receipt.results if r.item_id.endswith(ODD_TEST_ID))
    assert said in " ".join(told.unmet)
    # Only the calls that broke are kept, and none of them is the plan's own: nobody is asked whose fault it is.
    assert told.calls and told.calls[-1]["as_planned"] is False and told.calls[-1]["status"] >= 500


@pytest.mark.parametrize("routes, written", [(None, True), (1, False)], ids=["a route takes a value", "no route takes one"])
def test_it_is_written_only_where_a_route_takes_a_value(routes, written):
    product = PRODUCTS["tides"]
    plan = product.plan()
    plan = plan if routes is None else plan.model_copy(update={"routes": plan.routes[:routes]})
    made = generate_testing(plan, _order("tides", product.caps), product.level, SEED)
    assert (ODD_TEST_ID in [entry["id"] for entry in made.manifest]) is written
    assert (f"def {ODD_TEST_ID}(" in made.module_text) is written

"""The Writer's brief neither allows nor excuses a stub, a placeholder or a
template handler (locked spec, the Writer's own rule 1).

The brief compiler used to print the placeholder-connector route (a
capability that answers HTTP 503 "unavailable" and is not judged) and, below
pilot, "Factory-template handlers are accepted at this build level". Both are
gone. Every product and connector name below is invented.
"""

from __future__ import annotations

import pytest

import app.factory.build.brief_compiler as brief_compiler
from app.factory.blueprint import ProductBlueprint
from app.factory.product_architect import plan_blueprint

#: Text the old brief printed that allowed or excused a stand-in.
PERMISSIVE = (
    "placeholder connector",
    "HTTP 503",
    "error_kind unavailable",
    "is not judged",
    "Factory-template handlers",
    "accepted at this build level",
)


def _blueprint(product: str, cap: str, connector: str, level: str | None = None) -> ProductBlueprint:
    raw = {
        "schema_version": "product_blueprint.v1",
        "product_id": product,
        "product_name": product.replace("-", " ").title(),
        "vertical": "product",
        "summary": f"An invented product ({product}) for the brief scrub.",
        "capabilities": [
            {"id": f"{cap}_entries", "description": "keeps entries"},
            # Declared on both sides: the old compiler printed the 503 route here.
            {"id": cap, "description": "relays entries outside", "connectors": [connector]},
        ],
        "connectors": [connector],
    }
    if level is not None:
        raw["build_level"] = level
    return ProductBlueprint.model_validate(raw)


def _brief(bp: ProductBlueprint) -> str:
    return brief_compiler.compile_brief(bp, plan_blueprint(bp)).text


@pytest.mark.parametrize(
    "product,cap,connector",
    [
        ("lantern-works", "tide_relay", "moonwell_ledger_api"),
        ("quarry-desk", "slate_sync", "fernhill_booking"),
    ],
)
def test_compile_brief_prints_no_placeholder_route(product, cap, connector):
    text = _brief(_blueprint(product, cap, connector))
    for phrase in PERMISSIVE:
        assert phrase not in text, phrase
    # The capability that calls the outside system is still in the brief and
    # still owes its round trip: it is judged like every other capability.
    assert cap in text
    assert "one-record round-trip per capability" in text


@pytest.mark.parametrize(
    "product,cap,connector",
    [("kiln-board", "glaze_log", "ember_feed"), ("reed-ledger", "loom_count", "harbor_mail")],
)
def test_compile_brief_below_pilot_accepts_no_template(product, cap, connector):
    text = _brief(_blueprint(product, cap, connector, "prototype"))
    assert "Stubbed or templated capabilities are not done." in text
    for phrase in PERMISSIVE:
        assert phrase not in text, phrase
    # Below pilot the authorship floor does not bind (level data, unchanged).
    assert "launching-ready full-pilot floor" not in text


@pytest.mark.parametrize("level", ["pilot", "production", None])
def test_compile_brief_from_pilot_keeps_the_authorship_floor(level):
    text = _brief(_blueprint("orchard-desk", "graft_log", "cider_feed", level))
    assert "launching-ready full-pilot floor as done." in text
    assert "Stubbed or templated capabilities are not done." not in text
    for phrase in PERMISSIVE:
        assert phrase not in text, phrase

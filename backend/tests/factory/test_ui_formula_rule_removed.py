"""``gate_ui_end_to_end`` says nothing about a product's formula layer.

The gate used to look for an import of a module named ``formulas`` in one
folder of handler files. A rule keyed on a file name, a folder and a module
name is a layout check, not a fact about whether the product uses its
formulas: a live build that ran every derived field through its formula layer
from the route file was refused for it. The rule is removed whole -- not
fatal, not advisory, not in the stamped UI suite. Every other finding of the
gate is untouched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.build import ui_e2e
from app.factory.build.authority import BuildRole
from app.factory.build.gates import GateContext
from app.factory.build.ui_e2e import gate_ui_end_to_end, render_ui_tests


def _tree(root: Path, caps, *, formulas=True, handler_source="", extra_html=""):
    """A product tree whose console discovers ``caps`` and whose main app
    answers the discovery route; ``handler_source`` is every handler file."""
    (root / "app" / "static").mkdir(parents=True)
    (root / "app" / "actions").mkdir(parents=True)
    (root / "app" / "static" / "index.html").write_text(
        "<html><body><script>"
        "fetch('/v1/capabilities');" 'const u = "/v1/" + cap;'
        + extra_html + "</script></body></html>",
        encoding="utf-8",
    )
    for cap in caps:
        (root / "app" / "actions" / f"{cap}.py").write_text(handler_source, encoding="utf-8")
    if formulas:
        (root / "app" / "formulas.py").write_text("def evaluate(f, i):\n    return 0\n", encoding="utf-8")
    (root / "app" / "main.py").write_text(
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n\n"
        '@app.get("/v1/capabilities")\n'
        "def caps():\n"
        "    return {\"items\": %r}\n" % list(caps),
        encoding="utf-8",
    )
    return GateContext(workspace=root, role=BuildRole.WRITER, timeout_s=120)


def _speaks_of_formulas(result) -> bool:
    text = json.dumps(
        {"detail": result.detail, "findings": [str(f) for f in result.findings], "payload": result.payload},
        default=str,
    )
    return "formula" in text.lower()


@pytest.mark.parametrize("caps", [("alpha", "beta"), ("intake", "dispatch", "settle")])
def test_a_formula_layer_no_handler_imports_passes_and_is_not_mentioned(tmp_path, caps):
    result = gate_ui_end_to_end(_tree(tmp_path, caps))
    assert result.ok, result
    assert result.reason == ""
    assert result.payload["answered"] == ["/v1/capabilities"], result.payload
    assert not _speaks_of_formulas(result), result.payload


@pytest.mark.parametrize(
    "handler_source",
    ["from app import formulas\n", "import app.formulas as formulas\n"],
)
def test_a_handler_that_imports_the_formula_layer_passes_the_same_way(tmp_path, handler_source):
    result = gate_ui_end_to_end(_tree(tmp_path, ("alpha", "beta"), handler_source=handler_source))
    assert result.ok, result
    assert not _speaks_of_formulas(result), result.payload


@pytest.mark.parametrize("caps", [("alpha", "beta"), ("intake", "dispatch")])
def test_a_product_without_a_formula_layer_passes_the_same_way(tmp_path, caps):
    result = gate_ui_end_to_end(_tree(tmp_path, caps, formulas=False))
    assert result.ok, result
    assert not _speaks_of_formulas(result), result.payload


@pytest.mark.parametrize("dead", ["/v1/alpha/nothing/here", "/v1/beta/x/y/z"])
def test_a_route_the_ui_calls_that_answers_404_still_fails(tmp_path, dead):
    result = gate_ui_end_to_end(_tree(tmp_path, ("alpha", "beta"), extra_html="fetch('%s');" % dead))
    assert not result.ok
    assert result.reason == "ui_not_wired_end_to_end"
    assert str(result.findings[0]) == "the UI calls %s and the platform answers 404" % dead
    assert [s["route"] for s in result.payload["structured"]] == [dead]
    assert not _speaks_of_formulas(result), result.payload


@pytest.mark.parametrize(
    "specs",
    [
        {"book_slot": {"entity": "booking", "fields": []}},
        {"open_case": {"entity": "case", "fields": []}, "close_case": {"entity": "case", "fields": []}},
    ],
)
def test_the_stamped_ui_suite_asserts_nothing_about_formulas(specs):
    source = render_ui_tests(specs)
    assert "def test_every_route_the_ui_calls_answers" in source
    assert "formula" not in source.lower()
    compile(source, "test_ui_operator_flow.py", "exec")


@pytest.mark.parametrize("source", [ui_e2e.UI_E2E_PROBE, ui_e2e._render_probe()])
def test_the_gate_probe_carries_no_formula_rule(source):
    assert "formula" not in source.lower()
    compile(source, "ui_probe.py", "exec")

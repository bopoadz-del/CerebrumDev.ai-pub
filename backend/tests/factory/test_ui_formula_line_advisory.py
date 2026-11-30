"""``gate_ui_end_to_end``: a formula layer no handler file imports is reported
as an advisory, never a fatal finding.

Whether a product uses its formula layer is a judgment about the product, not
something a syntax test of one file layout observes: a live build that ran
every derived field through ``formulas.evaluate`` from its route layer was
refused twice because the import sat in the route file, not in a handler. The
gate states the line as an advisory, the stamped UI suite no longer fails on
it, and every fatal finding of the gate is untouched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.build.authority import BuildRole
from app.factory.build.gates import GateContext
from app.factory.build.ui_e2e import gate_ui_end_to_end, render_ui_tests

FORMULA_LINE = (
    "app/formulas.py ships and no capability the UI drives uses it: "
    "the formula layer is not reachable from the product"
)


def _tree(root: Path, caps, *, formulas=True, handler_source="", extra_html="", discover=True):
    """A product tree whose console discovers ``caps`` and whose main app
    answers the discovery route; ``handler_source`` is every handler file."""
    (root / "app" / "static").mkdir(parents=True)
    (root / "app" / "actions").mkdir(parents=True)
    (root / "app" / "static" / "index.html").write_text(
        "<html><body><script>"
        + ("fetch('/v1/capabilities');" 'const u = "/v1/" + cap;' if discover else "")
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


@pytest.mark.parametrize("caps", [("alpha", "beta"), ("intake", "dispatch", "settle")])
def test_gate_ui_end_to_end_passes_with_the_formula_line_as_advisory(tmp_path, caps):
    result = gate_ui_end_to_end(_tree(tmp_path, caps))
    assert result.ok, result
    assert result.reason == ""
    assert FORMULA_LINE in result.payload["advisory"], result.payload
    assert "%d capability(ies)" % len(caps) in result.detail


@pytest.mark.parametrize(
    "handler_source",
    ["from app import formulas\n", "import app.formulas as formulas\n"],
)
def test_gate_ui_end_to_end_states_no_formula_line_when_a_handler_imports_it(tmp_path, handler_source):
    result = gate_ui_end_to_end(_tree(tmp_path, ("alpha", "beta"), handler_source=handler_source))
    assert result.ok, result
    assert FORMULA_LINE not in result.payload["advisory"]
    assert FORMULA_LINE not in [str(f) for f in result.findings]


@pytest.mark.parametrize("caps", [("alpha", "beta"), ("intake", "dispatch")])
def test_gate_ui_end_to_end_states_no_formula_line_without_a_formula_layer(tmp_path, caps):
    result = gate_ui_end_to_end(_tree(tmp_path, caps, formulas=False))
    assert result.ok, result
    assert FORMULA_LINE not in result.payload["advisory"]


@pytest.mark.parametrize("dead", ["/v1/alpha/nothing/here", "/v1/beta/x/y/z"])
def test_gate_ui_end_to_end_still_fails_a_route_the_ui_calls_that_answers_404(tmp_path, dead):
    ctx = _tree(tmp_path, ("alpha", "beta"), extra_html="fetch('%s');" % dead)
    result = gate_ui_end_to_end(ctx)
    assert not result.ok
    assert result.reason == "ui_not_wired_end_to_end"
    assert str(result.findings[0]) == "the UI calls %s and the platform answers 404" % dead
    assert FORMULA_LINE in result.payload["advisory"]
    assert [s["route"] for s in result.payload["structured"]] == [dead]


@pytest.mark.parametrize(
    "specs",
    [
        {"book_slot": {"entity": "booking", "fields": []}},
        {"open_case": {"entity": "case", "fields": []}, "close_case": {"entity": "case", "fields": []}},
    ],
)
def test_render_ui_tests_does_not_fail_on_the_advisory_formula_line(specs):
    source = render_ui_tests(specs)
    assert "def test_every_route_the_ui_calls_answers" in source
    assert "def test_the_formulas_are_reachable_from_the_ui" not in source
    assert "the formula layer is not reachable" not in source
    compile(source, "test_ui_operator_flow.py", "exec")


@pytest.mark.parametrize("caps", [(), ("alpha", "beta")])
def test_gate_ui_end_to_end_states_no_formula_line_when_the_ui_drives_no_capability(tmp_path, caps):
    result = gate_ui_end_to_end(_tree(tmp_path, caps, discover=False))
    assert result.ok is (not caps), result
    assert FORMULA_LINE not in (result.payload.get("advisory") or [])
    assert FORMULA_LINE not in [str(f) for f in result.findings]

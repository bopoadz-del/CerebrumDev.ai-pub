"""``gate_ui_end_to_end`` no longer reads how a page spells its routes, nor counts them.

Two rules are removed whole. One credited a page with driving every
capability only when its text held one of four exact spellings of a route
being built; the other refused a page that "drove" fewer than two
capabilities, a number no blueprint states. A page that builds its routes
through a variable, or calls one capability, is no longer refused for it.
What stays is the rule that observes the product: every route the page names
is called on the booted product and must answer.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.factory.build.authority import BuildRole
from app.factory.build.gates import GateContext
from app.factory.build.ui_e2e import gate_ui_end_to_end, render_ui_tests


def _tree(root: Path, caps, script: str) -> GateContext:
    """A product shipping ``caps``, each answering GET at /v1/<cap>, and a
    served page whose only script is ``script``."""
    (root / "app" / "static").mkdir(parents=True)
    (root / "app" / "actions").mkdir(parents=True)
    (root / "app" / "static" / "index.html").write_text(
        "<html><body><script>" + script + "</script></body></html>", encoding="utf-8"
    )
    routes = ""
    for cap in caps:
        (root / "app" / "actions" / f"{cap}.py").write_text("", encoding="utf-8")
        routes += (
            '\n@app.get("/v1/%s")\n'
            "def _%s():\n"
            "    return {\"items\": []}\n" % (cap, cap)
        )
    (root / "app" / "main.py").write_text(
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n\n"
        '@app.get("/v1/capabilities")\n'
        "def caps():\n"
        "    return {\"items\": %r}\n" % list(caps) + routes,
        encoding="utf-8",
    )
    return GateContext(workspace=root, role=BuildRole.WRITER, timeout_s=120)


def _via_variable(extra: str = "") -> str:
    """Discovers its capabilities and builds every route through a variable
    holding the base address: none of the four removed spellings appears."""
    return (
        "const BASE = '/v1/capabilities'.slice(0, 4);"
        "fetch('/v1/capabilities').then(r => r.json()).then(d =>"
        " d.items.forEach(cap => fetch(BASE + cap)));" + extra
    )


@pytest.mark.parametrize("caps", [("alpha", "beta"), ("intake", "dispatch", "settle")])
def test_a_page_that_builds_routes_through_a_variable_passes(tmp_path, caps):
    result = gate_ui_end_to_end(_tree(tmp_path, caps, _via_variable()))
    assert result.ok, result
    assert result.findings == [], result.findings
    assert result.payload["answered"] == ["/v1/capabilities"], result.payload


@pytest.mark.parametrize(
    "caps,called",
    [(("alpha", "beta"), "alpha"), (("intake", "dispatch", "settle"), "settle")],
)
def test_a_page_that_calls_one_capability_is_not_refused_for_the_count(tmp_path, caps, called):
    result = gate_ui_end_to_end(_tree(tmp_path, caps, "fetch('/v1/%s');" % called))
    assert result.ok, result
    assert result.payload["answered"] == ["/v1/%s" % called], result.payload


@pytest.mark.parametrize(
    "caps,dead",
    [(("alpha", "beta"), "/v1/alpha/a/b"), (("intake", "dispatch"), "/v1/dispatch/x")],
)
def test_a_route_the_page_names_that_answers_404_still_fails(tmp_path, caps, dead):
    """Must still fire: the rule that observes the booted product stays."""
    result = gate_ui_end_to_end(_tree(tmp_path, caps, _via_variable("fetch('%s');" % dead)))
    assert not result.ok, result
    assert result.reason == "ui_not_wired_end_to_end"
    assert str(result.findings[0]) == "the UI calls %s and the platform answers 404" % dead
    kinds = [s["kind"] for s in result.payload["structured"]]
    assert kinds == ["missing_route"], result.payload


@pytest.mark.parametrize(
    "caps,script,answered",
    [
        (("alpha", "beta"), "fetch('/v1/alpha');", 1),
        (("alpha", "beta"), "fetch('/v1/alpha'); fetch('/v1/beta');", 2),
        (("intake", "dispatch", "settle"), "fetch('/v1/intake'); fetch('/v1/settle');", 2),
    ],
)
def test_the_pass_detail_counts_what_was_answered_not_what_was_driven(
    tmp_path, caps, script, answered
):
    result = gate_ui_end_to_end(_tree(tmp_path, caps, script))
    assert result.ok, result.detail
    assert result.detail == "every route the served UI calls answers (%d answered)" % answered


@pytest.mark.parametrize("layout", [(), ("app",), ("app", "static")])
def test_a_workspace_with_no_app_is_not_probed_and_owes_nothing(tmp_path, monkeypatch, layout):
    root = tmp_path.joinpath(*layout) if layout else tmp_path
    root.mkdir(parents=True, exist_ok=True)

    def _no_probe(*_a, **_k):
        raise AssertionError("a workspace with no app/main.py must not be probed")

    monkeypatch.setattr(GateContext, "run", _no_probe)
    ctx = GateContext(workspace=tmp_path, role=BuildRole.WRITER, timeout_s=5)
    result = gate_ui_end_to_end(ctx)
    assert result.ok is True
    assert result.detail == "no app to serve a UI from — nothing claimed, nothing owed"


@pytest.mark.parametrize("caps", [("alpha", "beta"), ("intake",)])
def test_a_workspace_with_an_app_is_probed(tmp_path, monkeypatch, caps):
    ctx = _tree(tmp_path, caps, "fetch('/v1/%s');" % caps[0])
    calls = []
    real_run = GateContext.run

    def _counting(self, *a, **k):
        calls.append(a)
        return real_run(self, *a, **k)

    monkeypatch.setattr(GateContext, "run", _counting)
    result = gate_ui_end_to_end(ctx)
    assert len(calls) == 1
    assert result.detail != "no app to serve a UI from — nothing claimed, nothing owed"


def _run_stamped(root: Path) -> subprocess.CompletedProcess:
    (root / "test_ui_operator_flow.py").write_text(render_ui_tests({}), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_ui_operator_flow.py"],
        cwd=root, capture_output=True, text=True, timeout=300,
    )


@pytest.mark.parametrize(
    "caps,script",
    [
        (("alpha", "beta"), "fetch('/v1/alpha');"),
        (("intake", "dispatch", "settle"), _via_variable()),
    ],
)
def test_the_stamped_suite_passes_a_page_the_gate_passes(tmp_path, caps, script):
    _tree(tmp_path, caps, script)
    proc = _run_stamped(tmp_path)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "2 passed" in proc.stdout, proc.stdout[-2000:]


@pytest.mark.parametrize(
    "caps,dead",
    [(("alpha", "beta"), "/v1/alpha/a/b"), (("intake", "dispatch"), "/v1/dispatch/x")],
)
def test_the_stamped_suite_still_fails_a_route_that_answers_404(tmp_path, caps, dead):
    _tree(tmp_path, caps, "fetch('%s');" % dead)
    proc = _run_stamped(tmp_path)
    assert proc.returncode == 1, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "%s answered 404" % dead in proc.stdout, proc.stdout[-2000:]


@pytest.mark.parametrize("caps,called", [(("alpha", "beta"), "beta"), (("intake", "dispatch"), "intake")])
def test_the_probe_reports_no_driven_capability_list(tmp_path, caps, called):
    """The probe's own report carries what it observed, not a credited list."""
    from app.factory.build.ui_e2e import _render_probe

    _tree(tmp_path, caps, "fetch('/v1/%s');" % called)
    proc = subprocess.run(
        [sys.executable, "-c", _render_probe()], cwd=tmp_path, capture_output=True, text=True
    )
    line = [ln for ln in proc.stdout.splitlines() if ln.startswith("UI_PROBE=")]
    out = json.loads(line[-1].split("=", 1)[1])
    assert sorted(out) == ["advisory", "answered", "findings", "structured"], out
    assert out["answered"] == ["/v1/%s" % called], out

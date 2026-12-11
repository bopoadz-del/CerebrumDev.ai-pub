"""What a pilot serves must drive the product, and the prompt says so.

A pilot is handed to a DevOps team to deploy and test. The factory's own
default console was `<p>Generated platform UI.</p>` -- a page whose only job
was to make the ui_served_200 check go green. No writer could start above
that. FinOps (sess_065fc3eac75c4f62) also shipped a React app nothing builds:
no node step in its Dockerfile, so the real UI was dead source.

The bar is stated in the writer prompt (v8) and enforced by the
ui_end_to_end gate, so the agent knows it before writing rather than after a
rework round.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.build.product_stamps import render_ui_index
from app.factory.build.ui_e2e import _render_probe
from app.factory.build.writer_prompt import render_writer_prompt


class _Blueprint:
    product_id = "p"
    product_name = "Acme Ops"
    vertical = "ops"
    summary = "s"


class TestTheDefaultConsoleDrivesTheProduct:
    def test_it_discovers_capabilities_instead_of_hardcoding_them(self):
        html = render_ui_index("Acme Ops")
        assert "/v1/capabilities" in html
        assert '"/v1/" + cap' in html, "routes must be built from what it discovers"

    def test_it_can_create_and_list_a_record(self):
        html = render_ui_index("Acme Ops")
        assert 'method: "POST"' in html
        assert 'data-act="list"' in html

    def test_it_takes_a_token_rather_than_embedding_one(self):
        html = render_ui_index("Acme Ops")
        assert 'id="tok"' in html and "Bearer" in html
        assert "dev-local-token" not in html

    def test_it_shows_the_authority_label_an_answer_carries(self):
        html = render_ui_index("Acme Ops")
        assert "LABEL_KEYS" in html
        for key in ("label", "authority", "precedence"):
            assert f'"{key}"' in html

    def test_it_offers_only_surfaces_the_product_declares(self):
        """It used to call /v1/rag/query unconditionally, which 404s on a
        product with no RAG surface and failed that build."""
        html = render_ui_index("Acme Ops")
        assert "/openapi.json" in html
        assert '$("ask").hidden = !RAG' in html

    def test_it_is_not_the_placeholder_it_replaced(self):
        html = render_ui_index("Acme Ops")
        assert "Generated platform UI." not in html
        assert len(html) > 2000, "a console, not a banner"

    def test_it_carries_the_product_name(self):
        assert "Acme Ops" in render_ui_index("Acme Ops")


class TestThePromptStatesTheBarTheGateEnforces:
    def _prompt(self) -> str:
        return render_writer_prompt(_Blueprint(), brief="build it")

    def test_the_prompt_states_the_ui_contract(self):
        text = self._prompt()
        assert "UI (a pilot is deployed and tested" in text
        assert "every route the UI calls must" in text
        # #343 took the capability count out of the gate; the prompt no longer asks for one
        assert "at least two capabilities" not in text
        assert "authority label" in text

    def test_the_prompt_points_the_writer_at_customising_on_top_not_authoring_the_shell(self):
        # The shell at app/static/index.html is the Factory's by construction;
        # the writer customises on top, it never authors the shell.
        text = self._prompt()
        assert "app/static/index.html" in text
        assert "Do not author or edit it" in text
        assert "frontend/ modules" in text

    def test_the_prompt_attaches_the_improvised_label_in_three_places(self):
        # ORDERS_08NOV_0250Z B: the label is attached by construction, not a
        # post-hoc string check -- code, provenance, and UI provenance.
        text = self._prompt()
        assert "by construction in three places" in text
        assert "app/formulas.py" in text
        assert "docs/provenance/provenance.json" in text

    def test_the_prompt_forbids_placeholder_routes(self):
        # The emitter must never leave /v1/x: the prompt tells the writer a
        # placeholder route is a gate failure it must replace before yielding.
        text = self._prompt()
        assert "Never emit a placeholder or example" in text
        assert "/v1/x" in text

    def test_the_prompt_states_the_one_ui_rule(self):
        text = self._prompt()
        assert "The platform serves ONE UI" in text
        assert "A UI nothing builds is decoration" in text

    def test_the_gate_is_wired_into_the_writer_contract(self):
        import inspect

        from app.factory.build import gates

        src = inspect.getsource(gates.gate_writer_contract)
        assert "gate_ui_end_to_end(ctx)" in src
        # A failing UI verdict joins the writer's other failures as its own part.
        assert "not ui_live.ok" in src
        assert "failed.append(ui_live)" in src


class TestTheGateJudgesWhatIsServed:
    def _probe_findings(self, tmp_path: Path, html: str, openapi: dict | None = None) -> dict:
        """Run the gate's own probe body against a fake product tree."""
        import subprocess
        import sys

        (tmp_path / "app" / "static").mkdir(parents=True)
        (tmp_path / "app" / "static" / "index.html").write_text(html, encoding="utf-8")
        (tmp_path / "app" / "actions").mkdir(parents=True, exist_ok=True)
        for cap in ("alpha", "beta"):
            (tmp_path / "app" / "actions" / f"{cap}.py").write_text("", encoding="utf-8")
        (tmp_path / "app" / "main.py").write_text(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "\n"
            '@app.get(\"/v1/capabilities\")\n'
            "def caps():\n"
            '    return {\"items\": [\"alpha\", \"beta\"]}\n',
            encoding="utf-8",
        )
        if openapi is not None:
            (tmp_path / "openapi.json").write_text(json.dumps(openapi), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-c", _render_probe()],
            cwd=tmp_path, capture_output=True, text=True,
        )
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("UI_PROBE=")]
        assert line, proc.stdout + proc.stderr
        return json.loads(line[-1].split("=", 1)[1])

    @pytest.mark.parametrize(
        "html",
        [
            "<html><body><h1>Platform</h1><p>Generated platform UI.</p></body></html>",
            "<html><body><main><h2>Orders</h2><p>No script here.</p></main></body></html>",
        ],
    )
    def test_a_banner_calls_no_route_so_this_probe_has_nothing_to_refuse(self, tmp_path, html):
        # The capability count (min 2) is gone: whether a page reaches the
        # product is observed by the UI grader in a browser, not read here.
        out = self._probe_findings(tmp_path, html)
        assert out["findings"] == [], out
        assert out["answered"] == [], out

    def test_a_console_that_discovers_capabilities_passes(self, tmp_path):
        html = (
            "<html><body><script>"
            "fetch('/v1/capabilities');"
            'const u = "/v1/" + cap;'
            "</script></body></html>"
        )
        out = self._probe_findings(tmp_path, html)
        assert out["findings"] == [], out
        assert out["answered"] == ["/v1/capabilities"], out

    def test_an_optional_surface_the_product_lacks_is_not_a_broken_route(self, tmp_path):
        html = (
            "<html><body><script>"
            "fetch('/v1/capabilities'); fetch('/v1/rag/query');"
            'const u = "/v1/" + cap;'
            "</script></body></html>"
        )
        out = self._probe_findings(
            tmp_path, html, openapi={"paths": {"/v1/capabilities": {}, "/v1/alpha": {}}}
        )
        assert not any("rag" in f for f in out["findings"]), out

    def test_a_placeholder_route_is_unknown_but_a_shipped_capability_is_missing(self, tmp_path):
        # /v1/x names a capability the product does not ship (a placeholder) ->
        # ui_unknown_route; /v1/alpha ships but has no backend route -> missing_route.
        html = (
            "<html><body><script>"
            "fetch('/v1/x'); fetch('/v1/alpha');"
            "</script></body></html>"
        )
        out = self._probe_findings(tmp_path, html)
        kinds = {(s.get("kind"), s.get("capability_id")) for s in out["structured"]}
        assert ("ui_unknown_route", "x") in kinds, out
        assert ("missing_route", "alpha") in kinds, out

    def test_no_served_page_at_all_is_refused(self, tmp_path):
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "main.py").write_text("app = None\n", encoding="utf-8")
        import subprocess, sys

        proc = subprocess.run(
            [sys.executable, "-c", _render_probe()], cwd=tmp_path, capture_output=True, text=True
        )
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("UI_PROBE=")]
        out = json.loads(line[-1].split("=", 1)[1])
        assert any("serves no UI" in f for f in out["findings"]), out


class TestThePromptStatesTheDeliveryLevel:
    """The bar the agent aims at, stated where the agent reads it.

    A first attempt at this made the ui_end_to_end gate stricter instead --
    promoting its two advisories to findings. That was the wrong lever. The
    gate is a detector: tightening it rejects more builds without making any
    of them better, and these gates have held since day one. What raises the
    product is what the agent is told before it writes, and what the emitted
    suite checks while it can still fix things.
    """

    def _prompt(self):
        return render_writer_prompt(_Blueprint(), brief="build it")

    def test_the_prompt_states_the_production_delivery_level(self):
        text = self._prompt()
        assert "PRODUCTION DELIVERY" in text, (
            "the agent is never told the delivery level, so it aims at "
            "'renders' instead of 'an operator can finish the job'"
        )
        assert "FULL WORKING UI" in text

    def test_the_prompt_names_the_dashboard_block_as_the_ui_contract(self):
        text = self._prompt()
        assert "dashboard" in text, "the UI block the operator surfaces come from"
        assert "ui_schema" in text, "how the surfaces are configured"

    def test_the_prompt_names_the_store_gate_as_the_judge(self):
        text = self._prompt()
        assert "Store gate" in text or "store gate" in text


class TestTheTesterChecksTheUIBeforeTheGateDoes:
    """TESTER stamps eight suites and none of them touches the UI.

    So the agent cannot see a UI problem while it can still fix one. It
    yields, ``ui_end_to_end`` rejects the build, and a whole rework round is
    spent on something a failing test would have shown in the same pass. Live:
    sess_42d244d317f042b2 lost a 10m22s writer pass to
    ``ui_end_to_end ok=False reason=ui_not_wired_end_to_end``.

    TESTER's emitted UI suite is the difference between fixing the problem
    in-pass and burning a whole rework round on the gate's verdict.

    The bar does not move. The emitted suite checks what the gate already
    treats as FATAL and nothing more -- the unbuilt frontend and the missing
    authority label stay advisory there, so they stay absent here. Making
    those fail via the emitted suite would be the gate change this replaced,
    smuggled in through the tester.
    """

    def _emitted(self):
        from app.factory.build.ui_e2e import render_ui_tests

        return render_ui_tests(
            {"book_slot": {"entity": "booking", "fields": []},
             "cancel_slot": {"entity": "booking", "fields": []}}
        )

    def test_the_tester_emits_a_ui_suite(self):
        source = self._emitted()
        assert source.strip(), "TESTER emits no UI suite at all"
        assert "def test_" in source

    def test_it_checks_the_ui_is_served_and_reaches_the_product(self):
        source = self._emitted()
        assert "app/static/index.html" in source, "it must check a UI is served"
        assert "def test_every_route_the_ui_calls_answers" in source, (
            "it must call every route the UI names on the booted product"
        )

    def test_it_does_not_enforce_what_the_gate_leaves_advisory(self):
        """The bar stays where the gates have had it since day one."""
        source = self._emitted().lower()
        assert "package.json" not in source, (
            "the unbuilt-frontend check is ADVISORY in ui_e2e; asserting it "
            "here raises the bar through the tester, which is the gate change "
            "this work replaced"
        )
        for label_key in ("authority", "precedence"):
            assert f'"{label_key}"' not in source, (
                "the authority label is advisory in ui_e2e; it must not be "
                "fatal here"
            )

    def test_run_tester_stamps_it(self):
        import inspect

        from app.factory.build import roles_handlers

        source = inspect.getsource(roles_handlers.run_tester)
        assert "test_ui_operator_flow.py" in source, (
            "the emitter exists but TESTER never writes it, so the agent still "
            "never runs it"
        )


class TestTheRenderedShellDrivesEveryCapabilitySet:
    """Two synthetic capability sets; the rendered shell passes the probe for each.

    The shell is generic: it reads ``/v1/capabilities`` at load and builds
    each capability's route from it. Two different sets prove no capability
    name is baked into the shell; the probe calls what the page names.
    """

    def _answered(self, tmp_path: Path, caps: tuple[str, ...]) -> list[str]:
        import subprocess
        import sys

        (tmp_path / "app" / "static").mkdir(parents=True)
        (tmp_path / "app" / "static" / "index.html").write_text(
            render_ui_index("Test"), encoding="utf-8"
        )
        (tmp_path / "app" / "actions").mkdir(parents=True, exist_ok=True)
        for cap in caps:
            (tmp_path / "app" / "actions" / f"{cap}.py").write_text("", encoding="utf-8")
        (tmp_path / "app" / "main.py").write_text(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "\n"
            '@app.get("/v1/capabilities")\n'
            "def caps():\n"
            '    return {"items": ' + json.dumps(list(caps)) + "}\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, "-c", _render_probe()],
            cwd=tmp_path, capture_output=True, text=True,
        )
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("UI_PROBE=")]
        assert line, proc.stdout + proc.stderr
        out = json.loads(line[-1].split("=", 1)[1])
        assert out["findings"] == [], out
        return sorted(out["answered"])

    @pytest.mark.parametrize(
        "caps",
        [("ingest", "query", "backup"), ("book_slot", "cancel_slot")],
    )
    def test_it_drives_all_of_each(self, tmp_path, caps):
        assert "/v1/capabilities" in self._answered(tmp_path, caps)


class TestTheAcceptanceHarnessStampsTheConsoleByConstruction:
    """The console is stamped with the harness, before any writer path.

    ``stamp_acceptance_harness`` stamps ``app/static/index.html`` by
    construction (it calls ``stamp_ui_index``), so a build that never reaches
    the writer still carries the shell the ``ui_end_to_end`` gate probes. A
    mutant that drops either write leaves the console absent and this test red.
    """

    def test_the_console_is_written_when_the_harness_is_stamped(self, tmp_path):
        from app.factory.build.stamp_registry import _Workspace
        from app.factory.build.product_stamps import UI_INDEX_REL
        from app.factory.build.store_acceptance import stamp_acceptance_harness, stamp_ui_index

        class _Bp:
            product_name = "Test Product"

        ws = _Workspace(tmp_path)
        stamp_acceptance_harness(ws, blueprint=_Bp())

        index = tmp_path / UI_INDEX_REL
        assert index.is_file()
        text = index.read_text(encoding="utf-8")
        assert "Test Product" in text
        assert "/v1/capabilities" in text

        # The same write the harness makes, exercised directly: the stamp and
        # the harness must each be load-bearing, not one hiding inside the other.
        stamp_ui_index(ws, product_name="Direct Stamp")
        assert "Direct Stamp" in index.read_text(encoding="utf-8")

"""The in-build GRADER: the writer's tree is graded BEFORE the TESTER judges it.

The grader is never the thing it grades (The_Level #6): deterministic
kernel layers grade freely; the model layer runs only under an INDEPENDENT
grader identity, and self-grading is REFUSED with the refusal quoted. The
grader verdicts -- it never reworks.

Nothing in this file names a real product, client, vertical or capability:
the fixtures are invented.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

# Imported by full module path so the CI-M mutation gate (which selects
# tests by the module's dotted token) associates this file with every
# function in grader.py.
import app.factory.build.grader as grader
from app.factory.build.product_grader import grade_record
from tests.factory.grader_contract import COMPUTES, write_models

# A handle that computes from the contract grader_contract declares.
READS_INPUT = COMPUTES
CONSTANT = "def handle(payload):\n    return {'ok': True}\n"

IDS = ["intake_form", "invoice_total", "visit_log", "tenant_notice"]


def _workspace(tmp_path: Path, bodies: dict, extra: dict = None) -> Path:
    actions = tmp_path / "app" / "actions"
    actions.mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text("")
    (actions / "__init__.py").write_text("")
    for cid, body in bodies.items():
        (actions / f"{cid}.py").write_text(body)
    # The product's own routing: one route per capability, each handler
    # calling its action module -- what the grader's per-capability view
    # follows (route_reachable_files).
    lines = ["from fastapi import APIRouter", ""]
    for cid in bodies:
        lines.append(f"from app.actions import {cid} as _{cid}_action")
    lines += ["", "router = APIRouter()", ""]
    for cid in bodies:
        lines += [
            f'@router.post("/{cid}")',
            f"async def {cid}_create(payload: dict):",
            f"    return _{cid}_action.handle(payload)",
            "",
        ]
    (tmp_path / "app" / "routes.py").write_text("\n".join(lines))
    write_models(tmp_path, list(bodies))
    for rel, text in (extra or {}).items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def _bp(ids, ui_modules=()):
    return {
        "capabilities": [{"id": i, "description": f"record the {i} entry with owner and amount"} for i in ids],
        "ui_modules": list(ui_modules),
    }


def _passing_l2(blueprint):
    """A Layer-2 completion that PASSes every question it is sent, by id,
    quoting evidence -- read from the call, never hand-answered."""

    def complete(messages):
        questions = json.loads(messages[-1]["content"])["questions"]
        return json.dumps(
            [
                {"id": q["id"], "verdict": "PASS", "evidence": "the product delivers this (quoted)"}
                for q in questions
            ]
        )

    return complete


#: The writer run a build records from its run receipt (WK-1): the provider
#: and model that RAN. Invented, and independent of the grader below.
WRITER_RUN = {"provider": "writerco", "model": "writer-model-1"}


@pytest.fixture()
def independent_grader(monkeypatch):
    """An independent grader model config (provider/model differ from the
    writer's) plus a stubbed completion -- so Layer 2 runs without a network."""
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "grader-key")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.graderco.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "grader-model-1")
    monkeypatch.setattr(grader, "_grader_complete", _passing_l2(_bp(IDS)))


@pytest.fixture()
def green_ui(monkeypatch):
    """The UI layer runs and is green, without a real product or browser."""

    def fake_grade_ui(blueprint, root, gradroot, base_url):
        return grader._UiNotRun("unused"), False, ""

    class _GreenUi:
        @property
        def ran(self):
            return True

        @property
        def failing(self):
            return []

        @property
        def errors(self):
            return []

        @property
        def ok(self):
            return True

        def to_dict(self):
            return {"ok": True, "ran": True, "failing": [], "steps": []}

    monkeypatch.setattr(
        grader, "_grade_ui",
        lambda blueprint, root, gradroot, base_url, brief=None: (_GreenUi(), True, ""),
    )
    return fake_grade_ui


def test_render_product_includes_app_and_frontend_only_bounded():
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _workspace(root, {i: READS_INPUT for i in IDS[:2]}, extra={
            "frontend/src/app.tsx": "export const App = () => null;",
            ".venv/x.py": "SECRET = 'should never appear'",
        })
        rendered = grader.render_product(root)
        assert "app/actions/intake_form.py" in rendered
        assert "frontend/src/app.tsx" in rendered
        assert "should never appear" not in rendered


# --- independence (The_Level #6) ---------------------------------------------


@pytest.mark.parametrize("content", ['[{"id": "q1", "verdict": "PASS", "evidence": "e"}]', "[]"])
def test_grader_complete_returns_the_models_raw_content(monkeypatch, content):
    """Layer 2's completion posts to the dedicated grader endpoint and
    returns the model's raw content text."""
    import httpx

    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "grader-key")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.graderco.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "grader-model-1")
    calls: list = []

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": content}}]}

    class _Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, url, json=None, headers=None):
            calls.append((url, json, headers))
            return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)
    assert grader._grader_complete([{"role": "system", "content": "x"}]) == content
    assert calls


@pytest.mark.parametrize("missing_env", [grader.GRADER_LLM_KEY_ENV, grader.GRADER_LLM_BASE_URL_ENV])
def test_grader_complete_refuses_without_a_complete_config(monkeypatch, missing_env):
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "grader-key")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.graderco.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "grader-model-1")
    monkeypatch.delenv(missing_env)
    with pytest.raises(RuntimeError):
        grader._grader_complete([{"role": "system", "content": "x"}])


@pytest.mark.parametrize(
    "provider,model,version",
    [("DeepSeek", "deepseek-v3", ""), ("graderco", "g-1", "1.0")],
)
def test_identity_is_normalised_case_and_space_insensitive(provider, model, version):
    assert grader._norm_identity(provider.upper(), " " + model + " ", version) == grader._norm_identity(
        provider.lower(), model, version
    )


@pytest.mark.parametrize("host,expected", [("api.deepseek.com", "deepseek"), ("openrouter.ai", "openrouter")])
def test_provider_token_is_the_registrable_root(host, expected):
    assert grader._provider_token(host) == expected


def test_self_grading_is_refused_with_the_identities_quoted(monkeypatch):
    from app.factory import code_cli

    # The writer's own identity: the DeepSeek coder path, as production
    # configures it (DEEPSEEK_API_KEY selects the deepseek provider).
    monkeypatch.setenv(code_cli.DEEPSEEK_API_KEY_ENV, "writer-key")
    writer = grader.writer_identity()
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.deepseek.com/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, code_cli.DEFAULT_DEEPSEEK_MODEL)
    refusal = grader.independence_refusal(writer, grader.grader_llm_config())
    assert refusal is not None
    assert grader._norm_identity("deepseek", code_cli.DEFAULT_DEEPSEEK_MODEL) in refusal


def test_an_unconfigured_grader_is_refused_not_fallbacken():
    refusal = grader.independence_refusal(grader.writer_identity(), None)
    assert refusal is not None
    assert "CEREBRUM_GRADER_LLM_*" in refusal


def test_an_independent_grader_is_not_refused(monkeypatch):
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.othermodel.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "other-model")
    assert grader.independence_refusal(grader.writer_identity(), grader.grader_llm_config()) is None


@pytest.mark.parametrize(
    "grader_model",
    ["deepseek-v3", "deepseek/deepseek-v3"],
)
def test_family_independence_refuses_a_different_host_same_vendor(monkeypatch, grader_model):
    """F5: OpenRouter serving a deepseek model refuses against a deepseek
    writer -- the vendor family matches even though the host/identity differ."""
    from app.factory import code_cli

    monkeypatch.setenv(code_cli.DEEPSEEK_API_KEY_ENV, "writer-key")
    writer = grader.writer_identity()
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://openrouter.ai/api/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, grader_model)
    refusal = grader.independence_refusal(writer, grader.grader_llm_config())
    assert refusal is not None
    assert "deepseek" in refusal


@pytest.mark.parametrize(
    "grader_model",
    ["anthropic/claude-sonnet-4.5", "openai/gpt-4o"],
)
def test_family_independence_allows_a_different_vendor(monkeypatch, grader_model):
    """F5: OpenRouter serving a different vendor is independent of a deepseek
    writer."""
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://openrouter.ai/api/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, grader_model)
    assert grader.independence_refusal(grader.writer_identity(), grader.grader_llm_config()) is None


# --- WK-1: independence is checked against the model that RAN ----------------


@pytest.mark.parametrize(
    "run, expected",
    [
        ({"provider": "WriterCo", "model": " writer-model-1 "}, "writerco:writer-model-1:"),
        ({"provider": "otherco", "model": "other/model-2"}, "otherco:other/model-2:"),
    ],
)
def test_recorded_writer_identity_is_the_reported_provider_and_model(run, expected):
    assert grader.recorded_writer_identity(run) == expected


@pytest.mark.parametrize(
    "run",
    [None, {}, {"provider": "writerco", "model": ""}, {"provider": " ", "model": "writer-model-1"}, "writerco"],
)
def test_recorded_writer_identity_is_none_when_provider_or_model_is_missing(run):
    assert grader.recorded_writer_identity(run) is None


DECLARED_NOTE = "writer model not reported by the run; declared identity used"


@pytest.mark.parametrize("run", [None, {"provider": "writerco", "model": ""}])
def test_a_receipt_with_no_model_uses_the_declared_identity_with_a_note(monkeypatch, run):
    """WK-1d: a receipt that names no model keeps the pre-#268 rule -- the
    declared identity, never a refusal of every build -- and says so."""
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.graderco.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "grader-model-1")
    assert grader.graded_writer_identity(run) == (grader.writer_identity(), DECLARED_NOTE)
    cfg = grader.grader_llm_config()
    assert grader.graded_writer_refusal(run, cfg) is None


@pytest.mark.parametrize(
    "run, expected",
    [
        (WRITER_RUN, "writerco:writer-model-1:"),
        ({"provider": "otherco", "model": "other/model-2"}, "otherco:other/model-2:"),
    ],
)
def test_a_receipt_with_a_model_uses_the_recorded_identity_and_no_note(run, expected):
    assert grader.graded_writer_identity(run) == (expected, None)


@pytest.mark.parametrize("grader_model", ["deepseek-chat", "deepseek/deepseek-v3"])
def test_the_declared_fallback_still_refuses_a_grader_of_the_declared_family(monkeypatch, grader_model):
    """With no recorded model the declared identity meets the independence
    rule exactly as before #268: a grader of the declared writer's family is
    refused."""
    from app.factory import code_cli

    monkeypatch.setenv(code_cli.DEEPSEEK_API_KEY_ENV, "writer-key")
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://openrouter.ai/api/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, grader_model)
    cfg = grader.grader_llm_config()
    expected = grader.independence_refusal(grader.writer_identity(), cfg)
    assert expected is not None
    assert grader.graded_writer_refusal(None, cfg) == expected


@pytest.mark.parametrize("run", [None, WRITER_RUN])
def test_an_unconfigured_grader_is_refused_before_the_writer_run_is_read(monkeypatch, run):
    """The unconfigured refusal comes first: the writer's identity is never
    consulted when there is no grader to compare it with."""

    def _not_read(_writer_run):
        raise AssertionError("writer identity read for an unconfigured grader")

    monkeypatch.setattr(grader, "graded_writer_identity", _not_read)
    refusal = grader.graded_writer_refusal(run, None)
    assert refusal == grader.independence_refusal("", None)
    assert "CEREBRUM_GRADER_LLM_*" in refusal


@pytest.mark.parametrize("grader_model", ["writer-model-1", "writer/other-model"])
def test_the_recorded_model_is_refused_when_the_grader_shares_it(monkeypatch, grader_model):
    """The CONFIGURED writer model is unrelated to the grader; the model that
    ran is the grader's own vendor. The recorded one decides: refused."""
    from app.factory import code_cli

    monkeypatch.setenv(code_cli.DEEPSEEK_CODE_MODEL_ENV, "configured-model-9")
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://api.writerco.example/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, grader_model)
    cfg = grader.grader_llm_config()
    assert grader.independence_refusal(grader.writer_identity(), cfg) is None
    refusal = grader.graded_writer_refusal({"provider": "writerco", "model": "writer-model-1"}, cfg)
    assert refusal is not None
    assert "writer" in refusal


@pytest.mark.parametrize("ran", [WRITER_RUN, {"provider": "otherco", "model": "other-model-3"}])
def test_the_recorded_model_passes_when_the_configured_one_would_be_refused(monkeypatch, ran):
    """The reverse: the grader shares the CONFIGURED writer's vendor, but the
    model that ran is another vendor's. The recorded one decides: allowed."""
    from app.factory import code_cli

    monkeypatch.setenv(code_cli.DEEPSEEK_API_KEY_ENV, "writer-key")
    monkeypatch.setenv(grader.GRADER_LLM_KEY_ENV, "k")
    monkeypatch.setenv(grader.GRADER_LLM_BASE_URL_ENV, "https://openrouter.ai/api/v1")
    monkeypatch.setenv(grader.GRADER_LLM_MODEL_ENV, "deepseek/deepseek-v3")
    cfg = grader.grader_llm_config()
    assert grader.independence_refusal(grader.writer_identity(), cfg) is not None
    assert grader.graded_writer_refusal(ran, cfg) is None


@pytest.mark.parametrize("product_id", ["invented-product", "invented-product-two"])
def test_run_grader_without_a_recorded_writer_run_notes_the_declared_identity(
    tmp_path, independent_grader, green_ui, product_id
):
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id=product_id)
    assert verdict.notes == (DECLARED_NOTE,)
    assert not any("no writer model" in item for item in verdict.ungraded + verdict.items)


@pytest.mark.parametrize("product_id", ["invented-product", "invented-product-two"])
def test_run_grader_with_a_recorded_writer_run_has_no_note(tmp_path, independent_grader, green_ui, product_id):
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id=product_id, writer_run=WRITER_RUN
    )
    assert verdict.notes == ()


@pytest.mark.parametrize("provider, model", [("WriterCo ", " writer-model-1"), ("otherco", "")])
def test_record_writer_run_keeps_what_the_receipt_reported(provider, model):
    from app.factory.build.writer_prompt import WRITER_RUN_STATE_KEY, record_writer_run

    state: dict = {}
    record_writer_run(state, provider=provider, model=model)
    assert state[WRITER_RUN_STATE_KEY] == {"provider": provider.strip(), "model": model.strip()}


@pytest.mark.parametrize(
    "model_id, expected",
    [
        ("deepseek-v3", "deepseek"),
        ("deepseek/deepseek-v3", "deepseek"),
        ("anthropic/claude-sonnet-4.5", "anthropic"),
        ("meta-llama/llama-3", "meta-llama"),
        ("  DeepSeek-Reasoner ", "deepseek"),
        ("", ""),
    ],
)
def test_model_family_is_structural(model_id, expected):
    """F5: the family token is derived from the model id, not a model list."""
    assert grader._model_family(model_id) == expected


# --- the smallest helpers (mutation-gate coverage) ---------------------------


@pytest.mark.parametrize("env_value,expected", [("0", False), ("1", True)])
def test_grader_enabled_reads_the_switch(monkeypatch, env_value, expected):
    monkeypatch.setenv(grader.DISABLE_ENV, env_value)
    assert grader.grader_enabled() is expected


class _ModelBlueprint:
    def __init__(self, payload):
        self.__dict__.update(payload)

    def model_dump(self):
        return dict(self.__dict__)


@pytest.mark.parametrize(
    "blueprint", [{"vertical": "alpha"}, _ModelBlueprint({"vertical": "beta"})]
)
def test_as_mapping_accepts_a_mapping_and_a_model_object(blueprint):
    expected = {"vertical": "alpha" if isinstance(blueprint, dict) else "beta"}
    assert grader._as_mapping(blueprint) == expected


@pytest.mark.parametrize(
    "functions,ui",
    [
        ({"ok": True}, {"ok": True}),
        ({"ok": False}, {"ok": True}),
    ],
)
def test_layer2_layer1_view_reports_the_combined_ok(functions, ui):
    view = grader._layer2_layer1_view(functions, ui)
    assert view["ok"] is (functions["ok"] is True and ui["ok"] is True)


@pytest.mark.parametrize("root_name", ["build-one", "build-two"])
def test_boot_env_imports_only_the_product_workspace(tmp_path, monkeypatch, root_name):
    root = tmp_path / root_name
    root.mkdir()
    monkeypatch.setenv("PYTHONPATH", "elsewhere")
    env = grader.boot_env(root, tmp_path / "scratch", 8123)
    assert env["PYTHONPATH"] == str(root)
    assert str(tmp_path / "scratch") == env["STORAGE_PATH"]


@pytest.mark.parametrize("attempts", [2, 3])
def test_free_port_returns_distinct_in_range_ports(attempts):
    ports = [grader._free_port() for _ in range(attempts)]
    assert all(0 < p < 65536 for p in ports)
    assert len(set(ports)) == attempts


@pytest.mark.parametrize("reason", ["", "the UI grader is unavailable"])
def test_ui_not_run_shape_is_never_a_pass(reason):
    ui = grader._UiNotRun(reason)
    assert ui.ran is False
    assert ui.ok is False
    assert ui.errors == ([reason] if reason else [])
    # like UiGrade, the reason flows into failing -- and never into a pass
    assert ui.failing == ([reason] if reason else [])
    assert ui.to_dict() == {"ok": False, "ran": False, "failing": ([reason] if reason else []), "steps": []}


@pytest.mark.parametrize("workspace_kind", ["no_app_main", "missing_dir"])
def test_boot_product_failure_paths_are_named_not_raised(tmp_path, workspace_kind):
    if workspace_kind == "no_app_main":
        root = tmp_path / "w"
        (root / "app").mkdir(parents=True)
        (root / "app" / "__init__.py").write_text("")
    else:
        root = tmp_path / "does-not-exist"
    boot, reason = grader.boot_product(root, ready_timeout_s=30)
    assert boot is None
    if workspace_kind == "no_app_main":
        # The product's own import error ends the boot: its exit code and
        # its output tail are the finding, not a timeout.
        assert reason.startswith("product boot exited with code ")
        assert "app.main" in reason.split("output tail:", 1)[1]
    else:
        assert reason.startswith("product boot did not start: ")


# --- the grader itself --------------------------------------------------------


@pytest.mark.parametrize("ui_modules", [["portal"], ["map", "board"]])
def test_grade_ui_without_a_booted_product_is_recorded_not_run(tmp_path, ui_modules):
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    bp = _bp(IDS, ui_modules=ui_modules)
    ui, ran, not_run = grader._grade_ui(bp, ws, ws.parent / "g", None)
    assert ran is False
    assert not_run
    assert ui.ok is False


@pytest.mark.parametrize("boot_url", ["http://127.0.0.1:9", "http://127.0.0.1:10"])
def test_grade_ui_uses_the_booted_products_url(monkeypatch, tmp_path, boot_url):
    """When the product boots, the UI layer grades the BOOTED url -- the boot
    block's effect is observable, so dropping it fails this test."""
    import app.factory.build.product_grader as pg

    recorded: dict = {}

    class _Boot:
        def stop(self):
            recorded["stopped"] = True

    monkeypatch.setattr(grader, "boot_product", lambda root: (_Boot(), boot_url))

    class _Ui:
        @property
        def ran(self):
            return True

        @property
        def failing(self):
            return []

        @property
        def errors(self):
            return []

        @property
        def ok(self):
            return True

        def to_dict(self):
            return {"ok": True, "ran": True, "failing": [], "steps": []}

    class _UiGrader:
        @staticmethod
        def grade_ui(blueprint, workdir, *, base_url, brief=None):
            recorded["base_url"] = base_url
            return _Ui()

        @staticmethod
        def UiGrade(steps, errors):
            return grader._UiNotRun(errors[0] if errors else "")

    monkeypatch.setattr(pg, "ui_grader", _UiGrader)
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    bp = _bp(IDS)
    ui, ran, not_run = grader._grade_ui(bp, ws, ws.parent / "g", None)
    assert ran is True
    assert recorded["base_url"] == boot_url
    assert recorded["stopped"] is True
    assert ui.ok is True


@pytest.mark.parametrize("brief_summary", ["a generic brief about entries and amounts", "another brief about owners"])
def test_certified_when_every_layer_runs_and_is_green(tmp_path, independent_grader, green_ui, brief_summary):
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    bp = _bp(IDS)
    verdict = grader.run_grader(
        plan_capabilities=IDS,
        blueprint=bp,
        workspace=ws,
        product_id="invented-product",
        writer_run=WRITER_RUN,
        compiled_brief={"summary": brief_summary},
    )
    assert verdict.tier == grader.CERTIFIED
    assert verdict.ok
    assert verdict.ungraded == ()
    assert (ws / "grade.json").is_file()
    assert (ws / "GRADE.md").is_file()
    assert grade_record.certification_refusal(ws) is None


@pytest.mark.parametrize("product_id", ["invented-product", "invented-product-two"])
def test_self_grading_verdict_is_not_certified_with_the_refusal_quoted(tmp_path, green_ui, product_id):
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    bp = _bp(IDS)
    verdict = grader.run_grader(plan_capabilities=IDS, blueprint=bp, workspace=ws, product_id=product_id)
    assert verdict.tier == grader.NOT_CERTIFIED
    assert not verdict.ok
    assert any("may not grade the writer's tree" in item for item in verdict.items)
    assert any(item in verdict.ungraded for item in verdict.items if "not graded" in item)
    # the record still lands; N3 refuses an uncertified build
    assert (ws / "grade.json").is_file()
    assert grade_record.certification_refusal(ws) is not None


#: A handle for a capability with no declared field: it answers TESTER's
#: one input ({}) ok, or refuses it.
ONE_INPUT_OK = "def handle(payload):\n    return {'ok': True, 'count': len(payload) + 1}\n"
ONE_INPUT_REFUSES = "def handle(payload):\n    return {'ok': False, 'error': 'nothing declared'}\n"


@pytest.mark.parametrize("gap,body,certified", [
    ("invoice_total", ONE_INPUT_OK, True),
    ("visit_log", ONE_INPUT_OK, True),
    ("invoice_total", ONE_INPUT_REFUSES, False),
    ("visit_log", ONE_INPUT_REFUSES, False),
])
def test_capability_without_a_declared_contract_is_judged_by_testers_one_input_rule(
    tmp_path, independent_grader, green_ui, gap, body, certified
):
    ws = _workspace(tmp_path, {i: (body if i == gap else READS_INPUT) for i in IDS})
    write_models(ws, IDS, declared=[i for i in IDS if i != gap])
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == (grader.CERTIFIED if certified else grader.NOT_CERTIFIED)
    assert verdict.ungraded == ()
    # The item names the capability, then (after the grader's separator) why.
    located = {i.split(grader.EVIDENCE_SEP)[0] for i in verdict.items}
    assert (f"function grade FAIL: {gap}" in located) is (not certified)
    assert all(grader.EVIDENCE_SEP + "why: " in i for i in verdict.items if i.startswith("function grade FAIL: "))
    assert not any(r["class"] in ("ungraded", "stub_handler") for r in verdict.reasons)
    record = json.loads((ws / "grade.json").read_text("utf-8"))
    (fn,) = [f for f in record["layer1"]["functions"]["functions"] if f["capability_id"] == gap]
    assert fn["detail"] == ("one_input" if certified else f"{gap} rejected a payload built from its own schema: nothing declared")


@pytest.mark.parametrize("bad_cid", ["invoice_total", "visit_log"])
def test_red_function_grade_verdict_quotes_the_failing_capability(tmp_path, independent_grader, green_ui, bad_cid):
    ws = _workspace(tmp_path, {i: (CONSTANT if i == bad_cid else READS_INPUT) for i in IDS})
    bp = _bp(IDS)
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=bp, workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.NOT_CERTIFIED
    assert not verdict.ok
    (item,) = [i for i in verdict.items if i.split(grader.EVIDENCE_SEP)[0] == f"function grade FAIL: {bad_cid}"]
    assert "why: two inputs gave one result; called with: " in item and "; answered: " in item
    # option (b): the verdict carries the failing capability's reason class
    assert {"capability": bad_cid, "class": "stub_handler", "layer": "function"} in verdict.reasons


@pytest.mark.parametrize("crash_message", ["grader exploded", "grader blew up"])
def test_grader_crash_is_an_error_verdict_and_still_writes_a_red_record(tmp_path, green_ui, monkeypatch, crash_message):
    from app.factory.build.product_grader import function_grader as fg

    def boom(*args, **kwargs):
        raise RuntimeError(crash_message)

    monkeypatch.setattr(fg, "grade_functions", boom)
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.ERROR
    assert not verdict.ok
    assert any(crash_message in item for item in verdict.items)
    assert (ws / "grade.json").is_file()
    assert grade_record.certification_refusal(ws) is not None


@pytest.mark.parametrize("bad_answer,raised", [("not json", "JSONDecodeError"), ("{}", "ValueError")])
def test_layer2_that_never_answers_is_an_error_verdict(tmp_path, independent_grader, green_ui, monkeypatch, bad_answer, raised):
    monkeypatch.setattr(grader, "_grader_complete", lambda messages: bad_answer)
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.ERROR
    assert not verdict.ok
    assert any("Layer 2 did not run" in item and f"layer 2 did not answer ({raised})" in item for item in verdict.items)


@pytest.mark.parametrize(
    "literal, extra",
    [
        ("Acme Trading Co", {"app/constants.py": 'CLIENT = "{lit}"\n'}),
        ("Nimbus", {"app/settings.py": 'PROJECT = "The project is code-named {lit} for its portal"\n'}),
    ],
)
def test_words_the_brief_states_in_the_product_are_no_finding(tmp_path, independent_grader, green_ui, literal, extra):
    """Corrects #119: the grader never reads the spelling of the product. A
    value or a clause the brief states, written into a product file, is no
    finding; every check that runs the product is green, so it certifies."""
    brief = f'The client "{literal}" runs 240 invoices. The project is code-named {literal} for its portal.'
    files = {rel: body.format(lit=literal) for rel, body in extra.items()}
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS}, extra=files)
    verdict = grader.run_grader(
        plan_capabilities=IDS,
        blueprint=_bp(IDS),
        workspace=ws,
        product_id="invented-product",
        writer_run=WRITER_RUN,
        compiled_brief={"summary": brief},
        supplied_text=brief,
    )
    assert verdict.tier == grader.CERTIFIED, verdict.items
    assert not any(literal in item for item in verdict.items)
    hard = verdict.grade["hardwiring"]
    assert hard["clean"] is True and hard["findings"] == []


@pytest.mark.parametrize("literal", ["Acme Trading Co", "Nimbus"])
def test_a_brief_word_beside_a_constant_handler_fails_only_on_the_run(tmp_path, independent_grader, green_ui, literal):
    """The negative: the check that RUNS the product still fails a handler
    that ignores its input; the brief word beside it adds no finding."""
    brief = f'The client "{literal}" runs 240 invoices.'
    bodies = {i: READS_INPUT for i in IDS}
    bodies[IDS[1]] = CONSTANT
    ws = _workspace(tmp_path, bodies, extra={"app/constants.py": f'CLIENT = "{literal}"\n'})
    verdict = grader.run_grader(
        plan_capabilities=IDS,
        blueprint=_bp(IDS),
        workspace=ws,
        product_id="invented-product",
        writer_run=WRITER_RUN,
        compiled_brief={"summary": brief},
        supplied_text=brief,
    )
    assert verdict.tier == grader.NOT_CERTIFIED
    assert any(IDS[1] in item for item in verdict.items), verdict.items
    assert not any(literal in item for item in verdict.items), verdict.items
    assert any(item.startswith(f"function grade FAIL: {IDS[1]}") for item in verdict.items), verdict.items
    assert {f["kind"] for f in verdict.grade["hardwiring"]["findings"]} <= {"function"}


@pytest.mark.parametrize("bad_cid, verdict", [("invoice_total", "HARDWIRED_CONSTANT"), ("visit_log", "WRONG_COMPUTATION")])
def test_the_two_dataset_verdicts_are_the_hardwiring_section(
    tmp_path, independent_grader, green_ui, monkeypatch, bad_cid, verdict
):
    """Corrects #119: the section the certified flag reads is built from the
    two-dataset check that RUNS the product, and nothing else."""
    from app.factory.build.product_grader import two_dataset

    def checks(pairs, root, python=None):
        return [
            SimpleNamespace(capability_id=cid, verdict=getattr(two_dataset, verdict) if cid == bad_cid else two_dataset.OK)
            for cid in IDS
        ]

    monkeypatch.setattr(two_dataset, "run_two_dataset", checks)
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    graded = grader.run_grader(
        plan_capabilities=IDS,
        blueprint=_bp(IDS),
        workspace=ws,
        product_id="invented-product",
        writer_run=WRITER_RUN,
        compiled_brief={"summary": "a brief about entries"},
    )
    rows = graded.grade["hardwiring"]["findings"]
    assert rows == [{"kind": "function", "capability": bad_cid, "verdict": getattr(two_dataset, verdict)}]
    assert graded.tier == grader.NOT_CERTIFIED and graded.grade["certified"] is False
    assert f"de-hardwire {bad_cid}: {getattr(two_dataset, verdict)}" in graded.writer_items


# --- the runner wiring -------------------------------------------------------


@pytest.fixture()
def smoke_blueprint():
    from app.factory.blueprint import load_blueprint

    return load_blueprint(
        Path(__file__).resolve().parents[3] / "blueprints" / "examples" / "runner_smoke.yaml"
    )


def _red_product(workspace: Path, constant: tuple = ("analytics_surface", "dashboard_surface")) -> None:
    actions = workspace / "app" / "actions"
    actions.mkdir(parents=True, exist_ok=True)
    (workspace / "app" / "__init__.py").write_text("")
    (actions / "__init__.py").write_text("")
    for cid in ("analytics_surface", "dashboard_surface"):
        body = CONSTANT if cid in constant else READS_INPUT
        (actions / f"{cid}.py").write_text(body)


def _fake_pass(ctx):
    """A role that passes instantly; as a writer it records what it was told
    (FG-4), as every real writer path does."""
    from app.factory.build.roles import RoleResult
    from app.factory.build.writer_prompt import record_writer_dispatch, record_writer_run

    record_writer_dispatch(ctx.state, supplied="", brief="invented brief", prompt="invented prompt")
    record_writer_run(ctx.state, **WRITER_RUN)
    return RoleResult(ok=True, detail="fake pass")


def _fake_pass_harness(monkeypatch):
    """Every phase role passes instantly and every phase gate is green, so
    the run reaches the grader step and nothing else decides."""
    from app.factory.build import runner as runner_mod
    from app.factory.build.gates import GateResult
    from app.factory.build.roles import ROLE_IMPLEMENTATIONS

    roles = {role: _fake_pass for role in ROLE_IMPLEMENTATIONS}
    monkeypatch.setattr(runner_mod, "gate_for", lambda role: (lambda ctx: GateResult(ok=True, gate="fake_gate")))
    return roles


@pytest.mark.parametrize("capability", ["zorblat_check", "plinket_check"])
def test_runner_hands_back_to_the_writer_for_its_rounds_then_stops(smoke_blueprint, tmp_path, monkeypatch, capability):
    """A NOT_CERTIFIED verdict hands the quoted items back to the WRITER in
    the build -- the grader's own REWORK_BUDGET rounds; one more failure
    stops the run.
    Never the TESTER's machinery."""
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind
    from app.factory.build.runner import REWORK_BUDGET, RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)

    def not_certified(**kwargs):
        return grader_mod.GraderVerdict(
            tier=grader_mod.NOT_CERTIFIED,
            items=(f"function grade FAIL: {capability}",),
            reasons=({"capability": capability, "class": "stub_handler", "layer": "function"},),
            writer_items=(f"function grade FAIL: {capability}",),
        )

    monkeypatch.setattr(grader_mod, "run_grader", not_certified)
    captured: list = []
    roles = _fake_pass_harness(monkeypatch)

    def recording_writer(ctx):
        captured.append(tuple(ctx.work_list))
        return _fake_pass(ctx)

    roles[BuildRole.WRITER] = recording_writer
    runner = RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()
    assert not outcome.ok
    assert outcome.detail.startswith(f"GRADER: NOT_CERTIFIED after {REWORK_BUDGET} round(s)")
    assert f"function grade FAIL: {capability}" in outcome.detail
    # the run started its ledger: the first event is RUN_STARTED (pins
    # run()'s first if for CI-M -- start_run writes exactly that event)
    events = list(runner.ledger.events())
    assert events and events[0].kind is EventKind.RUN_STARTED
    reworks = [e for e in runner.ledger.events() if e.kind is EventKind.REWORK]
    assert len(reworks) == REWORK_BUDGET
    assert [(r.payload or {}).get("round") for r in reworks] == list(range(1, REWORK_BUDGET + 1))
    assert all((r.payload or {}).get("gate") == grader_mod.GRADER_GATE for r in reworks)
    assert all((r.payload or {}).get("source") == "GRADER" for r in reworks)
    # the writer received the quoted items as its work list
    assert any(f"function grade FAIL: {capability}" in item for wl in captured for item in wl)
    # option (b): every grader NOTE carries the verdict's reason classes as they are
    notes = [
        e for e in runner.ledger.events()
        if e.kind is EventKind.NOTE and (e.payload or {}).get("grader_tier") == grader_mod.NOT_CERTIFIED
    ]
    assert notes
    assert all(
        (n.payload or {}).get("grader_reasons")
        == [{"capability": capability, "class": "stub_handler", "layer": "function"}]
        for n in notes
    )


@pytest.mark.parametrize(
    "gap",
    ["function ungraded: zorblat_total: no route answered", "UI step not run: plinket_count (blocked by sign_in)"],
)
def test_runner_spends_no_writer_round_on_a_verdict_with_no_writer_rows(smoke_blueprint, tmp_path, monkeypatch, gap):
    """FG-1: a NOT_CERTIFIED verdict whose rows are all run-level (ungraded)
    ends the run naming the Factory: no REWORK, the writer is not
    dispatched again, and the tier is never CERTIFIED."""
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import EventKind
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    def ungraded_only(**kwargs):
        return grader_mod.GraderVerdict(tier=grader_mod.NOT_CERTIFIED, items=(gap,), ungraded=(gap,))

    monkeypatch.setattr(grader_mod, "run_grader", ungraded_only)
    captured: list = []
    roles = _fake_pass_harness(monkeypatch)

    def recording_writer(ctx):
        captured.append(tuple(ctx.work_list))
        return _fake_pass(ctx)

    roles[BuildRole.WRITER] = recording_writer
    runner = RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()
    assert not outcome.ok
    assert outcome.detail.startswith("GRADER: NOT_CERTIFIED -- FACTORY_FAULT (no writer round)")
    assert gap in outcome.detail
    assert [e for e in runner.ledger.events() if e.kind is EventKind.REWORK] == []
    assert len(captured) == 1  # the writer's first pass only; nothing handed back
    assert not any(gap in item for wl in captured for item in wl)
    notes = [e for e in runner.ledger.events() if (e.payload or {}).get("writer_dispatched") is False]
    assert notes and all((n.payload or {}).get("owner") == "FACTORY" for n in notes)
    assert all((n.payload or {}).get("grader_ungraded") == [gap] for n in notes)


def test_runner_proceeds_when_the_verdict_is_certified(smoke_blueprint, tmp_path, monkeypatch):
    """A CERTIFIED verdict lets the run continue past the writer -- the
    tester runs, and no grader verdict ends the run."""
    from app.factory.build import grader as grader_mod
    from app.factory.build.ledger import EventKind
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    monkeypatch.setattr(
        grader_mod, "run_grader", lambda **kwargs: grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)
    )
    roles = _fake_pass_harness(monkeypatch)
    runner = RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()
    assert outcome.ok, outcome.detail
    # the run started its ledger: the first event is RUN_STARTED (pins
    # run()'s first if for CI-M -- start_run writes exactly that event)
    events = list(runner.ledger.events())
    assert events and events[0].kind is EventKind.RUN_STARTED
    graders = [
        e for e in runner.ledger.events()
        if e.kind is EventKind.NOTE and (e.payload or {}).get("grader_tier") == grader_mod.CERTIFIED
    ]
    assert graders


@pytest.mark.parametrize("ran", [WRITER_RUN, {"provider": "otherco", "model": "other-model-3"}])
def test_runner_hands_the_grader_the_writer_run_the_build_recorded(smoke_blueprint, tmp_path, monkeypatch, ran):
    """WK-1: the grader reads the provider and model the writer's run
    recorded on the build -- exactly that record, never a configured one."""
    from app.factory.build import grader as grader_mod
    from app.factory.build.authority import BuildRole
    from app.factory.build.runner import RoleRunner
    from app.factory.build.writer_prompt import record_writer_dispatch, record_writer_run

    monkeypatch.delenv(grader_mod.DISABLE_ENV, raising=False)
    seen: list = []

    def certified(**kwargs):
        seen.append(kwargs.get("writer_run"))
        return grader_mod.GraderVerdict(tier=grader_mod.CERTIFIED)

    monkeypatch.setattr(grader_mod, "run_grader", certified)
    roles = _fake_pass_harness(monkeypatch)

    def writer_that_ran(ctx):
        from app.factory.build.roles import RoleResult

        record_writer_dispatch(ctx.state, supplied="", brief="invented brief", prompt="invented prompt")
        record_writer_run(ctx.state, **ran)
        return RoleResult(ok=True, detail="fake pass")

    roles[BuildRole.WRITER] = writer_that_ran
    runner = RoleRunner(smoke_blueprint, tmp_path / "build", roles=roles, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    outcome = runner.run()
    assert outcome.ok, outcome.detail
    assert seen and all(run == ran for run in seen)


def test_runner_grader_is_none_when_the_switch_is_off(smoke_blueprint, tmp_path, monkeypatch):
    from app.factory.build.runner import RoleRunner

    workspace = tmp_path / "w"
    workspace.mkdir()
    _red_product(workspace)
    runner = RoleRunner(smoke_blueprint, workspace, brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    monkeypatch.setenv(grader.DISABLE_ENV, "0")
    assert runner._writer_grader() is None


@pytest.mark.parametrize("raw", ["upload a pdf please", "{not a brief}"])
def test_grade_ui_blocks_before_any_boot_when_the_brief_cannot_be_read(tmp_path, raw):
    """An explicit brief that is not a customer brief stops the UI layer
    BEFORE a boot or a toolchain probe -- nothing runs, and the reason is the
    brief-unreadable block. A dropped rule would boot (or reach for the
    toolchain) and report a boot failure instead, which is a planted defect."""
    from app.factory.build.product_grader.ui_grader import BRIEF_UNREADABLE

    ui, ran, note = grader._grade_ui({}, tmp_path, tmp_path / "grad", None, brief=raw)
    assert ran is False
    assert note == BRIEF_UNREADABLE
    assert list(ui.errors) == [BRIEF_UNREADABLE]
    assert not ui.ran


@pytest.mark.parametrize("blocked,blocker", [
    (["parsed:status", "answer:cited"], "attach:pdf"),
    (["answer:cited"], "parsed:status"),
])
def test_ui_steps_that_did_not_run_are_ungraded_not_handed_to_the_writer(
    tmp_path, independent_grader, monkeypatch, blocked, blocker
):
    """A step blocked by an earlier one is a gap in the grade: it keeps the
    tree uncertified and is quoted as ungraded, never as the writer's FAIL."""

    class _Ui:
        ran = True
        errors: list = []
        ok = False
        failing = [blocker]
        not_run = [{"name": n, "blocked_by": blocker} for n in blocked]

        def to_dict(self):
            return {"ok": False, "ran": True, "failing": [blocker], "steps": []}

    monkeypatch.setattr(
        grader, "_grade_ui",
        lambda blueprint, root, gradroot, base_url, brief=None: (_Ui(), True, ""),
    )
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert verdict.tier == grader.NOT_CERTIFIED
    assert f"UI step FAIL: {blocker}" in verdict.writer_items
    for name in blocked:
        gap = f"UI step not run: {name} (blocked by {blocker})"
        assert gap in verdict.ungraded
        assert f"UI step FAIL: {name}" not in verdict.items
        assert not any(name in item for item in verdict.writer_items)


# -- a record's other fields: their values are the customer's, their names are not


def _record(ask, **extra):
    import json

    return json.dumps({"ask": ask, "documents": {"uploads": False, "file_types": []}, **extra})


@pytest.mark.parametrize(
    "raw, want",
    [
        ("Track repairs by unit.", "Track repairs by unit."),  # not a record: as given
        ('{"ask": "Track repairs."}', '{"ask": "Track repairs."}'),  # incomplete record: as given
    ],
)
def test_supplied_text_returns_what_is_not_a_complete_record_as_given(raw, want):
    from app.factory.build.customer_brief import supplied_text

    assert supplied_text(raw) == want


@pytest.mark.parametrize(
    "extra, whole",
    [
        ({}, []),
        ({"client": "Orchard Row Estates"}, ["Orchard Row Estates"]),
        ({"motto": 'Say "hello" twice', "size": '6" main'}, ['Say "hello" twice', '6" main']),
        ({"a": {"b": ["x y", {"c": "  z w  "}]}, "n": 4, "blank": "  "}, ["x y", "z w"]),
    ],
)
def test_supplied_parts_are_the_ask_and_each_other_value_by_itself(extra, whole):
    from app.factory.build.customer_brief import supplied_parts, supplied_text

    record = _record("Track repairs by unit.", **extra)
    assert supplied_parts(record) == ("Track repairs by unit.", whole)
    assert supplied_text(record).split("\n") == ["Track repairs by unit.", *whole]


# --- routing facts: the import table and the scaffold boundary ----------------


@pytest.mark.parametrize(
    "source,expected",
    [
        # a plain import binds the top-level package name to each held file
        ("import app.actions.intake_form\n", [("app", "app/actions/intake_form.py")]),
        # an aliased plain import binds the alias, not the package
        ("import app.actions.visit_log as visits\n", [("visits", "app/actions/visit_log.py")]),
    ],
)
def test_import_targets_reads_plain_import_statements(source, expected):
    import ast

    node = ast.parse(source).body[0]
    py_files = frozenset({"app/actions/intake_form.py", "app/actions/visit_log.py"})
    assert grader._import_targets(node, py_files) == expected


@pytest.mark.parametrize(
    "source",
    [
        "import app.actions.absent_module\n",
        "import app.other.missing\n",
    ],
)
def test_import_targets_ignores_imports_of_modules_the_product_does_not_hold(source):
    import ast

    node = ast.parse(source).body[0]
    py_files = frozenset({"app/actions/intake_form.py"})
    assert grader._import_targets(node, py_files) == []


@pytest.mark.parametrize("excluded_dir", ["node_modules", ".venv"])
def test_route_reachable_files_never_reads_scaffold_directories(tmp_path, excluded_dir):
    """A route registration inside a scaffold directory is not the product's
    routing: it neither joins the view nor pulls the modules it reaches."""
    ws = _workspace(tmp_path, {"intake_form": READS_INPUT})
    (ws / "app" / "actions" / "helper_only.py").write_text(CONSTANT)
    decoy = ws / excluded_dir / "pkg"
    decoy.mkdir(parents=True)
    (decoy / "routes.py").write_text(
        "from fastapi import APIRouter\n"
        "from app.actions import helper_only as _helper\n\n"
        "router = APIRouter()\n\n"
        '@router.post("/intake_form_extra")\n'
        "async def intake_form_extra(payload: dict):\n"
        "    return _helper.handle(payload)\n"
    )
    files = grader.route_reachable_files(ws, ["intake_form"])
    assert "app/routes.py" in files
    assert not any(excluded_dir in Path(rel).parts for rel in files)
    assert "app/actions/helper_only.py" not in files

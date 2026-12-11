"""The Blind Rule as access control: the QA brief is stored where no root
the Writer's confinement may be granted can reach it (common order 3a.1)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import app.factory.build.agent_confine as agent_confine
import app.factory.build.coder_session as coder_session
import app.factory.build.codewhale_worker as codewhale_worker
import app.factory.build.grader as grader
import app.factory.build.qa.brief as qa
import app.factory.build.roles_handlers as roles_handlers
import app.factory.build.runner as runner
from app.factory.build.ledger import EventKind


def _brief(ids):
    return {
        "schema": qa.SCHEMA,
        "level": "prototype",
        "testing_list": [{"id": i, "capability_id": "cap_a", "kind": "http"} for i in ids],
        "grading_list": [],
    }


@pytest.mark.parametrize("parts", [("builds", "ws1"), ("a", "b", "deep ws")])
def test_no_writer_root_reaches_the_stored_qa_brief(tmp_path, parts):
    ws = tmp_path.joinpath(*parts)
    ws.mkdir(parents=True)
    root = qa.qa_root(ws)
    path = qa.store(_brief(["p1", "p2"]), root)
    target = os.path.realpath(path)
    for granted in runner.agent_rw_roots_for(ws):
        g = os.path.realpath(granted)
        assert not (target == g or target.startswith(g + os.sep)), granted


@pytest.mark.parametrize("parts", [("builds", "ws1"), ("x", "product")])
def test_confinement_narrowing_never_grants_the_qa_root(tmp_path, parts):
    """What the spawn really grants: ``narrow_rw_roots`` over each role's cwd
    and extras. The QA root, a same-parent sibling, is never among them."""
    ws = tmp_path.joinpath(*parts)
    ws.mkdir(parents=True)
    root = qa.qa_root(ws)
    root.mkdir()
    for role in runner.BuildRole:
        cwd = runner.role_staging_dir(ws, role) or ws
        cwd.mkdir(parents=True, exist_ok=True)
        extras = coder_session.agent_rw_extras(
            type("W", (), {"workspace": cwd, "destination": ws})()
        )
        granted = agent_confine.narrow_rw_roots(cwd, extras)
        assert os.path.realpath(root) not in {os.path.realpath(g) for g in granted}


@pytest.mark.parametrize("grant", ["grader_root", "grader_parent", "inside_grader"])
def test_qa_root_refused_when_the_writer_could_reach_it(tmp_path, monkeypatch, grant):
    ws = tmp_path / "builds" / "ws1"
    ws.mkdir(parents=True)
    leaked = ws.parent / (ws.name + ".grader")
    if grant == "grader_parent":
        leaked = ws.parent
    if grant == "inside_grader":
        leaked = leaked / "scratch"
    real = runner.agent_rw_roots_for
    monkeypatch.setattr(
        runner, "agent_rw_roots_for", lambda w: (*real(w), Path(leaked))
    )
    with pytest.raises(qa.BlindRuleBreach) as exc:
        qa.qa_root(ws)
    assert str(leaked) in str(exc.value)


# -- item: a broken QA brief or a breach LEAVES _brief_defined_checks ---------


class _Ledger:
    def __init__(self):
        self.appended = []

    def append(self, kind, **kw):
        self.appended.append((kind, kw))


def _runner_self(ws):
    from types import SimpleNamespace

    return SimpleNamespace(
        state={}, workspace=ws, blueprint={}, plan=None, blocks_root=None, ledger=_Ledger()
    )


@pytest.mark.parametrize(
    "fault, expected",
    [
        ("unreadable", qa.QABriefError),
        ("wrong_schema", qa.QABriefError),
        ("reach_parent", qa.BlindRuleBreach),
        ("reach_root", qa.BlindRuleBreach),
    ],
)
def test_a_bad_qa_brief_escapes_brief_defined_checks_as_its_typed_error(
    tmp_path, monkeypatch, fault, expected
):
    import app.factory.build.brief_gates as brief_gates

    ws = tmp_path / "builds" / "ws1"
    ws.mkdir(parents=True)
    grader_root = ws.parent / (ws.name + ".grader")
    if fault.startswith("reach"):
        leaked = ws.parent if fault == "reach_parent" else grader_root
        real = runner.agent_rw_roots_for
        monkeypatch.setattr(runner, "agent_rw_roots_for", lambda w: (*real(w), leaked))
    else:
        grader_root.mkdir()
        text = "{not json" if fault == "unreadable" else json.dumps({"schema": "qa_brief.v0"})
        (grader_root / qa.BRIEF_FILE).write_text(text, encoding="utf-8")
    monkeypatch.setattr(brief_gates, "compiled_acceptance_checks", lambda *a, **k: ())
    fake = _runner_self(ws)
    with pytest.raises(expected) as exc:
        runner.RoleRunner._brief_defined_checks(fake)
    assert isinstance(exc.value, qa.BlindRuleBreach) is (expected is qa.BlindRuleBreach)
    assert fake.ledger.appended == [], "a bad QA brief is never written off as a NOTE"


@pytest.mark.parametrize("boom", [RuntimeError("compiler down"), KeyError("acceptance")])
def test_an_unrelated_failure_still_notes_and_returns_none(tmp_path, monkeypatch, boom):
    import app.factory.build.brief_gates as brief_gates

    ws = tmp_path / "builds" / "ws1"
    ws.mkdir(parents=True)

    def raise_it(*a, **k):
        raise boom

    monkeypatch.setattr(brief_gates, "compiled_acceptance_checks", raise_it)
    fake = _runner_self(ws)
    assert runner.RoleRunner._brief_defined_checks(fake) is None
    [(kind, kw)] = fake.ledger.appended
    assert kind is EventKind.NOTE
    assert kw["payload"]["brief_checks_unavailable"].startswith(type(boom).__name__ + ":")


@pytest.mark.parametrize("exc", [qa.QABriefError("bad schema"), qa.BlindRuleBreach("reached")])
def test_qa_brief_fault_aborts_the_phase_as_a_factory_fault(tmp_path, exc):
    from types import SimpleNamespace

    import app.factory.build.failure_owner as failure_owner

    finished = []
    fake = SimpleNamespace(
        ledger=_Ledger(),
        _finish=lambda outcome, detail, **kw: finished.append((outcome, detail, kw)) or "done",
    )
    role = runner.BuildRole.TESTER
    assert runner.RoleRunner._qa_brief_fault(fake, role, exc, 2) == "done"
    [(kind, kw)] = fake.ledger.appended
    assert kind is EventKind.PHASE_ABORTED and kw["role"] is role
    assert kw["payload"]["reason"] == type(exc).__name__
    assert kw["payload"]["owner"] == failure_owner.FACTORY
    assert str(exc) in kw["detail"]
    [(outcome, detail, fkw)] = finished
    assert outcome is runner.Outcome.FAILED_ROLE_ERROR
    assert type(exc).__name__ in detail and fkw == {"phase": role, "rework": 2}


# -- item: the reach check covers the scratch and the rx paths ----------------


@pytest.mark.parametrize("case", ["base_is_qa_root", "base_inside_qa_root", "qa_root_in_a_scratch"])
def test_qa_root_refused_when_the_spawn_scratch_could_reach_it(tmp_path, monkeypatch, case):
    parent = tmp_path / "builds"
    if case == "qa_root_in_a_scratch":
        parent = tmp_path / (codewhale_worker.WRITER_SCRATCH_PREFIX + "abc")
    ws = parent / "ws1"
    ws.mkdir(parents=True)
    grader_root = ws.parent / (ws.name + ".grader")
    base = {
        "base_is_qa_root": grader_root,
        "base_inside_qa_root": grader_root / "tmp",
        "qa_root_in_a_scratch": tmp_path,
    }[case]
    monkeypatch.setattr(codewhale_worker, "scratch_base", lambda root=None: base)
    with pytest.raises(qa.BlindRuleBreach):
        qa.qa_root(ws)


@pytest.mark.parametrize("given", [None, "explicit"])
def test_scratch_base_is_where_local_scratch_makes_the_pass_scratch(tmp_path, given):
    import tempfile

    root = str(tmp_path / "other-disk") if given else None
    if root:
        os.makedirs(root)
    expected = Path(root) if root else Path(tempfile.gettempdir())
    assert codewhale_worker.scratch_base(root) == expected
    made, _ = codewhale_worker.local_scratch(tmp_path, root, device_of=lambda p: hash(p))
    assert made is not None and made.parent == expected
    made_name = made.name
    codewhale_worker.drop_scratch(made)
    assert made_name.startswith(codewhale_worker.WRITER_SCRATCH_PREFIX)


@pytest.mark.parametrize("name", ["builds", "tmp-not-a-scratch"])
def test_a_qa_root_beside_the_scratch_base_is_not_a_breach(tmp_path, monkeypatch, name):
    ws = tmp_path / name / "ws1"
    ws.mkdir(parents=True)
    monkeypatch.setattr(codewhale_worker, "scratch_base", lambda root=None: tmp_path)
    assert qa.qa_root(ws) == ws.parent / "ws1.grader"


@pytest.mark.parametrize("layout", ["plain_dir", "venv_prefix"])
def test_qa_root_refused_when_the_spawn_rx_paths_could_reach_it(tmp_path, monkeypatch, layout):
    """The executable's own directory (and a virtualenv's prefix) is granted
    read-execute by ``system_rx_paths``: a QA root inside it is reachable."""
    if layout == "plain_dir":
        tools = tmp_path / "tools"
        exe = tools / "agentcli"
    else:
        tools = tmp_path / "venv"
        (tools / "bin").mkdir(parents=True)
        (tools / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        exe = tools / "bin" / "agentcli"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    ws = tools / "ws1"
    ws.mkdir(parents=True)
    monkeypatch.setattr(coder_session, "agent_cli_executable", lambda: str(exe))
    with pytest.raises(qa.BlindRuleBreach) as exc:
        qa.qa_root(ws)
    assert os.path.realpath(str(tools)) in str(exc.value)


@pytest.mark.parametrize("with_scratch", [False, True])
def test_confinement_grants_is_what_the_spawn_installs(tmp_path, monkeypatch, with_scratch):
    cwd = tmp_path / "builds" / "ws1"
    cwd.mkdir(parents=True)
    scratch = tmp_path / "scratch-root" / "s1"
    scratch.mkdir(parents=True)
    exe = tmp_path / "tools" / "agentcli"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(agent_confine, "require_landlock", lambda: 1)
    monkeypatch.setattr(
        agent_confine,
        "make_preexec",
        lambda rw, rx, handled=0: seen.update(rw=list(rw), rx=list(rx)),
    )
    kw = {"scratch": scratch} if with_scratch else {}
    agent_confine.confinement_popen_kwargs(cwd, str(exe), (), **kw)
    rw, rx = agent_confine.confinement_grants(cwd, str(exe), (), **kw)
    assert (seen["rw"], seen["rx"]) == (rw, rx)
    assert (os.path.realpath(scratch) in rw) is with_scratch
    assert os.path.realpath(exe.parent) in rx


@pytest.mark.parametrize("configured", ["no-such-agent-cli-xyz", "exe_file"])
def test_agent_cli_executable_is_the_spawn_program(tmp_path, monkeypatch, configured):
    import app.factory.coder as coder

    if configured == "exe_file":
        exe = tmp_path / "agentcli"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        exe.chmod(0o755)
        configured = str(exe)
    monkeypatch.setattr(coder, "code_cli_command", lambda *a, **k: configured)
    assert coder_session.agent_cli_executable() == (
        coder_session.resolve_code_cli() or configured
    )
    assert coder_session.agent_cli_executable() == configured


# -- item: qa_root is the grader's own root ------------------------------------


@pytest.mark.parametrize("parts", [("builds", "ws1"), ("a", "deep ws")])
def test_qa_root_is_the_grader_default_root(tmp_path, monkeypatch, parts):
    ws = tmp_path.joinpath(*parts)
    ws.mkdir(parents=True)
    assert qa.qa_root(ws) == grader.default_grader_root(ws) == ws.parent / (ws.name + ".grader")
    moved = ws.parent / ("vault-of-" + ws.name)
    monkeypatch.setattr(grader, "default_grader_root", lambda w: moved)
    assert qa.qa_root(ws) == moved


# -- item: the Writer's PROMPT is blind ----------------------------------------


def _writer_ctx(ws, work_list=()):
    from app.factory.build.authority import BuildRole
    from app.factory.build.roles import RoleContext
    from app.factory.build.workspace import RoleWorkspace

    return RoleContext(
        role=BuildRole.WRITER,
        workspace=RoleWorkspace(BuildRole.WRITER, ws),
        blueprint=type(
            "B", (), {"product_id": "p", "product_name": "n", "vertical": "v", "summary": "s"}
        )(),
        plan=None,
        work_list=tuple(work_list),
        state={},
    )


_BLIND_BRIEFS = [
    {
        "probes": ["probe_qx7_zenith", "probe_qx7_nadir"],
        "criteria": ["crit_qx7_ledgerline"],
        "question": "Does the qx7 tally survive a reload of the vellum page?",
        "path": "/qx7/vellum-tally",
    },
    {
        "probes": ["probe_wm3_obelisk"],
        "criteria": ["crit_wm3_quillcount", "crit_wm3_inkwell"],
        "question": "Is the wm3 inkwell total shown after the quill import?",
        "path": "/wm3/inkwell-total",
    },
]


@pytest.mark.parametrize("spec", _BLIND_BRIEFS, ids=["qx7", "wm3"])
@pytest.mark.parametrize("rework", [False, True], ids=["first_pass", "rework_pass"])
def test_the_writer_prompt_carries_nothing_of_the_qa_brief(tmp_path, monkeypatch, spec, rework):
    """The Writer's prompt, composed by the real builder the WRITER handler
    uses (``render_writer_prompt`` via ``_run_writer_via_codewhale_worker``),
    on a first pass and on a rework pass, names no probe id, criterion id,
    question or probe path of the stored QA brief; nor does the dispatch
    record the grader reads."""
    from app.factory.build.codewhale_worker import WorkerError
    from app.factory.build.roles_models import RoleError

    ws = tmp_path / "builds" / "build"
    ws.mkdir(parents=True)
    brief = {
        "schema": qa.SCHEMA,
        "level": "prototype",
        "testing_list": [
            {"id": p, "capability_id": "cap_a", "kind": "http", "path": spec["path"]}
            for p in spec["probes"]
        ],
        "grading_list": [
            {"id": c, "capability_id": "cap_a", "question": spec["question"]}
            for c in spec["criteria"]
        ],
    }
    stored = qa.store(brief, qa.qa_root(ws))
    secrets = [*spec["probes"], *spec["criteria"], spec["question"], spec["path"]]
    on_disk = stored.read_text(encoding="utf-8")
    assert all(s in on_disk for s in secrets)

    handed = "FAILED tests/test_models.py::test_round_trip - boom"
    prompts = []

    def capture(prompt, dest, **kwargs):
        prompts.append(prompt)
        raise WorkerError("worker_exec_failed: captured")

    monkeypatch.setattr("app.factory.build.codewhale_worker.run_worker_job", capture)
    ctx = _writer_ctx(ws, work_list=(handed,) if rework else ())
    with pytest.raises(RoleError):
        roles_handlers._run_writer_via_codewhale_worker(ctx)
    assert prompts, "the real prompt builder ran"
    prompt = prompts[0]
    assert (handed in prompt) is rework, "the rework findings section is rendered"
    recorded = json.dumps(ctx.state, default=str)
    for secret in secrets:
        assert secret not in prompt, secret
        assert secret not in recorded, secret


@pytest.mark.parametrize("exc", [qa.QABriefError("bad schema"), qa.BlindRuleBreach("reached")])
def test_store_gate_reopen_ends_a_bad_qa_brief_as_run_does(tmp_path, exc):
    """``reopen_after_store_gate`` reaches ``_brief_defined_checks`` through
    ``decide``: the typed error ends the run through the same
    ``_qa_brief_fault`` and the decision is a STOP."""
    from types import SimpleNamespace

    import app.factory.build.failure_owner as failure_owner

    def decide(*a, **k):
        raise exc

    fake = SimpleNamespace(ledger=_Ledger(), decide=decide, _rework_rounds_this_build=lambda: 1)
    fake._finish = lambda outcome, detail, **kw: runner.BuildOutcome(
        outcome=outcome, detail=detail, failed_phase=kw.get("phase")
    )
    fake._qa_brief_fault = lambda role, e, rw: runner.RoleRunner._qa_brief_fault(fake, role, e, rw)
    decision = runner.RoleRunner.reopen_after_store_gate(fake, SimpleNamespace(ok=False))
    assert decision.kind == runner.DECISION_STOP
    assert decision.outcome is runner.Outcome.FAILED_ROLE_ERROR
    assert type(exc).__name__ in decision.detail
    [(kind, kw)] = fake.ledger.appended
    assert kind is EventKind.PHASE_ABORTED and kw["role"] is runner.BuildRole.STORE_MANAGER
    assert kw["payload"]["owner"] == failure_owner.FACTORY


def _brief_dispatch_ctx(ws, work_list=()):
    from app.factory.blueprint import load_blueprint
    from app.factory.build.authority import BuildRole
    from app.factory.build.roles import RoleContext
    from app.factory.build.workspace import RoleWorkspace
    from app.factory.product_architect import plan_blueprint

    smoke = Path(__file__).resolve().parents[3] / "blueprints/examples/runner_smoke.yaml"
    bp = load_blueprint(smoke)
    return RoleContext(
        role=BuildRole.WRITER,
        workspace=RoleWorkspace(BuildRole.WRITER, ws),
        blueprint=bp,
        plan=plan_blueprint(bp),
        work_list=tuple(work_list),
        state={},
    )


@pytest.mark.parametrize("spec", _BLIND_BRIEFS, ids=["qx7", "wm3"])
@pytest.mark.parametrize("rework", [False, True], ids=["first_pass", "rework_pass"])
def test_the_compiled_brief_dispatch_carries_nothing_of_the_qa_brief(tmp_path, spec, rework):
    """The default Writer path (brief dispatch, ``run_writer``): the brief is
    compiled by ``brief_compiler.compile_brief_from_ctx``, written by
    ``coder_session.write_brief_artifacts``, overlaid per phase by
    ``writer_phases.compile_phase_brief`` (what ``dispatch_compiled_brief`` is
    handed) and read back by ``coder_session._brief_text`` (what the CLI
    session is given). None of it names the stored QA brief's ids or texts."""
    from app.factory.build.brief_compiler import compile_brief_from_ctx
    from app.factory.build.writer_phases import WRITER_PHASE_BACKEND, compile_phase_brief

    ws = tmp_path / "builds" / "build"
    ws.mkdir(parents=True)
    brief = {
        "schema": qa.SCHEMA,
        "level": "prototype",
        "testing_list": [
            {"id": p, "capability_id": "cap_a", "kind": "http", "path": spec["path"]}
            for p in spec["probes"]
        ],
        "grading_list": [
            {"id": c, "capability_id": "cap_a", "question": spec["question"]}
            for c in spec["criteria"]
        ],
    }
    stored = qa.store(brief, qa.qa_root(ws))
    secrets = [*spec["probes"], *spec["criteria"], spec["question"], spec["path"]]
    assert all(s in stored.read_text(encoding="utf-8") for s in secrets)

    failed = "tests/test_routes.py::test_every_capability_route_answers [failure]"
    ctx = _brief_dispatch_ctx(ws, work_list=(failed,) if rework else ())
    compiled = compile_brief_from_ctx(ctx)
    assert ("A previous attempt failed these checks" in compiled.text) is rework
    assert (failed in compiled.text) is rework
    coder_session.write_brief_artifacts(ctx, compiled)
    phase_brief = compile_phase_brief(compiled, WRITER_PHASE_BACKEND)
    coder_session.write_brief_artifacts(ctx, phase_brief)
    handed = coder_session._brief_text(coder_session._workspace_root(ctx), phase_brief)
    assert phase_brief.text.strip() in handed
    recorded = json.dumps(ctx.state, default=str)
    for secret in secrets:
        for text in (compiled.text, phase_brief.text, handed, recorded):
            assert secret not in text, secret

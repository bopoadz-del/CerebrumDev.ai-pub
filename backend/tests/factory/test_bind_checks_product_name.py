"""The bind step checks the product's name as the blueprint gives it, and the
writer is told every UI check before its first round.

- The step's target is the blueprint's product name, never its id: a page
  that shows only the id does not pass it (the browser half of that runs in
  test_product_ui_grader through the node stand-in).
- A blueprint with no name has no bind step. The plan says so on the step's
  not-applicable row, and GRADE.md shows why.
- Every not-applicable row carries why.
- The writer's prompt carries each planned step with the sentence it is
  graded by, and the steps not planned with why, from the same plan the
  grader runs.

Every product id, name and capability below is invented.
"""

from __future__ import annotations

import pytest

import app.factory.build.product_grader.grade_md as grade_md
import app.factory.build.product_grader.ui_grader as ug
from app.factory.build.writer_prompt import render_writer_prompt

BPS = [
    {"product_id": "quillon-desk", "product_name": "Quillon Desk", "summary": "parcel files",
     "ui_modules": ["dock_board"], "capabilities": [{"id": "parcel_tally", "description": "Tally parcels."}]},
    {"product_id": "verrin_ops", "product_name": "Verrin (Kiln) Ops+", "summary": "kiln logs",
     "ui_modules": ["kiln_wall"], "capabilities": [{"id": "kiln_cycle", "description": "Log kiln cycles."}]},
]
NO_DOCS = {"ask": "Run the floor.", "documents": {"file_types": [], "uploads": False}}
PDF_ONLY = {"ask": "Read the files.", "documents": {"file_types": ["pdf"], "uploads": True}}


def _bind(plan):
    return [s for s in plan if s.kind == "bind"]


def _unnamed(bp, value):
    out = dict(bp)
    if value is None:
        out.pop("product_name")
    else:
        out["product_name"] = value
    return out


# --- the plan ---------------------------------------------------------------

@pytest.mark.parametrize("bp", BPS)
def test_the_bind_step_looks_for_the_name_not_the_id(bp):
    (step,) = _bind(ug.ui_plan(bp))
    assert step.target == bp["product_name"]
    assert step.target != bp["product_id"] and step.name == ug.BIND_STEP


@pytest.mark.parametrize("bp, padded", [(BPS[0], "  Quillon Desk \n"), (BPS[1], "\tVerrin (Kiln) Ops+ ")])
def test_the_name_is_read_without_its_surrounding_space(bp, padded):
    (step,) = _bind(ug.ui_plan(_unnamed(bp, padded)))
    assert step.target == bp["product_name"]


@pytest.mark.parametrize("value", [None, "", "   ", "\n\t"])
@pytest.mark.parametrize("bp", BPS)
def test_no_name_no_bind_step_and_the_plan_says_why(bp, value):
    nameless = _unnamed(bp, value)
    assert _bind(ug.ui_plan(nameless)) == []
    grade = ug.parse_report({"suites": []}, nameless)
    rows = [r for r in grade.not_applicable if r["kind"] == "bind"]
    assert rows == [{"name": ug.BIND_STEP, "kind": "bind", "target": "", "applicable": False,
                     "status": ug.NOT_APPLICABLE, "why": ug.NO_PRODUCT_NAME}]
    assert ug.BIND_STEP not in grade.failing


@pytest.mark.parametrize("bp", BPS)
def test_a_named_blueprint_has_no_not_applicable_bind_row(bp):
    grade = ug.parse_report({"suites": []}, bp, NO_DOCS)
    assert not [r for r in grade.not_applicable if r["kind"] == "bind"]
    assert ug.BIND_STEP in [s["name"] for s in grade.steps]


@pytest.mark.parametrize("brief, absent", [(NO_DOCS, {"attach:pdf", "attach:xlsx"}), (PDF_ONLY, {"attach:xlsx"})])
def test_a_step_the_brief_leaves_out_says_why(brief, absent):
    grade = ug.parse_report({"suites": []}, BPS[0], brief)
    rows = {r["name"]: r for r in grade.not_applicable}
    assert absent <= set(rows)
    assert all(rows[n]["why"] == ug.NOT_IN_BRIEF for n in absent)


@pytest.mark.parametrize("bp", BPS)
def test_the_bind_sentence_names_the_product_as_written(bp):
    (step,) = _bind(ug.ui_plan(bp))
    said = ug.expectation(step)
    assert f"'{bp['product_name']}'" in said and bp["product_id"] not in said


@pytest.mark.parametrize("fragment", ["s.target", "RegExp", "toBeVisible()", "\\\\s+"])
def test_the_bind_body_escapes_the_name_and_lets_spaces_vary(fragment):
    assert fragment in ug.KIND_JS["bind"]
    assert "[-_]" not in ug.KIND_JS["bind"]


@pytest.mark.parametrize("name, text, ok", [
    ("Ledger (Beta) + Co.", "LEDGER (beta) + co.", True),
    ("Ledger (Beta) + Co.", "Ledger Beta Co", False),
    ("Quay   Board", "quay\n board", True),
    ("Quay Board", "QuayBoard", False),
    ("Lettings Desk", "lettings-desk", False),
    ("a[b]\\c $1", "x A[B]\\C $1 y", True),
])
def test_the_bind_bodys_own_pattern_reads_the_name_as_a_user_would(tmp_path, name, text, ok):
    """The first line of the bind body (the pattern it builds from the name),
    run by node exactly as written, against the text a page shows."""
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip(reason="node is not installed")
    import re

    first, second = ug.KIND_JS["bind"].splitlines()[:2]
    assert first.startswith("const name = s.target")
    built = re.search(r"new RegExp\(name[^)]*\)", second)
    assert built, second
    script = tmp_path / "bind.js"
    script.write_text(
        f"const s = {{ target: {json.dumps(name)} }};\n{first}\n"
        f"console.log({built.group(0)}.test({json.dumps(text)}) ? 'yes' : 'no');\n",
        encoding="utf-8",
    )
    out = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == ("yes" if ok else "no"), out.stderr


@pytest.mark.parametrize("step, words", [
    ("bind:name", "the product's name on the first page"),
    ("load:/", "opening the app"),
])
def test_the_card_names_the_bind_step_for_what_it_checks(step, words):
    from app.factory.build.grader_findings import step_place

    assert step_place(step) == words
    assert "account" not in step_place("bind:name")


# --- GRADE.md ---------------------------------------------------------------

@pytest.mark.parametrize("rows, want", [
    ([{"name": "bind:name", "why": "no name given"}], "- UI steps not applicable: bind:name (no name given)"),
    ([{"name": "attach:pdf", "why": "off"}, {"name": "attach:xlsx"}],
     "- UI steps not applicable: attach:pdf (off), attach:xlsx"),
])
def test_grade_md_shows_why_a_step_is_not_applicable(rows, want):
    grade = {"product_id": "p", "layer1": {"functions": {}, "ui": {"steps": [], "not_applicable": rows}}, "layer2": {}}
    assert want in grade_md.render_md(grade).splitlines()


# --- what the writer is told -----------------------------------------------

@pytest.mark.parametrize("bp, brief", [(BPS[0], NO_DOCS), (BPS[1], PDF_ONLY)])
def test_the_writer_is_told_every_planned_step_and_its_sentence(bp, brief):
    text = ug.plan_for_writer(bp, brief)
    plan = ug.ui_plan(bp, brief)
    assert plan
    for step in plan:
        assert f"- {step.name}: {ug.expectation(step)}" in text.splitlines()
    for row in ug.parse_report({"suites": []}, bp, brief).not_applicable:
        assert f"- {row['name']}: not planned: {row['why']}" in text.splitlines()


@pytest.mark.parametrize("bp", BPS)
def test_the_writer_is_told_when_no_name_means_no_bind_step(bp):
    text = ug.plan_for_writer(_unnamed(bp, ""), NO_DOCS)
    assert f"- {ug.BIND_STEP}: not planned: {ug.NO_PRODUCT_NAME}" in text.splitlines()
    assert not [ln for ln in text.splitlines() if ln.startswith(f"- {ug.BIND_STEP}: the first page")]


@pytest.mark.parametrize("brief", ["not a brief at all", 42])
def test_an_unreadable_brief_tells_the_writer_no_checks(brief):
    assert ug.plan_for_writer(BPS[0], brief) == ""


class _Bp:
    def __init__(self, data):
        self.__dict__.update(data)


@pytest.mark.parametrize("bp", BPS)
def test_the_prompt_carries_the_plan_from_the_first_round(bp):
    section = ug.plan_for_writer(bp, NO_DOCS)
    prompt = render_writer_prompt(_Bp(bp), brief="b", ui_checks=section)
    assert section and section in prompt
    assert render_writer_prompt(_Bp(bp), brief="b").count(ug.WRITER_PLAN_HEAD) == 0


@pytest.mark.parametrize("bp", BPS)
def test_the_writer_dispatch_renders_the_plan_into_its_prompt(tmp_path, monkeypatch, bp):
    """The public path: the writer handler, before any round, hands the
    worker a prompt that already carries the plan the grader will run."""
    import json

    from app.factory.build.authority import BuildRole
    from app.factory.build.roles import RoleContext
    from app.factory.build.roles_handlers import _run_writer_via_codewhale_worker
    from app.factory.build.workspace import RoleWorkspace
    from tests.factory.test_codewhale_writer_dispatch import _plant_authored_handler, _receipt

    seen = {}

    def fake_run(prompt, dest, **kwargs):
        seen["prompt"] = prompt
        return _receipt(tools=[{"tool": "write", "path": "app/actions/cap.py"}])

    monkeypatch.setattr("app.factory.build.codewhale_worker.run_worker_job", fake_run)
    _plant_authored_handler(tmp_path / "build")
    ctx = RoleContext(
        role=BuildRole.WRITER,
        workspace=RoleWorkspace(BuildRole.WRITER, tmp_path / "build"),
        blueprint=_Bp(bp),
        plan=None,
        state={"brief": json.dumps(NO_DOCS)},
    )
    _run_writer_via_codewhale_worker(ctx)
    want = ug.plan_for_writer(bp, ug.brief_for_steps(bp, supplied=json.dumps(NO_DOCS)))
    assert want and want in seen["prompt"]
    assert f"- {ug.BIND_STEP}: the first page shows the product name '{bp['product_name']}'" in seen["prompt"]

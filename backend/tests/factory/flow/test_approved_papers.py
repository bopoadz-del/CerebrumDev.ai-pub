"""The papers a build was approved on, while the Writer works in the folder they stand in.
A pass that changes one closes all the same: the paper is put back, and what the Factory
itself changed meanwhile stays."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.approved_papers as approved_papers
import app.factory.flow.plan_audit as plan_audit
import app.factory.flow.plan_review as plan_review
from app.factory.flow import flow_run
from app.factory.flow.build_round import WorkerPassNotBuilt
from tests.factory.flow.test_build_round_chain import BUILD, FIRST, _product, _round, _writer

PLAN, PLAN_JSON, REVIEW = plan_review.PLAN_RELPATH, plan_review.PLAN_JSON_RELPATH, plan_review.REVIEW_RELPATH
CASES = [("prototype", ["svc/a.py"]), ("prototype", ["shop/till.py", "shop/stock.py"])]


def _formatted(path):
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")), indent=4), encoding="utf-8")


def _gone(path):
    path.unlink()


def _folder(path):
    path.unlink()
    path.mkdir()


def _papers(product):
    return {rel: (product / rel).read_bytes() for rel in approved_papers.PAPERS}


@pytest.mark.parametrize("level,paths", CASES)
@pytest.mark.parametrize("rel,change", [
    *((rel, _formatted) for rel in approved_papers.PAPERS if rel.endswith(".json")),
    (PLAN, lambda path: path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")),
    (PLAN, _gone), (PLAN_JSON, _folder),
])
def test_a_pass_that_changes_an_approved_paper_closes_and_the_paper_is_put_back(tmp_path, level, paths, rel, change):
    product, qa = _product(tmp_path, level, FIRST, paths)
    approved = _papers(product)

    def writer(prompt, root):
        done = _writer(paths)(prompt, root)
        change(root / rel)
        return done

    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and _papers(product) == approved
    plan_review.require_approved(product)


@pytest.mark.parametrize("level,paths", CASES)
def test_what_the_architect_corrects_while_a_pass_runs_stays_also_when_the_pass_changed_the_papers(tmp_path, level, paths):
    product, qa = _product(tmp_path, level, FIRST, paths)
    corrected = {rel: (product / rel).read_text(encoding="utf-8") + "\n" for rel in (PLAN, PLAN_JSON)}

    def writer(prompt, root):
        (root / REVIEW).write_text("{}", encoding="utf-8")
        plan_audit.put_in_force(root, qa, BUILD, corrected)
        _formatted(root / PLAN_JSON)
        return _writer(paths)(prompt, root)

    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT"
    assert {rel: (product / rel).read_text(encoding="utf-8") for rel in corrected} == corrected
    assert plan_review.load_review(product).locked_plan_sha256 == plan_review.sha256_of(product / PLAN)


@pytest.mark.parametrize("level,paths", CASES)
def test_a_pass_that_ends_badly_leaves_the_papers_as_approved_and_the_next_run_goes_on(tmp_path, level, paths):
    product, qa = _product(tmp_path, level, FIRST, paths)
    approved = _papers(product)

    def cut(prompt, root):
        _formatted(root / PLAN_JSON)
        raise WorkerPassNotBuilt("the worker went away")

    with pytest.raises(WorkerPassNotBuilt):
        _round(product, qa, cut, None)
    assert _papers(product) == approved
    (product / PLAN).write_text("cut off before it was put back", encoding="utf-8")
    _record, receipt = _round(product, qa, _writer(paths), None)
    assert receipt.status == "BUILT" and _papers(product) == approved


@pytest.mark.parametrize("level,paths", CASES)
def test_the_copy_of_another_build_is_not_used_and_an_unapproved_plan_is_not_kept(tmp_path, level, paths):
    product, qa = _product(tmp_path, level, FIRST, paths)
    approved_papers.stand(product, qa, "c" * 32)
    (product / PLAN).write_text("another plan", encoding="utf-8")
    assert approved_papers.put_back(product, qa, BUILD) == []
    approved_papers.renew(product, qa, BUILD)
    writer = _writer(paths)
    with pytest.raises(plan_review.PlanNotApproved):
        _round(product, qa, writer, None)
    assert writer.prompts == [] and flow_run.load_flow_run(product)["steps"][-1]["step"] == 6
    assert approved_papers.put_back(product, qa, "c" * 32) == [PLAN]


@pytest.mark.parametrize("stands", ["file", "link"])
def test_what_stands_in_the_place_of_their_folder_makes_way(tmp_path, stands):
    product, qa = _product(tmp_path, "prototype", FIRST)
    approved = _papers(product)
    approved_papers.stand(product, qa, BUILD)
    (product / "docs").rename(tmp_path / "away")
    if stands == "file":
        (product / "docs").write_text("x", encoding="utf-8")
    else:
        (product / "docs").symlink_to(tmp_path / "away", target_is_directory=True)
        _formatted(tmp_path / "away" / "WORK_PLAN.json")
    assert set(approved_papers.put_back(product, qa, BUILD)) >= {PLAN_JSON}
    assert _papers(product) == approved and not (product / "docs").is_symlink()

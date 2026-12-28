"""The Factory's own papers of a build stand in the product's folder and go nowhere with it.

One list and one filter (``own_files``) for five places: the zip, the saved branch, what the
Grader reads, the Tester's copy, and the product that is used in a browser. A document of the
product's own in the same folder is in all five.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory import flow_package
from app.factory.build.platform_identity import branch_of_record, mint_platform_id
from app.factory.flow import own_files
from app.factory.flow.grader import collect_evidence
from app.factory.flow.qa_ground import round_ground
from tests.factory.flow.small_products import BOTH, write_product
from tests.factory.flow.test_flow_package import _finished, _held, builds  # noqa: F401
from tests.factory.flow.test_live_product import _live

OWN = "docs/GUIDE.md"


def _put_papers(root: Path) -> None:
    """Every paper on the list, in capitals as the Factory writes them, beside those already there."""
    there = {p.name.lower() for p in (root / "docs").iterdir()}
    for name in own_files.FACTORY_RECORDS - there:
        stem, dot, suffix = name.partition(".")
        (root / "docs" / f"{stem.upper()}{dot}{suffix}").write_text("the Factory's\n", encoding="utf-8")
    assert {p.name.lower() for p in (root / "docs").iterdir()} >= own_files.FACTORY_RECORDS
    (root / "docs" / own_files.STOPS_DIR).mkdir(exist_ok=True)
    (root / "docs" / own_files.STOPS_DIR / "7.json").write_text("{}", encoding="utf-8")


def _docs(paths) -> set:
    return {p for p in (Path(p).as_posix() for p in paths) if p.startswith("docs/")}


def _files(folder: Path) -> set:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name, listed", [("Bakery Orders", ()), ("Yard Book", ("docs/BUILD_BRIEF.md", "docs/WORK_PLAN.md"))])
def test_none_of_ours_goes_and_the_products_own_document_does(tmp_path, builds, name, listed):  # noqa: F811
    """Also where a plan lists one of our papers: the plan decides about the product's own only."""
    assert own_files.FACTORY_RECORDS
    root, pid = _finished(tmp_path, name, (OWN, *listed)), mint_platform_id()
    _put_papers(root)
    before = _files(root)
    with round_ground(root, None) as (ground, _settings):
        copied = _files(ground)
    assert flow_package.save_to_builds(root, pid)["saved"] is True
    places = {
        "the zip": flow_package.product_files(root),
        "the saved branch": _held(builds, branch_of_record(pid)),
        "what the Grader reads": collect_evidence(root, max_bytes=1_000_000),
        "the Tester's copy": copied,
    }
    assert {place: _docs(files) for place, files in places.items()} == {place: {OWN} for place in places}
    assert _files(root) == before  # they stay where the build keeps them


@pytest.mark.parametrize("small", BOTH, ids=lambda s: s.things)
def test_the_product_that_is_used_in_a_browser_has_none_of_ours(tmp_path, small):
    root = write_product(tmp_path / "product", small)
    (root / "docs").mkdir()
    (root / OWN).write_text("how to use it\n", encoding="utf-8")
    _put_papers(root)
    with _live(root, small) as live:
        assert live.clean_start()["started"] is True and _docs(_files(live.ground)) == {OWN}
    assert (root / "docs" / "WORK_PLAN.json").is_file()


@pytest.mark.parametrize("path, ours", [
    ("docs/WORK_PLAN.md", True), ("docs/work_plan.md", True), ("docs/flow_stops/1.json", True), ("docs/flow_stops", False),
    ("WORK_PLAN.md", False), ("app/docs/WORK_PLAN.md", False), ("docs/manual/WORK_PLAN.md", False), ("docs", False), (OWN, False),
])
def test_a_paper_is_ours_by_its_place_and_its_name(path, ours):
    assert own_files.is_factory_record(Path(path)) is ours

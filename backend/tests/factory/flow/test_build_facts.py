"""build_facts: every fact comes from a real file at the product root, and
every refusal fires on a root that cannot bear the facts out
(module app.factory.flow.build_facts)."""

from __future__ import annotations

import json

import pytest

from app.factory.flow.build_facts import (
    PLAN_JSON_RELPATH,
    FactsError,
    derive_facts,
    inside_root,
    plan_files,
)
from tests.factory.flow.build_root import make_root


@pytest.mark.parametrize("gone", ["docs/WORK_PLAN.md", "docs/BUILD_BRIEF.md", "docs/WORK_PLAN.json"])
def test_a_root_missing_a_source_file_gives_no_facts(tmp_path, gone):
    make_root(tmp_path, ["src/a.py"])
    (tmp_path / gone).unlink()
    with pytest.raises(FactsError, match=gone.replace(".", r"\.")):
        derive_facts(tmp_path)


@pytest.mark.parametrize(
    "raw",
    [
        b"{not json",
        b'{"no_files": []}',
        b"[]",
        b'{"files": [{"path": "", "purpose": "x"}], "capabilities": []}',
        b'{"files": [{"path": 7, "purpose": "x"}], "capabilities": []}',
        b'{"files": [{"purpose": "no path"}], "capabilities": []}',
    ],
)
def test_a_work_plan_step_4_cannot_read_gives_no_facts(tmp_path, raw):
    make_root(tmp_path, ["src/a.py"])
    (tmp_path / PLAN_JSON_RELPATH).write_bytes(raw)
    with pytest.raises(FactsError, match="is not a work plan"):
        derive_facts(tmp_path)
    with pytest.raises(FactsError):
        plan_files(raw)


@pytest.mark.parametrize(
    "rel,inside",
    [
        ("src/a.py", True),
        ("docs\\notes.md", True),
        ("../outside.py", False),
        ("src/../../outside.py", False),
        ("/etc/outside.py", False),
        ("\\outside.py", False),
        ("C:/outside.py", False),
        ("C:outside.py", False),
        ("\\\\host\\share\\outside.py", False),
    ],
)
def test_inside_root_by_path_structure(rel, inside):
    assert inside_root(rel) is inside


@pytest.mark.parametrize("escape", ["parent", "absolute"])
def test_a_manifest_path_that_leaves_the_root_is_missing_even_when_the_file_exists(tmp_path, escape):
    root = tmp_path / "product"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    make_root(root, ["src/a.py"])
    leaving = "../outside.py" if escape == "parent" else str(outside)
    plan = json.loads((root / PLAN_JSON_RELPATH).read_text(encoding="utf-8"))
    plan["files"].append({"path": leaving, "purpose": "x"})
    (root / PLAN_JSON_RELPATH).write_text(json.dumps(plan), encoding="utf-8")
    facts = derive_facts(root)
    assert facts.files_written == ["src/a.py"]
    assert facts.manifest_missing == [leaving]


@pytest.mark.parametrize(
    "decision,expect_scratch",
    [("build_new", ["scratch_blocks/blk_s/block.json"]), ("not_used", [])],
)
def test_only_a_block_the_plan_builds_new_must_ship_a_block_json(tmp_path, decision, expect_scratch):
    """Step 4's rule (``work_plan._check_scratch_manifest``): a Build from
    Scratch block the plan leaves out ships nothing; one it builds new ships
    ``scratch_manifest_path``. Step 7 asks for exactly that."""
    make_root(tmp_path, ["src/a.py"], scratch=["blk_s"])
    plan = json.loads((tmp_path / PLAN_JSON_RELPATH).read_text(encoding="utf-8"))
    for block in plan["blocks"]:
        if block["block_id"] == "blk_s":
            block["decision"] = decision
    plan["files"] = [f for f in plan["files"] if not f["path"].startswith("scratch_blocks/")]
    raw = json.dumps(plan).encode("utf-8")
    (tmp_path / PLAN_JSON_RELPATH).write_bytes(raw)
    for rel in expect_scratch:
        (tmp_path / rel).unlink()
    manifest, scratch = plan_files(raw)
    assert (manifest, scratch) == (["src/a.py"], expect_scratch)
    assert derive_facts(tmp_path).manifest_missing == expect_scratch


@pytest.mark.parametrize("scratch", [["blk_a"], ["blk_a", "blk_b"]])
def test_every_block_built_new_must_ship_its_block_json(tmp_path, scratch):
    make_root(tmp_path, ["src/a.py"], scratch=scratch)
    assert derive_facts(tmp_path).manifest_missing == []
    shipped = [f"scratch_blocks/{n}/block.json" for n in scratch]
    for rel in shipped:
        (tmp_path / rel).unlink()
    facts = derive_facts(tmp_path)
    assert facts.manifest_missing == shipped
    assert facts.files_written == ["src/a.py"]

"""build_facts: every fact comes from a real file at the product root, and
every refusal fires on a root that cannot bear the facts out
(module app.factory.flow.build_facts)."""

from __future__ import annotations

import json

import pytest

from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, Usage
from app.factory.flow.brief_compiler import scratch_lines
from app.factory.flow.build_facts import (
    COLLECTED_RELPATH,
    PLAN_JSON_RELPATH,
    FactsError,
    derive_facts,
    inside_root,
    manifest_paths,
    scratch_names,
)
from app.factory.flow.collector import Collection, block_uses
from tests.factory.flow.build_root import make_root


@pytest.mark.parametrize("gone", ["docs/WORK_PLAN.md", "docs/BUILD_BRIEF.md", "docs/WORK_PLAN.json",
                                  "docs/BLOCKS_COLLECTED.json"])
def test_a_root_missing_a_source_file_gives_no_facts(tmp_path, gone):
    make_root(tmp_path, ["src/a.py"])
    (tmp_path / gone).unlink()
    with pytest.raises(FactsError, match=gone.replace(".", r"\.")):
        derive_facts(tmp_path)


@pytest.mark.parametrize(
    "files",
    [
        [{"path": ""}],
        [{"path": 7}],
        [{"path": "src/a.py"}, {"path": None}],
        [{"purpose": "no path"}],
        "not a list of files",
    ],
)
def test_a_work_plan_file_with_no_usable_path_gives_no_facts(tmp_path, files):
    make_root(tmp_path, ["src/a.py"])
    (tmp_path / PLAN_JSON_RELPATH).write_text(json.dumps({"files": files}), encoding="utf-8")
    with pytest.raises(FactsError):
        derive_facts(tmp_path)


@pytest.mark.parametrize("raw", [b"{not json", b'{"no_files": []}', b"[]"])
def test_manifest_paths_refuses_a_plan_with_no_files_list(raw):
    with pytest.raises(FactsError):
        manifest_paths(raw)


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
    (root / PLAN_JSON_RELPATH).write_text(
        json.dumps({"files": [{"path": "src/a.py"}, {"path": leaving}]}), encoding="utf-8"
    )
    facts = derive_facts(root)
    assert facts.files_written == ["src/a.py"]
    assert facts.manifest_missing == [leaving]


@pytest.mark.parametrize("collected", [b"{not json", b'{"pulled": {}}', b'{"from_scratch": "blk"}',
                                       b'{"from_scratch": [""]}', b'{"from_scratch": [3]}'])
def test_a_collection_with_no_usable_from_scratch_list_gives_no_facts(tmp_path, collected):
    make_root(tmp_path, ["src/a.py"])
    (tmp_path / COLLECTED_RELPATH).write_bytes(collected)
    with pytest.raises(FactsError):
        derive_facts(tmp_path)


def _order(caps):
    return ArchitectOrder(
        level="prototype",
        product_name="p",
        capabilities=[
            OrderCapability(id=cid, description="d", origin="user", requirements=["r"],
                            blocks=[OrderBlock(block_id=b, usage=u) for b, u in blocks])
            for cid, blocks in caps
        ],
    )


W, P, N = Usage.whole, Usage.partial, Usage.none


@pytest.mark.parametrize(
    "caps,from_scratch,expected",
    [
        # a used block the Store lacks, by block id; a pulled one is not scratch
        ([("cap_1", [("blk.one", W), ("blk_two", P)])], ["blk.one"], ["blk.one"]),
        # a capability using no block at all, or only blocks marked none, by its id
        ([("cap_1", []), ("cap_2", [("blk_x", N)]), ("cap_3", [("blk_y", W)])], [], ["cap_1", "cap_2"]),
        # one missing block asked for by two capabilities is one piece
        ([("cap_1", [("blk_m", W)]), ("cap_2", [("blk_m", P)])], ["blk_m"], ["blk_m"]),
    ],
)
def test_scratch_names_match_the_brief_compilers_build_from_scratch_list(caps, from_scratch, expected):
    """Seam: the names step 7 derives from typed files are exactly the names
    the brief compiler on master writes into Build from Scratch."""
    order = _order(caps)
    collection = Collection(uses=block_uses(order), from_scratch=from_scratch)
    collected = json.dumps(collection.as_json()).encode("utf-8")
    names = scratch_names(order, collected)
    assert names == expected
    written = list(dict.fromkeys(
        line[len("Scratch: "):line.index(". Capability: ")] for line in scratch_lines(order, collection)
    ))
    assert names == written


@pytest.mark.parametrize("scratch", [["blk_a"], ["blk_a", "blk_b"]])
def test_every_scratch_piece_must_ship_its_block_json(tmp_path, scratch):
    make_root(tmp_path, ["src/a.py"], scratch=scratch)
    facts = derive_facts(tmp_path)
    assert facts.manifest_missing == [f"scratch_blocks/{n}/block.json" for n in scratch]
    for n in scratch:
        (tmp_path / "scratch_blocks" / n).mkdir(parents=True)
        (tmp_path / "scratch_blocks" / n / "block.json").write_text("{}", encoding="utf-8")
    assert derive_facts(tmp_path).manifest_missing == []

"""Step 4: app.factory.build.work_plan reads WORK_PLAN.md and checks it against the manifest."""

from __future__ import annotations

import pytest

import app.factory.build.work_plan as work_plan
from app.factory.build.build_manifest import BuildManifest, FetchedBlock, ScratchItem
from app.factory.build.work_plan import (
    WorkPlanError,
    capability_ids_of,
    check_against_manifest,
    load_work_plan,
    parse_work_plan,
)

# Two neutral builds: invented ids, no product.
BUILDS = {
    "one_block": {
        "fetched": [("blk_store", "whole", "cap_a")],
        "scratch": [("cap_b", "architect", "")],
    },
    "two_blocks": {
        "fetched": [("blk_x", "partial", "cap_p"), ("blk_y", "none", "cap_q")],
        "scratch": [("cap_r", "missing_in_store", "blk_z")],
    },
}


def _manifest(name: str) -> BuildManifest:
    spec = BUILDS[name]
    return BuildManifest(
        tuple(FetchedBlock(b, u, "suggested", c, "sha256:0", "") for b, u, c in spec["fetched"]),
        tuple(ScratchItem(c, r, b) for c, r, b in spec["scratch"]),
    )


def _plan(name: str, *, drop: str = "", extra_file: str = "", usage: str = "") -> str:
    spec = BUILDS[name]
    caps = [c for _, _, c in spec["fetched"]] + [c for c, _, _ in spec["scratch"]]
    files = [f"app/{c}.py" for c in caps]
    lines = ["# Work plan", "", "## File manifest"]
    lines += [f"- {f}: code for {f}" for f in files]
    if extra_file:
        lines.append(f"- {extra_file}: extra")
    lines += ["", "## Route map"]
    lines += [f"- POST /api/{c}: {c}" for c in caps]
    lines += ["", "## Capability mapping"]
    lines += [f"- {c}: app/{c}.py" for c in caps if c != drop]
    lines += ["", "## Block execution"]
    lines += [f"- {b}: {usage or u}. wrap it in app code" for b, u, _ in spec["fetched"]]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("name", sorted(BUILDS))
def test_parse_work_plan_reads_the_four_sections(name):
    plan = parse_work_plan(_plan(name))
    caps = capability_ids_of(_manifest(name))
    assert [c.capability_id for c in plan.capabilities] == list(caps)
    assert [f.path for f in plan.files] == [f"app/{c}.py" for c in caps]
    assert [r.capability_id for r in plan.routes] == list(caps)
    assert [(b.block_id, b.usage) for b in plan.blocks] == [
        (b, u) for b, u, _ in BUILDS[name]["fetched"]
    ]
    check_against_manifest(plan, _manifest(name))


@pytest.mark.parametrize("section", work_plan.SECTIONS)
def test_parse_work_plan_refuses_a_missing_section(section):
    text = _plan("one_block").replace(f"## {section}", "## Something else")
    with pytest.raises(WorkPlanError, match=section):
        parse_work_plan(text)


@pytest.mark.parametrize("text", ["", "   \n", None])
def test_parse_work_plan_refuses_an_empty_plan(text):
    with pytest.raises(WorkPlanError, match="empty"):
        parse_work_plan(text)


@pytest.mark.parametrize(
    "bad_path",
    ["vendor/blocks/blk_store/block.py", "../outside.py", "/etc/passwd", "vendor\\blocks\\b\\x.py"],
)
def test_parse_work_plan_refuses_a_path_outside_the_product_or_in_a_block(bad_path):
    with pytest.raises(WorkPlanError, match="line"):
        parse_work_plan(_plan("one_block", extra_file=bad_path))


@pytest.mark.parametrize("ok_path", ["vendor/other/x.py", "blocks/cap_b/block.py"])
def test_parse_work_plan_accepts_paths_next_to_but_not_in_vendor_blocks(ok_path):
    plan = parse_work_plan(_plan("one_block", extra_file=ok_path))
    assert ok_path in [f.path for f in plan.files]


@pytest.mark.parametrize("usage", ["reuse", "forced"])
def test_parse_work_plan_refuses_an_unknown_usage(usage):
    with pytest.raises(WorkPlanError, match="usage"):
        parse_work_plan(_plan("two_blocks", usage=usage))


@pytest.mark.parametrize(
    "dup, where",
    [
        ("- app/cap_a.py: again", "## Route map"),
        ("- cap_a: app/cap_a.py", "## Block execution"),
        ("- blk_store: whole. again", "\n# end"),
    ],
)
def test_parse_work_plan_refuses_a_row_given_twice(dup, where):
    text = _plan("one_block") + "\n# end\n"
    text = text.replace(where, f"{dup}\n\n{where}", 1)
    with pytest.raises(WorkPlanError, match="twice|two rows"):
        parse_work_plan(text)


@pytest.mark.parametrize("name", sorted(BUILDS))
def test_parse_work_plan_refuses_a_section_given_twice(name):
    text = _plan(name) + "\n## Route map\n- GET /x: cap_a\n"
    with pytest.raises(WorkPlanError, match="appears twice"):
        parse_work_plan(text)


@pytest.mark.parametrize("name", sorted(BUILDS))
def test_parse_work_plan_refuses_an_empty_file_manifest_and_mapping(name):
    text = _plan(name)
    no_files = "\n".join(
        line for line in text.splitlines() if not line.startswith("- app/")
    )
    with pytest.raises(WorkPlanError, match="lists no file"):
        parse_work_plan(no_files)
    cut = text.split("## Capability mapping")[0] + "## Capability mapping\n\n## Block execution\n"
    with pytest.raises(WorkPlanError, match="maps no capability"):
        parse_work_plan(cut)


@pytest.mark.parametrize("body", ["cap_a", "cap_a:", ": app/x.py"])
def test_parse_work_plan_refuses_a_row_without_its_form(body):
    text = _plan("one_block").replace("## Capability mapping", f"## Capability mapping\n- {body}")
    with pytest.raises(WorkPlanError, match="expected"):
        parse_work_plan(text)


@pytest.mark.parametrize("name", sorted(BUILDS))
def test_check_against_manifest_refuses_an_unmapped_capability(name):
    drop = capability_ids_of(_manifest(name))[-1]
    plan = parse_work_plan(_plan(name, drop=drop))
    with pytest.raises(WorkPlanError, match=f"capabilities not mapped: {drop}"):
        check_against_manifest(plan, _manifest(name))


@pytest.mark.parametrize("name, other", [("one_block", "two_blocks"), ("two_blocks", "one_block")])
def test_check_against_manifest_refuses_another_builds_plan(name, other):
    plan = parse_work_plan(_plan(other))
    with pytest.raises(WorkPlanError) as err:
        check_against_manifest(plan, _manifest(name))
    message = str(err.value)
    assert "capabilities not in this build" in message
    assert "execution rows for blocks not fetched" in message
    assert "fetched blocks with no execution row" in message
    assert "routes name capabilities not in this build" in message


@pytest.mark.parametrize("name", sorted(BUILDS))
def test_check_against_manifest_refuses_a_mapping_to_an_unlisted_file(name):
    cap = capability_ids_of(_manifest(name))[0]
    text = _plan(name).replace(f"- {cap}: app/{cap}.py", f"- {cap}: app/{cap}.py, app/missing.py")
    with pytest.raises(WorkPlanError, match="app/missing.py"):
        check_against_manifest(parse_work_plan(text), _manifest(name))


@pytest.mark.parametrize("name", sorted(BUILDS))
def test_load_work_plan_reads_docs_work_plan_md(tmp_path, name):
    target = tmp_path / work_plan.WORK_PLAN_RELPATH
    with pytest.raises(WorkPlanError, match="no work plan"):
        load_work_plan(tmp_path, _manifest(name))
    target.parent.mkdir(parents=True)
    target.write_text(_plan(name), encoding="utf-8")
    plan = load_work_plan(tmp_path, _manifest(name))
    assert [c.capability_id for c in plan.capabilities] == list(capability_ids_of(_manifest(name)))


@pytest.mark.parametrize(
    "fetched_caps, scratch_caps, expected",
    [
        (("cap_1", "cap_1"), ("cap_2",), ("cap_1", "cap_2")),
        (("cap_9", "cap_3"), ("cap_3", "cap_9", "cap_4"), ("cap_9", "cap_3", "cap_4")),
    ],
)
def test_capability_ids_of_keeps_manifest_order_without_repeats(fetched_caps, scratch_caps, expected):
    shared = BuildManifest(
        tuple(
            FetchedBlock(f"b{i}", "whole", "s", cap, "sha256:0", "")
            for i, cap in enumerate(fetched_caps)
        ),
        tuple(ScratchItem(cap, "architect", "") for cap in scratch_caps),
    )
    assert capability_ids_of(shared) == expected

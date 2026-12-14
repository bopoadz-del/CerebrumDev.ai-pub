"""The Store as the Architect reads it: real block.json files in a tmp Store."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.store as store


def _store(tmp_path, blocks):
    for folder, manifest in blocks.items():
        path = tmp_path / store.REGISTRY / folder
        path.mkdir(parents=True)
        body = manifest if isinstance(manifest, str) else json.dumps(manifest)
        (path / store.MANIFEST).write_text(body, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    "fields, expected",
    [
        ([{"name": "a"}, {"name": " b "}, {"type": "x"}, "c"], ["a", "b"]),
        ({"x": {}, "y": {}}, ["x", "y"]),
        (None, []),
        ("text", []),
    ],
)
def test_field_names_reads_lists_and_objects(fields, expected):
    assert store.field_names(fields) == expected


@pytest.mark.parametrize(
    "manifest, expected",
    [
        (
            {"description": "Sorts  items", "when_to_use": "a list", "when_not": "a stream",
             "inputs": [{"name": "items"}], "outputs": {"sorted": {}}},
            "- b1: for: Sorts items | use when: a list | not when: a stream | inputs: items | outputs: sorted",
        ),
        (
            {},
            "- b1: for: (not declared) | use when: (not declared) | not when: (not declared)"
            " | inputs: (none declared) | outputs: (none declared)",
        ),
    ],
)
def test_index_line_never_guesses_a_blank_field(manifest, expected):
    assert store.index_line("b1", manifest) == expected


@pytest.mark.parametrize("count, tail", [(13, ", f11 (+1 more)"), (12, ", f11")])
def test_index_line_keeps_long_field_lists_to_one_line(count, tail):
    line = store.index_line("b", {"inputs": [{"name": f"f{i}"} for i in range(count)]})
    assert line.split(" | inputs: ")[1].split(" | ")[0].endswith(tail)


@pytest.mark.parametrize(
    "blocks, expected",
    [
        ({"z_dir": {"id": "zeta"}, "a_dir": {"id": "alpha"}}, ["alpha", "zeta"]),
        ({"folder_only": {"description": "d"}}, ["folder_only"]),
    ],
)
def test_block_lines_are_ordered_by_block_id(tmp_path, blocks, expected):
    lines = store.block_lines(_store(tmp_path, blocks))
    assert [line[2:].split(":")[0] for line in lines] == expected


@pytest.mark.parametrize("blocks", [{}, {"b": {"id": "b"}}])
def test_a_store_without_its_registry_is_refused(tmp_path, blocks):
    with pytest.raises(store.StoreReadError, match="no block_registry"):
        store.read_manifests(tmp_path / "elsewhere")


@pytest.mark.parametrize("body, reason", [("{not json", "cannot be read"), ("[1, 2]", "not a JSON object")])
def test_an_unreadable_manifest_is_never_skipped(tmp_path, body, reason):
    root = _store(tmp_path, {"good": {"id": "good"}, "bad": body})
    with pytest.raises(store.StoreReadError, match=reason):
        store.block_lines(root)


def _packs(root, packs):
    for folder, manifest in packs.items():
        path = root / store.PACKS / folder
        path.mkdir(parents=True)
        body = manifest if isinstance(manifest, str) else json.dumps(manifest)
        (path / store.PACK_MANIFEST).write_text(body, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "packs, expected",
    [
        ({"zeta_pack": {"id": "zeta_pack", "name": "Z"}, "alpha_pack": {"id": "alpha_pack"}}, ["alpha_pack", "zeta_pack"]),
        ({"folder_named": {"description": "d"}}, ["folder_named"]),
    ],
)
def test_read_packs_reads_each_packs_own_manifest(tmp_path, packs, expected):
    root = _packs(_store(tmp_path, {"b": {"id": "b"}}), packs)
    read = store.read_packs(root)
    assert sorted(read) == expected
    for pid in expected:
        folder, manifest = read[pid]
        assert folder == root / store.PACKS / pid
        assert manifest.get("id", pid) == pid


@pytest.mark.parametrize("blocks", [{"b": {"id": "b"}}, {"a": {"id": "a"}, "z": {"id": "z"}}])
def test_a_store_without_a_packs_folder_simply_has_no_packs(tmp_path, blocks):
    assert store.read_packs(_store(tmp_path, blocks)) == {}


@pytest.mark.parametrize("body, reason", [("{broken", "cannot be read"), ("[1, 2]", "not a JSON object")])
def test_an_unreadable_pack_manifest_is_never_skipped(tmp_path, body, reason):
    root = _packs(_store(tmp_path, {"good": {"id": "good"}}), {"fine": {"id": "fine"}, "bad": body})
    with pytest.raises(store.StoreReadError, match=reason):
        store.read_packs(root)


@pytest.mark.parametrize(
    "manifest, expected",
    [
        (
            {"name": " Console  Floor ", "description": "one page,  discovered", "tags": ["floor", " console "]},
            "- p1 (pack): Console Floor | for: one page, discovered | tags: floor, console",
        ),
        (
            {},
            "- p1 (pack): (not declared) | for: (not declared) | tags: (none declared)",
        ),
    ],
)
def test_pack_index_line_never_guesses_a_blank_field(manifest, expected):
    assert store.pack_index_line("p1", manifest) == expected


@pytest.mark.parametrize(
    "blocks, packs, expected",
    [
        (
            {"beta": {"id": "beta", "description": "b"}, "alpha": {"id": "alpha", "description": "a"}},
            {"floor": {"id": "floor", "name": "Floor", "description": "the console", "tags": ["ui"]}},
            ["- alpha: for: a", "- beta: for: b", "- floor (pack): Floor"],
        ),
        (
            {"omega": {"id": "omega"}},
            {"z_pack": {"id": "z_pack"}, "a_pack": {"id": "a_pack"}},
            ["- omega: for: (not declared)", "- a_pack (pack): (not declared)", "- z_pack (pack): (not declared)"],
        ),
    ],
)
def test_block_lines_lists_packs_beside_blocks(tmp_path, blocks, packs, expected):
    lines = store.block_lines(_packs(_store(tmp_path, blocks), packs))
    assert [line.split(" | ")[0] for line in lines] == expected

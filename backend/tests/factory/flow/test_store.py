"""The Store as the Architect reads it: real block.json files in a tmp Store."""

from __future__ import annotations

import json

import pytest

import app.factory.flow.architect_draft as architect_draft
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
    # A block the Store gave no certificate says so on its line.
    assert store.index_line("b1", manifest, None) == expected + f" | certificate: none (no {store.CERTIFICATE})"


@pytest.mark.parametrize("count, tail", [(13, ", f11 (+1 more)"), (12, ", f11")])
def test_index_line_keeps_long_field_lists_to_one_line(count, tail):
    line = store.index_line("b", {"inputs": [{"name": f"f{i}"} for i in range(count)]}, None)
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


@pytest.mark.parametrize("folder, pack_id", [("stored_as_x", "x_pack"), ("stored_as_y", "y_pack")])
def test_the_pack_id_is_read_from_the_manifest_not_the_folder(tmp_path, folder, pack_id):
    root = _packs(_store(tmp_path, {"b": {"id": "b"}}), {folder: {"id": pack_id}})
    read = store.read_packs(root)
    assert sorted(read) == [pack_id]
    assert read[pack_id][0] == root / store.PACKS / folder


@pytest.mark.parametrize("requires,said", [(["vector_search"], " | requires: vector_search"), (["a", " b "], " | requires: a, b"), ([], ""), (None, "")])
def test_the_architect_reads_which_blocks_a_block_cannot_work_without(tmp_path, requires, said):
    """Seat run, pilot: a block was suggested whole and could not be used, as it
    requires another that was never pulled; its line did not say so."""
    manifest = {"id": "b", "description": "d", "requires": requires}
    lines = store.block_lines(_store(tmp_path, {"b": manifest}))
    assert lines == [store.index_line("b", manifest, None) + said]
    system = architect_draft.draft_messages({"user_turns": [], "text": ""}, "pilot", lines)[0]["content"]
    assert lines[0] in system.splitlines() and '"requires" on a block\'s line names the blocks it cannot work without.' in system


@pytest.mark.parametrize("shared", ["floor", "console"])
def test_a_pack_id_that_equals_a_block_id_is_refused(tmp_path, shared):
    root = _packs(_store(tmp_path, {shared: {"id": shared}}), {shared: {"id": shared}})
    with pytest.raises(store.StoreReadError, match=shared):
        store.block_lines(root)


@pytest.mark.parametrize("block_id, pack_id", [("floor", "floor_pack"), ("console", "console_pack")])
def test_a_store_without_a_shared_id_still_reads(tmp_path, block_id, pack_id):
    root = _packs(_store(tmp_path, {block_id: {"id": block_id}}), {pack_id: {"id": pack_id}})
    lines = store.block_lines(root)
    assert [line.split(":")[0] for line in lines] == [f"- {block_id}", f"- {pack_id} (pack)"]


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

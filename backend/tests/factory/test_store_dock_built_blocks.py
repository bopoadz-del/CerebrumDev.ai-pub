"""Store dock check 2 (build-from-scratch half): the Store's own block form.

Runs against the pinned Store checkout (CI sets CEREBRUM_BLOCKS_ROOT). The
conforming blocks are copied from the Store itself, chosen by the Store's own
audit, so no block name or key list is written here.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import app.factory.build.store_dock_blocks as dock_blocks
from tests.factory.blocks_root import real_blocks_root

STORE = real_blocks_root()
pytestmark = pytest.mark.skipif(STORE is None, reason="no pinned Store checkout")


def _clean_store_blocks(count: int):
    audit = dock_blocks.store_form_audit(STORE)
    found = []
    for folder in sorted((STORE / "block_registry").iterdir()):
        if folder.is_dir() and (folder / "block.json").is_file() and not audit(folder)["errors"]:
            found.append(folder)
            if len(found) == count:
                break
    assert len(found) == count, "the pinned Store has too few blocks its own audit passes"
    return found


def _ship(product: Path, capability_ids):
    for cid, src in zip(capability_ids, _clean_store_blocks(len(capability_ids))):
        shutil.copytree(src, product / "blocks" / cid, ignore=shutil.ignore_patterns("__pycache__"))


def _store_required_keys():
    import importlib.util

    path = STORE.joinpath(*dock_blocks.STORE_FORM_AUDIT)
    spec = importlib.util.spec_from_file_location("required_keys_probe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.REQUIRED_MANIFEST_KEYS)


@pytest.mark.parametrize("capability_ids", [("cap_one",), ("cap_one", "cap_two")])
def test_built_blocks_in_store_form_pass(tmp_path, capability_ids):
    _ship(tmp_path, capability_ids)
    cert = dock_blocks.certify_built(tmp_path, STORE, capability_ids)
    assert cert.ok
    assert cert.conforming == capability_ids
    assert cert.reasons == ()


@pytest.mark.parametrize("which", [0, -1])
def test_a_store_required_key_dropped_fails_naming_that_key(tmp_path, which):
    key = _store_required_keys()[which]
    _ship(tmp_path, ("cap_one", "cap_two"))
    manifest = tmp_path / "blocks" / "cap_two" / "block.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data.pop(key)
    manifest.write_text(json.dumps(data), encoding="utf-8")
    cert = dock_blocks.certify_built(tmp_path, STORE, ("cap_one", "cap_two"))
    assert not cert.ok
    assert cert.conforming == ("cap_one",)
    assert f"cap_two: missing required field: {key}" in cert.reasons


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("no_folder", "cap_one: ships no blocks/cap_one/block.json"),
        ("no_manifest", "cap_one: ships no blocks/cap_one/block.json"),
        ("no_adapter", "cap_one: missing block.py"),
    ],
)
def test_a_missing_part_fails_with_its_reason(tmp_path, damage, reason):
    _ship(tmp_path, ("cap_one", "cap_two"))
    folder = tmp_path / "blocks" / "cap_one"
    if damage == "no_folder":
        shutil.rmtree(folder)
    elif damage == "no_manifest":
        (folder / "block.json").unlink()
    else:
        (folder / "block.py").unlink()
    cert = dock_blocks.certify_built(tmp_path, STORE, ("cap_one", "cap_two"))
    assert not cert.ok
    assert reason in cert.reasons
    assert cert.conforming == ("cap_two",)


@pytest.mark.parametrize("capability_ids", [("cap_one",), ("cap_one", "cap_two")])
def test_no_store_audit_at_the_pinned_root_fails_every_capability(tmp_path, capability_ids):
    _ship(tmp_path / "product", capability_ids)
    bare_store = tmp_path / "store"
    (bare_store / "block_registry").mkdir(parents=True)
    cert = dock_blocks.certify_built(tmp_path / "product", bare_store, capability_ids)
    assert not cert.ok
    assert cert.conforming == ()
    assert len(cert.reasons) == len(capability_ids)
    assert all("the pinned Store has no block-form audit" in r for r in cert.reasons)

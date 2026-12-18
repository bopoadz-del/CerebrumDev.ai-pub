"""The Collector's block hash covers the files ``block.json`` declares, and
nothing else on disk: ``__pycache__``, ``.git`` and leftovers do not move it."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest

import app.factory.flow.collector as collector

DECLARED = ("block.json", "block.py", "Dockerfile")


def _canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _block(folder, *, block_py="def run():\n    return 1\n", dockerfile="FROM scratch\n"):
    """A block dir with a real ``block.json`` carrying the ``digests`` map the
    Store issues: the body digest for ``block.json`` and file digests for the
    other declared files."""
    folder.mkdir(parents=True)
    body = {
        "id": "declared_hash",
        "description": "hashes only the files it declares",
        "inputs": [{"name": "x"}],
        "outputs": [{"name": "y"}],
        "acceptance": ["x"],
    }
    (folder / "block.py").write_text(block_py, encoding="utf-8")
    (folder / "Dockerfile").write_text(dockerfile, encoding="utf-8")
    manifest = {
        **body,
        "digests": {
            "block.json": hashlib.sha256(_canonical(body)).hexdigest(),
            "block.py": hashlib.sha256(block_py.encode("utf-8")).hexdigest(),
            "Dockerfile": hashlib.sha256(dockerfile.encode("utf-8")).hexdigest(),
        },
        "signature": "test-signature",
    }
    (folder / "block.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return folder


def _hash_over(folder, names):
    digest = hashlib.sha256()
    for name in sorted(names):
        digest.update(name.encode("utf-8") + b"\0")
        digest.update((folder / name).read_bytes() + b"\0")
    return digest.hexdigest()


@pytest.mark.parametrize("body", ["def run():\n    return 1\n", "def run():\n    return 2\n"])
def test_a_clean_block_hashes_to_the_stable_hash_over_its_declared_files(tmp_path, body):
    block = _block(tmp_path / "clean", block_py=body)
    expected = _hash_over(block, DECLARED)
    assert collector.tree_sha256(block) == expected
    assert collector.tree_sha256(block) == expected


@pytest.mark.parametrize("body", ["def run():\n    return 1\n", "def run():\n    return 2\n"])
def test_undeclared_files_on_disk_do_not_change_the_hash(tmp_path, body):
    clean = _block(tmp_path / "clean", block_py=body)
    dirty = tmp_path / "dirty"
    shutil.copytree(clean, dirty)
    (dirty / "__pycache__").mkdir()
    (dirty / "__pycache__" / "x.pyc").write_bytes(b"\x00\x01\x02")
    (dirty / ".git").mkdir()
    (dirty / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (dirty / "extra.txt").write_text("not declared\n", encoding="utf-8")

    assert collector.tree_sha256(dirty) == collector.tree_sha256(clean)
    assert collector.tree_sha256(dirty) == _hash_over(clean, DECLARED)


def _append(folder, name):
    path = folder / name
    path.write_bytes(path.read_bytes() + b"\n# changed\n")


def _change_manifest(folder, name):
    path = folder / name
    data = json.loads(path.read_text(encoding="utf-8"))
    data["description"] = "changed description"
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "name, mutate",
    [("block.py", _append), ("Dockerfile", _append), ("block.json", _change_manifest)],
    ids=["block.py", "Dockerfile", "block.json"],
)
def test_changing_a_declared_file_changes_the_hash(tmp_path, name, mutate):
    clean = _block(tmp_path / "clean")
    changed = tmp_path / "changed"
    shutil.copytree(clean, changed)
    mutate(changed, name)
    assert collector.tree_sha256(changed) != collector.tree_sha256(clean)


@pytest.mark.parametrize("body", ["A = 1\n", "B = 2\n"])
def test_a_folder_without_declared_digests_still_hashes_every_file(tmp_path, body):
    folder = tmp_path / "legacy"
    folder.mkdir()
    (folder / "block.json").write_text(json.dumps({"id": "legacy"}), encoding="utf-8")
    (folder / "block.py").write_text(body, encoding="utf-8")
    assert collector.tree_sha256(folder) == _hash_over(folder, ("block.json", "block.py"))

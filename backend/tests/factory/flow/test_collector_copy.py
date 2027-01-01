"""The Collector copies a Store block's declared files only."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import app.factory.flow.collector as collector
from app.factory.flow.architect_order import validate_order
from app.factory.flow.store import CERTIFICATE, MANIFEST, REGISTRY
from tests.factory.flow.store_certificates import certify

BLOCK_ID = "alpha"
DECLARED = ("block.json", "block.py", "Dockerfile")
CODE = b"def run(x):\n    return x\n"
DOCKERFILE = b"FROM scratch\n"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _store_block(
    root: Path,
    *,
    code: bytes = CODE,
    dockerfile: bytes = DOCKERFILE,
    extras: tuple[str, ...] | None = None,
) -> Path:
    """A Store-shaped block: the three files its digests map declares, and
    optionally the artifacts a Store folder on disk carries beside them."""
    folder = root / REGISTRY / BLOCK_ID
    folder.mkdir(parents=True)
    manifest = {
        "id": BLOCK_ID,
        "description": "does alpha",
        "inputs": [],
        "outputs": [],
        "acceptance": ["x"],
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["digests"] = {
        MANIFEST: _digest(canonical),
        "block.py": _digest(code),
        "Dockerfile": _digest(dockerfile),
    }
    (folder / "block.py").write_bytes(code)
    (folder / "Dockerfile").write_bytes(dockerfile)
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    certify(folder)
    for name in extras or ():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"not declared\n")
    return folder


def _order():
    return validate_order({
        "level": "prototype",
        "product_name": "P",
        "capabilities": [{
            "id": "c1",
            "description": "d",
            "origin": "architect",
            "blocks": [{"block_id": BLOCK_ID, "usage": "whole", "suggestion": ""}],
        }],
    })


def _files(folder: Path):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


@pytest.mark.parametrize("code, dockerfile", [
    (b"def run(x):\n    return x\n", b"FROM scratch\n"),
    (b"def run(y):\n    return [y, 2]\n", b"FROM scratch AS build\n"),
])
def test_a_store_block_copies_its_declared_files_byte_equal(tmp_path, code, dockerfile):
    store = tmp_path / "store"
    source = _store_block(store, code=code, dockerfile=dockerfile)
    ws = tmp_path / "ws"
    got = collector.collect(_order(), store, ws)
    dest = ws / collector.VENDOR_RELPATH / BLOCK_ID

    assert sorted(got.pulled) == [BLOCK_ID]
    assert _files(dest) == sorted(DECLARED)
    for name in DECLARED:
        assert (dest / name).read_bytes() == (source / name).read_bytes()
    assert got.pulled[BLOCK_ID]["sha256"] == collector.tree_sha256(dest)


@pytest.mark.parametrize("extras", [
    ("__pycache__/x.pyc", ".git/config", "extra.txt"),
    ("__pycache__/block.cpython-311.pyc", ".git/HEAD", "notes.md"),
])
def test_undeclared_store_files_are_not_copied(tmp_path, extras):
    store = tmp_path / "store"
    source = _store_block(store, extras=extras)
    ws = tmp_path / "ws"
    got = collector.collect(_order(), store, ws)
    dest = ws / collector.VENDOR_RELPATH / BLOCK_ID

    assert _files(source) == sorted([*DECLARED, CERTIFICATE, *extras])
    assert _files(dest) == sorted(DECLARED)
    for name in extras:
        assert not (dest / name).exists()
        assert not (dest / Path(name).parts[0]).exists()
    assert got.pulled[BLOCK_ID]["sha256"] == collector.tree_sha256(dest)


def test_a_declared_path_outside_the_block_is_refused(tmp_path):
    store = tmp_path / "store"
    source = _store_block(store)
    manifest = json.loads((source / MANIFEST).read_text(encoding="utf-8"))
    manifest["digests"]["../outside.txt"] = "0" * 64
    (source / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")

    with pytest.raises(collector.CollectError, match="not a file inside the block"):
        collector.collect(_order(), store, tmp_path / "ws")


def test_a_declared_file_absent_from_the_store_is_refused(tmp_path):
    store = tmp_path / "store"
    source = _store_block(store)
    (source / "Dockerfile").unlink()

    with pytest.raises(collector.CollectError, match="no such file"):
        collector.collect(_order(), store, tmp_path / "ws")

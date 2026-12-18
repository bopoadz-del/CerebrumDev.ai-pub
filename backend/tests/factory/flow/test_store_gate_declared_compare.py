"""The Store gate's block certificate compares what the Collector copied, not
every file of the Store folder (Order 1 follow-up, 18 Dec 2026).

Since #438/#439 the Collector hashes and copies only the files a block's
``block.json`` declares under ``digests`` (a pack with no digests is copied
whole, less bytecode caches and ``.git``). So the Store side of the comparison
must be that same copied set -- an undeclared cache the Store working copy
carries is not a difference. The fetched side stays every file in the vendored
copy, so a declared file the Writer changed or deleted, or a file it added
inside the block, still fails the certificate.

Every value case runs on two different blocks or packs (CI-M-b)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.factory.flow.collector import _pack_copy_files, copied_files
from app.factory.flow.store_gate import FAILED, PASSED, _compare_fetched, check_block_certificate

FILES_A = {"block.py": "A = 1\n", "handler.py": "def h():\n    return 1\n"}
FILES_B = {"core.py": "X = 2\n", "sub/util.py": "Y = 3\n", "block.py": "Z = 4\n"}
PACK_A = {"page.html": "<p>a</p>\n"}
PACK_B = {"a.css": "x{}\n", "js/app.js": "console.log(1)\n"}


def _write(folder: Path, files: dict, *, block_id="blk", declared: bool, extra: dict | None = None) -> Path:
    """Write a Store folder. ``declared`` → a ``block.json`` whose ``digests``
    map lists every file (plus itself): a block. Not ``declared`` → no
    ``block.json``: a pack. ``extra`` files are written but never declared."""
    folder.mkdir(parents=True, exist_ok=True)
    if declared:
        digests = {name: "0" * 64 for name in files}
        digests["block.json"] = "0" * 64
        (folder / "block.json").write_text(
            json.dumps({"id": block_id, "digests": digests}), encoding="utf-8"
        )
    for name, body in {**files, **(extra or {})}.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return folder


def _clean_copy(source: Path, dest: Path, files: dict, *, block_id="blk", declared: bool) -> Path:
    """The copy the Collector would make: the declared files (block.json + the
    files) for a block, or the files for a pack -- never the undeclared extras."""
    return _write(dest, files, block_id=block_id, declared=declared)


def _passes(entry: dict) -> bool:
    return check_block_certificate({"fetched": [entry], "scratch": []}).state == PASSED


@pytest.mark.parametrize("files", [FILES_A, FILES_B])
def test_an_undeclared_file_on_the_store_side_is_not_a_difference(tmp_path, files):
    # Both a cache and a plain undeclared file: the Store side is the declared
    # set, so neither counts -- a declared-only copy stays identical.
    source = _write(tmp_path / "store", files, declared=True,
                    extra={"__pycache__/block.cpython-311.pyc": "bytecode", "NOTES.md": "undeclared\n"})
    vendored = _clean_copy(source, tmp_path / "vendored", files, declared=True)
    entry = _compare_fetched("blk", vendored, source)
    assert entry["identical"] is True and entry["differs"] == []
    assert _passes(entry) and check_block_certificate({"fetched": [entry], "scratch": []}).state != FAILED


@pytest.mark.parametrize("files", [FILES_A, FILES_B])
def test_copied_files_for_a_block_is_the_declared_set_only(tmp_path, files):
    # The one definition: a block's copied set is its digests files (plus
    # block.json), never an undeclared file (cache or otherwise).
    source = _write(tmp_path / "blk", files, declared=True,
                    extra={"NOTES.md": "undeclared\n", "__pycache__/z.pyc": "bytecode"})
    got = {p.relative_to(source).as_posix() for p in copied_files(source)}
    assert got == set(files) | {"block.json"}


@pytest.mark.parametrize("files", [PACK_A, PACK_B])
def test_pack_copy_files_keeps_content_and_drops_caches_and_git(tmp_path, files):
    # A pack's copied set is every file less the bytecode caches and .git.
    source = _write(tmp_path / "pk", files, declared=False,
                    extra={"__pycache__/x.pyc": "b", "sub/__pycache__/y.pyc": "b", ".git/HEAD": "ref\n"})
    got = {p.relative_to(source).as_posix() for p in _pack_copy_files(source)}
    assert got == set(files)


@pytest.mark.parametrize("files", [FILES_A, FILES_B])
def test_a_declared_file_changed_in_the_copy_fails_and_is_named(tmp_path, files):
    source = _write(tmp_path / "store", files, declared=True)
    vendored = _clean_copy(source, tmp_path / "vendored", files, declared=True)
    name = next(iter(files))
    (vendored / name).write_text("TAMPERED\n", encoding="utf-8")
    entry = _compare_fetched("blk", vendored, source)
    assert entry["identical"] is False and f"{name}: changed" in entry["differs"]
    assert not _passes(entry)


@pytest.mark.parametrize("files", [FILES_A, FILES_B])
def test_a_declared_file_missing_from_the_copy_fails_and_is_named(tmp_path, files):
    source = _write(tmp_path / "store", files, declared=True)
    vendored = _clean_copy(source, tmp_path / "vendored", files, declared=True)
    name = next(iter(files))
    (vendored / name).unlink()
    entry = _compare_fetched("blk", vendored, source)
    assert entry["identical"] is False and f"{name}: missing" in entry["differs"]
    assert not _passes(entry)


@pytest.mark.parametrize("files", [FILES_A, FILES_B])
def test_a_file_the_writer_added_inside_the_block_fails_and_is_named(tmp_path, files):
    source = _write(tmp_path / "store", files, declared=True)
    vendored = _clean_copy(source, tmp_path / "vendored", files, declared=True)
    (vendored / "added_by_writer.py").write_text("sneaky = 1\n", encoding="utf-8")
    entry = _compare_fetched("blk", vendored, source)
    assert entry["identical"] is False and "added_by_writer.py: extra" in entry["differs"]
    assert not _passes(entry)


@pytest.mark.parametrize("files", [PACK_A, PACK_B])
def test_a_pack_ignores_a_store_cache_but_catches_a_changed_file(tmp_path, files):
    source = _write(tmp_path / "store", files, declared=False,
                    extra={"__pycache__/x.pyc": "bytecode", ".git/HEAD": "ref: x\n"})
    vendored = _clean_copy(source, tmp_path / "vendored", files, declared=False)
    clean = _compare_fetched("pk", vendored, source)
    assert clean["identical"] is True and clean["differs"] == []
    name = next(iter(files))
    (vendored / name).write_text("TAMPERED\n", encoding="utf-8")
    changed = _compare_fetched("pk", vendored, source)
    assert changed["identical"] is False and f"{name}: changed" in changed["differs"]

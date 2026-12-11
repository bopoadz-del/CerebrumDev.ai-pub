"""``strict_block_hash``: raw bytes, every file on disk (owner's ruling, 12 Dec).

A changed line ending, an added file, a renamed file or bytes moved between
two files all change the hash; only ``__pycache__`` folders are left out.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import app.factory.build.block_strict_hash as strict

TREES = {
    "one_file": {"block.py": b"def execute(x):\n    return x + 1\n"},
    "nested": {
        "block.json": b'{"name": "probe_block"}\n',
        "block.py": b"def execute(rows):\n    return sorted(rows)\n",
        "helpers/util.py": b"K = 3\n",
    },
}


def _write(root: Path, files) -> Path:
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root


@pytest.mark.parametrize("name", sorted(TREES))
def test_identical_trees_give_the_same_hash(tmp_path, name):
    a = strict.strict_block_hash(_write(tmp_path / "a", TREES[name]))
    b = strict.strict_block_hash(_write(tmp_path / "b", TREES[name]))
    assert a == b
    assert a.startswith("sha256:") and len(a) == len("sha256:") + 64


@pytest.mark.parametrize(
    ("rel", "lf"),
    [("block.py", b"A = 1\nB = 2\n"), ("helpers/util.py", b"K = 3\n")],
)
def test_lf_and_crlf_content_differ(tmp_path, rel, lf):
    a = strict.strict_block_hash(_write(tmp_path / "lf", {rel: lf}))
    b = strict.strict_block_hash(_write(tmp_path / "crlf", {rel: lf.replace(b"\n", b"\r\n")}))
    assert a != b


@pytest.mark.parametrize(("name", "extra"), [("one_file", "extra.py"), ("nested", "helpers/more.py")])
def test_an_extra_file_differs(tmp_path, name, extra):
    a = strict.strict_block_hash(_write(tmp_path / "a", TREES[name]))
    b = strict.strict_block_hash(_write(tmp_path / "b", {**TREES[name], extra: b""}))
    assert a != b


@pytest.mark.parametrize(("old", "new"), [("block.py", "block2.py"), ("helpers/util.py", "util.py")])
def test_a_renamed_file_differs(tmp_path, old, new):
    files = TREES["nested"]
    renamed = {(new if rel == old else rel): data for rel, data in files.items()}
    a = strict.strict_block_hash(_write(tmp_path / "a", files))
    b = strict.strict_block_hash(_write(tmp_path / "b", renamed))
    assert a != b


@pytest.mark.parametrize(
    ("first", "second"),
    [((b"ab", b"c"), (b"a", b"bc")), ((b"", b"xyz"), (b"xyz", b""))],
)
def test_moving_bytes_between_two_files_differs(tmp_path, first, second):
    # Same concatenated bytes, same names: only the length framing tells them apart.
    a = strict.strict_block_hash(_write(tmp_path / "a", {"p.py": first[0], "q.py": first[1]}))
    b = strict.strict_block_hash(_write(tmp_path / "b", {"p.py": second[0], "q.py": second[1]}))
    assert a != b


@pytest.mark.parametrize("cache_rel", ["__pycache__/block.cpython-312.pyc", "helpers/__pycache__/util.cpython-311.pyc"])
def test_pycache_content_is_ignored(tmp_path, cache_rel):
    clean = strict.strict_block_hash(_write(tmp_path / "a", TREES["nested"]))
    cached = strict.strict_block_hash(_write(tmp_path / "b", {**TREES["nested"], cache_rel: b"\x00compiled"}))
    assert clean == cached


@pytest.mark.parametrize("shape", ["missing", "a_file", "a_link_to_a_folder"])
def test_a_folder_that_is_not_a_directory_raises_with_its_path(tmp_path, shape):
    target = tmp_path / "probe"
    if shape == "a_file":
        target.write_bytes(b"x")
    elif shape == "a_link_to_a_folder":
        _write(tmp_path / "real", TREES["one_file"])
        os.symlink(tmp_path / "real", target, target_is_directory=True)
    with pytest.raises(strict.BlockStrictHashError) as err:
        strict.strict_block_hash(target)
    assert str(target) in err.value.reason


@pytest.mark.parametrize(("link_rel", "is_dir"), [("link.py", False), ("helpers/linked", True)])
def test_an_entry_neither_file_nor_folder_raises_with_its_path(tmp_path, link_rel, is_dir):
    root = _write(tmp_path / "block", TREES["nested"])
    pointee = root / ("helpers" if is_dir else "block.py")
    os.symlink(pointee, root / link_rel, target_is_directory=is_dir)
    with pytest.raises(strict.BlockStrictHashError) as err:
        strict.strict_block_hash(root)
    assert link_rel in err.value.reason
    assert "neither a regular file nor a directory" in err.value.reason

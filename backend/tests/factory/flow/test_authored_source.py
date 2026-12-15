"""What ``app.factory.flow.codewhale_worker.iter_authored_source`` counts as the
Writer's own source, on a whole product tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.flow.codewhale_worker import iter_authored_source
from app.factory.flow.factory_owned import OWNED_RELPATHS


def _write(root: Path, rel: str, data: bytes = b"x = 1\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.mark.parametrize(
    "source, ignored",
    [(["app/main.py", "tests/test_main.py"], "build"), (["web/src/a.ts", "tools/run.sh", "README.md"], "out")],
)
def test_only_the_writers_own_files_are_counted(tmp_path, source, ignored):
    for rel in source:
        _write(tmp_path, rel)
    _write(tmp_path, ".gitignore", f"{ignored}/\n".encode())
    for rel in (
        f"{ignored}/bundle.js",
        "lib/__pycache__/m.cpython-311.pyc",
        "lib/stray.pyc",
        ".pytest_cache/v/cache/lastfailed",
        ".venv/lib/site.py",
        "venv/lib/site.py",
        ".mypy_cache/a.json",
        ".ruff_cache/a",
    ):
        _write(tmp_path, rel)
    for owned in OWNED_RELPATHS:
        _write(tmp_path, f"{owned.as_posix()}/part/file.py")
    _write(tmp_path, "local.sqlite", b"SQLite format 3\x00rest")

    assert sorted(iter_authored_source(tmp_path)) == sorted([*source, ".gitignore"])

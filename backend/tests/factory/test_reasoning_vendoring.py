"""The reasoning socket goes into a product without a kit, and says so.

The Store holds no reasoning kit any more: what the kits said is in its teaching
packs. The emitted kernel then refuses every figure, and the build log names why.
"""
from __future__ import annotations

import importlib
import logging
import pathlib
import sys
import types

import pytest

from app.factory.build import reasoning_socket, roles_handlers
from tests.factory.blocks_root import real_blocks_root

FILES = [f"app/reasoning/{name}.py" for name in ("__init__", "kernel", "host", "pending", "routes")]


class FakeWorkspace:
    """Writes what the build writes, so a test can import it."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root

    def write_text(self, relative, body: str) -> None:
        target = self.root / pathlib.Path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")


def _ctx(root: pathlib.Path, vertical) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        workspace=FakeWorkspace(root), blueprint=types.SimpleNamespace(vertical=vertical), plan=None)


def test_the_pinned_store_holds_no_reasoning_kit():
    """Where this fails, the Store has kits again and the socket must carry them."""
    root = real_blocks_root()
    if root is None:
        pytest.fail("no Store checkout: set CEREBRUM_BLOCKS_ROOT")
    assert not sorted((root / "app" / "blocks").glob("*/invariants.yaml"))


@pytest.mark.parametrize("vertical", ["rail", None])
def test_the_socket_is_written_without_a_kit_and_the_log_says_why(tmp_path, caplog, vertical):
    with caplog.at_level(logging.ERROR):
        roles_handlers._emit_reasoning_socket(_ctx(tmp_path, vertical))
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert written == sorted(FILES)
    assert "5 files) with NO KIT: the Store holds none" in caplog.text
    assert "refuse every figure" in caplog.text


@pytest.mark.parametrize("vertical", ["rail", "fitout"])
def test_a_platform_without_a_kit_refuses_every_figure(tmp_path, monkeypatch, vertical):
    assert reasoning_socket.emit(_ctx(tmp_path, vertical)) == FILES
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        monkeypatch.delitem(sys.modules, name)
    module = importlib.import_module("app.reasoning.kernel")
    assert module.kernel.enabled is False and module.kernel.disabled_reason
    figure = module.Figure(quantity="rate", value=2500, unit="currency_per_m2")
    assert module.kernel.answer_time([figure]).verdict == "refused"

"""Runs the Store blocks this product carries, as the Store wrote them.

    from factory_stamped.store_blocks import arun, load, run

    run("<block id>", input={...})          the answer of the block; what its program says goes beside ``input``
    await arun("<block id>", input={...})   the same from an ``async def`` route: the call runs on a thread of its own
    load("<block id>")                      the block's module

A call waits until the block is done. On the thread of a running event loop that wait would hold every other
request the server has, so ``run`` refuses there and says to write ``await arun(...)``.

The Store's code calls its own package ``app``, and a product may have one of that name too. The Store's files stand
unchanged in ``vendor/store`` and are loaded as ``cerebrum_store.app``: only their own ``import app`` lines are answered
from there, so neither ``app`` ever stands in for the other.
"""

from __future__ import annotations

import asyncio
import builtins
import importlib
import inspect
import sys
from collections.abc import Iterator, Mapping
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

_ROOT = Path(__file__).resolve().parents[1] / "vendor" / "store"
_NAME = "cerebrum_store"
_TOPS = frozenset(("app", "block_registry"))
ON_THE_LOOP = ("run() was called on the server's own thread and would hold every other request: "
               "from an async route write `await arun(...)`")


def _import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    """What an ``import`` line of a Store file does."""
    top = name.partition(".")[0]
    if level or top not in _TOPS:
        return builtins.__import__(name, globals, locals, fromlist, level)
    if fromlist:
        return builtins.__import__(f"{_NAME}.{name}", globals, locals, fromlist, 0)
    importlib.import_module(f"{_NAME}.{name}")
    return sys.modules[f"{_NAME}.{top}"]


class _Loader(SourceFileLoader):
    def exec_module(self, module: ModuleType) -> None:
        module.__dict__["__builtins__"] = {**vars(builtins), "__import__": _import}
        super().exec_module(module)


class _Finder:
    @staticmethod
    def find_spec(fullname: str, path: Any = None, target: Any = None) -> Any:
        if not fullname.startswith(_NAME + "."):
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is not None and isinstance(spec.loader, SourceFileLoader):
            spec.loader = _Loader(spec.loader.name, spec.loader.path)
        return spec


class _Blocks(Mapping):
    """The Store's table of its blocks, of those that are here: a block's class, loaded when it is asked for."""

    def __getitem__(self, name: str) -> type:
        if name not in self:
            raise KeyError(name)
        base = importlib.import_module(f"{_NAME}.app.core.universal_base").UniversalBlock
        module = importlib.import_module(f"{_NAME}.app.blocks.{name}")
        for _, found in inspect.getmembers(module, inspect.isclass):
            if issubclass(found, base) and found.__module__.startswith(module.__name__):
                return found
        raise KeyError(name)

    def __contains__(self, name: object) -> bool:
        return name in set(self)

    def __iter__(self) -> Iterator[str]:
        return iter(sorted({p.stem for p in (_ROOT / "app" / "blocks").iterdir() if not p.name.startswith("_")}))

    def __len__(self) -> int:
        return len(set(self))


_top = ModuleType(_NAME)
_top.__path__ = [str(_ROOT)]
sys.modules[_NAME] = _top
sys.meta_path.insert(0, _Finder)
if (_ROOT / "app" / "blocks").is_dir():
    _blocks = importlib.import_module(f"{_NAME}.app.blocks")
    _blocks.BLOCK_REGISTRY = _Blocks()
    _blocks.get_block = _blocks.BLOCK_REGISTRY.get


def load(block_id: str) -> ModuleType:
    return importlib.import_module(f"{_NAME}.block_registry.{block_id}.block")


def run(block_id: str, /, **said: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:  # no event loop runs on this thread: waiting holds nobody else
        return load(block_id).run(**said)
    raise RuntimeError(ON_THE_LOOP)


async def arun(block_id: str, /, **said: Any) -> Any:
    """``run`` on a thread of its own, so the event loop goes on serving while the block works."""
    return await asyncio.to_thread(run, block_id, **said)

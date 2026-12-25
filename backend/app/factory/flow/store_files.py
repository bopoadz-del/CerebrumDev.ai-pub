"""The Store files the pulled blocks run on, beside each block's own folder.

A block's code calls the Store's package ``app`` and at times another block's
folder. Its certificate lists the files it was tested with. From these and the
block's own files the imports are followed, and a data file under ``app/`` goes
along when a copied file names it. Nothing here refuses: what is not there, or
cannot be read, is a word on the block's line.

Two things are left out. An import the code can do without, in a ``try`` that
takes its failure, is not followed. The Store's table of its blocks would bring
all of them; the loader (``flow_store_blocks``) has its own.
"""

from __future__ import annotations

import ast
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from packaging.utils import canonicalize_name

from app.factory.flow.factory_stamp import requirements_in
from app.factory.flow.store import REGISTRY

CODE = "app"
TABLE = "app/blocks/__init__.py"
CERTIFICATE = "certificate.json"
#: An ``except`` that names one of these takes the failure of an import.
TAKES_IT = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})


@dataclass
class _Read:
    """What one Python file asks for."""

    files: Set[str] = field(default_factory=set)  # Store files it imports
    outside: Set[str] = field(default_factory=set)  # modules it imports that the Store does not have
    can_use: Set[str] = field(default_factory=set)  # the same, in a ``try`` that takes the failure
    words: Set[str] = field(default_factory=set)  # the last part of each text in it: a file's name, maybe
    unread: str = ""


def _spared(tree: ast.AST) -> Set[int]:
    """The nodes whose import may fail: in a ``try`` that takes it, or for a type checker only."""
    spared: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            taken = any(
                h.type is None or any(isinstance(n, ast.Name) and n.id in TAKES_IT for n in ast.walk(h.type))
                for h in node.handlers
            )
        else:
            taken = isinstance(node, ast.If) and any(
                "TYPE_CHECKING" in (getattr(n, "id", ""), getattr(n, "attr", "")) for n in ast.walk(node.test)
            )
        if taken:
            spared.update(id(inner) for part in node.body for inner in ast.walk(part))
    return spared


class _Store:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._reads: Dict[str, _Read] = {}
        #: By their names as they are written: a disk may take ``ACTIONS.py`` for ``actions.py``.
        self.files = {path.relative_to(self.root).as_posix() for top in (CODE, REGISTRY)
                      for path in (self.root / top).rglob("*") if path.is_file() and "__pycache__" not in path.parts}
        self._folders = {folder.as_posix() for rel in self.files for folder in PurePosixPath(rel).parents}
        self._data: Dict[str, Set[str]] = defaultdict(set)
        for rel in self.files:
            if rel.startswith(f"{CODE}/") and not rel.endswith(".py"):
                self._data[PurePosixPath(rel).name].add(rel)

    def _module(self, name: str) -> Optional[str]:
        path = name.replace(".", "/")
        return next((rel for rel in (f"{path}.py", f"{path}/__init__.py") if rel in self.files), None)

    def _beside(self, rel: str, top: str) -> bool:
        """The module stands in the block's own folder, which the block puts on the path."""
        folders = PurePosixPath(rel).parents[:-2]
        return rel.startswith(f"{REGISTRY}/") and any(
            f"{folder}/{top}" in self._folders or f"{folder}/{top}.py" in self.files for folder in folders
        )

    def read(self, rel: str) -> _Read:
        if rel not in self._reads:
            self._reads[rel] = self._read(rel)
        return self._reads[rel]

    def _read(self, rel: str) -> _Read:
        try:
            tree = ast.parse((self.root / rel).read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError, ValueError) as exc:
            return _Read(unread=type(exc).__name__)
        found, spared, here = _Read(), _spared(tree), PurePosixPath(rel).parent.parts
        for node in ast.walk(tree):
            asked: List[List[str]] = []
            if isinstance(node, ast.Import):
                asked = [[alias.name] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                above = here[: len(here) - node.level + 1] if node.level else ()
                base = ".".join([*above, *filter(None, [node.module])])
                asked = [[base, *(f"{base}.{alias.name}" for alias in node.names)]]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.words.add(node.value.rsplit("/", 1)[-1])
            for names in asked:
                files, top = set(filter(None, map(self._module, names))), names[0].partition(".")[0]
                if files:
                    if id(node) not in spared:
                        found.files |= files - {TABLE}
                elif not getattr(node, "level", 0) and top not in sys.stdlib_module_names and not self._beside(rel, top):
                    (found.can_use if id(node) in spared else found.outside).add(names[0])
        return found

    def closed(self, start: Iterable[str]) -> Set[str]:
        """*start*, and every file those import."""
        seen, todo = set(start), list(start)
        while todo:
            rel = todo.pop()
            new = (self.read(rel).files if rel.endswith(".py") else set()) - seen
            seen |= new
            todo += new
        return seen

    def named_data(self, files: Iterable[str]) -> Set[str]:
        code = [rel for rel in files if rel.startswith(f"{CODE}/") and rel.endswith(".py")]
        return {data for rel in code for word in self.read(rel).words for data in self._data.get(word, ())}


def _texts(value: Any) -> List[str]:
    return [text for text in value if isinstance(text, str)] if isinstance(value, list) else []


def _certificate(store: _Store, folder: str) -> Tuple[Set[str], List[str], List[str]]:
    """The files a block's certificate lists, the packages it names, and what is amiss with it."""
    try:
        said = json.loads((store.root / folder / CERTIFICATE).read_text(encoding="utf-8"))
        listed, packages = _texts(said["files"]), _texts(said.get("packages"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set(), [], ["no certificate lists the Store files it runs on"]
    lost = [rel for rel in listed if rel not in store.files]
    notes = [f"not in the Store, though its certificate lists it: {', '.join(lost)}"] if lost else []
    return set(listed) - {*lost, TABLE}, packages, notes


def _packages(store: _Store, files: Iterable[str], named: List[str]) -> List[str]:
    """The packages the certificate and the copied requirements files name; one
    named without a version is left out where another line gives its bounds."""
    texts = list(named)
    for rel in files:
        if PurePosixPath(rel).match("requirements*.txt"):
            texts.append((store.root / rel).read_text(encoding="utf-8-sig", errors="replace"))
    found = {str(one): one for one in requirements_in("\n".join(texts))}
    bounded = {canonicalize_name(one.name) for one in found.values() if one.specifier}
    return sorted(text for text, one in found.items() if one.specifier or canonicalize_name(one.name) not in bounded)


def running_files(store_root: Path, blocks: Mapping[str, Tuple[Path, Mapping[str, Any]]]) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    """The Store files these blocks run on together, and for each block what its
    line says of them. ``blocks``: id -> its folder in the Store and its card."""
    store = _Store(store_root)
    own: Dict[str, Set[str]] = {}
    certified: Dict[str, Tuple[Set[str], List[str], List[str]]] = {}
    for block_id, (source, card) in blocks.items():
        folder = Path(source).relative_to(store.root).as_posix()
        certified[block_id] = _certificate(store, folder)
        own[block_id] = store.closed({f"{folder}/{name}" for name in card["digests"]} | certified[block_id][0])
    together = set().union(*own.values())
    # A package's own file runs before any module under it, also when another block brought it.
    packages = {PurePosixPath(rel).parent: rel for rel in together if PurePosixPath(rel).name == "__init__.py"}
    facts: Dict[str, Dict[str, Any]] = {}
    for block_id, files in own.items():
        above = {packages[folder] for rel in files for folder in PurePosixPath(rel).parents if folder in packages}
        ran = store.closed(files | above)
        reads = {rel: store.read(rel) for rel in ran if rel.endswith(".py")}
        named = _packages(store, ran, certified[block_id][1])
        known = {canonicalize_name(one.name) for one in requirements_in("\n".join(named))}
        outside = {name for read in reads.values() for name in read.outside}
        can_use = {name.partition(".")[0] for read in reads.values() for name in read.can_use}
        folder = f"{Path(blocks[block_id][0]).relative_to(store.root).as_posix()}/"
        facts[block_id] = {
            "imports_outside": sorted(name for name in outside if canonicalize_name(name.partition(".")[0]) not in known),
            "can_use": sorted(can_use - known - {name.partition(".")[0] for name in outside}),
            "packages": named,
            "unread": sorted(f"{rel.removeprefix(folder)} ({read.unread})" for rel, read in reads.items() if read.unread),
            "notes": certified[block_id][2],
        }
    return sorted(together | store.named_data(together)), facts

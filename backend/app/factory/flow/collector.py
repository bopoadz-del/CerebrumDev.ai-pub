"""Step 3, the Collector and the Cloner (merged): check every block the
Architect suggested against the Store and pull the ones it has.

A suggested block the Store has is copied into
``<workspace>/vendor/blocks/<id>/`` with only the files its ``block.json``
declares in its ``digests`` map, and with the hash of its files, so the Store
gate can later prove it was not changed. A Store block is taken by its
certificate (``store.not_taken``): one without a ``certificate.json``, whose
verdict is not a pass, whose card says it is not cleared for the Factory, or
whose certificate is for a level below the order's, is not copied and goes on
the "Build from Scratch" list with the reason. A suggested pack the Store has is
copied whole (less bytecode caches) into ``<workspace>/vendor/packs/<id>/``
and recorded under ``packs``: a pack is suggested like any block and pulled like any
block, never forced by code. A suggestion the Store holds neither as a block
nor as a pack goes on the "Build from Scratch" list; nothing halts. A block
marked ``none`` is listed in the manifest and never pulled. A Store that
holds one id as both a block and a pack is refused by the Store reader
before anything is pulled, so the Collector never has to choose between the
two. A Store block
whose ``block.json`` carries no non-empty ``digests`` map is refused before
anything is hashed or copied, with the block id named: the Collector never
falls back to copying a block the Store publishes no digests for. For each
pulled pack the collection also records, as facts, what its Python files import
from outside its folder.

The Store files the pulled blocks run on (``store_files``) are copied once, as
they are, into ``<workspace>/vendor/store/``, each with its hash in the
collection, and each block's entry says what it needs that is not among them.

After the pulls the Factory's own files are stamped into the workspace
(``factory_stamp.stamp``), at the order's level and with the country and
currency the order carries.
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence

from app.factory.flow.architect_order import ArchitectOrder, Usage
from app.factory.flow.factory_stamp import STORE_RELPATH, stamp
from app.factory.flow.store import certified, not_taken, read_blocks, read_certificate, read_packs, refuse_shared_ids
from app.factory.flow.store_files import running_files

VENDOR_RELPATH = Path("vendor") / "blocks"
PACKS_VENDOR_RELPATH = Path("vendor") / "packs"
COLLECTION_RELPATH = Path("docs") / "BLOCKS_COLLECTED.json"
NO_SUGGESTION = "(none given)"
NOT_IN_STORE = "(Not in the Store: it is on the Build from Scratch list.)"
NOT_TAKEN = "(In the Store, not taken: {why}. It is on the Build from Scratch list.)"


class CollectError(RuntimeError):
    """A Store block could not be copied into the workspace."""


@dataclass(frozen=True)
class BlockUse:
    capability_id: str
    block_id: str
    usage: Usage
    suggestion: str

    def manifest_line(self, from_scratch: bool = False, not_taken_why: str = "") -> str:
        """The locked manifest form. A block the Store does not hold says so, and
        one it holds and that was not taken says why, so the manifest and the
        Build from Scratch list agree."""
        suggestion = " ".join(self.suggestion.split()) or NO_SUGGESTION
        held = f" {NOT_TAKEN.format(why=not_taken_why)}" if from_scratch and not_taken_why else f" {NOT_IN_STORE}" if from_scratch else ""
        return f"Block: {self.block_id}. Usage: {self.usage.value}. Suggestion: {suggestion}{held}"


@dataclass
class Collection:
    uses: List[BlockUse]
    pulled: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    packs: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    from_scratch: List[str] = field(default_factory=list)
    store_files: Dict[str, str] = field(default_factory=dict)  # path under vendor/store -> sha256
    #: The Store blocks that were not taken, each with why (``store.not_taken``); each is on ``from_scratch``.
    not_taken: Dict[str, str] = field(default_factory=dict)

    def manifest_lines(self) -> List[str]:
        """One line per suggestion, in the order's order; a line said twice is
        kept once."""
        scratch = set(self.from_scratch)
        return list(dict.fromkeys(
            use.manifest_line(use.usage is not Usage.none and use.block_id in scratch, self.not_taken.get(use.block_id, ""))
            for use in self.uses
        ))

    def as_json(self) -> Dict[str, Any]:
        return {
            "pulled": self.pulled,
            "packs": self.packs,
            "from_scratch": self.from_scratch,
            "store_files": self.store_files,
            "not_taken": self.not_taken,
            "manifest": self.manifest_lines(),
        }


def block_uses(order: ArchitectOrder) -> List[BlockUse]:
    return [
        BlockUse(cap.id, block.block_id, block.usage, block.suggestion)
        for cap in order.capabilities
        for block in cap.blocks
    ]


def _declared_files(folder: Path) -> Optional[List[Path]]:
    """The files ``block.json``'s ``digests`` map declares, or ``None`` when
    the folder has no manifest or declares no digests (a pack, or a legacy
    block): then every file is hashed, as before. Names that would leave the
    folder are ignored."""
    try:
        data = json.loads((Path(folder) / "block.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    digests = data.get("digests") if isinstance(data, dict) else None
    if not isinstance(digests, dict) or not digests:
        return None
    paths: List[Path] = []
    for name in digests:
        if not isinstance(name, str):
            continue
        rel = PurePosixPath(name.replace("\\", "/"))
        if rel.is_absolute() or ".." in rel.parts:
            continue
        paths.append(Path(folder) / rel)
    return paths


def tree_sha256(folder: Path) -> str:
    """One hash over the block's declared files' relative paths and bytes, in
    path order. A block declares its files in ``block.json``'s ``digests``
    map, so undeclared files (``__pycache__``, ``*.pyc``, ``.git``, extras)
    cannot change the hash. A folder with no such declaration is hashed over
    every file, as before."""
    folder = Path(folder)
    declared = _declared_files(folder)
    paths = declared if declared is not None else [p for p in folder.rglob("*") if p.is_file()]
    digest = hashlib.sha256()
    for path in sorted((p for p in paths if p.is_file()), key=lambda p: p.relative_to(folder).as_posix()):
        digest.update(path.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def _python_files(folder: Path) -> List[Path]:
    return sorted(p for p in Path(folder).rglob("*.py") if p.is_file())


def _imported(tree: ast.AST) -> List[str]:
    """The absolute module names a parsed file imports; a relative import
    (``from . import x``) stays inside the block and is not listed."""
    names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return names


def import_facts(folder: Path) -> Dict[str, List[str]]:
    """What a pulled pack's own Python files import from outside its folder:
    each absolute module whose top-level name is neither a file or folder of
    the pack nor a standard-library module. A file that cannot be parsed is
    named under ``unread``, never skipped in silence."""
    folder = Path(folder)
    own = {p.stem if p.is_file() else p.name for p in folder.iterdir()}
    outside: set[str] = set()
    unread: List[str] = []
    for path in _python_files(folder):
        rel = path.relative_to(folder).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, ValueError) as exc:
            unread.append(f"{rel} ({type(exc).__name__})")
            continue
        for name in _imported(tree):
            top = name.split(".")[0]
            if top not in own and top not in sys.stdlib_module_names:
                outside.add(name)
    return {"imports_outside": sorted(outside), "unread": unread}


def _declared_copy_files(suggestion_id: str, source: Path, digests: Dict[str, Any]) -> List[Path]:
    """The files a block declares in its ``block.json`` digests map, as
    paths inside the Store folder. A declaration that is not a file inside the
    block is refused by name."""
    files: List[Path] = []
    for name in sorted(digests):
        rel = Path(str(name))
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            raise CollectError(
                f"{suggestion_id} declares {name!r} in its digests, which is not a file inside the block"
            )
        if not (source / rel).is_file():
            raise CollectError(f"{suggestion_id} declares {name!r} in its digests but the Store has no such file")
        files.append(rel)
    return files


#: A pack has no digests map; its whole folder is copied, less the caches a
#: checkout or an import leaves behind. This one tuple is the pack copy rule,
#: read by the pull below and by the Store gate's comparison -- one definition.
_PACK_IGNORE_PATTERNS = ("__pycache__", "*.pyc", "*.pyo", ".git")


def copy_rule_drops(parts: Sequence[str]) -> bool:
    """True when the pack copy rule leaves this relative path out: its own name
    or an enclosing directory name matches ``_PACK_IGNORE_PATTERNS``."""
    return any(fnmatch.fnmatch(part, pat) for part in parts for pat in _PACK_IGNORE_PATTERNS)


def _pack_copy_files(source: Path) -> List[Path]:
    """Every file the pack copy keeps out of ``source``: all files except those
    whose own name or an enclosing directory name matches
    ``_PACK_IGNORE_PATTERNS`` (bytecode caches, ``.git``)."""
    source = Path(source)
    kept: List[Path] = []
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        parts = path.relative_to(source).parts
        if copy_rule_drops(parts):
            continue
        kept.append(path)
    return kept


def copied_files(source: Path) -> List[Path]:
    """The files the Collector copies out of a Store folder into the product: a
    block's declared files (``block.json`` ``digests``, via ``_declared_files``)
    or, for a folder with no digests (a pack or legacy block), every file the
    pack copy keeps (``_pack_copy_files``). The one definition of "what is
    copied", read by the pack pull below and by the Store gate when it proves a
    fetched block was not changed."""
    declared = _declared_files(source)
    if declared is not None:
        return [path for path in declared if path.is_file()]
    return _pack_copy_files(source)


def _pull(
    suggestion_id: str,
    source: Path,
    workspace: Path,
    vendor_relpath: Path,
    declared: Dict[str, Any] | None = None,
) -> Path:
    dest = Path(workspace) / vendor_relpath / suggestion_id
    if dest.exists():
        shutil.rmtree(dest)
    try:
        if declared is None:
            dest.mkdir(parents=True, exist_ok=True)
            for src_file in _pack_copy_files(source):
                target = dest / src_file.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, target)
            return dest
        dest.mkdir(parents=True, exist_ok=True)
        for rel in _declared_copy_files(suggestion_id, source, declared):
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / rel, target)
    except OSError as exc:
        raise CollectError(f"{suggestion_id} could not be copied from the Store: {exc}") from exc
    return dest


def _copy_store_files(store_root: Path, files: Sequence[str], workspace: Path) -> Dict[str, str]:
    """Copy the files the pulled blocks run on, as they are; their hashes by path."""
    dest = Path(workspace) / STORE_RELPATH
    try:
        if dest.exists():
            shutil.rmtree(dest)
        for rel in files:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(store_root) / rel, dest / rel)
        return {rel: hashlib.sha256((dest / rel).read_bytes()).hexdigest() for rel in files}
    except OSError as exc:
        raise CollectError(f"the files the blocks run on could not be copied from the Store: {exc}") from exc


def _require_digests(store: Dict[str, Any]) -> None:
    """Refuse a Store in which a block publishes no ``digests`` map or an empty
    one, naming every offending block. Nothing is hashed or copied first."""
    missing = sorted(
        block_id
        for block_id, (_, manifest) in store.items()
        if not isinstance(manifest.get("digests"), dict) or not manifest["digests"]
    )
    if missing:
        raise CollectError(
            f"Store block(s) {', '.join(missing)} have missing or empty digests; refusing to collect"
        )


def collect(order: ArchitectOrder, store_root: Path, workspace: Path) -> Collection:
    """Pull every block or pack suggested ``whole`` or ``partial`` that the
    Store has; list the rest as Build from Scratch. Writes
    ``COLLECTION_RELPATH``."""
    store = read_blocks(Path(store_root))
    packs = read_packs(Path(store_root))
    refuse_shared_ids(store, packs)
    _require_digests(store)
    collection = Collection(uses=block_uses(order))
    for use in collection.uses:
        if use.usage is Usage.none or use.block_id in collection.pulled or use.block_id in collection.packs:
            continue
        if use.block_id in store:
            source, manifest = store[use.block_id]
            certificate = read_certificate(source)
            why = not_taken(manifest, certificate, order.level)
            if why:
                collection.not_taken[use.block_id] = why
                collection.from_scratch.append(use.block_id)
                continue
            dest = _pull(use.block_id, source, workspace, VENDOR_RELPATH, declared=manifest["digests"])
            collection.pulled[use.block_id] = {
                "path": (VENDOR_RELPATH / use.block_id).as_posix(),
                "sha256": tree_sha256(dest),
                "block": manifest,
                "certificate": certified(certificate),
            }
            continue
        if use.block_id in packs:
            source, manifest = packs[use.block_id]
            dest = _pull(use.block_id, source, workspace, PACKS_VENDOR_RELPATH)
            collection.packs[use.block_id] = {
                "path": (PACKS_VENDOR_RELPATH / use.block_id).as_posix(),
                "sha256": tree_sha256(dest),
                "manifest": manifest,
                **import_facts(dest),
            }
            continue
        if use.block_id not in collection.from_scratch:
            collection.from_scratch.append(use.block_id)
    files, facts = running_files(Path(store_root), {block_id: store[block_id] for block_id in collection.pulled})
    collection.store_files = _copy_store_files(store_root, files, workspace)
    for block_id, said in facts.items():
        collection.pulled[block_id].update(said)
    stamp(Path(workspace), order.level, locale=order.locale.model_dump() if order.locale else None)
    path = Path(workspace) / COLLECTION_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(collection.as_json(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return collection


#: Beside the QA lists, where no Writer reaches it: the collection as step 3 made it.
#: The Store moves on while a build runs, and the list and the copies stand in the
#: product, where a pass of the Writer that never ended may have left them changed.
SEAL = "STORE_COPIES.json"


def kept_sha256(folder: Path) -> str:
    """One hash over every file of a copy, less the caches the copy rule drops."""
    folder = Path(folder)
    digest = hashlib.sha256()
    for path in sorted((p for p in folder.rglob("*") if p.is_file()), key=lambda p: p.relative_to(folder).as_posix()):
        relative = path.relative_to(folder)
        if not copy_rule_drops(PurePosixPath(relative.as_posix()).parts):
            digest.update(relative.as_posix().encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def seal_collection(workspace: Path, qa_root: Path) -> None:
    """Write to the QA root the hash of step 3's list and of every copy it names. The
    hash of each of the ``store_files`` stands in the list, so the list's own seals them."""
    collection = load_collection(workspace)
    seal = {
        "list": hashlib.sha256((Path(workspace) / COLLECTION_RELPATH).read_bytes()).hexdigest(),
        "copies": {
            entry["path"]: kept_sha256(Path(workspace) / entry["path"])
            for entry in (*collection.pulled.values(), *collection.packs.values())
        },
    }
    Path(qa_root).mkdir(parents=True, exist_ok=True)
    (Path(qa_root) / SEAL).write_text(json.dumps(seal, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_seal(qa_root: Path) -> Optional[Dict[str, Any]]:
    """What ``seal_collection`` wrote; None for a build that began before there was a
    seal. A seal that cannot be read is an error: nothing may pass for its lack."""
    path = Path(qa_root) / SEAL
    if not path.is_file():
        return None
    try:
        seal = json.loads(path.read_text(encoding="utf-8"))
        return {"list": str(seal["list"]), "copies": {str(k): str(v) for k, v in seal["copies"].items()}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise CollectError(f"the seal of step 3's copies cannot be read: {exc}") from exc


def load_collection(workspace: Path) -> Collection:
    """The collection as step 3 wrote it. A missing or unreadable file means
    step 3 has not finished: ``CollectError``."""
    path = Path(workspace) / COLLECTION_RELPATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CollectError(f"step 3's collection at {COLLECTION_RELPATH} cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise CollectError(f"step 3's collection at {COLLECTION_RELPATH} is not a JSON object")
    return Collection(
        uses=[],
        pulled=dict(data.get("pulled") or {}),
        packs=dict(data.get("packs") or {}),
        from_scratch=list(data.get("from_scratch") or []),
        store_files=dict(data.get("store_files") or {}),
        not_taken=dict(data.get("not_taken") or {}),
    )


def pulled_blocks(workspace: Path) -> Dict[str, Dict[str, Any]]:
    """The blocks step 3 pulled, by id, each with its card; none where step 3
    has left no list. A list that is there and cannot be read is an error."""
    return load_collection(workspace).pulled if (Path(workspace) / COLLECTION_RELPATH).is_file() else {}


#: The kinds of a card's ``reads`` that are settings of the product's surroundings.
_SETTING_KINDS = ("env", "config", "credential")


def settings_said(block_id: str, card: Dict[str, Any]) -> List[str]:
    """What a block's card says of itself, when the card states that the block reads a
    setting; empty when it states none. Which words of it are about the setting is for the
    reader: code goes by the card's own ``reads``, never by its words."""
    reads = [r for r in card.get("reads") or [] if isinstance(r, dict) and r.get("kind") in _SETTING_KINDS]
    if not reads:
        return []
    said = [f"{block_id} reads: " + "; ".join(f"{r['kind']} {r.get('scope', '')}".strip() for r in reads)]
    said += [str(card["description"])] if card.get("description") else []
    return said + [str(a["check"]) for a in card.get("acceptance") or [] if isinstance(a, dict) and a.get("check")]


def shown(blocks_collected: str) -> str:
    """Step 3's list as the Writer reads it: the files the blocks run on are
    counted, not named one by one. A list without them is given as it stands."""
    data = json.loads(blocks_collected)
    if not data.get("store_files"):
        return blocks_collected
    count = f"{len(data['store_files'])} files in {STORE_RELPATH.as_posix()}/, the Store's own"
    return json.dumps({**data, "store_files": count}, indent=2, sort_keys=True) + "\n"

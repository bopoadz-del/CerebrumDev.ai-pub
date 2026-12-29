"""Step 9, the Store gate (the shipping dock): four checks, then STORE_GREEN.

1. QA receipts: the Tester and the Grader both passed, for this build.
2. Block certificate: every fetched block under ``vendor/blocks/<id>/`` and
   every fetched pack under ``vendor/packs/<id>/`` is byte-identical to the
   Store's copy; each file under ``vendor/store/`` that step 3 copied is as it
   was copied; every block built from scratch ships a ``block.json`` that
   follows the Store's form.
3. ``STORE_RECOMMENDATIONS.json``: the scratch blocks of a build that passed,
   each with its receipts. It never blocks.
4. Environment readiness, one fact per environment item of the level. An item
   whose level data names a proof (the boot receipt) is read from that proof.
   Every other item is present (declared in the build receipt, its paths
   re-checked as facts) and valid (every grading item that covers it is met).

All four pass: STORE_GREEN. Otherwise each failed check names its reasons. A
failure the QA brief never defined is advisory. The dock tests no behaviour;
it reads facts the earlier steps wrote.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.factory.flow import levels
from app.factory.flow.architect_order import Usage, load_order
from app.factory.flow.build_facts import PLAN_JSON_RELPATH, FactsError, derive_facts, on_disk, plan_files
from app.factory.flow.build_receipt import ReceiptError, load_receipt
from app.factory.flow.collector import (
    COLLECTION_RELPATH,
    PACKS_VENDOR_RELPATH,
    VENDOR_RELPATH,
    block_uses,
    copied_files,
    copy_rule_drops,
    kept_sha256,
    load_seal,
    tree_sha256,
)
from app.factory.flow.qa_brief import (
    BOOT_RECEIPT_PROOF,
    cover_key,
    environment_key,
    load_qa_brief,
    load_testing_manifest,
)
from app.factory.flow.factory_stamp import STORE_RELPATH
from app.factory.flow.qa_receipts import ReceiptMalformed, ReceiptMissing, load_receipts
from app.factory.flow.own_files import make_way
from app.factory.flow.store import read_blocks, read_packs
from app.factory.flow.store_signature import signed_by_the_store

GATE_SCHEMA = "store_gate.v1"
CERTIFICATE_SCHEMA = "block_certificate.v1"
RECOMMENDATIONS_SCHEMA = "store_recommendations.v1"
GATE_RELPATH = Path("docs") / "STORE_GATE.json"
CERTIFICATE_RELPATH = Path("docs") / "BLOCK_CERTIFICATE.json"
RECOMMENDATIONS_RELPATH = Path("docs") / "STORE_RECOMMENDATIONS.json"
SCRATCH_RELPATH = Path("scratch_blocks")
FORM_PATH = Path(__file__).parent / "standards" / "scratch_block_form.json"
BOOT_RECEIPT = "BOOT_RECEIPT.json"
TESTER_RECEIPT = "TESTER_RECEIPT.json"
GRADER_RECEIPT = "GRADER_RECEIPT.json"
PASSED = "passed"
FAILED = "failed"


class StoreGateError(RuntimeError):
    """The dock cannot read an input it needs; the reason names the input."""


@dataclass
class CheckResult:
    check: str
    state: str
    reasons: List[str] = field(default_factory=list)
    advisory: List[str] = field(default_factory=list)

    def as_json(self) -> Dict[str, Any]:
        return {"check": self.check, "state": self.state, "reasons": self.reasons, "advisory": self.advisory}


@dataclass
class StoreGateResult:
    build_id: str
    level: str
    checks: List[CheckResult]

    @property
    def status(self) -> str:
        return "STORE_GREEN" if all(c.state == PASSED for c in self.checks) else "NOT_READY"

    def as_json(self) -> Dict[str, Any]:
        return {
            "schema": GATE_SCHEMA,
            "build_id": self.build_id,
            "level": self.level,
            "status": self.status,
            "checks": [c.as_json() for c in self.checks],
        }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StoreGateError(f"{what} ({path.name}) cannot be read: {exc}") from exc


def _files(folder: Path) -> Dict[str, Path]:
    return {p.relative_to(folder).as_posix(): p for p in sorted(folder.rglob("*")) if p.is_file()}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ---- check 1: QA receipts -------------------------------------------------


def _failed_ids(receipt: Any) -> List[str]:
    """The item ids a receipt says failed (a probe that did not run counts)."""
    ids = [r.item_id for r in getattr(receipt, "results", []) if (not r.ran) or r.unmet]
    ids += [v.item_id for v in getattr(receipt, "verdicts", []) if v.verdict != "met"]
    return ids


def _listed_name(item_id: str) -> str:
    """The name to match against the brief's listed ids: a Tester result carries
    a pytest node id (``file::func[param]``), reduced to its function; a Grader
    id has no ``::`` and is returned as-is."""
    return item_id.rsplit("::", 1)[-1].split("[")[0]


def check_qa_receipts(qa_root: Path) -> CheckResult:
    """Both receipts PASS, and each carries this build's id and fingerprint.
    A failed item the brief never listed is advisory, unless the receipt
    names a level breach."""
    brief = load_qa_brief(qa_root)
    try:
        tester, grader = load_receipts(qa_root)
    except (ReceiptMissing, ReceiptMalformed) as exc:
        return CheckResult("qa_receipts", FAILED, [f"the receipts cannot be read: {exc}"])
    # The Testing List is the code-generated pytest module; its "listed" ids are
    # the manifest's test names (the Grading List is the Architect's). A failed
    # Tester result carries a pytest node id, so it is matched on its function.
    listed = {entry["id"] for entry in load_testing_manifest(qa_root)} | {item.id for item in brief.grading}
    result = CheckResult("qa_receipts", PASSED)
    for role, receipt in (("tester", tester), ("grader", grader)):
        if receipt.build_id != brief.build_id:
            result.reasons.append(f"{role} receipt is for build {receipt.build_id}, the brief is for {brief.build_id}")
        if receipt.fingerprint != brief.fingerprint:
            result.reasons.append(f"{role} receipt carries a different fingerprint from the QA brief")
        if receipt.status != "PASS":
            failed = _failed_ids(receipt)
            named = [i for i in failed if _listed_name(i) in listed]
            result.advisory += [
                f"{role} failed {i}, which the QA brief never listed" for i in failed if _listed_name(i) not in listed
            ]
            breaches = list(getattr(receipt, "level_breaches", []))
            if named or breaches or not failed:
                reason = f"{role} receipt status is {receipt.status}"
                reason += f"; failed items: {', '.join(named)}" if named else ""
                reason += f"; level breaches: {'; '.join(map(str, breaches))}" if breaches else ""
                result.reasons.append(reason)
    result.advisory += later_notes(tester, grader)
    result.state = FAILED if result.reasons else PASSED
    return result


def later_notes(tester: Any, grader: Any) -> List[str]:
    """What step 8 saw that holds no build: the stories that did not hold where no rule was
    found that the product breaks, then what the Grader saw beside his list. For the user, to fix later."""
    told = [f"{_listed_name(n.item_id)}: {said}" for n in tester.notes for said in n.unmet]
    return list(dict.fromkeys(told + list(grader.advisory)))


# ---- check 2: block certificate -------------------------------------------


def _kept_files(vendored: Path) -> List[str]:
    return [name for name in _files(vendored) if not copy_rule_drops(PurePosixPath(name).parts)]


def _is_the_stores_own(entry: Dict[str, Any], vendored: Path, store_root: Path, sealed: Optional[str], is_block: bool) -> Dict[str, Any]:
    """The Store moves on while a build runs, so a copy may differ from the Store of
    today and still be the Store's own, untouched since it was copied. ``sealed`` is its
    hash as step 3 made it, and where there is one nothing else counts. A build that
    began before there was a seal has the Store's signature: the card is that block's
    own and signed, and its files are the ones it names. A pack has none; its copy may
    lack a certificate the Store has given since, and nothing more."""
    if sealed is not None:
        if kept_sha256(vendored) == sealed:
            return entry if entry["identical"] else {**entry, "identical": True, "differs": [], "of_another_day": "as step 3 copied it"}
        return {**entry, "identical": False, "differs": entry["differs"] or ["changed since step 3 copied it"]}
    if entry["identical"]:
        return entry
    if is_block and signed_by_the_store(vendored, store_root, _kept_files(vendored)):
        why = "an earlier version, as the Store signed it"
    elif entry["differs"] == ["certificate.json: missing"]:
        why = "the Store has certified it since"
    else:
        return entry
    return {**entry, "identical": True, "differs": [], "of_another_day": why}


def _list_faults(product_root: Path, collected: Dict[str, Any], store: Mapping[str, Any], packs: Mapping[str, Any], seal: Optional[Mapping[str, Any]]) -> List[str]:
    """Whether step 3's list is still step 3's. With a seal, its hash says so. Without
    one, it must name what the Store has of the order and of the folders of copies: what
    the list leaves out, nobody would look at. A block the Store lacked at step 3 is on
    the list as one to build, and a folder of the Writer's own is no copy."""
    if seal is not None:
        now = _sha256(product_root / COLLECTION_RELPATH)
        return [] if now == seal["list"] else [f"{COLLECTION_RELPATH.as_posix()} is not as step 3 wrote it"]
    ours = {*store, *packs}
    listed = {*collected["pulled"], *(collected.get("packs") or {})}
    used = {use.block_id for use in block_uses(load_order(product_root)) if use.usage is not Usage.none}
    there = {f.name for folder in (VENDOR_RELPATH, PACKS_VENDOR_RELPATH) if (product_root / folder).is_dir()
             for f in (product_root / folder).iterdir() if f.is_dir()}
    left_out = ((used - set(collected.get("from_scratch") or [])) | there) & ours - listed
    return [f"{COLLECTION_RELPATH.as_posix()} does not name {name}, which the product has from the Store" for name in sorted(left_out)]


def _compare_fetched(block_id: str, vendored: Path, source: Path) -> Dict[str, Any]:
    # The Store side is what the Collector copies -- a block's declared files,
    # or, for a folder with no digests, the pack copy's kept files (collector
    # ``copied_files``) -- never every file of the Store folder, which carries
    # undeclared caches the Collector left behind. The fetched side is every
    # file in the vendored copy less the ones the same copy rule drops (the
    # interpreter writes a bytecode cache beside a module the build imported),
    # so a declared file the Writer changed or deleted, or any other file it
    # added inside the block, still fails the certificate.
    have = {name: path for name, path in _files(vendored).items()
            if not copy_rule_drops(PurePosixPath(name).parts)}
    want = {path.relative_to(source).as_posix(): path for path in copied_files(source)}
    differs = [f"{name}: changed" for name in sorted(have.keys() & want.keys())
               if have[name].read_bytes() != want[name].read_bytes()]
    differs += [f"{name}: missing" for name in sorted(want.keys() - have.keys())]
    differs += [f"{name}: extra" for name in sorted(have.keys() - want.keys())]
    return {"block_id": block_id, "pristine_sha256": tree_sha256(source),
            "vendored_sha256": tree_sha256(vendored), "identical": not differs, "differs": differs}


def _compare_store_files(product_root: Path, copied: Mapping[str, str]) -> Dict[str, Any]:
    """The files the blocks run on against their hashes in step 3's list. What a
    block wrote beside them when it ran is named, and is no difference."""
    have = {name: path for name, path in _files(product_root / STORE_RELPATH).items()
            if not copy_rule_drops(PurePosixPath(name).parts)}
    differs = [f"{name}: {'changed' if name in have else 'missing'}" for name in sorted(copied)
               if name not in have or _sha256(have[name]) != copied[name]]
    return {"block_id": STORE_RELPATH.as_posix(), "identical": not differs, "differs": differs,
            "written_beside": sorted(have.keys() - copied.keys())}


def _store_form() -> Dict[str, List[str]]:
    form = _read_json(FORM_PATH, "the scratch block form")
    return {k: list(form[k]) for k in ("store_issued", "required", "non_empty")}


def _scratch_form_keys(store_manifests: Dict[str, Dict[str, Any]], form: Dict[str, List[str]]) -> List[str]:
    common = set.intersection(*(set(m) for m in store_manifests.values())) if store_manifests else set()
    return sorted((common - set(form["store_issued"])) | set(form["required"]))


def check_scratch_block(product_root: Path, name: str, keys: List[str], form: Dict[str, List[str]]) -> Dict[str, Any]:
    path = Path(product_root) / SCRATCH_RELPATH / name / "block.json"
    entry: Dict[str, Any] = {"block_id": name, "form_ok": False, "missing": []}
    if not path.is_file():
        entry["missing"] = [f"{SCRATCH_RELPATH.as_posix()}/{name}/block.json"]
        return entry
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        entry["missing"] = [f"block.json cannot be read: {exc}"]
        return entry
    if not isinstance(data, dict):
        entry["missing"] = ["block.json is not a JSON object"]
        return entry
    missing = [k for k in keys if k not in data]
    missing += [f"{k} (empty)" for k in form["non_empty"] if k in data and not data[k]]
    entry["missing"] = missing
    entry["form_ok"] = not missing
    return entry


def _built_new_manifests(product_root: Path) -> List[str]:
    """The ``block.json`` path of every block the approved plan builds new
    (step 4's reading of ``docs/WORK_PLAN.json``). A block the plan leaves out
    is not certified."""
    plan = Path(product_root) / PLAN_JSON_RELPATH
    try:
        return plan_files(plan.read_bytes())[1]
    except (OSError, FactsError) as exc:
        raise StoreGateError(f"the work plan ({PLAN_JSON_RELPATH}) cannot be read: {exc}") from exc


def _sealed(seal: Optional[Mapping[str, Any]], folder: Path) -> Optional[str]:
    """The copy's hash in the seal; a copy the seal does not know is none of step 3's."""
    return None if seal is None else seal["copies"].get(folder.as_posix(), "not in the seal")


def _retired(name: str, vendored: Path, store_root: Path, sealed: Optional[str], recorded: Mapping[str, Any], is_block: bool) -> Dict[str, Any]:
    """The entry of a copy whose block or pack is no longer in the Store."""
    entry = {"block_id": name, "pristine_sha256": None, "vendored_sha256": tree_sha256(vendored) if vendored.is_dir() else None,
             "identical": False, "differs": ["the Store no longer has it"]}
    entry = _is_the_stores_own(entry, vendored, store_root, sealed, is_block)
    if not entry["identical"] and sealed is None:
        raise StoreGateError(f"{'block' if is_block else 'pack'} {name} was pulled but the Store has no such {'block' if is_block else 'pack'}")
    return {**entry, "recorded_sha256": recorded.get("sha256")}


def certify_blocks(product_root: Path, store_root: Path, build_id: str, seal: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Compare every pulled block with the Store, check every scratch block's
    form, and write ``docs/BLOCK_CERTIFICATE.json``. ``seal``: the list and the
    copies as step 3 made them (``collector.load_seal``)."""
    product_root = Path(product_root)
    collected = _read_json(product_root / COLLECTION_RELPATH, "the collected-blocks list")
    if not isinstance(collected, dict) or not isinstance(collected.get("pulled"), dict) \
            or not isinstance(collected.get("from_scratch"), list):
        raise StoreGateError(f"{COLLECTION_RELPATH.as_posix()} has no pulled / from_scratch")
    packs_collected = collected.get("packs") or {}
    store_files = collected.get("store_files") or {}
    for name, part in (("packs", packs_collected), ("store_files", store_files)):
        if not isinstance(part, dict):
            raise StoreGateError(f"{COLLECTION_RELPATH.as_posix()} has a {name} that is not an object")
    store = read_blocks(Path(store_root))
    packs = read_packs(Path(store_root))
    fetched: List[Dict[str, Any]] = []
    for block_id in sorted(collected["pulled"]):
        vendored = product_root / VENDOR_RELPATH / block_id
        sealed = _sealed(seal, VENDOR_RELPATH / block_id)
        if block_id not in store:
            fetched.append(_retired(block_id, vendored, Path(store_root), sealed, collected["pulled"][block_id], is_block=True))
            continue
        entry = _compare_fetched(block_id, vendored, store[block_id][0]) if vendored.is_dir() else {
            "block_id": block_id, "pristine_sha256": tree_sha256(store[block_id][0]), "vendored_sha256": None,
            "identical": False, "differs": [f"{VENDOR_RELPATH.as_posix()}/{block_id}: folder missing"]}
        entry = _is_the_stores_own(entry, vendored, Path(store_root), sealed, is_block=True)
        entry["recorded_sha256"] = collected["pulled"][block_id].get("sha256")
        fetched.append(entry)
    # A pulled pack is certified like a pulled block: its vendored copy under
    # vendor/packs/<id>/ must match the Store, compared file by file (a pack
    # declares no digests, so ``_compare_fetched`` uses the pack copy's kept
    # files). It joins the same ``fetched`` list the certificate checks.
    for pack_id in sorted(packs_collected):
        vendored = product_root / PACKS_VENDOR_RELPATH / pack_id
        sealed = _sealed(seal, PACKS_VENDOR_RELPATH / pack_id)
        if pack_id not in packs:
            fetched.append(_retired(pack_id, vendored, Path(store_root), sealed, packs_collected[pack_id], is_block=False))
            continue
        entry = _compare_fetched(pack_id, vendored, packs[pack_id][0]) if vendored.is_dir() else {
            "block_id": pack_id, "pristine_sha256": tree_sha256(packs[pack_id][0]), "vendored_sha256": None,
            "identical": False, "differs": [f"{PACKS_VENDOR_RELPATH.as_posix()}/{pack_id}: folder missing"]}
        entry = _is_the_stores_own(entry, vendored, Path(store_root), sealed, is_block=False)
        entry["recorded_sha256"] = packs_collected[pack_id].get("sha256")
        fetched.append(entry)
    if store_files:  # a list from before there were any has none
        fetched.append(_compare_store_files(product_root, store_files))
    form = _store_form()
    keys = _scratch_form_keys({bid: manifest for bid, (_, manifest) in store.items()}, form)
    scratch = [check_scratch_block(product_root, PurePosixPath(rel).parent.name, keys, form)
               for rel in _built_new_manifests(product_root)]
    certificate = {"schema": CERTIFICATE_SCHEMA, "build_id": build_id, "fetched": fetched, "scratch": scratch,
                   "list_faults": _list_faults(product_root, collected, store, packs, seal)}
    make_way(product_root / CERTIFICATE_RELPATH)
    _write_json(product_root / CERTIFICATE_RELPATH, certificate)
    return certificate


def check_block_certificate(certificate: Dict[str, Any]) -> CheckResult:
    result = CheckResult("block_certificate", PASSED)
    result.reasons += certificate.get("list_faults") or []
    for entry in certificate["fetched"]:
        if not entry["identical"]:
            result.reasons.append(f"fetched block {entry['block_id']} differs from the Store: {'; '.join(entry['differs'])}")
        if entry.get("written_beside"):
            result.advisory.append(f"to know: beside the Store's files in {entry['block_id']} stand {', '.join(entry['written_beside'][:20])}")
    for entry in certificate["scratch"]:
        if not entry["form_ok"]:
            # The form is for the Store that may take the block one day; the product runs without it.
            result.advisory.append(f"to fix later: the card of the new block {entry['block_id']} lacks {'; '.join(entry['missing'])}")
    result.state = FAILED if result.reasons else PASSED
    return result


# ---- check 3: STORE_RECOMMENDATIONS.json ----------------------------------


def write_store_recommendations(product_root: Path, qa_root: Path, certificate: Dict[str, Any]) -> CheckResult:
    """One entry per scratch block that kept the Store's form, each with the
    receipts. Any error becomes an advisory note; this check never blocks."""
    result = CheckResult("store_recommendations", PASSED)
    try:
        brief = load_qa_brief(qa_root)
        receipts = [{"path": name, "sha256": _sha256(Path(qa_root) / name)} for name in (TESTER_RECEIPT, GRADER_RECEIPT)]
        blocks = []
        for entry in certificate["scratch"]:
            if entry["form_ok"]:
                block_json = _read_json(Path(product_root) / SCRATCH_RELPATH / entry["block_id"] / "block.json", "scratch block")
                blocks.append({"block_id": entry["block_id"], "block_json": block_json, "receipts": receipts})
        _write_json(Path(product_root) / RECOMMENDATIONS_RELPATH, {
            "schema": RECOMMENDATIONS_SCHEMA, "build_id": brief.build_id,
            "fingerprint": brief.fingerprint, "blocks": blocks})
    except (OSError, StoreGateError) as exc:
        result.advisory.append(f"STORE_RECOMMENDATIONS.json was not written: {exc}")
    return result


# ---- check 4: environment readiness ---------------------------------------


#: The Dockerfile instructions that give the command: the line's first token.
INSTRUCTIONS = frozenset(("ENTRYPOINT", "CMD"))


def _instructions(text: str) -> List[str]:
    """The Dockerfile's instructions, each on one line: a line that ends in a backslash goes
    on in the next, so the CMD of a HEALTHCHECK is no instruction of its own."""
    whole: List[str] = []
    held = ""
    for line in map(str.strip, text.splitlines()):
        if line.startswith("#") or (held and not line):
            continue
        if line.endswith("\\"):
            held += line[:-1] + " "
            continue
        whole.append(held + line)
        held = ""
    return [*whole, held] if held else whole


def start_differs(product_root: Path | str, argv: Sequence[str]) -> str:
    """Why ``check_environment`` will not take *argv* as the start of a product with this
    Dockerfile; "" when it will, or there is no Dockerfile."""
    path = Path(product_root) / "Dockerfile"
    if not path.is_file():
        return ""
    command = dockerfile_command(path.read_text(encoding="utf-8", errors="replace"))
    if command == list(argv):
        return ""
    runs = "has no command written as a JSON list" if command is None else f"runs {json.dumps(command)}"
    return f'"argv" under "start" in your close declaration is {json.dumps(list(argv))} and the Dockerfile {runs}: write the two alike'


def dockerfile_command(text: str) -> Optional[List[str]]:
    """The exec-form command a Dockerfile runs: its last ENTRYPOINT followed by
    its last CMD. ``None`` when either is in shell form or neither exists."""
    found: Dict[str, Any] = {}
    for line in _instructions(text):
        parts = line.split(None, 1)
        word = parts[0].upper() if parts else ""
        if word not in INSTRUCTIONS:
            continue
        rest = parts[1].strip() if len(parts) > 1 else ""
        try:
            value = json.loads(rest) if rest.startswith("[") else None
        except ValueError:
            value = None
        found[word] = value if isinstance(value, list) and all(isinstance(a, str) for a in value) else None
    if not found or any(v is None for v in found.values()):
        return None
    return list(found.get("ENTRYPOINT") or []) + list(found.get("CMD") or [])


def _docker_boot(product_root: Path, qa_root: Path) -> List[str]:
    receipt = _read_json(Path(qa_root) / BOOT_RECEIPT, "the boot receipt")
    reasons: List[str] = []
    if receipt.get("booted") is not True:
        reasons.append("the boot receipt does not say booted: true")
    dockerfile = Path(product_root) / "Dockerfile"
    if not dockerfile.is_file():
        return reasons + ["the product has no Dockerfile"]
    if receipt.get("dockerfile_sha256") != _sha256(dockerfile):
        reasons.append("the boot receipt's dockerfile_sha256 is not the product's Dockerfile")
    command = dockerfile_command(dockerfile.read_text(encoding="utf-8"))
    if command is None:
        reasons.append("the Dockerfile has no exec-form CMD / ENTRYPOINT")
    elif receipt.get("start_argv") != command:
        reasons.append(f"the booted start.argv {receipt.get('start_argv')} is not the Dockerfile's command {command}")
    return reasons


def _declared_paths(product_root: Path, facts: Any, entry: Any) -> List[str]:
    """Why an environment declaration does not hold, re-checked as facts: each
    path inside the root, on disk and in the work plan's file manifest."""
    reasons: List[str] = []
    if not entry.paths:
        reasons.append("declares no path")
    for rel in entry.paths:
        if not on_disk(product_root, rel):
            reasons.append(f"{rel} is not on disk")
        elif rel not in facts.manifest:
            reasons.append(f"{rel} is not in the work plan's file manifest")
    return reasons


def _present(product_root: Path, item_id: str, receipt: Any, facts: Any) -> List[str]:
    """(a) The build receipt declares the item and its paths hold."""
    entries = [e for e in receipt.environment if e.id == item_id]
    if len(entries) != 1:
        return [f"the build receipt declares it {len(entries)} times, it needs exactly one entry"]
    return _declared_paths(product_root, facts, entries[0])


def _judged(brief: Any, grader: Any, item_id: str) -> List[str]:
    """(b) Every grading item that covers the item is ``met`` in the Grader's receipt."""
    key = environment_key(item_id)
    covering = [g.id for g in brief.grading if any(cover_key(c) == key for c in g.covers)]
    if not covering:
        return [f"no grading item covers {key}"]
    verdicts = {v.item_id: v.verdict for v in grader.verdicts}
    return [f"grading item {i} covering {key} is {verdicts.get(i, 'not judged')}, not met"
            for i in covering if verdicts.get(i) != "met"]


#: How the dock reads an item whose level data names a ``proof``. An item with
#: no proof is declared by the Writer and judged by the Grader.
PROOF_CHECKS = {BOOT_RECEIPT_PROOF: _docker_boot}


def check_environment(product_root: Path, qa_root: Path, level_id: str) -> CheckResult:
    """One fact per environment item of the level. The item's ``proof`` (level
    data) says which fact; an item without one must be declared in the build
    receipt (present) and judged ``met`` by the Grader (valid)."""
    product_root, qa_root = Path(product_root), Path(qa_root)
    result = CheckResult("environment", PASSED)
    declared: List[Dict[str, str]] = []
    for item in levels.environment_items(level_id):
        proof = item.get("proof")
        if proof is None:
            declared.append(item)
        elif proof in PROOF_CHECKS:
            result.reasons += [f"{item['id']}: {r}" for r in PROOF_CHECKS[proof](product_root, qa_root)]
        else:
            result.reasons.append(f"{item['id']}: its proof {proof!r} is not one the dock can read")
    if declared:
        try:
            receipt, facts = load_receipt(product_root), derive_facts(product_root)
            brief = load_qa_brief(qa_root)
            grader = load_receipts(qa_root)[1]
        except (ReceiptError, FactsError, ReceiptMissing, ReceiptMalformed) as exc:
            result.reasons += [f"{i['id']}: its facts cannot be read: {exc}" for i in declared]
        else:
            for item in declared:
                result.reasons += [f"{item['id']}: {r}" for r in _present(product_root, item["id"], receipt, facts)]
                result.reasons += [f"{item['id']}: {r}" for r in _judged(brief, grader, item["id"])]
    result.state = FAILED if result.reasons else PASSED
    return result


# ---- the entry -------------------------------------------------------------


def run_store_gate(product_root: Path, qa_root: Path, store_root: Path) -> StoreGateResult:
    """Run the four checks; write ``docs/STORE_GATE.json`` and the certificate."""
    product_root, qa_root = Path(product_root), Path(qa_root)
    level_id = load_order(product_root).level
    build_id = load_qa_brief(qa_root).build_id
    receipts = check_qa_receipts(qa_root)
    certificate = certify_blocks(product_root, store_root, build_id, load_seal(qa_root))
    blocks = check_block_certificate(certificate)
    recommendations = write_store_recommendations(product_root, qa_root, certificate) \
        if receipts.state == PASSED else CheckResult("store_recommendations", PASSED,
                                                     advisory=["no recommendations: the QA receipts did not pass"])
    environment = check_environment(product_root, qa_root, level_id)
    outcome = StoreGateResult(build_id, level_id, [receipts, blocks, recommendations, environment])
    make_way(product_root / GATE_RELPATH)
    _write_json(product_root / GATE_RELPATH, outcome.as_json())
    return outcome

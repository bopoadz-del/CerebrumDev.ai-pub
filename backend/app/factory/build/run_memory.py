"""Persistent, machine-checked run memory for Factory models."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.factory.build.authority import capability_name, capability_route

MEMORY_SCHEMA = "factory_run_memory.v1"
SCHEMA_VERSION = 1
MEMORY_FILENAME = "writer_memory.json"
HISTORY_DIRNAME = "writer_memory_history"
MAX_INJECTION_RECORDS = 20
MAX_INJECTION_BYTES = 4096


class MemoryError(ValueError):
    pass


class MemoryMigrationError(MemoryError):
    pass


class MemoryWriteRefused(MemoryError):
    pass


class ConcurrentMemoryWrite(MemoryError):
    pass


@dataclass(frozen=True)
class Injection:
    text: str
    held: int
    relevant: int
    stale: int
    omitted: int
    sampled_capabilities: Tuple[str, ...] = ()


@dataclass(frozen=True)
class MemoryUpdate:
    written: int
    closed: int
    reopened: int
    refused: Tuple[str, ...]
    grade_file: str = ""


def memory_path(workspace: Path | str) -> Path:
    root = Path(workspace)
    return root.parent / (root.name + ".grader") / MEMORY_FILENAME


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _finding_key(layer: str, identity: Any) -> str:
    return _canonical([layer, str(identity)])


def _safe_relative(path: Path, root: Path) -> str:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise MemoryWriteRefused("memory pointer is outside the product repository") from exc
    if not rel.parts or any(part in {"", ".", ".."} for part in rel.parts):
        raise MemoryWriteRefused("memory pointer has no safe repository-relative file")
    return rel.as_posix()


def _read_source(path: Path) -> Tuple[str, List[str], str]:
    try:
        body = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise MemoryWriteRefused(f"memory source is unreadable: {path.name}") from exc
    return body, body.splitlines(keepends=True), hashlib.sha256(body.encode("utf-8")).hexdigest()


def _symbol_span(root: Path, rel: str, symbol: str) -> Dict[str, Any]:
    path = root / rel
    _safe_relative(path, root)
    if not path.is_file():
        raise MemoryWriteRefused(f"memory finding names a nonexistent file: {rel}")
    body, lines, _ = _read_source(path)
    try:
        tree = ast.parse(body)
    except SyntaxError as exc:
        raise MemoryWriteRefused(f"memory finding names an unparseable source file: {rel}") from exc
    nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol
    ]
    if len(nodes) != 1:
        raise MemoryWriteRefused(f"memory finding does not name exactly one existing symbol: {symbol}")
    node = nodes[0]
    start, end = int(node.lineno), int(node.end_lineno or node.lineno)
    span = "".join(lines[start - 1 : end])
    return {
        "file": rel,
        "symbol": symbol,
        "line_start": start,
        "line_end": end,
        "span_sha256": hashlib.sha256(span.encode("utf-8")).hexdigest(),
    }


def _file_span(root: Path, rel: str) -> Dict[str, Any]:
    path = root / rel
    _safe_relative(path, root)
    if not path.is_file():
        raise MemoryWriteRefused(f"memory finding names a nonexistent file: {rel}")
    _body, lines, _ = _read_source(path)
    if not lines:
        raise MemoryWriteRefused(f"memory finding names an empty source file: {rel}")
    span = "".join(lines)
    return {
        "file": rel,
        "symbol": "",
        "line_start": 1,
        "line_end": len(lines),
        "span_sha256": hashlib.sha256(span.encode("utf-8")).hexdigest(),
    }


def _read_span(root: Path, pointer: Mapping[str, Any]) -> str:
    rel = str(pointer.get("file") or "")
    path = root / rel
    _safe_relative(path, root)
    if not path.is_file():
        raise MemoryWriteRefused(f"memory pointer file is missing: {rel}")
    _body, lines, _ = _read_source(path)
    start, end = pointer.get("line_start"), pointer.get("line_end")
    if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int) or not isinstance(end, int):
        raise MemoryWriteRefused("memory pointer line range is not integral")
    if start < 1 or end < start or end > len(lines):
        raise MemoryWriteRefused("memory pointer line range is outside its file")
    span = "".join(lines[start - 1 : end])
    if hashlib.sha256(span.encode("utf-8")).hexdigest() != pointer.get("span_sha256"):
        raise MemoryWriteRefused("memory pointer content does not match its fingerprint")
    symbol = str(pointer.get("symbol") or "")
    if symbol and path.suffix == ".py":
        checked = _symbol_span(root, rel, symbol)
        if checked["line_start"] != start or checked["line_end"] != end:
            raise MemoryWriteRefused("memory pointer symbol moved from its recorded span")
    return span


def _route_pointer(root: Path, route: str) -> Dict[str, Any]:
    methods = frozenset({"get", "post", "put", "patch", "delete", "options", "head", "api_route"})
    app = root / "app"
    if not app.is_dir():
        raise MemoryWriteRefused("memory finding names a route but the product has no application source")
    for path in sorted(app.rglob("*.py")):
        body, _lines, _ = _read_source(path)
        try:
            tree = ast.parse(body)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                if decorator.func.attr not in methods:
                    continue
                values = [a.value for a in decorator.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                values += [
                    kw.value.value
                    for kw in decorator.keywords
                    if kw.arg in {"path", "url"} and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
                ]
                if route in values:
                    rel = _safe_relative(path, root)
                    return _symbol_span(root, rel, node.name)
    raise MemoryWriteRefused(f"memory finding names a nonexistent route: {route}")


def _capability_pointer(root: Path, capabilities: Sequence[str], capability: str) -> Dict[str, Any]:
    if capability not in capabilities:
        raise MemoryWriteRefused(f"memory finding names a capability outside the blueprint: {capability}")
    rel = "app/actions/" + capability_name(capability) + ".py"
    return _symbol_span(root, rel, "handle")


def _layer2_subjects(blueprint: Mapping[str, Any]) -> Dict[str, Mapping[str, str]]:
    from app.factory.build.product_grader.layer2 import layer2_questions

    return {str(q["text"]): q for q in layer2_questions(blueprint)}


def _function_finding(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: copy.deepcopy(row[key])
        for key in (
            "capability_id",
            "two_input_passed",
            "mutants_killed",
            "mutants_survived",
            "detail",
            "depends_on",
            "one_input_passed",
            "blocks_cannot_run",
            "ok",
        )
        if key in row
    }


def extract_findings(
    grade: Mapping[str, Any],
    blueprint: Mapping[str, Any],
    workspace: Path | str,
    capabilities: Sequence[str],
    build_id: str,
    grade_file: str,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Validate every code reference before returning records for one atomic write."""
    root = Path(workspace)
    found: List[Dict[str, Any]] = []
    refused: List[str] = []
    index = 0

    def add(layer: str, identity: str, rule: str, capability: str, finding: Mapping[str, Any], pointer: Dict[str, Any], item: str) -> None:
        nonlocal index
        key = _finding_key(layer, identity)
        found.append({
            "schema_version": SCHEMA_VERSION,
            "id": _digest(key),
            "finding_key": key,
            "kind": "finding",
            "grade_schema": str(grade.get("schema") or ""),
            "status": "open",
            "rule": rule,
            "capability_id": capability,
            "finding": copy.deepcopy(dict(finding)),
            "writer_item": item,
            "pointer": pointer,
            "source": {"build_id": build_id, "grade_file": grade_file, "finding_index": index},
            "pass_streak": 0,
            "last_head": "",
            "history": [],
        })
        index += 1

    functions = (grade.get("layer1") or {}).get("functions") or {}
    for row in functions.get("functions") or []:
        if not isinstance(row, Mapping) or row.get("ok") is True:
            continue
        cid = str(row.get("capability_id") or "")
        if not cid:
            refused.append("function finding has no capability reference")
            continue
        from app.factory.build.grader import _with_evidence
        from app.factory.build.product_grader.function_grader import ONE_RESULT, function_evidence

        try:
            pointer = _capability_pointer(root, capabilities, cid)
        except MemoryWriteRefused:
            raise
        rule = "stub_handler" if row.get("two_input_passed") is True or row.get("detail") == ONE_RESULT else "handler_error"
        clean = _function_finding(row)
        evidence = function_evidence(SimpleNamespace(**{
            "mutants_survived": [],
            "two_input_passed": False,
            "one_input_passed": False,
            "detail": "",
            "probe": {},
            **clean,
        }))
        add("function", cid, rule, cid, clean, pointer, _with_evidence(f"function grade FAIL: {cid}", evidence))

    ui = (grade.get("layer1") or {}).get("ui") or {}
    subjects = _layer2_subjects(blueprint)
    for row in ui.get("steps") or []:
        if not isinstance(row, Mapping) or row.get("passed") is True or row.get("status") == "not_run":
            continue
        name, target, kind = str(row.get("name") or ""), str(row.get("target") or ""), str(row.get("kind") or "")
        pointer: Optional[Dict[str, Any]] = None
        cid = next((c for c in capabilities if target == capability_route(c)), "")
        if cid:
            _route_pointer(root, target)
            pointer = _capability_pointer(root, capabilities, cid)
        elif kind == "route":
            pointer = _route_pointer(root, target)
        elif kind == "screen":
            from app.factory.build.product_grader.ui_grader import _slug
            from app.factory.build.ui_surface import _safe

            module = next((m for m in blueprint.get("ui_modules") or [] if name == f"screen:{_slug(str(m))}"), "")
            if module:
                pointer = _file_span(root, f"frontend/src/modules/{_safe(str(module))}.tsx")
        if pointer is None:
            refused.append(f"UI finding has no verifiable code reference: {name}")
            continue
        add("ui", name, "failed_ui_step", cid, row, pointer, f"UI step FAIL: {name}")

    for row in (grade.get("hardwiring") or {}).get("findings") or []:
        if not isinstance(row, Mapping) or row.get("kind") != "function":
            continue
        cid = str(row.get("capability") or "")
        pointer = _capability_pointer(root, capabilities, cid)
        add("hardwiring", cid, "hardwired_value", cid, row, pointer, f"de-hardwire {cid}: {row.get('verdict')}")

    from app.factory.build.product_grader.grade_record import layer2_task, open_layer2

    for row in open_layer2(grade.get("layer2") or {}):
        question = str(row.get("question") or "")
        subject = subjects.get(question)
        if subject is None:
            refused.append("review finding names no question from the blueprint")
            continue
        cid = str(subject.get("capability") or "")
        if cid:
            pointer = _capability_pointer(root, capabilities, cid)
        elif subject.get("about"):
            pointer = _file_span(root, f"frontend/src/modules/{subject['about']}.tsx")
        else:
            refused.append("review finding has no capability, route, file or symbol reference")
            continue
        add("layer2", question, "layer2_fail", cid, row, pointer, layer2_task(row))
    return found, refused


def workspace_fingerprint(workspace: Path | str) -> str:
    from app.factory.build.runner import rework_seed_paths

    root = Path(workspace)
    digest = hashlib.sha256()
    for rel in sorted(set(rework_seed_paths(root))):
        path = root / rel
        if not path.is_file():
            continue
        digest.update(rel.encode("utf-8") + b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            continue
        digest.update(b"\0")
    return digest.hexdigest()


class RunMemory:
    def __init__(self, workspace: Path | str, capabilities: Sequence[str], path: Optional[Path | str] = None, blueprint: Any = None) -> None:
        self.workspace = Path(workspace)
        self.capabilities = tuple(str(c) for c in capabilities)
        if blueprint is None:
            self.blueprint: Mapping[str, Any] = {"capabilities": [{"id": c} for c in self.capabilities]}
        elif isinstance(blueprint, Mapping):
            self.blueprint = blueprint
        else:
            from app.factory.build.grader import _as_mapping

            self.blueprint = _as_mapping(blueprint)
        self.path = Path(path) if path else memory_path(workspace)
        self._revision = self._disk_revision()

    def _disk_revision(self) -> str:
        try:
            return hashlib.sha256(self.path.read_bytes()).hexdigest()
        except FileNotFoundError:
            return ""
        except OSError as exc:
            raise MemoryError("run memory is unreadable") from exc

    def _load(self) -> List[Dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError, ValueError) as exc:
            raise MemoryMigrationError("run memory cannot be read as its declared schema") from exc
        if not isinstance(raw, Mapping) or raw.get("schema") != MEMORY_SCHEMA or not isinstance(raw.get("records"), list):
            raise MemoryMigrationError("run memory requires factory_run_memory.v1")
        records = raw["records"]
        from app.factory.build.product_grader.grade_record import SCHEMA as GRADE_SCHEMA

        for record in records:
            if not isinstance(record, Mapping) or record.get("schema_version") != SCHEMA_VERSION:
                raise MemoryMigrationError("run memory record requires schema version 1")
            if record.get("grade_schema") != GRADE_SCHEMA:
                raise MemoryMigrationError("run memory record requires a supported source grade schema")
            if not isinstance(record.get("finding_key"), str) or not isinstance(record.get("pointer"), Mapping):
                raise MemoryMigrationError("run memory record has no typed finding identity and pointer")
            source = record.get("source")
            grade_file = source.get("grade_file") if isinstance(source, Mapping) else None
            if not isinstance(grade_file, str) or not grade_file:
                raise MemoryMigrationError("run memory record has no source grade pointer")
            try:
                snapshot = (self.path.parent / grade_file).resolve()
                snapshot.relative_to(self.path.parent.resolve())
                source_grade = json.loads(snapshot.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise MemoryMigrationError("run memory source grade is not re-openable") from exc
            if not isinstance(source_grade, Mapping) or source_grade.get("schema") != record.get("grade_schema"):
                raise MemoryMigrationError("run memory source grade does not match its record schema")
        return copy.deepcopy(records)

    def read(self) -> List[Dict[str, Any]]:
        records = self._load()
        for record in records:
            pointer = record.get("fix", {}).get("pointer") if record.get("status") == "fixed" else record.get("pointer")
            try:
                _read_span(self.workspace, pointer or {})
            except (MemoryWriteRefused, TypeError, AttributeError):
                record["freshness"] = "stale"
            else:
                record["freshness"] = "fresh"
        self._revision = self._disk_revision()
        return records

    def _write(self, records: Sequence[Mapping[str, Any]]) -> None:
        if self._disk_revision() != self._revision:
            raise ConcurrentMemoryWrite("run memory changed after it was read; refusing to overwrite another writer")
        payload = _canonical({"schema": MEMORY_SCHEMA, "records": list(records)}) + "\n"
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            raise MemoryError("run memory could not be written") from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        self._revision = self._disk_revision()

    def _snapshot(self, grade: Mapping[str, Any]) -> str:
        directory = self.path.parent / HISTORY_DIRNAME
        digest = _digest(grade)
        path = directory / f"{digest}.json"
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        try:
            directory.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                tmp.write_text(json.dumps(grade, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                os.replace(tmp, path)
        except OSError as exc:
            raise MemoryError("run memory grade snapshot could not be written") from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return path.relative_to(self.path.parent).as_posix()

    def previous_payload(self, records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        active = [r for r in records if r.get("status") == "open"]
        return {
            "failure_names": [str(r.get("writer_item") or "") for r in active],
            "failure_keys": [str(r["finding_key"]) for r in active],
            "contested_keys": [str(r["finding_key"]) for r in active if r.get("pass_streak") == 1],
        }

    def overturned_keys(self, records: Sequence[Mapping[str, Any]]) -> frozenset[str]:
        return frozenset(str(r["finding_key"]) for r in records if r.get("status") == "overturned")

    def record_grade(self, grade: Mapping[str, Any], *, build_id: str, can_pass: bool, pr: str = "") -> MemoryUpdate:
        if not isinstance(grade, Mapping):
            raise MemoryWriteRefused("run memory requires the structured grade record")
        if not isinstance(build_id, str) or not build_id.strip() or not isinstance(can_pass, bool):
            raise MemoryWriteRefused("run memory requires a build id and a boolean pass observation")
        from app.factory.build.product_grader.grade_record import _schema_errors

        errors = _schema_errors(grade)
        if errors:
            raise MemoryMigrationError("run memory refuses an unknown or invalid source grade schema: " + "; ".join(errors))
        head = workspace_fingerprint(self.workspace)
        grade_file = self._snapshot(grade)
        current, refused = extract_findings(grade, self.blueprint, self.workspace, self.capabilities, build_id, grade_file)
        expected_revision = self._revision
        records = self.read()
        self._revision = expected_revision
        by_key = {str(r["finding_key"]): r for r in records}
        current_keys = {str(r["finding_key"]) for r in current}
        reopened = 0
        for new in current:
            key = str(new["finding_key"])
            old = by_key.get(key)
            if old is None:
                new["last_head"] = head
                new["history"] = [{"status": "raised", "source": copy.deepcopy(new["source"]), "head": head}]
                records.append(new)
                by_key[key] = new
                continue
            if old.get("status") == "overturned":
                continue
            if old.get("status") == "fixed":
                reopened += 1
            old["status"] = "open"
            old["pass_streak"] = 0
            old["finding"] = new["finding"]
            old["writer_item"] = new["writer_item"]
            old["pointer"] = new["pointer"]
            old["source"] = new["source"]
            old["last_head"] = head
            old.setdefault("history", []).append({"status": "reopened" if old.get("fix") else "raised", "source": copy.deepcopy(new["source"]), "head": head})
        closed = 0
        for record in records:
            if record.get("status") != "open" or record["finding_key"] in current_keys:
                continue
            if record.get("capability_id") and record.get("capability_id") not in self.capabilities:
                continue
            if not can_pass or record.get("last_head") == head:
                continue
            streak = int(record.get("pass_streak") or 0) + 1
            record["pass_streak"] = streak
            record["last_head"] = head
            if streak < 2:
                record.setdefault("history", []).append({"status": "passed_once", "build_id": build_id, "grade_file": grade_file, "head": head})
                continue
            record["status"] = "fixed"
            active = record.get("pointer") or {}
            try:
                fix_pointer = _file_span(self.workspace, str(active.get("file") or "")) if not active.get("symbol") else _symbol_span(
                    self.workspace, str(active.get("file") or ""), str(active.get("symbol") or "")
                )
            except MemoryWriteRefused:
                record["status"] = "open"
                record["pass_streak"] = 1
                continue
            record["fix"] = {"build_id": build_id, "pr": str(pr or ""), "pointer": fix_pointer, "grade_file": grade_file}
            record.setdefault("history", []).append({"status": "fixed", "build_id": build_id, "grade_file": grade_file, "head": head})
            closed += 1
        self._write(records)
        return MemoryUpdate(len(current), closed, reopened, tuple(refused), grade_file)

    def overturn(self, finding_key: str, *, ruling_id: str, build_id: str) -> None:
        if not isinstance(ruling_id, str) or not ruling_id.strip():
            raise MemoryWriteRefused("an overturned finding requires a fleet-manager ruling id")
        records = self.read()
        matches = [r for r in records if r.get("finding_key") == finding_key]
        if len(matches) != 1:
            raise MemoryWriteRefused("an overturned finding must name exactly one recorded finding")
        record = matches[0]
        record["status"] = "overturned"
        record["pass_streak"] = 0
        record["ruling"] = {"id": str(ruling_id).strip(), "build_id": str(build_id)}
        record.setdefault("history", []).append({"status": "overturned", "ruling_id": str(ruling_id).strip(), "build_id": str(build_id)})
        self._write(records)

    def inject(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        capability_ids: Sequence[str],
        rule_classes: Sequence[str] = (),
        role: str = "writer",
    ) -> Injection:
        caps = set(str(c) for c in capability_ids)
        rules = set(str(r) for r in rule_classes)
        relevant: List[Mapping[str, Any]] = []
        stale = 0
        for record in records:
            if record.get("capability_id") not in caps or (rules and record.get("rule") not in rules):
                continue
            if role != "grader" and record.get("status") == "overturned":
                continue
            if record.get("freshness") == "stale":
                stale += 1
                continue
            relevant.append(record)
        selected: List[str] = []
        selected_records: List[Mapping[str, Any]] = []
        held = 0
        omitted = 0
        total = f"RUN MEMORY -- you hold {{held}} of {len(relevant)} relevant records; {stale} stale excluded; {{omitted}} omitted by budget."
        for record in reversed(relevant):
            if held >= MAX_INJECTION_RECORDS:
                omitted += 1
                continue
            pointer = record.get("fix", {}).get("pointer") if record.get("status") == "fixed" else record.get("pointer")
            try:
                span = _read_span(self.workspace, pointer or {})
            except MemoryWriteRefused:
                omitted += 1
                continue
            finding = _canonical(record.get("finding") or {})
            if record.get("status") == "fixed":
                fix = record.get("fix") or {}
                line = f"- last build you were failed for {finding}; the fix that worked was {span} (build {fix.get('build_id')}; PR {fix.get('pr') or 'not recorded'})"
            elif record.get("status") == "overturned":
                line = f"- prior finding {finding} was overturned by ruling {(record.get('ruling') or {}).get('id')}; do not raise it again. Source span: {span}"
            else:
                line = f"- prior finding {finding}; re-read source span: {span}"
            candidate = total.format(held=held + 1, omitted=omitted) + "\n" + "\n".join([*selected, line]) + "\n"
            if len(candidate.encode("utf-8")) > MAX_INJECTION_BYTES:
                omitted += 1
                continue
            selected.append(line)
            selected_records.append(record)
            held += 1
        while selected:
            text = total.format(held=held, omitted=omitted) + "\n" + "\n".join(selected) + "\n"
            if len(text.encode("utf-8")) <= MAX_INJECTION_BYTES:
                break
            selected.pop()
            selected_records.pop()
            held -= 1
            omitted += 1
        sampled = {str(r["capability_id"]) for r in selected_records if r.get("capability_id")}
        text = total.format(held=held, omitted=omitted) + "\n" + "\n".join(selected) + ("\n" if selected else "")
        return Injection(text, held, len(relevant), stale, omitted, tuple(sorted(sampled)))


def prompt_memory(workspace: Path | str, blueprint: Any, *, role: str = "writer") -> str:
    if not isinstance(blueprint, Mapping):
        from app.factory.build.grader import _as_mapping

        blueprint = _as_mapping(blueprint)
    raw_capabilities = blueprint.get("capabilities") or []
    normalized_capabilities = [
        dict(c) if isinstance(c, Mapping) else dict(vars(c)) if hasattr(c, "__dict__") else {"id": getattr(c, "id", "")}
        for c in raw_capabilities
    ]
    blueprint = dict(blueprint, capabilities=normalized_capabilities)
    capabilities = [str(c.get("id") or "") for c in normalized_capabilities if c.get("id")]
    registry = RunMemory(workspace, capabilities, blueprint=blueprint)
    if not registry.path.exists():
        return ""
    return registry.inject(registry.read(), capability_ids=capabilities, role=role).text

"""Phase 1 -- write-time entailment gate for graded verdicts.

Extends the existing evidence validators (``grade_record.is_pass``,
``foreman.validate_audit``) with a closed defect catalogue, inline span
entailment against file content at the graded commit SHA, AST symbol
resolution, and test-evidence triple binding. A verdict whose evidence
does not entail what it quotes is rejected before it can be written; in
``warn`` mode the rejection is logged and counted but the verdict passes.

No case is special-cased: every rule below is a general mechanism over
verdict structure, file content and run records.
"""

from __future__ import annotations

import ast
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)

#: Closed catalogue of defect codes a FAIL verdict may cite. Unregistered
#: codes are rejected; the catalogue is data, extended by PR, never by the
#: grading model.
DEFECT_CATALOGUE = frozenset({
    "MISSING_TEST",
    "UNBACKED_CLAIM",
    "STALE_EVIDENCE",
    "SPEC_DEVIATION",
    "REGRESSION",
    "SECURITY",
    "DATA_LOSS",
    "ERROR_HANDLING",
    "RESOURCE_LEAK",
    "DOC_DRIFT",
})

MODE_ENV = "ROLE_GATE_MODE"
MODE_ENFORCE = "enforce"
MODE_WARN = "warn"

PASS = "PASS"
FAIL = "FAIL"

# Reject reason codes (also emitted in telemetry).
R_SCHEMA = "verdict_schema"
R_UNREGISTERED_DEFECT = "unregistered_defect_code"
R_EMPTY_EVIDENCE = "empty_evidence_set"
R_FILE_MISSING = "file_missing_at_sha"
R_LINE_OUT_OF_RANGE = "line_out_of_range"
R_SPAN_MISMATCH = "span_mismatch"
R_SYMBOL_UNRESOLVED = "symbol_unresolved"
R_RUN_HASH_MISSING = "run_hash_missing"
R_RUN_SHA_MISMATCH = "run_sha_mismatch"
R_TEST_NOT_EXECUTED = "test_not_executed"


def normalize_span(text: str) -> str:
    """The one locked normalization for span comparison: line endings to
    LF, trailing whitespace stripped per line, internal whitespace runs
    collapsed, leading/trailing blank lines dropped."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"\s+", " ", ln).rstrip() for ln in text.split("\n")]
    return "\n".join(lines).strip("\n").strip()


def git_file_reader(repo_root: Path) -> Callable[[str, str], Optional[str]]:
    """Read a file's content at a commit SHA via ``git show``. Returns
    None when the path does not exist at that SHA."""

    def read(path: str, sha: str) -> Optional[str]:
        proc = subprocess.run(
            ["git", "show", f"{sha}:{path}"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
        )
        return proc.stdout if proc.returncode == 0 else None

    return read


def symbol_header(source: str, symbol: str) -> Optional[str]:
    """The definition header of a top-level or nested symbol: decorator
    lines plus the ``def``/``class`` line(s) through the end of the
    signature (the ``:``), excluding docstring and body. None when the
    symbol does not resolve in the AST of ``source``."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    lines = source.splitlines()

    def find(node: ast.AST) -> Optional[ast.AST]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if child.name == symbol:
                    return child
            found = find(child)
            if found is not None:
                return found
        return None

    target = find(tree)
    if target is None:
        return None
    start = min([d.lineno for d in target.decorator_list] + [target.lineno])
    body_start = target.body[0].lineno if target.body else target.end_lineno
    # Header ends at the last signature line: the line before the first
    # body statement (single-line defs keep def+body on one line; the def
    # line alone is the header there).
    end = body_start - 1 if body_start > target.lineno else target.lineno
    return "\n".join(lines[start - 1 : end])


@dataclass
class Reject:
    reason_code: str
    message: str


@dataclass
class GateResult:
    decision: str  # "accept" | "reject" | "warn"
    rejects: List[Reject] = field(default_factory=list)
    backed_claim_count: int = 0
    telemetry: Dict[str, Any] = field(default_factory=dict)


class EntailmentGate:
    """Validates structured verdict evidence at write time.

    ``file_reader(path, sha) -> Optional[str]`` resolves file content at
    the graded SHA (default: ``git show`` in ``repo_root``).
    ``changed_lines`` maps path -> set of changed line numbers in the
    graded diff; a diff-hunk span is acceptable only for those lines.
    ``test_runs`` maps run hash -> {"sha": str, "executed": [test names]}.
    """

    def __init__(
        self,
        repo_root: Optional[Path] = None,
        file_reader: Optional[Callable[[str, str], Optional[str]]] = None,
        mode: Optional[str] = None,
    ) -> None:
        self._reader = file_reader or git_file_reader(Path(repo_root or "."))
        raw = (mode or os.environ.get(MODE_ENV) or MODE_ENFORCE).lower()
        self.mode = MODE_WARN if raw == MODE_WARN else MODE_ENFORCE

    def check_verdict(
        self,
        verdict: Mapping[str, Any],
        graded_sha: str,
        changed_lines: Optional[Mapping[str, Sequence[int]]] = None,
        test_runs: Optional[Mapping[str, Mapping[str, Any]]] = None,
        turn_id: str = "",
    ) -> GateResult:
        rejects: List[Reject] = []
        label = str(verdict.get("id") or verdict.get("question") or "<verdict>")
        kind = verdict.get("verdict")
        if kind not in (PASS, FAIL):
            rejects.append(Reject(R_SCHEMA, f"{label}: verdict must be exactly PASS or FAIL, got {kind!r}"))
        if kind == FAIL:
            codes = verdict.get("defect_codes")
            if not isinstance(codes, Sequence) or isinstance(codes, str) or not codes:
                rejects.append(Reject(R_SCHEMA, f"{label}: FAIL cites no defect code"))
            else:
                for code in codes:
                    if code not in DEFECT_CATALOGUE:
                        rejects.append(
                            Reject(R_UNREGISTERED_DEFECT, f"{label}: unregistered defect code {code!r}")
                        )
        pointers = verdict.get("pointers")
        backed = 0
        if not isinstance(pointers, Sequence) or isinstance(pointers, str) or not pointers:
            rejects.extend(self._check_layer1(label, kind, verdict.get("layer1")))
        else:
            for p in pointers:
                if not isinstance(p, Mapping):
                    rejects.append(Reject(R_SCHEMA, f"{label}: evidence pointer is not a mapping"))
                    continue
                pre = self._check_pointer(label, p, graded_sha, changed_lines or {}, test_runs or {})
                rejects.extend(pre)
                if not pre:
                    backed += 1
        decision = "accept" if not rejects else ("warn" if self.mode == MODE_WARN else "reject")
        telemetry = {
            "role": "grader",
            "decision": decision,
            "reason_code": rejects[0].reason_code if rejects else "ok",
            "reject_reasons": sorted({r.reason_code for r in rejects}),
            "hedge_count": 0,
            "backed_claim_count": backed,
            "tool_call_count": 0,
            "turn_id": turn_id,
            "mode": self.mode,
        }
        logger.info("entailment_gate %s", telemetry)
        return GateResult(decision=decision, rejects=rejects, backed_claim_count=backed, telemetry=telemetry)

    def _check_layer1(self, label: str, kind: Any, layer1: Any) -> List[Reject]:
        """Empty pointer evidence is rejected for its verdict class unless
        the verdict carries executed Layer-1 deterministic evidence, shaped
        as ``grade_record`` records it: ``ok`` bool plus ``functions`` and
        ``ui`` parts that each ran and recorded a bool ``ok``."""
        if layer1 is None:
            return [Reject(R_EMPTY_EVIDENCE, f"{label}: {kind or 'verdict'} with empty evidence set")]
        if not isinstance(layer1, Mapping):
            return [Reject(R_SCHEMA, f"{label}: layer1 evidence is not a mapping")]
        bad = []
        if not isinstance(layer1.get("ok"), bool):
            bad.append("ok is not a bool")
        for part in ("functions", "ui"):
            sub = layer1.get(part)
            if not isinstance(sub, Mapping) or not isinstance(sub.get("ok"), bool):
                bad.append(f"{part} is not a mapping with a bool ok")
        if bad:
            return [Reject(R_SCHEMA, f"{label}: layer1 evidence not executed ({'; '.join(bad)})")]
        return []

    def _check_pointer(
        self,
        label: str,
        pointer: Mapping[str, Any],
        graded_sha: str,
        changed_lines: Mapping[str, Sequence[int]],
        test_runs: Mapping[str, Mapping[str, Any]],
    ) -> List[Reject]:
        ptype = pointer.get("type")
        if ptype == "file_line":
            return self._check_file_line(label, pointer, graded_sha, changed_lines)
        if ptype == "symbol":
            return self._check_symbol(label, pointer, graded_sha)
        if ptype == "test_run":
            return self._check_test_run(label, pointer, graded_sha, test_runs)
        return [Reject(R_SCHEMA, f"{label}: unknown pointer type {ptype!r}")]

    def _check_file_line(
        self,
        label: str,
        pointer: Mapping[str, Any],
        graded_sha: str,
        changed_lines: Mapping[str, Sequence[int]],
    ) -> List[Reject]:
        path, line, span = pointer.get("path"), pointer.get("line"), pointer.get("quoted_span")
        content = self._reader(str(path), graded_sha) if path else None
        if content is None:
            return [Reject(R_FILE_MISSING, f"{label}: file {path!r} missing at SHA {graded_sha}")]
        lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if not isinstance(line, int) or line < 1 or line > len(lines):
            return [Reject(R_LINE_OUT_OF_RANGE, f"{label}: {path}:{line} out of range at SHA {graded_sha}")]
        actual = normalize_span(lines[line - 1])
        quoted = normalize_span(str(span or ""))
        if quoted and quoted == actual:
            return []
        hunk = normalize_span(str(pointer.get("diff_hunk") or ""))
        if hunk and quoted == hunk and line in set(changed_lines.get(str(path), ())):
            return []
        return [Reject(
            R_SPAN_MISMATCH,
            f"{label}: quoted_span does not match {path}:{line} at SHA {graded_sha} "
            f"(quoted {quoted!r}, actual {actual!r})",
        )]

    def _check_symbol(self, label: str, pointer: Mapping[str, Any], graded_sha: str) -> List[Reject]:
        path, symbol, span = pointer.get("path"), pointer.get("symbol"), pointer.get("quoted_span")
        content = self._reader(str(path), graded_sha) if path else None
        if content is None:
            return [Reject(R_FILE_MISSING, f"{label}: file {path!r} missing at SHA {graded_sha}")]
        header = symbol_header(content, str(symbol or ""))
        if header is None:
            return [Reject(R_SYMBOL_UNRESOLVED, f"{label}: symbol {symbol!r} does not resolve in {path} at SHA {graded_sha}")]
        if normalize_span(str(span or "")) == normalize_span(header):
            return []
        return [Reject(
            R_SPAN_MISMATCH,
            f"{label}: quoted_span is not the definition header of {symbol!r} in {path} at SHA {graded_sha}",
        )]

    def _check_test_run(
        self,
        label: str,
        pointer: Mapping[str, Any],
        graded_sha: str,
        test_runs: Mapping[str, Mapping[str, Any]],
    ) -> List[Reject]:
        run_hash, test_name = str(pointer.get("run_hash") or ""), str(pointer.get("test_name") or "")
        run = test_runs.get(run_hash)
        if run is None:
            return [Reject(R_RUN_HASH_MISSING, f"{label}: run hash {run_hash!r} does not exist")]
        if str(run.get("sha") or "") != graded_sha:
            return [Reject(
                R_RUN_SHA_MISMATCH,
                f"{label}: run {run_hash!r} ran at SHA {run.get('sha')!r}, not graded SHA {graded_sha}",
            )]
        executed = run.get("executed") or []
        if test_name not in executed:
            return [Reject(
                R_TEST_NOT_EXECUTED,
                f"{label}: test {test_name!r} is not in the executed-test list of run {run_hash!r}",
            )]
        return []

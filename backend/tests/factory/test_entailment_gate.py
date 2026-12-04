"""Phase 1 entailment gate: parametrized cases a-h from the 5-layer plan.

Every content assertion runs through the real gate with an injected
file reader (hermetic; no git repo needed). Two inputs per rule, one
negative per rule.
"""

from __future__ import annotations

import pytest

from app.factory.build.product_grader.entailment_gate import (
    R_SCHEMA,
    DEFECT_CATALOGUE,
    MODE_ENFORCE,
    MODE_WARN,
    R_EMPTY_EVIDENCE,
    R_FILE_MISSING,
    R_RUN_HASH_MISSING,
    R_RUN_SHA_MISMATCH,
    R_SPAN_MISMATCH,
    R_SYMBOL_UNRESOLVED,
    R_TEST_NOT_EXECUTED,
    R_UNREGISTERED_DEFECT,
    EntailmentGate,
    normalize_span,
    symbol_header,
)

SHA = "a" * 40
OTHER_SHA = "b" * 40

FILES = {
    "pkg/alpha.py": (
        "import os\n"
        "\n"
        "@decorator\n"
        "def compute_total(\n"
        "    left: int,\n"
        "    right: int,\n"
        ") -> int:\n"
        "    return left + right\n"
    ),
    "pkg/beta.py": "class Ledger:\n    def close(self) -> None:\n        pass\n",
}

RUNS = {
    "run-1": {"sha": SHA, "executed": ["test_alpha", "test_beta"]},
    "run-2": {"sha": OTHER_SHA, "executed": ["test_gamma"]},
}


def reader(path, sha):
    return FILES.get(path)


def gate(mode=MODE_ENFORCE):
    return EntailmentGate(file_reader=reader, mode=mode)


def check(v, sha=SHA, mode=MODE_ENFORCE, **kw):
    kw.setdefault("test_runs", RUNS)
    return gate(mode).check_verdict(v, sha, **kw)


def ok_verdict(**over):
    v = {
        "id": "q1",
        "verdict": "PASS",
        "pointers": [{"type": "test_run", "run_hash": "run-1", "test_name": "test_alpha"}],
    }
    v.update(over)
    return v


# (a) valid pointer + matching span + valid run hash -> accepted
@pytest.mark.parametrize(
    "pointer",
    [
        {"type": "file_line", "path": "pkg/alpha.py", "line": 1, "quoted_span": "import os"},
        {"type": "file_line", "path": "pkg/beta.py", "line": 1, "quoted_span": "class Ledger:"},
        {"type": "test_run", "run_hash": "run-1", "test_name": "test_beta"},
    ],
)
def test_valid_pointers_accepted(pointer):
    res = check(ok_verdict(pointers=[pointer]), SHA)
    assert res.decision == "accept", [r.message for r in res.rejects]
    assert res.backed_claim_count == 1


# (b) real file:line with mismatched span -> rejected
@pytest.mark.parametrize(
    "path,line,span",
    [
        ("pkg/alpha.py", 1, "import sys"),
        ("pkg/beta.py", 1, "class Ledger: pass"),
    ],
)
def test_mismatched_span_rejected(path, line, span):
    p = {"type": "file_line", "path": path, "line": line, "quoted_span": span}
    res = check(ok_verdict(pointers=[p]), SHA)
    assert res.decision == "reject"
    assert [r.reason_code for r in res.rejects] == [R_SPAN_MISMATCH]
    assert f"{path}:{line}" in res.rejects[0].message


# (c) real test name with missing/mismatched run hash -> rejected
@pytest.mark.parametrize(
    "pointer,code",
    [
        ({"type": "test_run", "run_hash": "run-404", "test_name": "test_alpha"}, R_RUN_HASH_MISSING),
        ({"type": "test_run", "run_hash": "run-2", "test_name": "test_gamma"}, R_RUN_SHA_MISMATCH),
        ({"type": "test_run", "run_hash": "run-1", "test_name": "test_gamma"}, R_TEST_NOT_EXECUTED),
    ],
)
def test_test_run_triple_binding(pointer, code):
    res = check(ok_verdict(pointers=[pointer]), SHA)
    assert res.decision == "reject"
    assert [r.reason_code for r in res.rejects] == [code]


# (d) unregistered defect code -> rejected
@pytest.mark.parametrize("code", ["MADE_UP", "REGRESION"])
def test_unregistered_defect_code_rejected(code):
    v = ok_verdict(verdict="FAIL", defect_codes=[code])
    res = check(v, SHA)
    assert res.decision == "reject"
    assert [r.reason_code for r in res.rejects] == [R_UNREGISTERED_DEFECT]
    assert code in res.rejects[0].message


@pytest.mark.parametrize("code", sorted(DEFECT_CATALOGUE)[:2])
def test_registered_defect_code_accepted(code):
    v = ok_verdict(verdict="FAIL", defect_codes=[code])
    assert check(v, SHA).decision == "accept"


# (e) file missing at SHA -> rejected
@pytest.mark.parametrize("path", ["pkg/gone.py", "pkg/nope.py"])
def test_file_missing_at_sha_rejected(path):
    p = {"type": "file_line", "path": path, "line": 1, "quoted_span": "x = 1"}
    res = check(ok_verdict(pointers=[p]), SHA)
    assert [r.reason_code for r in res.rejects] == [R_FILE_MISSING]
    assert path in res.rejects[0].message


# (f) symbol does not resolve -> rejected
@pytest.mark.parametrize("symbol", ["missing_fn", "ComputeTotal"])
def test_symbol_unresolved_rejected(symbol):
    p = {"type": "symbol", "path": "pkg/alpha.py", "symbol": symbol, "quoted_span": "def x():"}
    res = check(ok_verdict(pointers=[p]), SHA)
    assert [r.reason_code for r in res.rejects] == [R_SYMBOL_UNRESOLVED]
    assert symbol in res.rejects[0].message


# (g) span matching only after stated normalization -> accepted
@pytest.mark.parametrize(
    "line,span",
    [
        (1, "  import   os  \n"),
        (7, "    )   ->   int:  "),
    ],
)
def test_normalization_accepted(line, span):
    p = {"type": "file_line", "path": "pkg/alpha.py", "line": line, "quoted_span": span}
    res = check(ok_verdict(pointers=[p]), SHA)
    assert res.decision == "accept", [r.message for r in res.rejects]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("a\r\n  b   c \r\n", "a\n b c"),
        ("  x\ty  \r z\n\n", "x y\n z"),
    ],
)
def test_normalize_span_locked(raw, expected):
    assert normalize_span(raw) == expected


# (h) empty evidence set -> rejected for its class; a Layer-1 deterministic
# PASS is accepted with executed Layer-1 evidence (corrected bar, 05:55Z).
@pytest.mark.parametrize("kind,extra", [("PASS", {}), ("FAIL", {"defect_codes": ["REGRESSION"]})])
@pytest.mark.parametrize("pointers", [[], None])
def test_empty_evidence_rejected(kind, extra, pointers):
    v = ok_verdict(verdict=kind, pointers=pointers, **extra)
    res = check(v, SHA)
    assert res.decision == "reject"
    assert R_EMPTY_EVIDENCE in [r.reason_code for r in res.rejects]


@pytest.mark.parametrize(
    "kind,layer1,extra",
    [
        ("PASS", {"ok": True, "functions": {"ok": True}, "ui": {"ok": True}}, {}),
        ("PASS", {"ok": True, "functions": {"ok": True, "seed": 7}, "ui": {"ok": True, "steps": 3}}, {}),
        ("FAIL", {"ok": False, "functions": {"ok": False}, "ui": {"ok": True}}, {"defect_codes": ["REGRESSION"]}),
    ],
)
def test_layer1_executed_evidence_accepted(kind, layer1, extra):
    v = ok_verdict(verdict=kind, pointers=[], layer1=layer1, **extra)
    res = check(v, SHA)
    assert res.decision == "accept", [r.message for r in res.rejects]


@pytest.mark.parametrize(
    "layer1",
    [
        {"ok": "yes", "functions": {"ok": True}, "ui": {"ok": True}},
        {"ok": True, "functions": {"ok": True}},
        {"ok": True, "functions": {"ok": 1}, "ui": {"ok": True}},
        {"ok": True, "functions": {"ok": True}, "ui": None},
        "GREEN",
    ],
)
def test_layer1_unexecuted_evidence_rejected(layer1):
    v = ok_verdict(pointers=[], layer1=layer1)
    res = check(v, SHA)
    assert res.decision == "reject"
    assert R_SCHEMA in [r.reason_code for r in res.rejects]


# Symbol header rule (note 13): signature accepted; body line and whole
# function rejected.
HEADER = "@decorator\ndef compute_total(\n left: int,\n right: int,\n) -> int:"


@pytest.mark.parametrize(
    "span,accepted",
    [
        (HEADER, True),
        ("@decorator\ndef  compute_total(\n  left: int,\n  right: int,\n) -> int:", True),
        ("def compute_total(\n    left: int,\n    right: int,\n) -> int:", False),
        ("@decorator\ndef compute_total(left: int, right: int) -> int:", False),
        ("return left + right", False),
        (HEADER + "\nreturn left + right", False),
    ],
)
def test_symbol_header_rule(span, accepted):
    p = {"type": "symbol", "path": "pkg/alpha.py", "symbol": "compute_total", "quoted_span": span}
    res = check(ok_verdict(pointers=[p]), SHA)
    assert (res.decision == "accept") is accepted, [r.message for r in res.rejects]


def test_symbol_header_excludes_body():
    header = symbol_header(FILES["pkg/alpha.py"], "compute_total")
    assert "return" not in header
    assert header.startswith("@decorator")
    assert symbol_header(FILES["pkg/alpha.py"], "absent") is None


# Diff hunk: allowed only when the pointer resolves to a changed line.
@pytest.mark.parametrize("changed,accepted", [([2], True), ([3], False), ([], False)])
def test_diff_hunk_only_on_changed_line(changed, accepted):
    p = {
        "type": "file_line",
        "path": "pkg/alpha.py",
        "line": 2,
        "quoted_span": "import json",
        "diff_hunk": "import json",
    }
    res = check(ok_verdict(pointers=[p]), SHA, changed_lines={"pkg/alpha.py": changed})
    assert (res.decision == "accept") is accepted, [r.message for r in res.rejects]


# Mode: warn logs and passes; enforce rejects. Same input both ways.
@pytest.mark.parametrize("path", ["pkg/gone.py", "pkg/nope.py"])
def test_warn_mode_passes_and_counts(path):
    p = {"type": "file_line", "path": path, "line": 1, "quoted_span": "x = 1"}
    v = ok_verdict(pointers=[p])
    warned = check(v, SHA, mode=MODE_WARN)
    assert warned.decision == "warn"
    assert warned.telemetry["reject_reasons"] == [R_FILE_MISSING]
    enforced = check(v, SHA)
    assert enforced.decision == "reject"


@pytest.mark.parametrize("turn,backed", [("t-9", 1), ("t-42", 1)])
def test_telemetry_shape(turn, backed):
    res = check(ok_verdict(), SHA, turn_id=turn)
    for key in ("role", "decision", "reason_code", "hedge_count", "backed_claim_count", "tool_call_count", "turn_id"):
        assert key in res.telemetry
    assert res.telemetry["turn_id"] == turn
    assert res.telemetry["backed_claim_count"] == backed


@pytest.mark.parametrize(
    "good",
    [
        {"type": "file_line", "path": "pkg/alpha.py", "line": 1, "quoted_span": "import os"},
        {"type": "test_run", "run_hash": "run-1", "test_name": "test_beta"},
    ],
)
def test_mixed_pointers_backed_count(good):
    v = ok_verdict(pointers=[
        good,
        {"type": "file_line", "path": "pkg/gone.py", "line": 1, "quoted_span": "x"},
    ])
    res = check(v, SHA)
    assert res.decision == "reject"
    assert res.backed_claim_count == 1


# Survivor-killers: real git reader, schema branches, symbol file-missing.
import subprocess  # noqa: E402

from app.factory.build.product_grader.entailment_gate import git_file_reader  # noqa: E402


@pytest.mark.parametrize("name,body", [("one.py", "x = 1\n"), ("two.py", "y = 2\n")])
def test_git_file_reader_reads_at_sha(tmp_path, name, body):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "PATH": __import__("os").environ["PATH"]}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    (tmp_path / name).write_text(body)
    subprocess.run(["git", "add", name], cwd=tmp_path, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c"], cwd=tmp_path, env=env, check=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, env=env,
                         capture_output=True, text=True, check=True).stdout.strip()
    read = git_file_reader(tmp_path)
    assert read(name, sha) == body
    assert read("absent.py", sha) is None
    assert read(name, "0" * 40) is None


@pytest.mark.parametrize("kind", ["pass", None])
def test_verdict_kind_schema(kind):
    res = check(ok_verdict(verdict=kind))
    assert res.decision == "reject"
    assert R_SCHEMA in [r.reason_code for r in res.rejects]


@pytest.mark.parametrize("pointer", ["not-a-mapping", {"type": "telepathy"}])
def test_bad_pointer_schema(pointer):
    res = check(ok_verdict(pointers=[pointer]))
    assert res.decision == "reject"
    assert R_SCHEMA in [r.reason_code for r in res.rejects]


@pytest.mark.parametrize("path", ["pkg/gone.py", "pkg/nope.py"])
def test_symbol_file_missing(path):
    p = {"type": "symbol", "path": path, "symbol": "f", "quoted_span": "def f():"}
    res = check(ok_verdict(pointers=[p]))
    assert [r.reason_code for r in res.rejects] == [R_FILE_MISSING]


@pytest.mark.parametrize("codes", [None, "REGRESSION", []])
def test_fail_without_code_list(codes):
    v = ok_verdict(verdict="FAIL", defect_codes=codes)
    res = check(v)
    assert res.decision == "reject"
    assert R_SCHEMA in [r.reason_code for r in res.rejects]

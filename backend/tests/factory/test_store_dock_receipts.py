"""Store dock check 1: both QA receipts are PASS (locked spec D.1, contract 5).

Receipts are written with FQA's real ``write_receipts`` and read back by the
dock through ``certify_receipts``; every refusal names who failed and why.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.build.store_dock_receipts as dock_receipts
from app.factory.build.qa.brief import RECEIPTS_FILE, qa_root, write_receipts


@pytest.mark.parametrize(
    "tester, grader",
    [
        ({"verdict": "PASS"}, {"verdict": "PASS"}),
        ({"verdict": "PASS", "probes": 7}, {"verdict": "PASS", "notes": "level specs met"}),
    ],
)
def test_certify_receipts_two_passes_is_green(tmp_path: Path, tester, grader):
    root = qa_root(tmp_path / "ws")
    write_receipts(root, tester, grader)
    cert = dock_receipts.certify_receipts(root)
    assert cert.ok is True
    assert cert.reasons == ()
    assert cert.verdicts == (("tester", "PASS"), ("grader", "PASS"))


@pytest.mark.parametrize(
    "tester, grader, expected",
    [
        ({"verdict": "FAIL"}, {"verdict": "PASS"}, ["the Tester verdict is FAIL, not PASS"]),
        ({"verdict": "PASS"}, {"verdict": "FAIL"}, ["the Grader verdict is FAIL, not PASS"]),
        (
            {"verdict": "ERROR"},
            {"verdict": "PASS"},
            ["the Tester run ended in a Factory error (ERROR), so the product was not judged"],
        ),
        (
            {"verdict": "FAIL"},
            {"verdict": "ERROR"},
            [
                "the Tester verdict is FAIL, not PASS",
                "the Grader run ended in a Factory error (ERROR), so the product was not judged",
            ],
        ),
        ({"verdict": "PASS"}, None, ["no Grader receipt: the Grader recorded no verdict"]),
    ],
)
def test_certify_receipts_any_non_pass_fails_with_its_reason(tmp_path: Path, tester, grader, expected):
    root = tmp_path / "vault"
    write_receipts(root, tester, grader)
    cert = dock_receipts.certify_receipts(root)
    assert cert.ok is False
    assert list(cert.reasons) == expected


@pytest.mark.parametrize("make_root", [lambda p: p / "never", lambda p: qa_root(p / "ws")])
def test_certify_receipts_missing_file_fails(tmp_path: Path, make_root):
    cert = dock_receipts.certify_receipts(make_root(tmp_path))
    assert cert.ok is False
    assert cert.reasons == (f"no QA receipts: {RECEIPTS_FILE} was never written",)


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        json.dumps({"schema": "qa_receipts.v0", "tester": {"verdict": "PASS"}, "grader": {"verdict": "PASS"}}),
    ],
)
def test_certify_receipts_unreadable_file_fails_not_green(tmp_path: Path, body):
    root = tmp_path / "vault"
    root.mkdir()
    (root / RECEIPTS_FILE).write_text(body, encoding="utf-8")
    cert = dock_receipts.certify_receipts(root)
    assert cert.ok is False
    assert len(cert.reasons) == 1
    assert cert.reasons[0].startswith("the QA receipts could not be read: ")


@pytest.mark.parametrize(
    "tester, grader",
    [
        ({"verdict": "PASS"}, "PASS"),
        ([{"verdict": "PASS"}], {"verdict": "PASS"}),
    ],
)
def test_certify_receipts_record_not_an_object_is_no_receipt(tmp_path: Path, tester, grader):
    root = tmp_path / "vault"
    root.mkdir()
    body = {"schema": "qa_receipts.v1", "tester": tester, "grader": grader}
    (root / RECEIPTS_FILE).write_text(json.dumps(body), encoding="utf-8")
    cert = dock_receipts.certify_receipts(root)
    assert cert.ok is False
    assert any(r.startswith("no ") and "receipt" in r for r in cert.reasons)

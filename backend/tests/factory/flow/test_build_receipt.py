"""build_receipt: write_receipt, load_receipt and the BuildReceipt rules
(module app.factory.flow.build_receipt)."""

from __future__ import annotations

import json

import pytest

from app.factory.flow.build_receipt import (
    RECEIPT_RELPATH,
    BuildReceipt,
    ReceiptInvalid,
    ReceiptNotFound,
    load_receipt,
    write_receipt,
)

H1, H2 = "a" * 64, "b" * 64


def _data(**over):
    base = {
        "build_id": "b1",
        "round": 1,
        "status": "BUILT",
        "level": "prototype",
        "work_plan_sha256": H1,
        "build_brief_sha256": H2,
        "files_written": ["src/m1.py"],
        "manifest_missing": [],
        "selftest": {"argv": ["pytest"], "exit_code": 0, "timed_out": False, "output_tail": "ok", "seconds": 0.1},
        "start": {"argv": ["uvicorn", "app:app"], "port": 8000, "health": "/health"},
    }
    base.update(over)
    return base


@pytest.mark.parametrize("build_id,rnd", [("b1", 1), ("zz9", 2)])
def test_receipt_file_round_trip(tmp_path, build_id, rnd):
    receipt = BuildReceipt.model_validate(_data(build_id=build_id, round=rnd))
    path = write_receipt(tmp_path, receipt)
    assert path == tmp_path / RECEIPT_RELPATH
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["schema"] == "build_receipt.v1"
    again = load_receipt(tmp_path)
    assert (again.build_id, again.round) == (build_id, rnd)


def test_missing_file_says_so(tmp_path):
    with pytest.raises(ReceiptNotFound):
        load_receipt(tmp_path)


@pytest.mark.parametrize(
    "over",
    [
        {"manifest_missing": ["src/m2.py"]},
        {"selftest": {"argv": ["t"], "exit_code": 1, "timed_out": False, "output_tail": "", "seconds": 0.1}},
        {"selftest": {"argv": ["t"], "exit_code": None, "timed_out": True, "output_tail": "", "seconds": 0.1}},
        {"start": None},
        {"start": {"argv": [], "port": 8000, "health": "/h"}},
        {"start": {"argv": ["x"], "port": 0, "health": "/h"}},
        {"start": {"argv": ["x"], "port": 70000, "health": "/h"}},
        {"start": {"argv": ["x"], "port": 8000, "health": "h"}},
        {"start": {"argv": ["x", ""], "port": 8000, "health": "/h"}},
        {"work_plan_sha256": "xyz"},
        {"build_brief_sha256": "A" * 64},
        {"files_written": ["/etc/passwd"]},
        {"files_written": ["../out.py"]},
        {"manifest_missing": ["C:/x.py"], "status": "NOT_BUILT", "files_written": ["a/../../b"]},
        {"round": 0},
        {"schema": "build_receipt.v2"},
        {"unknown_field": 1},
    ],
)
def test_a_receipt_that_breaks_a_rule_is_refused(over):
    with pytest.raises(ValueError):
        BuildReceipt.model_validate(_data(**over))


@pytest.mark.parametrize(
    "over",
    [
        {"status": "NOT_BUILT", "manifest_missing": ["src/m2.py"], "start": None},
        {"status": "NOT_BUILT", "selftest": {"argv": ["t"], "exit_code": 2, "timed_out": False, "output_tail": "", "seconds": 0.1}},
    ],
)
def test_a_not_built_receipt_may_carry_the_red_facts(over):
    assert BuildReceipt.model_validate(_data(**over)).status == "NOT_BUILT"


@pytest.mark.parametrize("text", ["nope", json.dumps({"schema": "build_receipt.v1"})])
def test_load_refuses_a_bad_file(tmp_path, text):
    (tmp_path / "docs").mkdir()
    (tmp_path / RECEIPT_RELPATH).write_text(text, encoding="utf-8")
    with pytest.raises(ReceiptInvalid):
        load_receipt(tmp_path)

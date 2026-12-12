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
    make_receipt,
    write_receipt,
)
from app.factory.flow.build_facts import derive_facts
from app.factory.flow.build_selftest import SelfTestResult
from tests.factory.flow.build_root import make_root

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


def _facts_data(root, **over):
    f = derive_facts(root)
    facts = {"level": f.level, "work_plan_sha256": f.work_plan_sha256, "build_brief_sha256": f.build_brief_sha256,
             "files_written": f.files_written, "manifest_missing": f.manifest_missing}
    facts.update(over)
    return _data(**facts)


@pytest.mark.parametrize("build_id,rnd", [("b1", 1), ("zz9", 2)])
def test_receipt_file_round_trip(tmp_path, build_id, rnd):
    make_root(tmp_path, ["src/m1.py"])
    receipt = BuildReceipt.model_validate(_facts_data(tmp_path, build_id=build_id, round=rnd))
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


@pytest.mark.parametrize(
    "lie",
    [
        {"level": "no-such-level"},
        {"work_plan_sha256": "0" * 64},
        {"build_brief_sha256": "0" * 64},
        {"files_written": ["src/m1.py", "never/written.py"]},
        {"files_written": []},
        {"manifest_missing": ["src/m1.py"], "status": "NOT_BUILT"},
    ],
)
def test_write_refuses_facts_the_root_does_not_bear_out(tmp_path, lie):
    make_root(tmp_path, ["src/m1.py"])
    receipt = BuildReceipt.model_validate(_facts_data(tmp_path, **lie))
    with pytest.raises(ReceiptInvalid):
        write_receipt(tmp_path, receipt)


@pytest.mark.parametrize(
    "paths,scratch,expect_missing",
    [
        (["src/a.py", "src/b.py"], [], ["src/b.py"]),
        (["src/a.py"], ["blk"], ["scratch_blocks/blk/block.json"]),
    ],
)
def test_a_file_missing_on_disk_means_not_built(tmp_path, paths, scratch, expect_missing):
    make_root(tmp_path, paths, scratch=scratch)
    for rel in expect_missing:
        (tmp_path / rel).unlink(missing_ok=True)
    green = SelfTestResult(argv=["t"], exit_code=0, timed_out=False, output_tail="", seconds=0.1)
    receipt = make_receipt(tmp_path, build_id="m", round=1, selftest=green,
                           start={"argv": ["x"], "port": 8000, "health": "/h"})
    assert receipt.status == "NOT_BUILT"
    assert receipt.manifest_missing == expect_missing


@pytest.mark.parametrize("missing", [["env_settings"], ["deploy_scripts", "env_settings"]])
def test_built_refuses_environment_items_not_declared(missing):
    with pytest.raises(ValueError):
        BuildReceipt.model_validate(_data(environment_missing=missing))
    assert BuildReceipt.model_validate(_data(environment_missing=missing, status="NOT_BUILT")).status == "NOT_BUILT"


@pytest.mark.parametrize("level,lie", [("pilot", []), ("pilot", ["env_settings"])])
def test_write_refuses_an_environment_gap_list_the_root_does_not_bear_out(tmp_path, level, lie):
    make_root(tmp_path, ["src/m1.py"], level=level)
    data = _facts_data(tmp_path, status="NOT_BUILT", environment_missing=lie)
    with pytest.raises(ReceiptInvalid):
        write_receipt(tmp_path, BuildReceipt.model_validate(data))


@pytest.mark.parametrize("bad", ["../out.env", "/abs/out.env", "C:\out.env"])
def test_an_environment_path_outside_the_root_is_refused_by_the_receipt(bad):
    good = _data(environment=[{"id": "env_settings", "paths": ["ops/app.env"]}], status="NOT_BUILT")
    assert BuildReceipt.model_validate(good).environment[0].paths == ["ops/app.env"]
    with pytest.raises(ValueError):
        BuildReceipt.model_validate(_data(environment=[{"id": "env_settings", "paths": [bad]}], status="NOT_BUILT"))

"""Store dock check 3: STORE_RECOMMENDATIONS.json (locked spec D.3, ruling 6.2).

Real inputs: the manifest is parsed by FBRIEF's ``manifest_from_dict``, the
receipts are written by FQA's ``write_receipts`` and read by the dock's check 1.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import app.factory.build.store_dock_recommendations as dock_recs
from app.factory.build.build_manifest import manifest_from_dict
from app.factory.build.qa.brief import RECEIPTS_FILE, write_receipts
from app.factory.build.store_dock_receipts import certify_receipts
from app.factory.build.store_override import tree_hash


def _manifest(scratch):
    return manifest_from_dict({"schema": "build_manifest.v1", "fetched": [], "build_from_scratch": scratch})


def _ship(product: Path, cid: str, text: str) -> None:
    folder = product / "blocks" / cid
    folder.mkdir(parents=True)
    (folder / "block.json").write_text(json.dumps({"name": cid}), encoding="utf-8")
    (folder / "block.py").write_text(text, encoding="utf-8")


def _receipts(tmp_path: Path, tester="PASS", grader="PASS"):
    vault = tmp_path / "vault"
    write_receipts(vault, {"verdict": tester}, {"verdict": grader})
    return certify_receipts(vault), vault / RECEIPTS_FILE


@pytest.mark.parametrize(
    "scratch",
    [
        [{"capability_id": "cap_ledger", "reason": "architect"}],
        [
            {"capability_id": "cap_ledger", "reason": "architect"},
            {"capability_id": "cap_mailer", "reason": "missing_in_store", "block_id": "store_mailer"},
        ],
    ],
)
def test_write_recommendations_offers_each_scratch_block_with_its_receipts(tmp_path: Path, scratch):
    product = tmp_path / "product"
    for i, row in enumerate(scratch):
        _ship(product, row["capability_id"], f"def run(x):\n    return x * {i + 2}\n")
    receipts, receipts_file = _receipts(tmp_path)
    out = dock_recs.write_recommendations(
        tmp_path / "record", product, _manifest(scratch).build_from_scratch, receipts, receipts_file, checks_passed=True
    )
    assert out.written == tmp_path / "record" / dock_recs.RECOMMENDATIONS_FILE
    assert out.offered == tuple(r["capability_id"] for r in scratch)
    assert out.notes == ()
    body = json.loads(out.written.read_text(encoding="utf-8"))
    assert body["schema"] == "store_recommendations.v1"
    sha = hashlib.sha256(receipts_file.read_bytes()).hexdigest()
    for row, block in zip(scratch, body["blocks"]):
        assert block["capability_id"] == row["capability_id"]
        assert block["reason"] == row["reason"]
        assert block["store_block_id"] == row.get("block_id", "")
        assert block["content_hash"] == tree_hash(product / "blocks" / row["capability_id"])
        assert block["receipts"] == {"tester": "PASS", "grader": "PASS", "receipts_sha256": sha}


@pytest.mark.parametrize(
    "tester, grader, checks_passed",
    [("PASS", "PASS", False), ("FAIL", "PASS", True), ("PASS", "ERROR", True)],
)
def test_write_recommendations_not_written_unless_build_passed(tmp_path: Path, tester, grader, checks_passed):
    product = tmp_path / "product"
    _ship(product, "cap_ledger", "def run(x):\n    return x\n")
    receipts, receipts_file = _receipts(tmp_path, tester, grader)
    rows = _manifest([{"capability_id": "cap_ledger", "reason": "architect"}]).build_from_scratch
    out = dock_recs.write_recommendations(
        tmp_path / "record", product, rows, receipts, receipts_file, checks_passed=checks_passed
    )
    assert out.written is None
    assert out.offered == ()
    assert out.notes == ("not written: the build did not pass the checks before it",)
    assert not (tmp_path / "record" / dock_recs.RECOMMENDATIONS_FILE).exists()


@pytest.mark.parametrize("missing", ["cap_ledger", "cap_mailer"])
def test_write_recommendations_leaves_out_an_unshipped_folder_with_a_note(tmp_path: Path, missing):
    product = tmp_path / "product"
    scratch = [{"capability_id": "cap_ledger", "reason": "architect"}, {"capability_id": "cap_mailer", "reason": "architect"}]
    for row in scratch:
        if row["capability_id"] != missing:
            _ship(product, row["capability_id"], "def run(x):\n    return x\n")
    receipts, receipts_file = _receipts(tmp_path)
    out = dock_recs.write_recommendations(
        tmp_path / "record", product, _manifest(scratch).build_from_scratch, receipts, receipts_file, checks_passed=True
    )
    kept = tuple(r["capability_id"] for r in scratch if r["capability_id"] != missing)
    assert out.offered == kept
    assert out.notes == (f"{missing}: left out, the build ships no blocks/{missing}/",)
    assert [b["capability_id"] for b in json.loads(out.written.read_text(encoding="utf-8"))["blocks"]] == list(kept)


@pytest.mark.parametrize("break_what", ["out_dir_is_a_file", "receipts_file_gone"])
def test_write_recommendations_failure_is_a_note_never_a_raise(tmp_path: Path, break_what):
    product = tmp_path / "product"
    _ship(product, "cap_ledger", "def run(x):\n    return x\n")
    receipts, receipts_file = _receipts(tmp_path)
    out_dir = tmp_path / "record"
    if break_what == "out_dir_is_a_file":
        out_dir.write_text("not a folder", encoding="utf-8")
    else:
        receipts_file.unlink()
    rows = _manifest([{"capability_id": "cap_ledger", "reason": "architect"}]).build_from_scratch
    out = dock_recs.write_recommendations(out_dir, product, rows, receipts, receipts_file, checks_passed=True)
    assert out.written is None
    assert out.offered == ()
    assert len(out.notes) == 1 and out.notes[0].startswith("not written: ")


@pytest.mark.parametrize(
    ("unreadable", "exc"),
    [
        ("cap_ledger", PermissionError(13, "Permission denied", "blocks/cap_ledger/block.py")),
        ("cap_mailer", FileNotFoundError(2, "No such file or directory", "blocks/cap_mailer/block.json")),
    ],
)
def test_write_recommendations_unhashable_folder_is_a_note_never_a_raise(tmp_path: Path, monkeypatch, unreadable, exc):
    product = tmp_path / "product"
    scratch = [{"capability_id": "cap_ledger", "reason": "architect"}, {"capability_id": "cap_mailer", "reason": "architect"}]
    for row in scratch:
        _ship(product, row["capability_id"], "def run(x):\n    return x\n")

    def hash_or_fail(folder):
        if Path(folder).name == unreadable:
            raise exc
        return tree_hash(folder)

    monkeypatch.setattr(dock_recs, "tree_hash", hash_or_fail)
    receipts, receipts_file = _receipts(tmp_path)
    out = dock_recs.write_recommendations(
        tmp_path / "record", product, _manifest(scratch).build_from_scratch, receipts, receipts_file, checks_passed=True
    )
    assert out.written is None
    assert out.offered == ()
    assert out.notes == (f"not written: {unreadable}: blocks/{unreadable}/ could not be hashed: {exc}",)
    assert not (tmp_path / "record" / dock_recs.RECOMMENDATIONS_FILE).exists()

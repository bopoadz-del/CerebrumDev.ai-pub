"""Chain: a work plan manifest on disk -> dispatches and fails -> a real self-test
run -> BUILD_LEDGER.json and BUILD_RECEIPT.json on disk -> read back as step 8 does.

Modules: app.factory.flow.build_referee, build_selftest, build_receipt.
"""

from __future__ import annotations

import sys

import pytest

from app.factory.flow.build_receipt import BuildReceipt, ReceiptNotFound, load_receipt, write_receipt
from app.factory.flow.build_referee import DispatchRefused, FailLedger
from app.factory.flow.build_selftest import run_selftest

H = "c" * 64


def _manifest(root, paths):
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "MANIFEST.txt").write_text("\n".join(paths), encoding="utf-8")
    return (root / "docs" / "MANIFEST.txt").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    "paths,failing,agents",
    [
        (["svc/a.py", "svc/b.py"], ["svc/a.py"], ("one", "two")),
        (["pkg/x.py", "pkg/y.py", "pkg/z.py"], ["pkg/y.py", "pkg/z.py"], ("red", "blue")),
    ],
)
def test_build_round_from_files_to_receipt(tmp_path, paths, failing, agents):
    manifest = _manifest(tmp_path, paths)
    for rel in paths:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    ledger = FailLedger(manifest)
    for agent in agents:
        ledger.check_dispatch(failing, agent)
        ledger.record(failing, agent, accepted=False)
    with pytest.raises(DispatchRefused):
        ledger.check_dispatch(failing, "late-agent")
    ledger.save(tmp_path)

    result = run_selftest(tmp_path, [sys.executable, "-c", "print('green')"], 30)
    reread = FailLedger.load(tmp_path, manifest)
    receipt = BuildReceipt(
        build_id="chain1", round=1, status="BUILT", level="prototype",
        work_plan_sha256=H, build_brief_sha256=H, files_written=paths, manifest_missing=[],
        selftest=result, start={"argv": ["run"], "port": 8000, "health": "/health"},
        dispatches=reread.dispatches, takeovers=reread.takeovers(),
    )
    write_receipt(tmp_path, receipt)

    got = load_receipt(tmp_path)
    assert got.status == "BUILT"
    assert [t.agent for t in got.takeovers] == [agents[-1]]
    assert [d.outcome for d in got.dispatches] == ["failed", "failed", "refused"]
    assert got.selftest.exit_code == 0


def test_a_red_selftest_cannot_become_a_built_receipt(tmp_path):
    result = run_selftest(tmp_path, [sys.executable, "-c", "raise SystemExit(5)"], 30)
    with pytest.raises(ValueError):
        BuildReceipt(
            build_id="c2", round=1, status="BUILT", level="pilot",
            work_plan_sha256=H, build_brief_sha256=H, files_written=[], manifest_missing=[],
            selftest=result, start={"argv": ["run"], "port": 1, "health": "/"},
        )
    with pytest.raises(ReceiptNotFound):
        load_receipt(tmp_path)

"""Chain: a work plan manifest on disk -> dispatches and fails -> a real self-test
run -> BUILD_LEDGER.json and BUILD_RECEIPT.json on disk -> read back as step 8 does.

Modules: app.factory.flow.build_referee, build_selftest, build_receipt.
"""

from __future__ import annotations

import sys

import pytest

from app.factory.flow.build_facts import derive_facts
from app.factory.flow.build_receipt import ReceiptNotFound, load_receipt, make_receipt, write_receipt
from app.factory.flow.build_referee import DispatchRefused, FailLedger
from app.factory.flow.build_selftest import run_selftest
from tests.factory.flow.build_root import make_root

START = {"argv": ["run"], "port": 8000, "health": "/health"}
ENVIRONMENT = [{"id": "deploy_scripts", "paths": ["ops/up.sh"]}, {"id": "env_settings", "paths": ["ops/e.env"]}]


@pytest.mark.parametrize(
    "paths,failing,agents,level,environment",
    [
        (["svc/a.py", "svc/b.py"], ["svc/a.py"], ("one", "two"), "prototype", None),
        (["pkg/x.py", "pkg/y.py", "pkg/z.py", "ops/up.sh", "ops/e.env"], ["pkg/y.py", "pkg/z.py"], ("red", "blue"), "pilot", ENVIRONMENT),
    ],
)
def test_build_round_from_files_to_receipt(tmp_path, paths, failing, agents, level, environment):
    make_root(tmp_path, paths, level=level)
    manifest = derive_facts(tmp_path).manifest
    ledger = FailLedger(manifest)
    for agent in agents:
        ledger.check_dispatch(failing, agent)
        ledger.record(failing, agent, accepted=False, reason="the delivery's own test is red")
    with pytest.raises(DispatchRefused):
        ledger.check_dispatch(failing, "late-agent")
    ledger.save(tmp_path)

    result = run_selftest(tmp_path, [sys.executable, "-c", "print('green')"], 30)
    reread = FailLedger.load(tmp_path, manifest)
    receipt = make_receipt(
        tmp_path, build_id="chain1", round=1, selftest=result, start=START, environment=environment,
        dispatches=reread.dispatches, takeovers=reread.takeovers(),
    )
    write_receipt(tmp_path, receipt)

    got = load_receipt(tmp_path)
    assert got.status == "BUILT"
    assert got.level == level
    assert got.files_written == paths
    assert got.work_plan_sha256 == derive_facts(tmp_path).work_plan_sha256
    assert [t.agent for t in got.takeovers] == [agents[-1]]
    assert [d.outcome for d in got.dispatches] == ["failed", "failed", "refused"]
    assert got.selftest.exit_code == 0


@pytest.mark.parametrize("code", [5, 2])
def test_a_red_selftest_makes_a_not_built_receipt(tmp_path, code):
    make_root(tmp_path, ["a/b.py"])
    result = run_selftest(tmp_path, [sys.executable, "-c", f"raise SystemExit({code})"], 30)
    assert make_receipt(tmp_path, build_id="c2", round=1, selftest=result, start=START).status == "NOT_BUILT"
    with pytest.raises(ReceiptNotFound):
        load_receipt(tmp_path)

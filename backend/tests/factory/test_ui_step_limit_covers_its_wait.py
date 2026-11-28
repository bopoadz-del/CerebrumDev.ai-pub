"""Each UI step's test has room for the wait its own body declares.

A step whose body waits for the product (the parsed mark, the cited answer)
used to run inside Playwright's default test limit, which is shorter than the
wait: the test ended first and the product was charged with a time-out the
grader caused, and the chain steps after it were never run. The wait, the
sentence the writer is handed and the test's own limit now read one source."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

import app.factory.build.product_grader.ui_grader as ug

sys.path.insert(0, str(Path(__file__).parent))
import ui_spec_harness as h  # noqa: E402

BPS = [
    {"product_id": "quay-board", "product_name": "Quay Board", "summary": "berth bookings",
     "ui_modules": ["berth_desk"], "capabilities": [{"id": "berth_plan", "description": "Plan berths."}]},
    {"product_id": "farm-ledger", "product_name": "Farm Ledger", "summary": "crop costs",
     "ui_modules": ["field_map", "ledger"],
     "capabilities": [{"id": "crop_cost", "description": "Cost crops."}, {"id": "yield_log", "description": "Log yields."}]},
]

DOC_KINDS = ("load", "bind", "attach_pdf", "attach_xlsx", "parsed", "cited_answer")


def _declared_waits(kind):
    """Every explicit wait (``timeout: N``) written in a kind's body."""
    return [int(n) for n in re.findall(r"timeout:\s*(\d+)", ug.KIND_JS[kind])]


def _run(bp, tmp_path):
    token = "the-boot-token"
    fx = ug.write_fixtures(bp, tmp_path / "fx")
    first = f"tenant {bp['product_id']} {bp.get('product_name', '')}"
    with h.server({}, bodies={"/": first, "POST /__upload": "parsed ok", "POST /__ask": "total 1,240 [1]"},
                  token=token) as base:
        return h.run_spec_full(ug.render_spec(bp), tmp_path, base, fixtures=fx["pdf"].parent, bearer=token,
                               only_kinds=DOC_KINDS)


@pytest.mark.parametrize("bp", BPS)
def test_every_step_sets_a_limit_longer_than_its_own_wait(tmp_path, bp):
    """The rendered spec run under node: every step that ran, in both the
    free steps and the serial chain, set its own limit, and that limit is
    longer than every wait its body declares."""
    got, limits = _run(bp, tmp_path)
    assert set(got.values()) == {"passed"}, got
    kinds = {s.name: s.kind for s in ug.ui_plan(bp)}
    assert set(limits) == set(got) and len(got) >= len(DOC_KINDS)
    for name, ms in limits.items():
        assert ms == ug.step_timeout_ms(kinds[name]), name
        assert all(ms > w for w in _declared_waits(kinds[name])), (name, ms)


@pytest.mark.parametrize("kind,limit", [
    ("parsed", 90_000),
    ("cited_answer", 120_000),
    ("load", 30_000),
    ("attach_pdf", 30_000),
    ("no-such-kind", 30_000),  # a kind with no declared wait gets only the base time
])
def test_a_step_limit_is_the_base_time_plus_its_declared_wait(kind, limit):
    assert ug.step_timeout_ms(kind) == limit


@pytest.mark.parametrize("kind", sorted(ug.KIND_WAIT_MS))
def test_the_wait_the_body_runs_and_the_writer_is_told_are_the_one_value(kind):
    ms = ug.KIND_WAIT_MS[kind]
    assert _declared_waits(kind) == [ms]
    assert f"within {ms // 1000} s" in ug.KIND_EXPECTS[kind]
    assert ug.step_timeout_ms(kind) > ms


@pytest.mark.parametrize("kind", sorted(set(ug.KIND_JS) - set(ug.KIND_WAIT_MS)))
def test_a_body_that_declares_no_wait_writes_none(kind):
    """A wait written into a body outside the one source would outlive its
    test again: no kind outside it writes one."""
    assert _declared_waits(kind) == []
    assert ug.step_timeout_ms(kind) == ug.STEP_TIMEOUT_MS


@pytest.mark.parametrize("bp", BPS)
def test_both_step_groups_set_the_limit_before_they_run(bp):
    spec = ug.render_spec(bp)
    assert spec.count("test.setTimeout(LIMIT[s.kind]); await run(s, request);") == 2
    limit_line = next(line for line in spec.splitlines() if line.startswith("const LIMIT = "))
    for kind in ug.KIND_JS:
        assert f'"{kind}": {ug.step_timeout_ms(kind)}' in limit_line

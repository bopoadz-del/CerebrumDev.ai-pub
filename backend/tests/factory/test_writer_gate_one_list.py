"""The writer gate hands back every failing check of one pass in one list.

Build 1 lost a writer round per failure: its tree failed the UI check AND
assumed a money value, but the gate stopped at the UI check, so the writer
heard of the money value only one round later. The checks after the three
preconditions (Factory-owned files, no output, compile) now all run, and
their failures come back together.

Every product here is invented: its capability, fields and locale.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.build.authority import BuildRole
from app.factory.build.findings import Finding
from app.factory.build.gates import GateContext, GateResult, _one_list, gate_writer_contract
from app.factory.build.money_contract import (
    DECLARED_LOCALE_REL,
    MONEY_ASSUMED,
    MONEY_SETTINGS_REL,
    declared_locale,
    render_declared_locale,
    render_money_settings,
)
from app.factory.build.ui_e2e import UI_NOT_WIRED


def _stamp(cid: str) -> str:
    return (
        f'"""Handler for capability {cid}.\n\n'
        "Written by the factory WRITER role (coder LLM). Blocks are invoked through\n"
        'the local dispatch runtime -- this module makes no network call.\n"""\n'
        'AUTHORED_BY = "coder LLM"\n'
    )


def _tree(root: Path, cid: str, field: str, locale, body: str, main: str, page: bool = False) -> Path:
    models = (
        f"class {cid.title().replace('_', '')}:\n"
        f'    FIELDS = ["{field}", "memo"]\n'
        "    CONSTRAINTS = {}\n"
        f'    MONEY_FIELDS = ["{field}"]\n'
    )
    files = {
        "app/__init__.py": "",
        "app/actions/__init__.py": "",
        "app/models.py": models,
        f"app/actions/{cid}.py": _stamp(cid) + body,
        "app/main.py": main,
    }
    if page:
        files["app/static/index.html"] = "<!doctype html><title>console</title>\n"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / DECLARED_LOCALE_REL).parent.mkdir(parents=True, exist_ok=True)
    (root / DECLARED_LOCALE_REL).write_text(render_declared_locale(locale), encoding="utf-8")
    (root / MONEY_SETTINGS_REL).write_text(render_money_settings(), encoding="utf-8")
    return root


def _gate(root: Path) -> GateResult:
    return gate_writer_contract(GateContext(workspace=root, role=BuildRole.WRITER))


# Two ways to fail the UI check: no page to serve at all, or a page whose
# product cannot boot, so the UI probe never reports.
NO_BOOT_A = 'raise RuntimeError("console not wired")\n'
NO_BOOT_B = "import app.module_that_is_not_there\n"
UI_FAILS = [(NO_BOOT_A, False), (NO_BOOT_B, True)]


@pytest.mark.parametrize(
    "cid, field, locale, body, literal",
    [
        (
            "quillet_invoice",
            "net_amount",
            declared_locale("gb", "gbp"),
            "\n\ndef handle(payload):\n    return {'vat': payload['net_amount'] * 0.2}\n",
            "0.2",
        ),
        (
            "brask_receipt",
            "gross_total",
            declared_locale("ae", "aed"),
            "\n\ndef handle(payload):\n    return {'currency': 'AED', 'total': payload['gross_total']}\n",
            "'AED'",
        ),
    ],
)
@pytest.mark.parametrize("main, page", UI_FAILS)
def test_a_tree_that_fails_the_ui_check_and_assumes_money_gets_both(
    tmp_path, cid, field, locale, body, literal, main, page
):
    result = _gate(_tree(tmp_path, cid, field, locale, body, main, page))

    assert result.ok is False
    shapes = {f.finding_shape for f in result.findings}
    assert UI_NOT_WIRED in shapes, result.findings
    assert MONEY_ASSUMED in shapes, result.findings
    money = [f for f in result.findings if f.finding_shape == MONEY_ASSUMED]
    assert any(literal in f for f in money), money
    assert all(f.startswith(f"app/actions/{cid}.py:") for f in money), money
    reasons = [row["reason"] for row in result.payload["failed_checks"]]
    assert UI_NOT_WIRED in reasons and MONEY_ASSUMED in reasons
    # The first failing check still names the verdict.
    assert result.reason == reasons[0]


@pytest.mark.parametrize(
    "cid, field, locale",
    [
        ("quillet_invoice", "net_amount", declared_locale("gb", "gbp")),
        ("brask_receipt", "gross_total", declared_locale("ae", "aed")),
    ],
)
def test_money_read_from_settings_adds_no_money_finding(tmp_path, cid, field, locale):
    """Negative: the UI still fails, the money rule must NOT fire."""
    body = (
        "\nfrom app.money_settings import tax_rate\n\n\n"
        f"def handle(payload):\n    return {{'vat': payload['{field}'] * tax_rate()}}\n"
    )
    result = _gate(_tree(tmp_path, cid, field, locale, body, NO_BOOT_A))

    assert result.ok is False
    shapes = {f.finding_shape for f in result.findings}
    assert UI_NOT_WIRED in shapes, result.findings
    assert MONEY_ASSUMED not in shapes, result.findings
    reasons = [row["reason"] for row in (result.payload.get("failed_checks") or [])]
    assert MONEY_ASSUMED not in reasons


# -- the fold itself ---------------------------------------------------------


def _fail(gate: str, reason: str, findings, **payload) -> GateResult:
    return GateResult(ok=False, gate=gate, reason=reason, detail=f"{reason}: d", findings=findings, payload=payload)


@pytest.mark.parametrize(
    "gate, reason, findings",
    [("ui_end_to_end", "ui_not_wired", ["route /a does not answer"]), ("writer_formulas", "formula_bad", [])],
)
def test_one_failure_is_returned_as_it_was_emitted(gate, reason, findings):
    only = _fail(gate, reason, findings, finding_shape=reason)
    assert _one_list([only]) is only


def test_two_failures_keep_each_findings_own_check_and_shape():
    first = _fail("ui_end_to_end", "ui_not_wired", ["route /a does not answer"], structured=[1])
    second = _fail("writer_contract", "money_assumed", ["app/x.py:3: 0.2"], check="money_check", money_findings=1)
    folded = _one_list([first, second])

    assert folded.ok is False
    assert folded.reason == "ui_not_wired"
    assert [str(f) for f in folded.findings] == ["route /a does not answer", "app/x.py:3: 0.2"]
    assert [f.check_id for f in folded.findings] == ["ui_end_to_end", "money_check"]
    assert [f.finding_shape for f in folded.findings] == ["ui_not_wired", "money_assumed"]
    assert [f.gate for f in folded.findings] == ["ui_end_to_end", "writer_contract"]
    assert folded.detail == "ui_not_wired: d; money_assumed: d"
    assert folded.payload["structured"] == [1] and folded.payload["money_findings"] == 1
    assert "check" not in folded.payload
    assert folded.payload["failed_checks"] == [
        {"gate": "ui_end_to_end", "reason": "ui_not_wired"},
        {"gate": "writer_contract", "reason": "money_assumed"},
    ]


def test_a_failure_with_no_finding_line_is_not_lost_in_the_fold():
    silent = _fail("ui_end_to_end", "ui_not_wired", [], finding_shape="ui_not_wired")
    loud = _fail("writer_formulas", "formula_bad", ["formula f1 unlabelled"])
    folded = _one_list([loud, silent])

    assert len(folded.findings) == 2
    last = folded.findings[1]
    assert isinstance(last, Finding)
    assert str(last) == "ui_not_wired: d"
    assert (last.check_id, last.finding_shape, last.gate) == ("ui_end_to_end", "ui_not_wired", "ui_end_to_end")
    assert folded.reason == "formula_bad"


def test_the_first_failure_wins_a_shared_payload_key():
    a = _fail("g1", "r1", ["x"], shared="first")
    b = _fail("g2", "r2", ["y"], shared="second")
    assert _one_list([a, b]).payload["shared"] == "first"
    assert _one_list([b, a]).payload["shared"] == "second"

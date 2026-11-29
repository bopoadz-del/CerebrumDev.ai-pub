"""The writer gate hands back every failing check of one pass in one list.

Build 1 lost a writer round per failure: its tree failed the UI check AND
assumed a money value, but the gate stopped at the UI check, so the writer
heard of the money value only one round later. The checks after the three
preconditions (Factory-owned files, no output, compile) now all run, and
their failures come back together.

Every product here is invented: its capability, fields and locale.
"""

from __future__ import annotations

from functools import wraps
from pathlib import Path
from subprocess import TimeoutExpired
from types import SimpleNamespace

import pytest

from app.factory.build import authorship, factory_owned, gates, image_sufficiency, money_contract, ui_e2e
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


@pytest.mark.parametrize(
    "g1, r1, line1, g2, r2, line2, check2",
    [
        ("ui_end_to_end", "ui_not_wired", "route /a does not answer", "writer_contract", "money_assumed", "app/x.py:3: 0.2", "money_check"),
        ("writer_behaviour", "writer_behaviour_failed", "POST /b persisted", "image_gate", "image_missing", "image missing vendor/", "image_check"),
    ],
)
def test_two_failures_keep_each_findings_own_check_and_shape(g1, r1, line1, g2, r2, line2, check2):
    first = _fail(g1, r1, [line1], structured=[1])
    second = _fail(g2, r2, [line2], check=check2, money_findings=1)
    folded = _one_list([first, second])

    assert folded.ok is False
    assert folded.reason == r1
    assert [str(f) for f in folded.findings] == [line1, line2]
    assert [f.check_id for f in folded.findings] == [g1, check2]
    assert [f.finding_shape for f in folded.findings] == [r1, r2]
    assert [f.gate for f in folded.findings] == [g1, g2]
    assert folded.detail == f"{r1}: d; {r2}: d"
    assert folded.payload["structured"] == [1] and folded.payload["money_findings"] == 1
    assert "check" not in folded.payload
    assert folded.payload["failed_checks"] == [
        {"gate": g1, "reason": r1},
        {"gate": g2, "reason": r2},
    ]


@pytest.mark.parametrize(
    "gate, reason, check, shape",
    [("ui_end_to_end", "ui_not_wired", "c1", "s1"), ("writer_formulas", "formula_bad", "c2", "s2")],
)
def test_a_failure_with_no_finding_line_is_not_lost_in_the_fold(gate, reason, check, shape):
    """The finding made from a silent failure names that failure's own check
    and shape (its payload), not its gate or reason."""
    silent = _fail(gate, reason, [], check=check, finding_shape=shape)
    loud = _fail("writer_money", "money_bad", ["app/y.py:1: 'EUR'"])
    folded = _one_list([loud, silent])

    assert len(folded.findings) == 2
    last = folded.findings[1]
    assert isinstance(last, Finding)
    assert str(last) == f"{reason}: d"
    assert (last.check_id, last.finding_shape, last.gate) == (check, shape, gate)
    assert folded.reason == "money_bad"


@pytest.mark.parametrize("v1, v2", [("first", "second"), (3, [4])])
def test_the_first_failure_wins_a_shared_payload_key(v1, v2):
    a = _fail("g1", "r1", ["x"], shared=v1)
    b = _fail("g2", "r2", ["y"], shared=v2)
    assert _one_list([a, b]).payload["shared"] == v1
    assert _one_list([b, a]).payload["shared"] == v2



# -- a check that raises after an earlier failure ------------------------------
#
# When the gate stopped at its first failure, a check after it never ran. Now
# every check runs, so one that raises (a UI probe past its timeout) after an
# earlier failure is named "not checked, owed" and the earlier failures come
# back. With no earlier failure the raise goes up as it always did.

HANGS = "import time\nwhile True:\n    time.sleep(1)\n"


def _broken_models_tree(root: Path, cid: str, models) -> Path:
    files = {
        "app/__init__.py": "",
        "app/actions/__init__.py": "",
        f"app/actions/{cid}.py": _stamp(cid) + "\n\ndef handle(payload):\n    return {'ok': True}\n",
        "app/main.py": HANGS,
        "app/static/index.html": "<!doctype html><title>console</title>\n",
    }
    if models is not None:
        files["app/models.py"] = models
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "cid, models",
    [("ferrow_ticket", None), ("ombel_lease", "class Lease:\n    FIELDS = ['term']\n")],
)
def test_a_product_that_hangs_at_boot_after_a_behaviour_failure_gets_a_verdict(tmp_path, cid, models):
    """Real tree, real probes: the models fail the behaviour check, then the
    UI probe boots a main.py that never returns. The writer still hears its
    behaviour failure; the UI check is owed, never a crash."""
    root = _broken_models_tree(tmp_path, cid, models)
    result = gate_writer_contract(GateContext(workspace=root, role=BuildRole.WRITER, timeout_s=8))

    assert result.ok is False
    assert result.payload["not_checked"] == [
        {"check": "ui_e2e.gate_ui_end_to_end", "raised": "TimeoutExpired"}
    ]
    assert "not checked, owed: ui_e2e.gate_ui_end_to_end (TimeoutExpired)" in result.detail
    assert result.findings, result.detail


OK, FAIL = "ok", "fail"
BOTH, MISSING = "misloaded_and_missing", "missing"


def _gate_fake(real, name, outcome):
    @wraps(real)
    def fake(*_args, **_kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == OK:
            return GateResult(ok=True, gate=name, detail=f"{name} ok")
        return GateResult(
            ok=False, gate=name, reason=f"{name}_failed", detail=f"{name} failed", findings=[f"{name} finding"]
        )

    return fake


def _money_fake(outcome):
    @wraps(money_contract.money_verdict)
    def fake(_root):
        if isinstance(outcome, BaseException):
            raise outcome
        status = "FAIL" if outcome == FAIL else "PASS"
        return SimpleNamespace(status=status, reason="", findings=["app/actions/x.py:2: 0.15"])

    return fake


def _image_fake(outcome):
    @wraps(image_sufficiency.check)
    def fake(_root):
        if isinstance(outcome, BaseException):
            raise outcome
        return SimpleNamespace(
            ok=outcome == OK,
            misloaded=("app/main.py:4",) if outcome == BOTH else (),
            missing=("vendor/blk",) if outcome in (BOTH, MISSING) else (),
            causes={},
            detail=f"image {outcome}",
            judged=True,
        )

    return fake


def _harness(monkeypatch, tmp_path, behaviour=OK, surface=OK, ui=OK, money=OK, formulas=OK, image=OK) -> GateResult:
    monkeypatch.setattr(factory_owned, "unrestored", lambda _ws: [])
    monkeypatch.setattr(authorship, "agent_written_handler_ids_in_workspace", lambda _ws: ["cap_a"])
    monkeypatch.setattr(
        gates, "gate_workspace_compiles", lambda _ctx: GateResult(ok=True, gate="compiles", detail="compiles")
    )
    monkeypatch.setattr(gates, "gate_writer_behaviour", _gate_fake(gates.gate_writer_behaviour, "behaviour", behaviour))
    monkeypatch.setattr(gates, "gate_ui_surface", _gate_fake(gates.gate_ui_surface, "surface", surface))
    monkeypatch.setattr(ui_e2e, "gate_ui_end_to_end", _gate_fake(ui_e2e.gate_ui_end_to_end, "ui", ui))
    monkeypatch.setattr(gates, "gate_writer_formulas", _gate_fake(gates.gate_writer_formulas, "formulas", formulas))
    monkeypatch.setattr(money_contract, "money_verdict", _money_fake(money))
    monkeypatch.setattr(image_sufficiency, "check", _image_fake(image))
    return gate_writer_contract(GateContext(workspace=tmp_path, role=BuildRole.WRITER))


@pytest.mark.parametrize(
    "outcomes, reason, owed",
    [
        (
            {"behaviour": FAIL, "ui": TimeoutExpired("probe", 5)},
            "behaviour_failed",
            [{"check": "ui_e2e.gate_ui_end_to_end", "raised": "TimeoutExpired"}],
        ),
        (
            {"surface": FAIL, "money": ValueError("bad locale file"), "image": OSError("unreadable")},
            "surface_failed",
            [
                {"check": "money_contract.money_verdict", "raised": "ValueError"},
                {"check": "image_sufficiency.check", "raised": "OSError"},
            ],
        ),
    ],
)
def test_a_raise_after_a_failure_is_owed_and_the_failure_comes_back(monkeypatch, tmp_path, outcomes, reason, owed):
    result = _harness(monkeypatch, tmp_path, **outcomes)

    assert result.ok is False
    assert result.reason == reason
    assert result.payload["not_checked"] == owed
    assert result.detail.endswith(
        "; not checked, owed: " + ", ".join(f"{row['check']} ({row['raised']})" for row in owed)
    )
    assert [str(f) for f in result.findings] == [reason.replace("_failed", " finding")]


@pytest.mark.parametrize(
    "outcomes, raised",
    [
        ({"ui": TimeoutExpired("probe", 5)}, TimeoutExpired),
        ({"formulas": KeyError("errors")}, KeyError),
        ({"surface": RuntimeError("probe died")}, RuntimeError),
    ],
)
def test_a_raise_with_no_earlier_failure_goes_up_as_before(monkeypatch, tmp_path, outcomes, raised):
    """Negative: nothing failed before the raise, so nothing is owed in its
    place -- the raise is the result, as it always was."""
    with pytest.raises(raised):
        _harness(monkeypatch, tmp_path, **outcomes)


@pytest.mark.parametrize("outcomes", [{"behaviour": FAIL}, {"surface": FAIL, "money": FAIL}])
def test_no_raise_owes_nothing(monkeypatch, tmp_path, outcomes):
    result = _harness(monkeypatch, tmp_path, **outcomes)
    assert result.ok is False
    assert "not_checked" not in result.payload
    assert "not checked" not in result.detail


@pytest.mark.parametrize(
    "outcomes, reasons",
    [
        ({"surface": FAIL, "money": FAIL}, ["surface_failed", MONEY_ASSUMED]),
        ({"formulas": FAIL, "ui": FAIL}, ["ui_failed", "formulas_failed"]),
        (
            {"behaviour": FAIL, "surface": FAIL, "formulas": FAIL},
            ["behaviour_failed", "surface_failed", "formulas_failed"],
        ),
    ],
)
def test_every_failing_check_is_in_the_list_in_order(monkeypatch, tmp_path, outcomes, reasons):
    result = _harness(monkeypatch, tmp_path, **outcomes)
    assert [row["reason"] for row in result.payload["failed_checks"]] == reasons


@pytest.mark.parametrize(
    "image, present, absent",
    [
        (BOTH, "locked_block_loaded_elsewhere", "image_missing_runtime_path"),
        (MISSING, "image_missing_runtime_path", "locked_block_loaded_elsewhere"),
    ],
)
def test_a_misloaded_block_is_the_only_image_failure_named(monkeypatch, tmp_path, image, present, absent):
    result = _harness(monkeypatch, tmp_path, behaviour=FAIL, image=image)
    reasons = [row["reason"] for row in result.payload["failed_checks"]]
    assert reasons == ["behaviour_failed", present]
    assert absent not in reasons


@pytest.mark.parametrize("image", [OK, MISSING])
def test_all_checks_passing_is_a_pass_with_nothing_owed(monkeypatch, tmp_path, image):
    result = _harness(monkeypatch, tmp_path, image=image)
    assert result.ok is (image == OK)
    assert "not_checked" not in (result.payload or {})

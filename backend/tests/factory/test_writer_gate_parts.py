"""gates.gate_writer_contract hands back every failing check of one pass.

Build 1 lost a writer round per failure: its tree failed the UI check AND
assumed a money value, but the gate stopped at the UI check, so the writer
heard of the money value only one round later. The checks after the three
preconditions (Factory-owned files, no output, compile) now all run. Each
failure stays its own GateResult (``GateResult.parts``, built by
``gates._together``) so it keeps its own reason and key; ``gates._owed``
names a check that raised after an earlier failure "not checked, owed";
``brief_gates.narrowed`` drops the parts of checks moved to advisory.

Every product, capability, field and reason here is invented.
"""

from __future__ import annotations

from pathlib import Path
from subprocess import TimeoutExpired
from types import SimpleNamespace

import pytest

from app.factory.build import authorship, brief_gates, factory_owned, gates, image_sufficiency, money_contract, ui_e2e
from app.factory.build.authority import BuildRole
from app.factory.build.findings import Finding
from app.factory.build.gates import GateContext, GateResult, _owed, _together, gate_writer_contract
from app.factory.build.money_contract import (
    DECLARED_LOCALE_REL,
    MONEY_ASSUMED,
    MONEY_SETTINGS_REL,
    declared_locale,
    render_declared_locale,
    render_money_settings,
)
from app.factory.build.ui_e2e import UI_NOT_WIRED

WC = brief_gates.WRITER_CONTRACT_CHECK


def _ok(gate: str) -> GateResult:
    return GateResult(ok=True, gate=gate, detail=f"{gate} ok")


def _bad(gate: str, reason: str, *lines: str, **payload) -> GateResult:
    return GateResult(ok=False, gate=gate, reason=reason, detail=f"{reason}: {gate}", findings=list(lines), payload=payload)


def _money(status: str, *lines: str):
    return SimpleNamespace(status=status, findings=list(lines), reason="")


def _image(ok=True, misloaded=(), missing=()):
    return SimpleNamespace(ok=ok, misloaded=list(misloaded), missing=list(missing), causes={}, detail="image", judged=True)


def _raise(exc):
    def check(*_a, **_k):
        raise exc

    return check


@pytest.fixture
def checks(monkeypatch):
    """Every writer check passes unless a test sets it; preconditions pass."""
    monkeypatch.setattr(factory_owned, "unrestored", lambda _ws: [])
    monkeypatch.setattr(authorship, "agent_written_handler_ids_in_workspace", lambda _ws: ["thrum_ledger"])
    monkeypatch.setattr(gates, "gate_workspace_compiles", lambda _ctx: _ok("compiles"))
    table = {
        "behaviour": lambda _ctx: _ok("writer_behaviour"),
        "surface": lambda _ctx: _ok("ui_surface"),
        "ui": lambda _ctx: _ok("ui_end_to_end"),
        "money": lambda _ws: _money("PASS"),
        "formulas": lambda _ctx: _ok("writer_formulas"),
        "image": lambda _ws: _image(),
    }

    def apply():
        monkeypatch.setattr(gates, "gate_writer_behaviour", table["behaviour"])
        monkeypatch.setattr(gates, "gate_ui_surface", table["surface"])
        monkeypatch.setattr(ui_e2e, "gate_ui_end_to_end", table["ui"])
        monkeypatch.setattr(money_contract, "money_verdict", table["money"])
        monkeypatch.setattr(gates, "gate_writer_formulas", table["formulas"])
        monkeypatch.setattr(image_sufficiency, "check", table["image"])

    table["apply"] = apply
    return table


def _run(checks, tmp_path) -> GateResult:
    checks["apply"]()
    return gate_writer_contract(GateContext(workspace=tmp_path, role=BuildRole.WRITER))


@pytest.mark.parametrize(
    "first, second",
    [
        (("ui", _bad("ui_end_to_end", "ui_zorp", "the console calls /api/zorp")), ("money", _money("FAIL", "app/x.py:3: 0.2"))),
        (("behaviour", _bad("writer_behaviour", "swallow_blat", "route keeps blat")), ("image", _image(ok=False, missing=["vendor/"]))),
    ],
)
def test_two_failing_checks_come_back_as_two_parts(checks, tmp_path, first, second):
    checks[first[0]] = (lambda v: lambda *_a: v)(first[1])
    checks[second[0]] = (lambda v: lambda *_a: v)(second[1])
    result = _run(checks, tmp_path)

    assert result.ok is False
    assert len(result.parts) == 2
    assert result.parts[0] is first[1]
    # Each part keeps its own reason; the verdict is named by the first.
    assert result.reason == first[1].reason
    assert result.parts[1].reason != result.parts[0].reason
    assert len(result.findings) == len(result.parts[0].findings) + len(result.parts[1].findings)
    # Each finding names the check it came from, not the verdict's.
    assert [f.check_id for f in result.findings] == [f.check_id for p in result.parts for f in p.findings]
    assert [p["reason"] for p in result.to_json()["parts"]] == [p.reason for p in result.parts]


@pytest.mark.parametrize("missing", [["vendor/"], ["data/", "seed/"]])
def test_an_image_both_misloaded_and_missing_is_one_part(checks, tmp_path, missing):
    """The image check gives one verdict a pass: a misloaded block wins over a missing path."""
    checks["behaviour"] = lambda _ctx: _bad("writer_behaviour", "swallow_blat", "route keeps blat")
    checks["image"] = lambda _ws: _image(ok=False, misloaded=["app/x.py:1"], missing=missing)
    result = _run(checks, tmp_path)

    assert [p.reason for p in result.parts] == ["swallow_blat", "locked_block_loaded_elsewhere"]


@pytest.mark.parametrize("which", ["ui", "formulas"])
def test_one_failing_check_is_returned_as_emitted(checks, tmp_path, which):
    """Negative: one failure, nothing owed -- no parts, the check's own verdict."""
    alone = _bad(f"zz_{which}", f"{which}_wrong", f"{which} line")
    checks[which] = lambda *_a: alone
    result = _run(checks, tmp_path)

    assert result is alone
    assert result.parts == ()
    assert "parts" not in result.to_json()


@pytest.mark.parametrize("money_status", ["PASS", "WITHHELD"])
def test_every_check_passing_is_ok_with_no_parts(checks, tmp_path, money_status):
    """Negative: nothing fails, so nothing is gathered."""
    checks["money"] = lambda _ws: _money(money_status)
    result = _run(checks, tmp_path)
    assert result.ok is True
    assert result.parts == ()


@pytest.mark.parametrize("exc", [TimeoutExpired("probe", 5), OSError("no such file")])
def test_a_raise_after_an_earlier_failure_is_owed_not_a_crash(checks, tmp_path, exc):
    behaviour = _bad("writer_behaviour", "swallow_blat", "route keeps blat")
    checks["behaviour"] = lambda _ctx: behaviour
    checks["ui"] = _raise(exc)
    result = _run(checks, tmp_path)

    assert result.ok is False
    assert result.payload["not_checked"] == [{"check": "ui_end_to_end", "raised": type(exc).__name__}]
    assert f"not checked, owed: ui_end_to_end ({type(exc).__name__})" in result.detail
    assert list(result.findings) == list(behaviour.findings)
    # One failure: no parts; the owed check is never billed as a pass or a fail.
    assert result.parts == ()


@pytest.mark.parametrize("which, exc", [("surface", RuntimeError("boom")), ("image", TimeoutExpired("probe", 9))])
def test_a_raise_with_no_earlier_failure_goes_up(checks, tmp_path, which, exc):
    checks[which] = _raise(exc)
    with pytest.raises(type(exc)):
        _run(checks, tmp_path)


@pytest.mark.parametrize("n", [1, 3])
def test_owed_records_only_after_a_failure(n):
    owed: list = []
    with pytest.raises(KeyError):
        _owed([], owed, "zz_check", KeyError("k"))
    assert owed == []
    failed = [_bad("g", f"r{i}", "x") for i in range(n)]
    assert _owed(failed, owed, "zz_check", ValueError("v")) is None
    assert owed == [{"check": "zz_check", "raised": "ValueError"}]


@pytest.mark.parametrize("gate, reason", [("ui_surface", "no_page"), ("writer_formulas", "formula_bent")])
def test_a_part_with_no_finding_line_is_heard_by_its_detail(gate, reason):
    silent = GateResult(ok=False, gate=gate, reason=reason, detail=f"{reason} detail")
    loud = _bad("writer_behaviour", "swallow_blat", "route keeps blat")
    result = _together([loud, silent], [])

    assert [str(f) for f in result.findings] == ["route keeps blat", f"{reason} detail"]
    assert result.findings[1].check_id == gate
    assert result.findings[1].finding_shape == reason


@pytest.mark.parametrize("own", ["ui_end_to_end", "writer_formulas"])
def test_a_check_id_set_on_the_part_survives_the_merge(own):
    a = _bad(WC, MONEY_ASSUMED, "app/a.py:1: 0.2")
    b = GateResult(ok=False, gate=WC, reason="ui_zorp", findings=["zorp"], payload={"check": own})
    result = _together([a, b], [])
    assert [f.check_id for f in result.findings] == [WC, own]
    assert result.payload["finding_checks"] == [WC, own]


# --- brief_gates.narrowed: an advisory part is not carried -------------------


@pytest.mark.parametrize("advisory", ["ui_end_to_end", "writer_formulas"])
def test_narrowed_drops_the_parts_of_advisory_checks(advisory):
    kept = _bad(WC, MONEY_ASSUMED, "app/a.py:1: 0.2")
    dropped = _bad(advisory, "zz_wrong", "zz line")
    verdict = _together([kept, dropped], [])
    split = brief_gates.split_failures(verdict, frozenset({WC}))
    narrow = brief_gates.narrowed(verdict, split)

    assert narrow.parts == (kept,)
    assert [str(f) for f in narrow.findings] == ["app/a.py:1: 0.2"]
    assert narrow.payload["advisory_checks"] == [advisory]
    assert narrow.payload["finding_checks"] == [WC]


@pytest.mark.parametrize("other", ["ui_end_to_end", "writer_formulas"])
def test_narrowed_keeps_every_part_when_all_are_defined(other):
    """Negative: nothing advisory, nothing dropped."""
    a = _bad(WC, MONEY_ASSUMED, "a")
    b = _bad(other, "zz_wrong", "b")
    verdict = _together([a, b], [])
    narrow = brief_gates.narrowed(verdict, brief_gates.split_failures(verdict, frozenset({WC, other})))
    assert narrow.parts == (a, b)
    assert "advisory_checks" not in narrow.payload


@pytest.mark.parametrize("lines", [("a", "b"), ("only",)])
def test_narrowed_leaves_a_verdict_without_parts_alone(lines):
    one = _bad(WC, "zz_reason", *lines)
    narrow = brief_gates.narrowed(one, brief_gates.split_failures(one, frozenset({WC})))
    assert narrow.parts == ()
    assert [str(f) for f in narrow.findings] == list(lines)


# --- one real tree through the public gate: build 1's shape ----------------


def _stamp(cid: str) -> str:
    return (
        f'"""Handler for capability {cid}.\n\n'
        "Written by the factory WRITER role (coder LLM). Blocks are invoked through\n"
        'the local dispatch runtime -- this module makes no network call.\n"""\n'
        'AUTHORED_BY = "coder LLM"\n'
    )


def _tree(root: Path, cid: str, field: str, locale, body: str) -> Path:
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
        "app/main.py": 'raise RuntimeError("console not wired")\n',
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / DECLARED_LOCALE_REL).parent.mkdir(parents=True, exist_ok=True)
    (root / DECLARED_LOCALE_REL).write_text(render_declared_locale(locale), encoding="utf-8")
    (root / MONEY_SETTINGS_REL).write_text(render_money_settings(), encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "cid, field, locale, body, literal",
    [
        ("quillet_invoice", "net_amount", declared_locale("gb", "gbp"),
         "\n\ndef handle(payload):\n    return {'vat': payload['net_amount'] * 0.2}\n", "0.2"),
        ("brask_receipt", "gross_total", declared_locale("ae", "aed"),
         "\n\ndef handle(payload):\n    return {'currency': 'AED', 'total': payload['gross_total']}\n", "'AED'"),
    ],
)
def test_a_real_tree_failing_the_ui_and_assuming_money_gets_both(tmp_path, cid, field, locale, body, literal):
    result = gate_writer_contract(GateContext(workspace=_tree(tmp_path, cid, field, locale, body), role=BuildRole.WRITER))

    assert result.ok is False
    reasons = [p.reason for p in result.parts]
    assert UI_NOT_WIRED in reasons and MONEY_ASSUMED in reasons, result.detail
    money = [f for f in result.findings if isinstance(f, Finding) and f.finding_shape == MONEY_ASSUMED]
    assert any(literal in f for f in money), money


def test_a_real_tree_with_money_from_settings_adds_no_money_part(tmp_path):
    """Negative: the UI still fails, the money rule must NOT fire."""
    body = (
        "\nfrom app.money_settings import tax_rate\n\n\n"
        "def handle(payload):\n    return {'vat': payload['net_amount'] * tax_rate()}\n"
    )
    result = gate_writer_contract(
        GateContext(workspace=_tree(tmp_path, "quillet_invoice", "net_amount", declared_locale("gb", "gbp"), body), role=BuildRole.WRITER)
    )
    assert result.ok is False
    reasons = [p.reason for p in result.parts] or [result.reason]
    assert MONEY_ASSUMED not in reasons, result.detail
    assert UI_NOT_WIRED in reasons, result.detail

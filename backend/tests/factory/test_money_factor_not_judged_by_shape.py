"""A money value divided or multiplied by a variable is not refused by its shape.

The money gate used to refuse every money value scaled by a factor that was
not read from app.money_settings, another money value or a field declared as
a quantity. It read the shape of the code as a fact about the product: a rate
for a period divided by the number of days in that period, held in a local
variable, stopped a real build at WRITER although no value was invented.
Whether a product assumes a money value nobody gave is seen by running it
against what the blueprint states, never by which names sit beside a division
sign. That rule is removed; the two rules that compare the code with data the
user declared or with a number typed into the code stay:

* the declared country or currency code written as a literal -> FAIL;
* a money value scaled by a number typed into the code (0 and 1 exempt) -> FAIL.

Everything here is invented: the Zorblat product, its fields and its locales.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.build.money_contract import (
    DECLARED_LOCALE_REL,
    MONEY_RULES,
    MONEY_SETTINGS_REL,
    RULE_CODE_LITERAL,
    RULE_DECLARED_FIELDS,
    RULE_RATE_LITERAL,
    declared_locale,
    money_rule,
    money_verdict,
    render_declared_locale,
    render_money_settings,
)

MODELS = '''
class ZorblatFee:
    FIELDS = ["fee_amount", "cap_amount", "head_count", "memo"]
    CONSTRAINTS = {}
    MONEY_FIELDS = ["fee_amount", "cap_amount"]
'''


def _product(root: Path, action: str, country: str = "QX", currency: str = "QXZ") -> Path:
    for rel, body in {"app/models.py": MODELS, "app/actions/zorblat_fee.py": action}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (root / DECLARED_LOCALE_REL).parent.mkdir(parents=True, exist_ok=True)
    (root / DECLARED_LOCALE_REL).write_text(
        render_declared_locale(declared_locale(country, currency)), encoding="utf-8"
    )
    (root / MONEY_SETTINGS_REL).write_text(render_money_settings(), encoding="utf-8")
    return root


@pytest.mark.parametrize("body", [
    # a rate for a period divided by the length of the period, held in a local
    "def handle(payload):\n"
    "    fee = payload['fee_amount']\n"
    "    span = payload.get('span', 7.0)\n"
    "    if span <= 0:\n"
    "        span = 1.0\n"
    "    return {'ok': True, 'per_unit': fee / span}\n",
    # an undeclared field as the divisor
    "def handle(payload):\n    return {'ok': True, 'each': payload['fee_amount'] / payload['head_count']}\n",
    # a parameter as the multiplier, the product returned
    "def handle(payload, fx):\n    return payload['cap_amount'] * fx\n",
    # the variable on the left of the money value
    "def handle(payload, weight):\n    return {'ok': True, 'part': weight * payload['fee_amount']}\n",
])
def test_a_money_value_scaled_by_a_variable_is_not_refused(tmp_path, body):
    verdict = money_verdict(_product(tmp_path, body))
    assert verdict.status == "PASS", verdict.findings


@pytest.mark.parametrize("body,literal,line", [
    ("def handle(payload):\n    return {'ok': True, 'fee': payload['fee_amount'] * 0.05}\n", "0.05", 2),
    ("def handle(payload):\n    return {'ok': True, 'fee': 0.2 * payload['fee_amount']}\n", "0.2", 2),
    ("def handle(payload):\n    x = 1\n    return payload['cap_amount'] / 3 <= payload['fee_amount']\n", "3", 3),
    ("def handle(payload):\n    return {'ok': True, 'fee': payload['fee_amount'] // 4}\n", "4", 2),
])
def test_a_rate_typed_into_the_code_stays_refused(tmp_path, body, literal, line):
    verdict = money_verdict(_product(tmp_path, body))
    assert verdict.status == "FAIL"
    assert verdict.findings == [
        f"app/actions/zorblat_fee.py:{line}: a money value is scaled by the literal {literal} -- "
        + money_rule(RULE_RATE_LITERAL)
    ]


@pytest.mark.parametrize("body", [
    "def handle(payload):\n    return {'ok': True, 'fee': payload['fee_amount'] * 1}\n",
    "def handle(payload):\n    return {'ok': True, 'fee': 0 * payload['cap_amount']}\n",
    "def handle(payload):\n    return {'ok': True, 'n': payload['head_count'] * 0.5}\n",
    "def handle(payload):\n    return {'ok': True, 'flag': payload['fee_amount'] * True}\n",
])
def test_an_identity_a_bool_or_a_non_money_operand_is_not_a_typed_rate(tmp_path, body):
    verdict = money_verdict(_product(tmp_path, body))
    assert verdict.status == "PASS", verdict.findings


@pytest.mark.parametrize("country,currency", [("QX", "QXZ"), ("ZZ", "ZZQ")])
def test_the_declared_code_as_a_literal_stays_refused(tmp_path, country, currency):
    body = f"def handle(payload, span):\n    unit = '{currency}'\n    return {{'u': unit, 'v': payload['fee_amount'] / span}}\n"
    verdict = money_verdict(_product(tmp_path, body, country, currency))
    assert verdict.status == "FAIL"
    assert verdict.findings == [
        f"app/actions/zorblat_fee.py:2: the declared code '{currency}' is a literal -- " + money_rule(RULE_CODE_LITERAL)
    ]


@pytest.mark.parametrize("key", ["unsourced_factor", "quantity"])
def test_the_rule_table_holds_no_factor_rule(key):
    assert [r.key for r in MONEY_RULES] == [RULE_CODE_LITERAL, RULE_RATE_LITERAL, RULE_DECLARED_FIELDS]
    with pytest.raises(KeyError):
        money_rule(key)


@pytest.mark.parametrize("name,kind,stored", [("head_count", "count", "int"), ("span", "duration", "float")])
def test_the_emitted_model_lists_no_quantity_fields(name, kind, stored):
    from app.factory.build.roles_handlers import _render_models

    src = _render_models({"zorblat_fee": {"entity": "zorblat_fee", "fields": [
        {"name": "fee_amount", "type": "money"},
        {"name": name, "type": kind},
    ]}})
    assert "MONEY_FIELDS = ['fee_amount']" in src
    assert "QUANTITY_FIELDS" not in src
    assert f"{name}: Optional[{stored}]" in src or f"{name}: {stored}" in src, src


@pytest.mark.parametrize("fields", [
    [{"name": "fee_amount", "type": "money"}, {"name": "head_count", "type": "count"}],
    [{"name": "cap_amount", "type": "currency"}, {"name": "span", "type": "duration"}, {"name": "memo", "type": "str"}],
])
def test_every_model_list_the_money_rules_name_is_one_the_emitted_model_carries(fields):
    import re

    from app.factory.build.money_contract import money_brief_lines, money_prompt_section
    from app.factory.build.roles_handlers import _render_models

    src = _render_models({"zorblat_fee": {"entity": "zorblat_fee", "fields": fields}})
    emitted = set(re.findall(r"^\s+([A-Z][A-Z_]*_FIELDS) = ", src, re.M))
    told = money_prompt_section() + "\n".join(money_brief_lines({"locale": {"country": "QX", "currency": "QXZ"}}))
    named = set(re.findall(r"\b([A-Z][A-Z_]*_FIELDS)\b", told))
    assert named, told
    assert named <= emitted, (named, emitted)

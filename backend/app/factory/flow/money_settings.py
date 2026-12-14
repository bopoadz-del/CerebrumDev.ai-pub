"""Money settings of this product, read at run time and never typed into code.

The Factory owns this file: it is stamped into the product and is not edited
there. Country and currency come from the deploy environment first
(``PLATFORM_COUNTRY``, ``PLATFORM_CURRENCY``), then from
``declared_locale.json`` beside this file when the Factory stamped one. The
tax rate (``PLATFORM_TAX_RATE``) and every other rate the customer owns
(``PLATFORM_RATE_<NAME>``) are operator settings with no default: a money
path that needs one refuses until it is set.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DECLARED_PATH = Path(__file__).with_name("declared_locale.json")


class MoneySettingMissing(RuntimeError):
    """A money path needs a setting nobody declared."""


def _declared(key: str) -> str:
    if not DECLARED_PATH.is_file():
        return ""
    return str(json.loads(DECLARED_PATH.read_text(encoding="utf-8")).get(key) or "").strip()


def _setting(env: str, key: str = "") -> str:
    value = (os.getenv(env) or "").strip() or (_declared(key) if key else "")
    if not value:
        raise MoneySettingMissing(f"{env} is not set")
    return value


def country() -> str:
    return _setting("PLATFORM_COUNTRY", "country")


def currency() -> str:
    return _setting("PLATFORM_CURRENCY", "currency")


def tax_rate() -> float:
    return float(_setting("PLATFORM_TAX_RATE"))


def rate(name: str) -> float:
    """A named rate the operator sets (a fee, an exchange rate, a discount)."""
    if not (name.isidentifier() and name == name.lower()):
        raise ValueError(f"a rate name is lower_snake_case, not {name!r}")
    return float(_setting(f"PLATFORM_RATE_{name.upper()}"))

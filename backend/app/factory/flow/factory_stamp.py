"""What the Factory stamps into a product (spec W5 points 3 and 4).

Everything stamped lands in ``<workspace>/factory_stamped/``:

* ``constraints.txt``: the pinned set of framework versions. When a
  requirements file already in the tree names a pinned distribution with a
  bound its pin does not meet, the pins of the whole group that distribution is
  pinned with are left out. Only the names and bounds written in those files are
  read: a conflict that comes from the dependencies of an unpinned package is
  not seen here.
* ``money_settings.py`` (and ``declared_locale.json`` when a country and
  currency are declared), only from the level the data names upwards.

The versions and the money level are data: ``standards/factory_stamp.json``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from app.factory.flow import levels, money_settings

DATA_PATH = Path(__file__).resolve().parent / "standards" / "factory_stamp.json"
STAMPED_RELPATH = Path("factory_stamped")
CONSTRAINTS_NAME = "constraints.txt"
MONEY_NAME = "money_settings.py"
LOCALE_NAME = "declared_locale.json"


class StampError(ValueError):
    """What was given to stamp is not usable."""


def _data() -> Dict[str, Any]:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


# What pip itself cuts from a requirement line: a comment, then per-line options.
_LINE_TAIL = re.compile(r"(^|\s)(#|--).*$")


def _declared_requirements(workspace: Path) -> List[Requirement]:
    """Every requirement the tree's ``requirements*.txt`` files declare."""
    found: List[Requirement] = []
    for path in sorted(Path(workspace).rglob("requirements*.txt")):
        try:
            text = path.read_text(encoding="utf-8-sig")
            if "\x00" in text:
                raise ValueError("it holds NUL bytes, so it is not UTF-8 text")
            lines = text.splitlines()
        except (OSError, ValueError) as exc:
            raise StampError(f"{path.name} in {path.parent.name} could not be read: {exc}") from exc
        for line in lines:
            try:
                found.append(Requirement(_LINE_TAIL.sub("", line).rstrip("\\ \t").strip()))
            except InvalidRequirement:
                continue  # a comment, a blank or a pip option line
    return found


def render_constraints(declared: List[Requirement]) -> str:
    data = _data()
    pins = data["pins"]
    excluded: Set[str] = set()
    for requirement in declared:
        name = canonicalize_name(requirement.name)
        if name in pins and not requirement.specifier.contains(pins[name], prereleases=True):
            excluded.add(name)
            for group in data["pinned_together"]:
                if name in group:
                    excluded.update(group)
    return "".join(f"{name}=={version}\n" for name, version in pins.items() if name not in excluded)


def money_applies(level_id: str) -> bool:
    ids = levels.level_ids()
    return ids.index(level_id) >= ids.index(_data()["money_from_level"])


def _code(value: str, length: int, label: str) -> str:
    code = value.strip().upper()
    if not (len(code) == length and code.isascii() and code.isalpha()):
        raise StampError(f"{label} must be a {length}-letter code, not {value!r}")
    return code


def stamp(workspace: Path, level_id: str, *, locale: Optional[Dict[str, str]] = None) -> List[str]:
    """Write the Factory's files for *level_id* and remove any of them this
    stamp does not write; returns their relative paths.
    ``locale`` is ``{"country", "currency"}`` when the user declared them."""
    folder = Path(workspace) / STAMPED_RELPATH
    files = {CONSTRAINTS_NAME: render_constraints(_declared_requirements(workspace)).encode("utf-8")}
    if money_applies(level_id):
        files[MONEY_NAME] = Path(money_settings.__file__).read_bytes()
        if locale is not None:
            declared = {
                "country": _code(locale["country"], 2, "country"),
                "currency": _code(locale["currency"], 3, "currency"),
            }
            files[LOCALE_NAME] = (json.dumps(declared, sort_keys=True) + "\n").encode("utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    for name in (CONSTRAINTS_NAME, MONEY_NAME, LOCALE_NAME):
        if name not in files:
            (folder / name).unlink(missing_ok=True)  # left by an earlier stamp
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return [(STAMPED_RELPATH / name).as_posix() for name in files]


def writer_lines(workspace: Path) -> List[str]:
    """What the Writer is told about the files stamped in *workspace*; empty
    when nothing is stamped."""
    folder = Path(workspace) / STAMPED_RELPATH
    lines: List[str] = []
    if (folder / CONSTRAINTS_NAME).is_file():
        lines.append(
            f"Install with `pip install -c {STAMPED_RELPATH.as_posix()}/{CONSTRAINTS_NAME} -r requirements.txt`, "
            "in the Dockerfile too, and declare a pinned framework package without a version bound of your own."
        )
    if (folder / MONEY_NAME).is_file():
        lines.append(
            f"Read country, currency, tax rate and every other rate from {STAMPED_RELPATH.as_posix()}/{MONEY_NAME} "
            "(country(), currency(), tax_rate(), rate(name)); never type one into code. tax_rate() is a fraction "
            "(0.15 is 15 per cent). When it raises "
            "MoneySettingMissing, answer the request with an error naming the setting, never with a figure."
        )
        lines.append(
            "Each of those is a deploy setting the operator sets: country() reads PLATFORM_COUNTRY (a two-letter "
            "country code), currency() reads PLATFORM_CURRENCY (a three-letter currency code), tax_rate() reads "
            "PLATFORM_TAX_RATE, and rate(name) reads PLATFORM_RATE_ followed by the name in capitals (a number, 0 "
            "or more). The work plan names every one of these settings the product reads, by this exact name, in "
            "the purpose of the file that reads it: the product is started for its tests with the settings the "
            "plan names and with no other, so a setting the plan does not name is not set."
        )
    if lines:
        lines.append(f"Copy {STAMPED_RELPATH.as_posix()}/ into the product image.")
    return lines

"""What the Factory stamps into a product (spec W5 points 3 and 4).

Everything stamped lands in ``<workspace>/factory_stamped/``:

* ``constraints.txt``: the one pinned set of framework versions, so the same
  build resolves the same versions on any day. A pin that a requirements file
  already in the tree bounds differently is left out, so a pulled block's own
  declaration never makes the install impossible.
* ``money_settings.py`` (and ``declared_locale.json`` when a country and
  currency are declared), only from the level the data names upwards.

The versions and the money level are data: ``standards/factory_stamp.json``.
"""

from __future__ import annotations

import json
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


def _declared_requirements(workspace: Path) -> List[Requirement]:
    """Every requirement the tree's ``requirements*.txt`` files declare."""
    found: List[Requirement] = []
    for path in sorted(Path(workspace).rglob("requirements*.txt")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise StampError(f"{path.name} in {path.parent.name} could not be read: {exc}") from exc
        for line in lines:
            try:
                found.append(Requirement(line.split(" #", 1)[0].strip()))
            except InvalidRequirement:
                continue  # a comment, a blank or a pip option line
    return found


def render_constraints(declared: List[Requirement]) -> str:
    pins = _data()["pins"]
    excluded: Set[str] = set()
    for requirement in declared:
        name = canonicalize_name(requirement.name)
        if name in pins and not requirement.specifier.contains(pins[name], prereleases=True):
            excluded.add(name)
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
    """Write the Factory's files for *level_id*; returns their relative paths.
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
            "(country(), currency(), tax_rate(), rate(name)); never type one into code. When it raises "
            "MoneySettingMissing, answer the request with an error naming the setting, never with a figure."
        )
    if lines:
        lines.append(f"Copy {STAMPED_RELPATH.as_posix()}/ into the product image.")
    return lines

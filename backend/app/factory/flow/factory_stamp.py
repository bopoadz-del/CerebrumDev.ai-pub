"""What the Factory stamps into a product (spec W5 points 3 and 4).

Everything stamped lands in ``<workspace>/factory_stamped/``:

* ``constraints.txt``: the pinned set of framework versions. When a
  requirements file already in the tree names a pinned distribution with a
  bound its pin does not meet, the pins of the whole group that distribution is
  pinned with are left out. Only the names and bounds written in those files are
  read: a conflict that comes from the dependencies of an unpinned package is
  not seen here.
* ``store_blocks.py``, when step 3 copied the Store files that blocks run on
  (``vendor/store``): the loader the product calls them through.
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
BLOCKS_NAME = "store_blocks.py"
#: What is stamped as ``store_blocks.py``. It is the product's code, not the flow's.
BLOCKS_PATH = Path(__file__).resolve().parents[1] / "flow_store_blocks.py"
STORE_RELPATH = Path("vendor") / "store"


class StampError(ValueError):
    """What was given to stamp is not usable."""


def _data() -> Dict[str, Any]:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


# What pip itself cuts from a requirement line: a comment, then per-line options.
_LINE_TAIL = re.compile(r"(^|\s)(#|--).*$")


def requirements_in(text: str) -> List[Requirement]:
    """The requirements a requirements file declares."""
    found: List[Requirement] = []
    for line in text.splitlines():
        try:
            found.append(Requirement(_LINE_TAIL.sub("", line).rstrip("\\ \t").strip()))
        except InvalidRequirement:
            continue  # a comment, a blank or a pip option line
    return found


def _declared_requirements(workspace: Path) -> List[Requirement]:
    """Every requirement the tree's ``requirements*.txt`` files declare. One that
    cannot be read is refused, but not one that came along for another block."""
    found: List[Requirement] = []
    for path in sorted(Path(workspace).rglob("requirements*.txt")):
        try:
            text = path.read_text(encoding="utf-8-sig")
            if "\x00" in text:
                raise ValueError("it holds NUL bytes, so it is not UTF-8 text")
        except (OSError, ValueError) as exc:
            if path.is_relative_to(Path(workspace) / STORE_RELPATH):
                continue
            raise StampError(f"{path.name} in {path.parent.name} could not be read: {exc}") from exc
        found += requirements_in(text)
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
    if (Path(workspace) / STORE_RELPATH).is_dir():
        files[BLOCKS_NAME] = BLOCKS_PATH.read_bytes()
    if money_applies(level_id):
        files[MONEY_NAME] = Path(money_settings.__file__).read_bytes()
        if locale is not None:
            declared = {
                "country": _code(locale["country"], 2, "country"),
                "currency": _code(locale["currency"], 3, "currency"),
            }
            files[LOCALE_NAME] = (json.dumps(declared, sort_keys=True) + "\n").encode("utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    for name in (CONSTRAINTS_NAME, BLOCKS_NAME, MONEY_NAME, LOCALE_NAME):
        if name not in files:
            (folder / name).unlink(missing_ok=True)  # left by an earlier stamp
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return [(STAMPED_RELPATH / name).as_posix() for name in files]


def money_lines(workspace: Path) -> List[str]:
    """What the money settings are called and the form each one has; empty where the
    Factory stamped no money file in *workspace*."""
    if not (Path(workspace) / STAMPED_RELPATH / MONEY_NAME).is_file():
        return []
    return [
        (
            f"Read country, currency, tax rate and every other rate from {STAMPED_RELPATH.as_posix()}/{MONEY_NAME} "
            "(country(), currency(), tax_rate(), rate(name)); never type one into code. tax_rate() is a fraction "
            "(0.15 is 15 per cent). When it raises "
            "MoneySettingMissing, answer the request with an error naming the setting, never with a figure."
        ),
        (
            "Each of those is a deploy setting the operator sets: country() reads PLATFORM_COUNTRY (a two-letter "
            "country code), currency() reads PLATFORM_CURRENCY (a three-letter currency code), tax_rate() reads "
            "PLATFORM_TAX_RATE, and rate(name) reads PLATFORM_RATE_ followed by the name in capitals (a number, 0 "
            "or more). The work plan names every one of these settings the product reads, by this exact name, in "
            "the purpose of the file that reads it: the product is started for its tests with the settings the "
            "plan names and with no other, so a setting the plan does not name is not set."
        ),
    ]


def money_fault(name: str, value: str) -> str:
    """Why *value* is no use in the money setting *name*, by the rule the stamped files
    read it with; "" when it is good, and for a setting that is none of the Factory's."""
    try:
        if name == "PLATFORM_COUNTRY":
            _code(value, 2, name)
        elif name == "PLATFORM_CURRENCY":
            _code(value, 3, name)
        elif name == money_settings.TAX_RATE or name.startswith(money_settings.RATE_LEAD):
            money_settings.read_figure(name, value)
    except (StampError, money_settings.MoneySettingInvalid) as exc:
        return str(exc)
    return ""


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
    blocks = (folder / BLOCKS_NAME).is_file()
    if blocks:
        lines += [
            f"A pulled Store block runs from this product's own copy: `from {STAMPED_RELPATH.as_posix()}."
            f"{Path(BLOCKS_NAME).stem} import arun, run, load`, then `run(\"<block id>\", input={{...}}, ...)`. Its card names its "
            "inputs, and the top of vendor/blocks/<block id>/block.py says how it is called. Where that file only passes the "
            f"call on, read the block's code in the file it imports, under {STORE_RELPATH.as_posix()}/. When it refuses it raises, "
            "or answers with status `error`, and gives its reason. `load(\"<block id>\")` is the block's module, for the classes it offers. A call "
            "waits until the block is done, so on the server's own thread it would hold every other request: `run` called "
            "there raises, and from an `async def` route you write `await arun(\"<block id>\", input={...}, ...)`, which "
            "runs it on a thread of its own. Never import from vendor/. "
            "Code you take from a block into a file of the product and change there is the product's own: what it imports from the "
            "Store's package `app` is not in the product, so take that along too, or reach it through `load`.",
            "For each block you use, put in requirements.txt the packages its line names, and the known package that "
            "gives each module its line says it imports. What it `can also use` is only for what that adds.",
            "A block keeps its records in the folder the setting DATA_DIR names, or in the database its block.py asks "
            "for. Without the folder they are only in memory, and gone when the product stops. If you use a block that "
            "keeps records, make DATA_DIR the plan's data_dir_setting and set it in the product image.",
        ]
    lines += money_lines(workspace)
    if lines:
        also = f" and the whole of {STORE_RELPATH.as_posix()}/" if blocks else ""
        lines.append(f"Copy {STAMPED_RELPATH.as_posix()}/{also} into the product image.")
    if blocks:
        lines.append(f"No .dockerignore or .gitignore may leave out a part of {STORE_RELPATH.as_posix()}/.")
    return lines

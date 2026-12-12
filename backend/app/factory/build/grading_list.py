"""The grading levels as data, and the per-build list produced from them.

The level rules live in ONE versioned data file (``grade_levels.v1.json``):
each line is a general statement over "each approved feature", "each record"
or the product as a whole. Nothing in the data names a product, a feature,
a file path, a route or a wording.

The per-build list is produced from that file and ONE build's blueprint: the
level's feature lines are instantiated once per approved capability (the
capability's own id and description fill the line), the product lines and the
two blockers are carried as they stand. The same produced list is handed to
the writer before coding and to the grader; one source, the same words.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

DATA_FILE = Path(__file__).with_name("grade_levels.v1.json")

#: Item kinds a produced list carries.
ITEM_BLOCKER = "blocker"
ITEM_FEATURE = "feature"
ITEM_PRODUCT = "product"


@dataclass(frozen=True)
class GradingItem:
    """One line of a build's grading list."""

    kind: str
    text: str
    #: The capability id the line is instantiated for; None for general lines.
    capability_id: Optional[str] = None

    def to_json(self) -> dict:
        out = {"kind": self.kind, "text": self.text}
        if self.capability_id is not None:
            out["capability_id"] = self.capability_id
        return out


@dataclass(frozen=True)
class GradingList:
    """A build's whole list: the level's lines applied to its blueprint."""

    level: str
    items: tuple

    def to_json(self) -> dict:
        return {
            "level": self.level,
            "scope_rules": list(level_scope_rules(self.level)),
            "items": [item.to_json() for item in self.items],
        }


_cache: Optional[dict] = None


def level_data() -> Mapping[str, Any]:
    """The parsed level data file; one source for every reader."""
    global _cache
    if _cache is None:
        _cache = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return _cache


def canonical_level(raw: Any) -> Optional[str]:
    """The canonical level name, with the data file's aliases folded in.

    A value the data does not define is None, never a guess: "light" reads
    as prototype because the data declares it an alias, not by a special
    case in code.
    """
    if raw is None:
        return None
    name = str(raw).strip()
    if not name:
        return None
    levels = level_data().get("levels", {})
    if name in levels:
        return name
    for canonical, body in levels.items():
        if name in (body.get("aliases") or []):
            return canonical
    return None


def level_aliases() -> Mapping[str, tuple]:
    """Every declared alias and the canonical level it folds to."""
    out = {}
    for canonical, body in level_data().get("levels", {}).items():
        for alias in body.get("aliases") or []:
            out[alias] = canonical
    return out


def level_blockers() -> tuple:
    """The two blockers, carried at every level."""
    return tuple(
        GradingItem(ITEM_BLOCKER, str(b["text"]))
        for b in level_data().get("blockers", [])
    )


def level_scope_rules(raw_level: Any) -> tuple:
    """The three scope rules, carried unchanged at every level."""
    return tuple(str(r) for r in level_data().get("scope_rules", []))


def _capabilities(blueprint: Any) -> list:
    if isinstance(blueprint, Mapping):
        caps = blueprint.get("capabilities")
    else:
        caps = getattr(blueprint, "capabilities", None)
    out = []
    for cap in caps or []:
        if isinstance(cap, Mapping):
            cap_id = cap.get("id")
            desc = cap.get("description")
        else:
            cap_id = getattr(cap, "id", None)
            desc = getattr(cap, "description", None)
        if cap_id:
            out.append((str(cap_id), str(desc or "")))
    return out


def produce_grading_list(blueprint: Any) -> GradingList:
    """The grading list for ONE build: the data file's lines for the
    blueprint's declared level, instantiated with its approved capabilities."""
    if isinstance(blueprint, Mapping):
        raw_level = blueprint.get("build_level")
    else:
        raw_level = getattr(blueprint, "build_level", None)
    level = canonical_level(raw_level)
    if level is None:
        raise ValueError(
            f"blueprint declares no level the data file defines: {raw_level!r}"
        )
    body = level_data()["levels"][level]
    items: list = list(level_blockers())
    for cap_id, desc in _capabilities(blueprint):
        what = f"Feature {cap_id}" + (f" ({desc})" if desc else "")
        for line in body.get("feature_lines", []):
            items.append(GradingItem(ITEM_FEATURE, f"{what}: {line}", cap_id))
    for line in body.get("product_lines", []):
        items.append(GradingItem(ITEM_PRODUCT, line))
    return GradingList(level=level, items=tuple(items))

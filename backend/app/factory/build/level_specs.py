"""Loader for the build-level data (``standards/build_levels.json``).

The file is the one copy of the golden rules, the level question and the three
levels (goal, capability limit, tier, environment readiness, specs, the not-at-this-level list and
the questions). Every figure and every sentence is read from it; nothing here
repeats them. Callers ask by level id, which is one of the ids the file holds.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMA = "build_levels.v1"
LEVELS_PATH = Path(__file__).resolve().parent.parent / "standards" / "build_levels.json"


class LevelDataError(ValueError):
    """The level data is unreadable or malformed."""


@lru_cache(maxsize=1)
def _load() -> dict[str, Any]:
    try:
        data = json.loads(LEVELS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LevelDataError(f"build level data not readable: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise LevelDataError(f"build level data is not schema {SCHEMA}")
    if not isinstance(data.get("levels"), list) or not data["levels"]:
        raise LevelDataError("build level data holds no levels")
    return data


def load_levels() -> list[dict[str, Any]]:
    """The levels, in the order the file holds them (lowest first)."""
    return [dict(item) for item in _load()["levels"]]


def level_ids() -> list[str]:
    return [item["id"] for item in _load()["levels"]]


def level(level_id: str) -> dict[str, Any]:
    for item in _load()["levels"]:
        if item["id"] == level_id:
            return dict(item)
    raise KeyError(f"unknown build level: {level_id!r}")


def golden_rules() -> list[str]:
    return list(_load()["golden_rules"])


def level_question() -> str:
    return str(_load()["level_question"])


def questions_for(level_id: str) -> list[dict[str, str]]:
    return [dict(q) for q in level(level_id)["questions"]]


def specs_text(level_id: str) -> str:
    """The level's goal, tier and specs as plain text lines."""
    item = level(level_id)
    lines = [f"Goal: {item['goal']} Max {item['max_capabilities']} capabilities. {item['tier']}"]
    lines += [f"- {spec['topic']}: {spec['text']}" for spec in item["specs"]]
    return "\n".join(lines)


def not_at_this_level(level_id: str) -> list[str]:
    return list(level(level_id)["not_at_this_level"])


def environment_for(level_id: str) -> list[dict[str, str]]:
    """The level's environment readiness items (the Store gate's check 4),
    each ``{"id", "text"}`` as the file holds them. A malformed item is
    refused, never skipped."""
    items = level(level_id).get("environment")
    if not isinstance(items, list) or not items:
        raise LevelDataError(f"level {level_id!r} holds no environment items")
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"id", "text"} or not all(
            isinstance(item[k], str) and item[k].strip() for k in ("id", "text")
        ):
            raise LevelDataError(f"level {level_id!r} environment item is not {{id, text}}: {item!r}")
        out.append({"id": item["id"], "text": item["text"]})
    if len({item["id"] for item in out}) != len(out):
        raise LevelDataError(f"level {level_id!r} environment ids repeat")
    return out


def max_capabilities(level_id: str) -> int:
    return int(level(level_id)["max_capabilities"])

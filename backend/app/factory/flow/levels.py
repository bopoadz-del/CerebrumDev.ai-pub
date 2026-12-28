"""Loader for the build-level data (``flow/standards/build_levels.json``).

The file is the one copy of the golden rules, the level question and the three
levels (goal, capability limit, tier, whether the chat reads uploaded documents,
environment readiness, specs, the not-at-this-level list, the questions, and for
a level that teaches it how the chat asks).
Every figure and every sentence is read from it; nothing here repeats them.
Callers ask by level id, which is one of the ids the file holds.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMA = "build_levels.v1"
LEVELS_PATH = Path(__file__).resolve().parent / "standards" / "build_levels.json"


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


def asking_for(level_id: str) -> dict[str, Any] | None:
    """How the chat asks at this level, for a level whose data teaches it
    (``asking``); None for a level whose questions are asked as they are written.
    A teaching without its idea, a step, its word at a full level or a worked talk is
    malformed data."""
    asking = level(level_id).get("asking")
    if asking is None:
        return None
    whole = isinstance(asking, dict) and asking.get("idea") and asking.get("full") and asking.get("steps") and all(
        example.get("business") and example.get("talk") and example.get("reached") for example in asking.get("examples") or [{}]
    )
    if not whole:
        raise LevelDataError(f"build level {level_id!r} teaches how to ask without its idea, its steps, its last word or a worked talk")
    return dict(asking)


def specs_text(level_id: str) -> str:
    """The level's goal, tier and specs as plain text lines."""
    item = level(level_id)
    lines = [f"Goal: {item['goal']} Max {item['max_capabilities']} capabilities. {item['tier']}"]
    lines += [f"- {spec['topic']}: {spec['text']}" for spec in item["specs"]]
    return "\n".join(lines)


def not_at_this_level(level_id: str) -> list[str]:
    return list(level(level_id)["not_at_this_level"])


def environment_items(level_id: str) -> list[dict[str, str]]:
    """The level's environment readiness items (the Store gate's check 4), each
    an ``{"id", "text"}`` pair, so a checker matches on the id, never the
    wording. An item may also name the ``proof`` that shows it as a fact (for
    example ``boot_receipt``), so code learns from the data which item a
    receipt proves. An item without a non-empty id and text, a proof that is
    not a non-empty string, or an id given twice, is malformed data."""
    items = level(level_id)["environment"]
    out: list[dict[str, str]] = []
    for item in items:
        ok = isinstance(item, dict) and all(
            isinstance(item.get(key), str) and item[key].strip() for key in ("id", "text")
        )
        if not ok:
            raise LevelDataError(f"build level {level_id!r} has an environment item without an id and text")
        entry = {"id": item["id"], "text": item["text"]}
        if "proof" in item:
            proof = item["proof"]
            if not (isinstance(proof, str) and proof.strip()):
                raise LevelDataError(f"build level {level_id!r} environment item {item['id']!r} has an empty proof")
            entry["proof"] = proof
        out.append(entry)
    ids = [item["id"] for item in out]
    if len(set(ids)) != len(ids):
        raise LevelDataError(f"build level {level_id!r} repeats an environment item id")
    return out


def environment_for(level_id: str) -> list[str]:
    """The text of the level's environment readiness items, in file order."""
    return [item["text"] for item in environment_items(level_id)]


def max_capabilities(level_id: str) -> int:
    return int(level(level_id)["max_capabilities"])


_PLAN_SIZE = ("words_per_feature", "least_words", "most_words", "base_files", "files_per_feature", "most_files", "routes_per_feature")


def plan_size(level_id: str, features: int) -> dict[str, int] | None:
    """How large a work plan of *features* features is meant to be at this level, in words,
    files and routes (the level's ``plan_size``); None for a level that sets no aim."""
    data = level(level_id).get("plan_size")
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != set(_PLAN_SIZE) or not all(type(n) is int and n > 0 for n in data.values()):
        raise LevelDataError(f"build level {level_id!r} has a plan_size without the whole numbers {', '.join(_PLAN_SIZE)}")
    return {
        "words": min(max(data["words_per_feature"] * features, data["least_words"]), data["most_words"]),
        "files": min(data["base_files"] + data["files_per_feature"] * features, data["most_files"]),
        "routes": data["routes_per_feature"] * features,
    }


def chat_uploads(level_id: str) -> bool:
    """Whether the chat at this level may read the user's uploaded documents
    (the level's ``chat_uploads`` flag). A level without a true/false flag is
    malformed data, never read as either answer."""
    value = level(level_id).get("chat_uploads")
    if not isinstance(value, bool):
        raise LevelDataError(f"build level {level_id!r} carries no true/false chat_uploads flag")
    return value

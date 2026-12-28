"""How large a work plan is, beside the aim of its level (``levels.plan_size``).

The aim is told to the Writer before he plans. A plan over it is told once, with what makes
it long; he tightens it himself. Code never cuts his text, and a plan that stays over is
reviewed and built like any other, with his reason on the record.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict

from app.factory.flow import levels

#: How many of the longest lines, and of the features with the most routes, are named.
NAMED = 5


class PlanSize(BaseModel):
    """The size of one plan, its aim, by how much it is over, and the Writer's reason."""

    model_config = ConfigDict(extra="forbid")

    is_: Dict[str, int]
    aim: Dict[str, int]
    over: Dict[str, int]
    reason: Optional[str] = None


def aim_lines(level_id: str, features: int) -> List[str]:
    """What the Writer is told of the size before he plans; nothing at a level with no aim."""
    aim = levels.plan_size(level_id, features)
    if aim is None:
        return []
    return [
        "HOW LARGE THIS PLAN IS MEANT TO BE",
        f"For the {features} features of this brief: about {aim['words']} words in all as the plan is written out, "
        f"{aim['files']} files and {aim['routes']} routes. It is an aim, not a limit, and it is met by saying things once: "
        "each rule stands in one place and is pointed to elsewhere; a route's purpose is a sentence or two; no file only "
        "passes a call on. The plan still covers everything, and nothing the user asked for is left out to save words. "
        'Where the product truly needs more, plan it and say why in "size_reason".',
    ]


def measure(text: str, reviewed: Any, level_id: str, features: int, reason: Optional[str]) -> Optional[PlanSize]:
    """The size of the plan in *text*, read as *reviewed*; None at a level with no aim."""
    aim = levels.plan_size(level_id, features)
    if aim is None:
        return None
    is_ = {"words": len(text.split()), "files": len(reviewed.files), "routes": len(reviewed.routes)}
    return PlanSize(is_=is_, aim=aim, over={k: is_[k] - aim[k] for k in aim if is_[k] > aim[k]}, reason=reason)


def over_note(text: str, reviewed: Any, size: PlanSize) -> str:
    """What the Writer is told of a plan over its aim: by how much, and where it is long."""
    parts: Dict[str, int] = {}
    lines: List[tuple] = []
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
        elif section and line.strip():
            count = len(line.split())
            parts[section] = parts.get(section, 0) + count
            lines.append((count, f"{section}: {line.split(': ', 1)[0].removeprefix('- ')}"))

    def most(counted: List[tuple]) -> str:
        return "; ".join(f"{name} ({count})" for count, name in sorted(counted, key=lambda one: -one[0])[:NAMED])

    over = ", ".join(f"{size.is_[k]} {k} against {size.aim[k]} ({n} over)" for k, n in size.over.items())
    said = [f"THE SIZE OF THE PLAN, counted by code and said this once: {over}."]
    if "words" in size.over:
        said.append(f"Words by part: {most([(n, name) for name, n in parts.items()])}. The longest lines: {most(lines)}.")
    if "routes" in size.over:
        said.append(f"The features with the most routes: {most([(len(m.routes), m.id) for m in reviewed.mapping])}.")
    said.append(
        "Tighten it yourself while you answer the points above: say each rule once and point to it, and join what does the same "
        "work. Drop nothing the user asked for and nothing a point above asks for. Where it must stay over, say why in "
        '"size_reason"; the plan is not held for it.'
    )
    return "\n".join(said)

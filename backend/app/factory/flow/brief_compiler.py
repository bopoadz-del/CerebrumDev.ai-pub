"""The brief compiler: the code that formats ``docs/BUILD_BRIEF.md`` from the
architect order (the Architect's JSON payload) and the Collector's work.

The order drives the frame. What the brief carries, from the locked spec:
the golden rules; the level's specs and its "not at this level" list in both
the target and the build sections; every capability with the user's words
exactly as they said them; the two lists (Store blocks pulled, with their
fresh specs from the Store's own records, and the blocks to build from
scratch); the block manifest. It never forces a block: the Writer receives
suggestions only.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from app.factory.flow import levels
from app.factory.flow.architect_order import ArchitectOrder, Origin, OrderCapability
from app.factory.flow.collector import Collection
from app.factory.flow.store import index_line

BRIEF_RELPATH = Path("docs") / "BUILD_BRIEF.md"
NONE_LINE = "- (none)"


def quoted(text: str) -> str:
    """The user's words as a quote, every line kept as they wrote it."""
    return "\n".join(f"> {line}" for line in text.split("\n"))


def _level_lines(level_id: str) -> List[str]:
    outside = [f"- {item}" for item in levels.not_at_this_level(level_id)] or [NONE_LINE]
    return [
        f"Build level: {level_id}",
        levels.specs_text(level_id),
        "",
        "Not at this level (do not build any of it):",
        *outside,
    ]


def _capability(cap: OrderCapability) -> List[str]:
    whose = "the user's" if cap.origin is Origin.user else "the Architect's (the user may remove it)"
    lines = [f"### {cap.id}: {cap.description}", f"Origin: {whose}."]
    if cap.requirements:
        lines.append("The user's words:")
        lines.extend(quoted(req) for req in cap.requirements)
    for block in cap.blocks:
        suggestion = f" ({block.suggestion})" if block.suggestion.strip() else ""
        lines.append(f"Suggested block: {block.block_id}, {block.usage.value}{suggestion}")
    return lines + [""]


def compile_brief(order: ArchitectOrder, collection: Collection) -> str:
    rules = [f"{n}. {rule}" for n, rule in enumerate(levels.golden_rules(), 1)]
    capabilities = [line for cap in order.capabilities for line in _capability(cap)]
    unassigned = [quoted(text) for text in order.unassigned_requirements] or [NONE_LINE]
    pulled = [
        f"{index_line(bid, entry['block'])} | files: {entry['path']}"
        for bid, entry in sorted(collection.pulled.items())
    ] or [NONE_LINE]
    scratch = [f"- {bid}" for bid in collection.from_scratch] or [NONE_LINE]
    manifest = collection.manifest_lines() or ["(no block was suggested)"]
    sections = [
        f"# BUILD BRIEF: {order.product_name}",
        order.summary,
        "",
        "## Golden rules",
        *rules,
        "",
        "## Target",
        *_level_lines(order.level),
        f"At most {levels.max_capabilities(order.level)} capabilities.",
        "",
        "## Capabilities",
        *capabilities,
        "## The user's lines no capability carries",
        *unassigned,
        "",
        "## Store blocks pulled (suggestions only; use them where they truly do the job)",
        *pulled,
        "",
        "## Build from Scratch",
        *scratch,
        "",
        "## Build",
        "Build every capability above for real, at this level only.",
        *_level_lines(order.level),
        "",
        "## Block manifest",
        *manifest,
    ]
    return "\n".join(sections) + "\n"


def write_brief(workspace: Path, order: ArchitectOrder, collection: Collection) -> Path:
    path = Path(workspace) / BRIEF_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(compile_brief(order, collection), encoding="utf-8")
    return path

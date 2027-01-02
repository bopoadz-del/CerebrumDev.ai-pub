"""The brief compiler: the code that formats ``docs/BUILD_BRIEF.md`` from the
architect order (the Architect's JSON payload) and the Collector's work.

The order drives the frame. What the brief carries, from the locked spec:
the golden rules; the level's specs, its environment readiness items and its
"not at this level" list in both the target and the build sections (an empty
list reads "- (none)"); every capability with the user's words
exactly as they said them; the user's out-of-scope lines; the two lists (Store blocks pulled, with their
fresh specs from the Store's own records, and the blocks to build from
scratch); the block manifest. It never forces a block: the Writer receives
suggestions only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from app.factory.flow import levels
from app.factory.flow.architect_order import DOCUMENT_KINDS, RECORD_RULES, ArchitectOrder, Origin, OrderCapability, Usage
from app.factory.flow.collector import Collection
from app.factory.flow.store import index_line, pack_index_line

#: How the limits the Store states for a block are named to the Writer (``store.stated_limits``).
STATED_LIMITS = "limits the Store states for it"

BRIEF_RELPATH = Path("docs") / "BUILD_BRIEF.md"
NONE_LINE = "- (none)"


def quoted(text: str) -> str:
    """The user's words as a quote, every line kept as they wrote it."""
    return "\n".join(f"> {line}" for line in text.split("\n"))


def _level_lines(level_id: str) -> List[str]:
    outside = [f"- {item}" for item in levels.not_at_this_level(level_id)] or [NONE_LINE]
    ready = [f"- {text}" for text in levels.environment_for(level_id)] or [NONE_LINE]
    return [
        f"Build level: {level_id}",
        levels.specs_text(level_id),
        "",
        "Environment readiness (the product ships with all of it):",
        *ready,
        "",
        "Not at this level (do not build any of it):",
        *outside,
    ]


KERNEL_HEADER = "WHAT THE PRODUCT MUST MEET (this level and every level below it):"
KERNEL_RULE = (
    "Each line is a requirement on the finished product. Plan the routes, request fields, files and "
    "settings each one needs, and build them for real. A line with a condition applies only when the "
    "product has what it names: you judge that from the capabilities."
)


def level_kernel_lines(level_id: str) -> List[str]:
    """The level kernel for the Writer's plan pass, before any plan exists: every
    requirement of ``standards/level_checks.json`` at *level_id* and below,
    under its own level's name. Nothing about the product is known yet, so
    each condition a requirement turns on is named, never decided here."""
    # level_checks reads the plan model, which reads this module's BRIEF_RELPATH
    from app.factory.flow.level_checks import Fact, requirement_lines

    lines: List[str] = [KERNEL_HEADER, KERNEL_RULE]
    named = None
    for level, text in requirement_lines(level_id, frozenset(), frozenset(Fact)):
        if level != named:
            lines += ["", f"{level}:"]
            named = level
        lines.append(f"- {text}")
    return lines


def _choices(manifest: Dict[str, Any]) -> str:
    """Each declared input with a closed list of values, as ``name: a, b``."""
    inputs = manifest.get("inputs")
    rows = inputs if isinstance(inputs, list) else []
    found = [
        f"{row['name']}: {', '.join(str(o) for o in row['options'])}"
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("options"), list)
    ]
    return "; ".join(found)


def pulled_line(block_id: str, entry: Dict[str, Any]) -> str:
    """A pulled block as the brief shows it: its Store index line, the input
    values its block.json declares, the limits the Store states for it, what it
    needs that was not copied with it (the Collector's facts) and where its
    files are."""
    parts = [index_line(block_id, entry["block"])]
    choices = _choices(entry["block"])
    if choices:
        parts.append(f"declared input values: {choices}")
    if entry.get("limits"):
        parts.append(f"{STATED_LIMITS}: {'; '.join(entry['limits'])}")
    outside = entry.get("imports_outside") or []
    if outside:
        parts.append(f"imports from outside its folder (not pulled): {', '.join(outside)}")
    for said, names in (("packages", entry.get("packages")), ("can also use", entry.get("can_use")),
                        ("files not read for imports", entry.get("unread"))):
        if names:
            parts.append(f"{said}: {', '.join(names)}")
    return " | ".join([*parts, *(entry.get("notes") or []), f"files: {entry['path']}"])


def pack_line(pack_id: str, entry: Dict[str, Any]) -> str:
    """A pulled pack as the brief shows it: its Store index line (marked a
    pack), what its files import from outside its folder (the Collector's
    facts) and where its files are. A pack takes a block decision like a
    pulled block: use it whole, use part of it, or leave it out; its source is
    never edited and its files are not listed in the plan."""
    parts = [pack_index_line(pack_id, entry["manifest"])]
    outside = entry.get("imports_outside") or []
    if outside:
        parts.append(f"imports from outside its folder (not pulled): {', '.join(outside)}")
    unread = entry.get("unread") or []
    if unread:
        parts.append(f"files not read for imports: {', '.join(unread)}")
    return " | ".join(parts + [f"files: {entry['path']}"])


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


def scratch_lines(order: ArchitectOrder, collection: Collection) -> List[str]:
    """One ``Scratch: <name>. Capability: <id>. Reason: <why>`` line for every
    piece the Store cannot supply: each suggested block the Store does not
    hold, or holds and did not take (``Collection.not_taken``, with why), each
    named by the block id, once per capability that asked for it, and
    each capability with no block it uses whole or in part (named by the
    capability id)."""
    missing = set(collection.from_scratch)
    lines: List[str] = []
    for cap in order.capabilities:
        used = [b for b in cap.blocks if b.usage is not Usage.none]
        for block in used:
            if block.block_id in missing:
                why = collection.not_taken.get(block.block_id)
                reason = f"the Store holds {block.block_id}, and it was not taken: {why}." if why else f"the Store holds no block {block.block_id}."
                line = f"Scratch: {block.block_id}. Capability: {cap.id}. Reason: {reason}"
                if line not in lines:
                    lines.append(line)
        if not used:
            why = (
                "every Store block suggested for it is marked none."
                if cap.blocks
                else "no Store block was suggested for it."
            )
            lines.append(f"Scratch: {cap.id}. Capability: {cap.id}. Reason: {why}")
    return lines


def rule_texts(order: ArchitectOrder) -> List[str]:
    """Each rule of each kind of record as one text, in the order the brief tells them."""
    return [
        f"{rule.record}, {said}: {line}"
        for rule in order.records
        for kind, said in RECORD_RULES.items()
        for line in getattr(rule, kind)
    ]


def record_lines(order: ArchitectOrder) -> List[str]:
    """The rules of each kind of record, one line each; nothing when the order has none."""
    told = [f"- {text}" for text in rule_texts(order)]
    return ["## The rules of each record (each is tried on the finished product)", *told, ""] if told else []


def document_lines(order: ArchitectOrder) -> List[str]:
    """What the user's documents give, as the Architect sorted it: each part with its
    kind, its use and the user's words as a quote, so that no line of theirs reads as a
    part of the brief; nothing when they uploaded none."""
    if not (order.document_parts or order.document_set_aside):
        return []
    lines = ["## What the user's documents give (sorted by the Architect, in the user's own words: build each part as its kind)"]
    for part in order.document_parts:
        lines += [
            f"### {part.id}: {part.kind}",
            f"From the user's file {part.document}. For {part.capability_id}: {part.use}",
            f"Built as: {DOCUMENT_KINDS[part.kind][1]}.",
            quoted(part.words),
            "",
        ]
    lines += [f"- Set aside by the Architect, not built from: {entry.why}" for entry in order.document_set_aside]
    return [*lines, ""]


def compile_brief(order: ArchitectOrder, collection: Collection) -> str:
    rules = [f"{n}. {rule}" for n, rule in enumerate(levels.golden_rules(), 1)]
    capabilities = [line for cap in order.capabilities for line in _capability(cap)]
    unassigned = [quoted(text) for text in order.unassigned_requirements] or [NONE_LINE]
    pulled = (
        [pulled_line(bid, entry) for bid, entry in sorted(collection.pulled.items())]
        + [pack_line(pid, entry) for pid, entry in sorted(collection.packs.items())]
    ) or [NONE_LINE]
    scope = [quoted(text) for text in order.out_of_scope] or [NONE_LINE]
    scratch = scratch_lines(order, collection) or [NONE_LINE]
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
        *record_lines(order),
        "## The user's lines no capability carries",
        *unassigned,
        "",
        *document_lines(order),
        "## Out of scope (the user's words; build none of it)",
        *scope,
        "",
        "## Store blocks pulled (finished, tested code to build from: take and change what this product needs, call what serves as it stands)",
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


# ---- the Writer's prompt ---------------------------------------------------
# The prompt itself is built in ``flow/prompt.py`` (spec W1: the one door).
# These names stay importable here so existing callers do not change.
from app.factory.flow.prompt import (  # noqa: F401
    BLIND_SENTENCE,
    TWO_FAILS_ALERT,
    WRITER_TEACHING,
    WriterPromptError,
    two_fails_alert,
)

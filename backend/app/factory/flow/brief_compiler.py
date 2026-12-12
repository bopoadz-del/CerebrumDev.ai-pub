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
from app.factory.flow.architect_order import ArchitectOrder, Origin, OrderCapability, Usage
from app.factory.flow.collector import Collection
from app.factory.flow.store import index_line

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
    values its block.json declares, what its files import from outside its
    folder (the Collector's facts) and where its files are."""
    parts = [index_line(block_id, entry["block"])]
    choices = _choices(entry["block"])
    if choices:
        parts.append(f"declared input values: {choices}")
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
    hold (named by the block id, once per capability that asked for it), and
    each capability with no block it uses whole or in part (named by the
    capability id)."""
    missing = set(collection.from_scratch)
    lines: List[str] = []
    for cap in order.capabilities:
        used = [b for b in cap.blocks if b.usage is not Usage.none]
        for block in used:
            if block.block_id in missing:
                line = (
                    f"Scratch: {block.block_id}. Capability: {cap.id}. "
                    f"Reason: the Store holds no block {block.block_id}."
                )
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


def compile_brief(order: ArchitectOrder, collection: Collection) -> str:
    rules = [f"{n}. {rule}" for n, rule in enumerate(levels.golden_rules(), 1)]
    capabilities = [line for cap in order.capabilities for line in _capability(cap)]
    unassigned = [quoted(text) for text in order.unassigned_requirements] or [NONE_LINE]
    pulled = [pulled_line(bid, entry) for bid, entry in sorted(collection.pulled.items())] or [NONE_LINE]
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
        "## The user's lines no capability carries",
        *unassigned,
        "",
        "## Out of scope (the user's words; build none of it)",
        *scope,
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


# ---- the Writer's prompt: the one door from the brief to the Writer --------

BLIND_SENTENCE = "You do not have access to the test cases. Build the feature as described."

WRITER_TEACHING = """You are the Writer of a software Factory. Your two rules:
1. No stubs and no placeholders. Every file you write does its job for real; \
never ship an empty function, a canned return, a TODO or a feature wired to nothing.
2. Two fails, then take over. When a sub-agent you gave a piece to has failed \
it twice, write that code yourself and do not delegate it again.
A Build from Scratch item named by a block id (the Store holds no such \
block) is a block: when you build it new, it ships its own \
scratch_blocks/<name>/block.json in the Store's block.json form (inputs, \
outputs, reads, writes, never, acceptance), listed in the WORK_PLAN file \
manifest, and it is not done without it. An item named by a capability (no \
Store block was suggested for it, or every one is marked none) is ordinary \
product code, not a Store block: plan its files under that capability and \
ship no block.json for it."""

TWO_FAILS_ALERT = (
    "[SYSTEM ALERT: Sub-agent {name} has failed twice. "
    "Take over and write this code yourself. Do not delegate again.]"
)


class WriterPromptError(TypeError):
    """An input to the Writer's prompt is not text."""


def two_fails_alert(sub_agent: str) -> str:
    """The two-fails alert for *sub_agent*, in its fixed words."""
    name = sub_agent.strip()
    if not name:
        raise WriterPromptError("the two-fails alert needs the sub-agent's name")
    return TWO_FAILS_ALERT.format(name=name)


def _texts(label: str, values: object) -> List[str]:
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise WriterPromptError(f"{label} must be a list of text lines")
    if not all(isinstance(v, str) for v in values):
        raise WriterPromptError(f"every item of {label} must be text")
    return [v for v in values if v.strip()]


def compile_writer_prompt(build_brief_md: str, *, system_alerts: List[str], facts: List[str]) -> str:
    """The Writer's prompt for one turn: its teaching, the blind sentence, every
    system alert word for word, the facts (on a retry, the QA feedback as the
    failed behaviour only), then the build brief.

    Every input is text the caller already holds. Nothing here opens a file,
    so no QA file or QA folder can reach the Writer through this door; a path
    or any non-text input is refused."""
    if not isinstance(build_brief_md, str):
        raise WriterPromptError("the build brief must be passed as its text, never as a path")
    if not build_brief_md.strip():
        raise WriterPromptError("the build brief is empty")
    alerts = _texts("system_alerts", system_alerts)
    known = _texts("facts", facts)
    parts = [WRITER_TEACHING, "", BLIND_SENTENCE]
    if alerts:
        parts += ["", *alerts]
    if known:
        parts += ["", "## Facts", *(f"- {fact}" for fact in known)]
    parts += ["", build_brief_md.rstrip("\n")]
    return "\n".join(parts) + "\n"

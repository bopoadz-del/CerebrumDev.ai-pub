"""The Writer's prompt: the ONE door (spec W1).

Every prompt the Writer receives is built here and leaves through
``flow_run.check_blind``: the plan pass and the plan revise (``plan_pass_prompt``,
``plan_revise_prompt``), and each build pass including the retry after step 8
(``flow_run.step7_prompt`` / ``flow_run.writer_turn_prompt``, which compose through
``compile_writer_prompt`` here). Step 7 itself runs as it does today; this module
is where the text it hands the Writer is made.

A plan prompt is made before step 6, when no QA list exists yet: with no
list file in the sealed root there is nothing to compare, and with one there
it leaves through ``check_blind`` as the build prompts do.

The teaching below carries the meaning the spec names from the old Writer's
prompt, written for the new engine: rules 1 and 2 with the fixed two-fails
alert, the blind sentence, how a pass runs, the process rules, and how a
helper is briefed. No progress log is ordered here: step 7 writes only the
approved file manifest. Nothing names a product frame: no fixed
file layout, no fixed specialist list, no Factory-written check command.

Every input is text the caller already holds. Nothing here opens a product
file, so no QA file or QA folder can reach the Writer through this door; a
path or any non-text input is refused. The level checks' requirement text
(spec W3) is passed in by ``build_run.writer_prompt``, which reads it from
``flow/standards/level_checks.json``.

Every prompt made here is a ``WriterPrompt``: its ``held`` text is that same
prompt with only the caller's facts or feedback lines blanked, so the Blind
Rule allows what the Factory sends in this prompt and nothing it does not send.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Sequence

BLIND_SENTENCE = "You do not have access to the test cases. Build the feature as described."

WRITER_TEACHING = """You are the Writer of a software Factory. Your two rules:
1. No stubs and no placeholders. Every file you write does its job for real; \
never ship an empty function, a canned return, a TODO or a feature wired to nothing. \
No hardwiring: no fixed answer and no fake data stands in for a real path, in your \
own work or in what you accept from a sub-agent.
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

PASS_RULES = """HOW A PASS RUNS:
- NEVER START THE PRODUCT AS A SERVER (nothing left listening or running in \
the background): a server never returns, your pass goes silent and the \
Factory ends it as stalled. Every command you run must end by itself; give \
any command that could wait a time limit, and when one is cut, read its \
output and move on."""

PROCESS_RULES = """PROCESSES (you share this machine with the Factory that is running you):
- NEVER stop processes by name or pattern. The Factory's own server runs on \
this machine; a name-based kill stops the Factory, and your build dies with it.
- Stop ONLY processes you started yourself, by the exact PID you captured \
when you started them. If you did not record a PID, leave the process alone.
- Never bind or probe the port in $PORT -- it belongs to the Factory. Prefer \
in-process test clients over starting a server at all; if you must start \
one, use a high port of your own and stop it by PID."""

HELPER_BRIEFING = """BRIEFING A HELPER (a helper you start sees none of this prompt and none of \
your work so far -- only what you hand it):
- Hand each helper a brief it can finish alone: the files it owns and the \
files it must not touch (yours, the other helpers', and every Factory-owned \
file); the contracts it writes to, copied into its brief, not referred to; \
the command it runs to check itself before it reports; and what it reports \
back (files written, tests added, anything it could not do).
- When it returns, read what it wrote before you build on it: a helper's \
"done" is a claim, not a result."""

FACTORY_FILES_HEADER = "## Factory files (use them; never create, edit or delete them)"
LEVEL_CHECKS_HEADER = "## Level checks (the product must meet each of these)"

TWO_FAILS_ALERT = (
    "[SYSTEM ALERT: Sub-agent {name} has failed twice. "
    "Take over and write this code yourself. Do not delegate again.]"
)


class WriterPromptError(TypeError):
    """An input to the Writer's prompt is not text."""


class WriterPrompt(str):
    """A Writer prompt. ``held`` is the same text with every checked line (a
    fact, a line of the auditor's feedback) replaced by a gap."""

    held: str


def _compose(before: List[str], checked: List[str], after: List[str]) -> WriterPrompt:
    """One list of lines makes both the prompt and its ``held`` text."""
    prompt = WriterPrompt("\n".join([*before, *(f"- {line}" for line in checked), *after]) + "\n")
    prompt.held = "\n".join([*before, *("- \0" for _ in checked), *after]) + "\n"
    return prompt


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


def compile_writer_prompt(
    build_brief_md: str,
    *,
    system_alerts: List[str],
    facts: List[str],
    level_checks: Sequence[str] = (),
    factory_files: Sequence[str] = (),
) -> WriterPrompt:
    """The Writer's prompt for one build turn: its teaching (rules, how a pass
    runs, the process rules, how a helper is briefed), the
    blind sentence, every system alert word for word, the level checks'
    requirement text (``level_checks``; empty means no level-checks section),
    what to do with the stamped files (``factory_files``; empty means none),
    the facts (on a retry, the QA feedback as the failed behaviour only), then
    the build brief.

    Every input is text the caller already holds. Nothing here opens a file,
    so no QA file or QA folder can reach the Writer through this door; a path
    or any non-text input is refused."""
    if not isinstance(build_brief_md, str):
        raise WriterPromptError("the build brief must be passed as its text, never as a path")
    if not build_brief_md.strip():
        raise WriterPromptError("the build brief is empty")
    alerts = _texts("system_alerts", system_alerts)
    checks = _texts("level_checks", level_checks)
    known = _texts("facts", facts)
    stamped = _texts("factory_files", factory_files)
    parts = [WRITER_TEACHING, "", PASS_RULES, "", PROCESS_RULES, "", HELPER_BRIEFING, "", BLIND_SENTENCE]
    if alerts:
        parts += ["", *alerts]
    if stamped:
        parts += ["", FACTORY_FILES_HEADER, *(f"- {text}" for text in stamped)]
    if checks:
        parts += ["", LEVEL_CHECKS_HEADER, *(f"- {text}" for text in checks)]
    if known:
        parts += ["", "## Facts"]
    return _compose(parts, known, ["", build_brief_md.rstrip("\n")])


def plan_pass_prompt(build_brief_md: str, *, plan_teaching: str, product_root: Path, qa_root: Path) -> WriterPrompt:
    """The Writer's prompt for the plan pass (spec W2: the Writer writes the
    work plan itself): the plan teaching the caller holds, the blind sentence,
    then the build brief. Where QA lists exist it leaves through
    ``check_blind``; a leak refuses the prompt with every leak named."""
    return _plan_prompt(build_brief_md, plan_teaching=plan_teaching, feedback=[], product_root=product_root, qa_root=qa_root)


def plan_revise_prompt(
    build_brief_md: str,
    *,
    plan_teaching: str,
    feedback: List[str],
    product_root: Path,
    qa_root: Path,
) -> WriterPrompt:
    """The Writer's prompt for the plan revise after a round-1 audit: the same
    plan pass, with the auditor's feedback as facts, under the same blind check."""
    return _plan_prompt(
        build_brief_md, plan_teaching=plan_teaching, feedback=feedback, product_root=product_root, qa_root=qa_root
    )


def _plan_prompt(
    build_brief_md: str,
    *,
    plan_teaching: str,
    feedback: List[str],
    product_root: Path,
    qa_root: Path,
) -> WriterPrompt:
    if not isinstance(plan_teaching, str) or not plan_teaching.strip():
        raise WriterPromptError("the plan teaching must be passed as its text")
    if not isinstance(build_brief_md, str) or not build_brief_md.strip():
        raise WriterPromptError("the build brief must be passed as its text, never as a path")
    notes = _texts("feedback", feedback)
    parts = [plan_teaching.rstrip("\n"), "", BLIND_SENTENCE]
    if notes:
        parts += ["", "## The auditor's feedback (answer every line)"]
    prompt = _compose(parts, notes, ["", build_brief_md.rstrip("\n")])
    # deferred: flow_run and qa_brief import this module through brief_compiler
    from app.factory.flow import flow_run, qa_brief

    sealed = qa_brief.sealed_root(Path(product_root), Path(qa_root))
    if not (sealed / qa_brief.QA_BRIEF_NAME).is_file():
        return prompt
    return flow_run.check_blind(prompt, sealed, Path(product_root))

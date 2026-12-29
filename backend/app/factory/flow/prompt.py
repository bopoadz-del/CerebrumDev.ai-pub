"""The Writer's prompt text: the blind sentence, the two-fails alert, and the plan
prompt door.

The build prompt (step 7) is the **execution handoff** built in
``build_run.execution_handoff``: the same stage-4 prompt the plan pass read (the
single source plus the shared rules block) with the approved plan block added.
There is no second prompt bundle here. Every handoff leaves through
``flow_run.check_blind``.

A plan prompt is made before step 6, when no QA list exists yet: with no
list file in the sealed root there is nothing to compare, and with one there
it leaves through ``check_blind`` as the build prompts do.

The teaching lives in ``flow.rules`` (one shared rules block). Every prompt
made here is a ``WriterPrompt``: its ``held`` text is that same prompt with only
the caller's facts or feedback lines blanked, so the Blind Rule allows what the
Factory sends in this prompt and nothing it does not send.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from app.factory.flow.rules import (  # noqa: F401 — the rules block's shared constants
    BLIND_SENTENCE,
    FACTORY_FILES_HEADER,
    HELPER_BRIEFING,
    LEVEL_CHECKS_HEADER,
    PASS_RULES,
    PROCESS_RULES,
    WRITER_TEACHING,
)

TWO_FAILS_ALERT = (
    "[SYSTEM ALERT: Sub-agent {name} has failed twice on work item {work_item}. "
    "Take over and write this code yourself. Do not delegate again.]"
)


class WriterPromptError(TypeError):
    """An input to the Writer's prompt is not text."""


class WriterPrompt(str):
    """A Writer prompt. ``held`` is the same text with every checked line (a
    fact, a line of the auditor's feedback) replaced by a gap."""

    held: str
    #: Where the facts of this pass end, in the text and in ``held``: what is put in goes after them.
    after_facts: Tuple[int, int] = (0, 0)


def _compose(before: List[str], checked: List[str], after: List[str]) -> WriterPrompt:
    """One list of lines makes both the prompt and its ``held`` text."""
    prompt = WriterPrompt("\n".join([*before, *(f"- {line}" for line in checked), *after]) + "\n")
    prompt.held = "\n".join([*before, *("- \0" for _ in checked), *after]) + "\n"
    return prompt


def two_fails_alert(sub_agent: str, work_item: str) -> str:
    """The two-fails alert for *sub_agent* on *work_item* (the ledger's key), in
    its fixed words: rotating agents never read as resetting the ledger."""
    name = sub_agent.strip()
    if not name:
        raise WriterPromptError("the two-fails alert needs the sub-agent's name")
    item = work_item.strip()
    if not item:
        raise WriterPromptError("the two-fails alert needs the work item's key")
    return TWO_FAILS_ALERT.format(name=name, work_item=item)


def _texts(label: str, values: object) -> List[str]:
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise WriterPromptError(f"{label} must be a list of text lines")
    if not all(isinstance(v, str) for v in values):
        raise WriterPromptError(f"every item of {label} must be text")
    return [v for v in values if v.strip()]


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

"""Step 7 actions: what the Writer's loop calls, built on the referee, the
self-test, the receipt and the brief compiler. Every fact comes from the files
at the product root; nothing here asks a model.

- ``open_ledger``: the fail ledger of the product, its manifest read from
  ``docs/WORK_PLAN.json`` (never from the caller), loaded when saved before.
- ``writer_prompt``: the Writer's next prompt, only for an approved plan
  (``require_approved``, the one gate of every coding prompt). The brief is read from
  ``docs/BUILD_BRIEF.md``, followed by the approved ``docs/WORK_PLAN.md``
  (``approved_plan_section``); the requirement text of the level checks
  (``level_check_lines``); one two-fails alert (the compiler's own text) per
  agent that holds a closed work item; ``facts`` are passed through.
- ``close_build``: the Writer says the round is done. The self-test is run
  HERE (the caller cannot hand in a result), the receipt is made from the
  files and written. The plan must be approved (``require_approved``) or
  nothing is run and nothing is written. ``environment`` is the Writer's
  declaration for the level's environment items other than the one the boot receipt proves. ``NOT_BUILT`` is the refusal: it names what is missing.
"""

from __future__ import annotations

from pathlib import Path

from app.factory.flow.brief_compiler import compile_writer_prompt, two_fails_alert
from app.factory.flow.build_facts import BRIEF_RELPATH, PLAN_JSON_RELPATH, plan_files
from app.factory.flow.build_receipt import BuildReceipt, EnvironmentEntry, StartSpec, make_receipt, write_receipt
from app.factory.flow.build_referee import LEDGER_RELPATH, FailLedger
from app.factory.flow.build_selftest import run_selftest
from app.factory.flow.factory_stamp import writer_lines
from app.factory.flow.level_checks import Fact, ProductIntake, checks_for, facts_of
from app.factory.flow.plan_review import PLAN_RELPATH, PlanReview, require_approved
from app.factory.flow.work_plan import parse_plan

APPROVED_PLAN_HEADER = "APPROVED WORK PLAN (build these files and routes):"
APPROVED_PLAN_RULE = "Build the approved plan's files and routes; a change to a route is a change to the plan."
# Facts the plan does not show: only the user's intake knows them.
INTAKE_FACTS = frozenset({Fact.DOCUMENTS, Fact.STATED_SIZE})


def level_check_lines(root: Path, level_id: str) -> list[str]:
    """The requirement text of every level check the approved plan brings in at
    *level_id* (spec W3, from ``standards/level_checks.json``). Whether the
    product has documents or a stated size is not in the plan, so a check that
    turns on one of those is listed with that condition named, for the Writer
    to judge; it is neither dropped nor stated as owed outright."""
    plan = parse_plan((root / PLAN_JSON_RELPATH).read_bytes())
    held = facts_of(plan, ProductIntake(has_documents=False, stated_size=None))
    lines = []
    for check in checks_for(level_id, held | INTAKE_FACTS):
        unknown = [fact.value.replace("_", " ") for fact in check.applies_when if fact in INTAKE_FACTS]
        condition = f" (only if the product has: {', '.join(unknown)})" if unknown else ""
        lines.append(check.requirement + condition)
    return lines


def approved_plan_section(root: Path, review: PlanReview) -> str:
    """The approved WORK_PLAN.md as the Writer's step-7 input, with the sha the
    review approved. ``require_approved`` has already matched the file to it."""
    plan = (root / PLAN_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    return "\n".join(
        [APPROVED_PLAN_HEADER, f"(docs/WORK_PLAN.md, sha256 {review.approved_plan_sha256})", APPROVED_PLAN_RULE, "", plan]
    )


def open_ledger(root: Path | str) -> FailLedger:
    root = Path(root)
    manifest, _scratch = plan_files((root / PLAN_JSON_RELPATH).read_bytes())
    if (root / LEDGER_RELPATH).is_file():
        return FailLedger.load(root, manifest)
    return FailLedger(manifest)


def writer_prompt(root: Path | str, *, facts: list[str]) -> str:
    root = Path(root)
    review = require_approved(root)
    brief = (root / BRIEF_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    brief = brief + "\n\n" + approved_plan_section(root, review) + "\n"
    agents: list[str] = []
    for item in open_ledger(root).takeovers():
        if item["agent"] not in agents:
            agents.append(item["agent"])
    return compile_writer_prompt(
        brief,
        system_alerts=[two_fails_alert(a) for a in agents],
        facts=facts,
        level_checks=level_check_lines(root, review.level),
        factory_files=writer_lines(root),
    )


def close_build(
    root: Path | str,
    *,
    build_id: str,
    round: int,
    start: StartSpec | dict | None,
    environment: list[EnvironmentEntry | dict] | None = None,
    selftest_argv: list[str],
    timeout_s: float,
) -> BuildReceipt:
    root = Path(root)
    require_approved(root)
    ledger = open_ledger(root)
    result = run_selftest(root, selftest_argv, timeout_s)
    receipt = make_receipt(
        root,
        build_id=build_id,
        round=round,
        selftest=result,
        start=start,
        environment=environment,
        dispatches=ledger.dispatches,
        takeovers=ledger.takeovers(),
    )
    write_receipt(root, receipt)
    return receipt


def run_build(root: Path | str, *, facts: list[str]) -> str:
    """The entry of step 7: the Writer's first prompt. ``writer_prompt`` holds
    the one gate (``plan_review.require_approved``): without an approved plan
    nothing is returned and ``PlanNotApproved`` is raised."""
    return writer_prompt(root, facts=facts)

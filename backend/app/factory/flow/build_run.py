"""Step 7 actions: what the Writer's loop calls, built on the referee, the
self-test, the receipt and the single source. Every fact comes from the files
at the product root; nothing here asks a model.

- ``open_ledger``: the fail ledger of the product, its manifest read from
  ``docs/WORK_PLAN.json`` (never from the caller), loaded when saved before.
- ``execution_handoff``: the step-7 execution handoff, only for an approved plan
  (``require_approved``, the one gate of every coding prompt). The CodeWhale
  Writer is stateless, so the handoff is self-contained: the stage-4 prompt's
  single source (``docs/BUILD_BRIEF.md`` + ``docs/BLOCKS_COLLECTED.json``) under
  the build envelope of the shared rules block (``rules.BUILD_RULES_BLOCK``: no
  plan-pass text), followed by the approved ``docs/WORK_PLAN.md``
  (``approved_plan_section``), what the review that approved it still found
  (``open_points_section``), the sheet the Writer fills in when he closes
  (``sheet_section``), one two-fails alert per closed work item (keyed
  on the item), and the ``facts`` (failure facts, declaration instructions).
- ``close_build``: the Writer says the round is done. The self-test is run
  HERE (the caller cannot hand in a result), the receipt is made from the
  files and written. The plan must be approved (``require_approved``) or
  nothing is run and nothing is written. ``environment`` is the Writer's
  declaration for the level's environment items other than the one the boot receipt proves. ``NOT_BUILT`` is the refusal: it names what is missing.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Callable

from app.factory.flow.architect_order import load_order
from app.factory.flow.brief_compiler import rule_texts, two_fails_alert
from app.factory.flow.build_facts import BRIEF_RELPATH, PLAN_JSON_RELPATH, plan_files
from app.factory.flow.build_receipt import BuildReceipt, EnvironmentEntry, StartSpec, make_receipt, write_receipt
from app.factory.flow.build_referee import LEDGER_RELPATH, FailLedger
from app.factory.flow.build_selftest import install_requirements, run_selftest
from app.factory.flow.collector import COLLECTION_RELPATH, load_collection, pulled_blocks
from app.factory.flow.factory_stamp import BLOCKS_NAME, STAMPED_RELPATH, writer_lines
from app.factory.flow.grader import WORKSPACE_DIRS, product_tree
from app.factory.flow.level_checks import Fact, ProductIntake, facts_of, requirement_lines
from app.factory.flow.plan_review import PLAN_RELPATH, PlanReview, load_review, open_points, require_approved
from app.factory.flow.prompt import WriterPrompt
from app.factory.flow.rules import BUILD_RULES_BLOCK
from app.factory.flow.work_plan import Decision, parse_plan, plan_messages

APPROVED_PLAN_HEADER = "APPROVED WORK PLAN (build these files and routes):"
APPROVED_PLAN_RULE = "Build the approved plan's files and routes; a change to a route is a change to the plan."
OPEN_POINTS_HEADER = "THE ARCHITECT'S OPEN POINTS (the plan is approved; close each of these while you build it):"
OPEN_POINTS_RULE = (
    "Each is closed in the code, inside the plan's files, routes and fields, and shown by a test of yours. Where one asks "
    "for a file, a route or a field the plan does not have, the plan stands: do what can be done without it."
)
SHEET_HEADER = "THE SHEET (what this product is to meet; you fill it in when you close the build):"
FACTS_HEADER = "## Facts (of this pass, in the order they matter; the rest of the brief follows)"
SHEET_RULE = (
    "For each row name the test of yours that shows it, or say in one line why it cannot be kept inside the plan. "
    "A row you cannot name a test for is work that is not done yet."
)
#: How a rule of a record stands on the sheet: its test is one that breaks it.
RULE_ROW = "a rule of a record, shown by a test that breaks it and is refused with nothing stored:"
#: How a part of the user's documents stands on it: its test is one that sees it used.
PART_ROW = "a part of the user's documents, shown by a test that uses the product where it says and fails when the part is changed or taken out:"
# Facts the plan does not show: only the user's intake knows them.
INTAKE_FACTS = frozenset({Fact.DOCUMENTS, Fact.STATED_SIZE})


def level_check_lines(root: Path, level_id: str) -> list[str]:
    """The requirement text of every level check the approved plan brings in at
    *level_id* (spec W3, from ``standards/level_checks.json``). Whether the
    product has documents or a stated size is not in the plan, so a check that
    turns on one of those is listed with that condition named, for the Writer
    to judge; it is neither dropped nor stated as owed outright."""
    plan = parse_plan((root / PLAN_JSON_RELPATH).read_bytes())
    held = facts_of(plan, ProductIntake(has_documents=False, stated_size=None), pulled_blocks(root))
    return [text for _, text in requirement_lines(level_id, held, INTAKE_FACTS)]


def approved_plan_section(root: Path, review: PlanReview) -> str:
    """The approved WORK_PLAN.md as the Writer's step-7 input, with the sha the
    review approved. ``require_approved`` has already matched the file to it."""
    plan = (root / PLAN_RELPATH).read_text(encoding="utf-8").rstrip("\n")
    return "\n".join(
        [APPROVED_PLAN_HEADER, f"(docs/WORK_PLAN.md, sha256 {review.plan_in_force})", APPROVED_PLAN_RULE, "", plan]
    )


def open_points_section(review: PlanReview) -> list[str]:
    """One section with what the Architect still asks of the build, or none."""
    points = open_points(review)
    return ["\n".join([OPEN_POINTS_HEADER, OPEN_POINTS_RULE, "", *(f"- {p}" for p in points)])] if points else []


def sheet_rows(root: Path | str) -> list[tuple[str, str]]:
    """What the product is to meet, as ``(row id, text)``: the order's capabilities, the
    rules of each record, the parts of the user's documents, the lines of the level that this plan brings in, what the plan's
    review left open, and the blocks the plan uses. Every text is one the Writer already
    holds."""
    root = Path(root)
    order = load_order(root)
    rows = [("C", f"{cap.id}: {cap.description}") for cap in order.capabilities]
    rows += [("R", f"{RULE_ROW} {text}") for text in rule_texts(order)]
    rows += [("D", f"{PART_ROW} {part.id} ({part.kind}), for {part.capability_id}: {part.use}") for part in order.document_parts]
    rows += [("M", line) for line in level_check_lines(root, order.level)]
    rows += [("P", point) for point in open_points(load_review(root))]
    rows += [("B", f"the product is built on the block {block}: {how}") for block, how in used_blocks(root)]
    counts: dict[str, int] = {}
    numbered = []
    for kind, text in rows:
        counts[kind] = counts.get(kind, 0) + 1
        numbered.append((f"{kind}{counts[kind]}", " ".join(text.split())))
    return numbered


def used_blocks(root: Path | str) -> list[tuple[str, str]]:
    """The pulled blocks the plan uses and how, where the product has the loader to call them."""
    root = Path(root)
    if not (root / STAMPED_RELPATH / BLOCKS_NAME).is_file():
        return []
    pulled = load_collection(root).pulled
    plan = parse_plan((root / PLAN_JSON_RELPATH).read_bytes())
    return [(b.block_id, b.how) for b in plan.blocks
            if b.block_id in pulled and b.decision in (Decision.use_whole, Decision.use_part)]


def _imported(tree: ast.AST, modules: set[str]) -> set[str]:
    """The names a file has from any of *modules*, each known by its last part."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            whole = (node.module or "").rpartition(".")[2] in modules
            names |= {alias.asname or alias.name for alias in node.names if whole or alias.name in modules}
        elif isinstance(node, ast.Import):
            names |= {alias.asname or alias.name.partition(".")[0] for alias in node.names if alias.name.rpartition(".")[2] in modules}
    return names


def _handed_over(tree: ast.AST, names: set[str]) -> set[str]:
    """The texts a file hands to a call of one of *names*, as they stand or by a name it gave them."""
    given = {target.id: node.value.value for node in ast.walk(tree)
             if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
             for target in node.targets if isinstance(target, ast.Name)}
    texts = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = node.func
        while isinstance(called, ast.Attribute):
            called = called.value
        if isinstance(called, ast.Name) and called.id in names:
            for value in [*node.args, *(word.value for word in node.keywords)]:
                said = given.get(value.id) if isinstance(value, ast.Name) else getattr(value, "value", None)
                texts |= {said} if isinstance(said, str) else set()
    return texts


def uncalled_rows(root: Path | str) -> list[str]:
    """The sheet's rows of the blocks that no code of the product calls. A block is called
    where a Python file of the product that uses the loader names it, or where a file hands its
    name to a helper of the product that leads to the loader. A fact; why it is so is the Writer's to say."""
    root = Path(root)
    aside = {"vendor", STAMPED_RELPATH.as_posix(), "tests"}
    code = {rel: (root / rel).read_text(encoding="utf-8", errors="replace") for rel in product_tree(root, set(WORKSPACE_DIRS))
            if rel.suffix == ".py" and rel.parts[0] not in aside}
    calling = [text for text in code.values() if Path(BLOCKS_NAME).stem in text]
    trees = []
    for rel, text in code.items():
        try:
            trees.append((rel.parent.name if rel.stem == "__init__" else rel.stem, ast.parse(text)))
        except (SyntaxError, ValueError):
            continue  # a file that is not Python hands nothing over; the product's own tests say it is broken
    leading, handed = {Path(BLOCKS_NAME).stem}, set()
    while more := {name for name, tree in trees if name not in leading and _imported(tree, leading)}:
        leading |= more
    for _, tree in trees:
        handed |= _handed_over(tree, _imported(tree, leading))
    return [f"B{n}" for n, (block, _) in enumerate(used_blocks(root), 1)
            if block not in handed and not any(quote + block + quote in text for text in calling for quote in ("'", '"'))]


def sheet_section(root: Path | str) -> str:
    return "\n".join([SHEET_HEADER, SHEET_RULE, "", *(f"- {row}: {text}" for row, text in sheet_rows(root))])


def open_ledger(root: Path | str) -> FailLedger:
    root = Path(root)
    manifest, _scratch = plan_files((root / PLAN_JSON_RELPATH).read_bytes())
    if (root / LEDGER_RELPATH).is_file():
        return FailLedger.load(root, manifest)
    return FailLedger(manifest)


def execution_handoff(root: Path | str, *, facts: list[str]) -> str:
    """Step 7's execution handoff: the stage-4 Writer prompt builder's output
    (the single source — docs/BUILD_BRIEF.md and docs/BLOCKS_COLLECTED.json)
    under the build envelope of the shared rules block, which tells the coder
    this pass writes the code and carries no plan-pass instruction, followed by
    the approved WORK_PLAN.md block (hash-matched
    to ``approved_plan_sha256``), the review's open points, the sheet and one two-fails alert per closed work item.
    The facts of this pass come before all of it: in two real runs they stood last, and a Writer whose reader
    cuts a long file never got to them. Self-contained because the CodeWhale Writer is stateless. Only
    for an approved plan (``require_approved``)."""
    root = Path(root)
    review = require_approved(root)
    order = load_order(root)
    collection = load_collection(root)
    brief = (root / BRIEF_RELPATH).read_text(encoding="utf-8")
    blocks = (root / COLLECTION_RELPATH).read_text(encoding="utf-8")
    system, user = plan_messages(
        brief, blocks, order, collection, order.level, factory_files=writer_lines(root), rules=BUILD_RULES_BLOCK
    )
    sections = [system["content"], user["content"], approved_plan_section(root, review), *open_points_section(review), sheet_section(root)]
    alerts = [two_fails_alert(item["agent"], item["work_item_id"]) for item in open_ledger(root).takeovers()]
    if alerts:
        sections.append("\n".join(alerts))
    body = "\n\n".join(sections) + "\n"
    first = held = ""
    if facts:
        first = f"{FACTS_HEADER}\n" + "\n".join(f"- {fact}" for fact in facts) + "\n\n"
        held = f"{FACTS_HEADER}\n" + "\n".join("- \0" for _ in facts) + "\n\n"
    prompt = WriterPrompt(first + body)
    prompt.held = held + body
    prompt.after_facts = (len(first), len(held))
    return prompt


def close_build(
    root: Path | str,
    *,
    build_id: str,
    round: int,
    start: StartSpec | dict | None,
    environment: list[EnvironmentEntry | dict] | None = None,
    selftest_argv: list[str],
    timeout_s: float,
    papers_back: Callable[[], object] = lambda: None,
) -> BuildReceipt:
    """``papers_back`` writes the approved papers again as they were approved: the self-test is the
    product's own command and runs in its folder, where a formatter changes them as well."""
    root = Path(root)
    require_approved(root)
    ledger = open_ledger(root)
    # The product's requirements are installed for the Factory's own runs of it
    # (this self-test, then the Tester's start). A failed install is the red
    # result: the self-test is not run on a product that cannot be imported.
    installed = install_requirements(root, timeout_s)
    if installed is not None and installed.exit_code != 0:
        result = installed
    else:
        try:
            result = run_selftest(root, selftest_argv, timeout_s)
        finally:
            papers_back()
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

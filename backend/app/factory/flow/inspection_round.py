"""The inspection as part of step 8: what is inspected and how it is started, read from
the files of the build, and one inspector per model (``inspection.inspect``)."""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Sequence

from app.factory.flow import grader, inspection, qa_brief, quality_report
from app.factory.flow.architect_order import ArchitectOrder
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.build_receipt import BuildReceipt
from app.factory.flow.build_run import INTAKE_FACTS
from app.factory.flow.collector import pulled_blocks
from app.factory.flow.level_checks import ProductIntake, facts_of
from app.factory.flow.live_product import LiveProduct
from app.factory.flow.qa_receipts import (
    INSPECTION_FILE,
    INSPECTION_FILES,
    InspectionReceipt,
    TesterReceipt,
    load_inspection_receipt,
    proven_faults,
    write_inspection_receipt,
)
from app.factory.flow.qa_round import BOOT_FAILURE_BEHAVIOUR, Inspector
from app.factory.flow.work_plan import WorkPlan, parse_plan

log = logging.getLogger("cerebrumdev.factory.flow")

#: What a route of the plan tells somebody who is to use it.
ROUTE_KEYS = (
    "method", "path", "purpose", "request", "required", "fixed_set", "reply", "sample", "sent_as", "needs_first", "id_sources",
)
TEST_FOLDERS = frozenset({"tests", "test", "__tests__", "e2e"})
#: An inspection that could not be done is taken up once more.
ATTEMPTS = 2


def is_test(path: str) -> bool:
    """Whether a file is one of the product's own tests: what they say is no use of it."""
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return bool(TEST_FOLDERS & set(parts[:-1])) or name.startswith("test_") or ".test." in name or ".spec." in name


def left_targets(root: Path, qa: Path, tester: TesterReceipt) -> List[qa_brief.Target]:
    """The safety rules of the plan that no story showed, for the inspector to try on the running product."""
    return [
        qa_brief.Target(key=quality_report.plan_key(one["id"]), text=f"{one['line']} (no story showed it: {one['why']})")
        for one in quality_report.left_by_stories(root, qa, tester)
    ]


def subject(
    root: Path,
    qa: Path,
    order: ArchitectOrder,
    receipt: BuildReceipt,
    plan: WorkPlan,
    *,
    fingerprint: str,
    told: Sequence[str],
    left: Sequence[qa_brief.Target] = (),
) -> inspection.Subject:
    facts = facts_of(plan, ProductIntake(has_documents=False, stated_size=None), pulled_blocks(root)) | INTAKE_FACTS
    files = grader.collect_evidence(root, max_bytes=inspection.MOST_FILE_CHARS * 4)
    return inspection.Subject(
        build_id=receipt.build_id,
        fingerprint=fingerprint,
        order=order,
        level_id=order.level,
        targets=[*inspection.coverage(order, order.level, facts), *left],
        files={name: text for name, text in files.items() if not is_test(name)},
        routes=[route.model_dump(mode="json", include=set(ROUTE_KEYS), exclude_defaults=True) for route in plan.routes],
        settings=[{"name": name, "value": value} for name, value in qa_brief.load_start_settings(qa).items()],
        told=told,
    )


def open_product(root: Path, receipt: BuildReceipt, plan: WorkPlan, settings: Mapping[str, str]) -> LiveProduct:
    """The built product, ready to be started as the Writer said it starts."""
    assert receipt.start is not None  # a build that is BUILT names its start
    sign_in = plan.readiness.get("sign_in_route")
    path = next((route.path for route in plan.routes if route.key() == sign_in), "")
    return LiveProduct(
        root,
        receipt.start,
        settings=settings,
        data_dir_setting=plan.data_dir_setting,
        app_entry=plan.app_entry,
        sign_in_path=path,
        credential=plan.credential,
    )


def _told(tester: TesterReceipt, before: Path) -> List[str]:
    """What the first inspector is told: what the tests saw, and what the round before
    this one proved, with its steps. The list is tried whole again all the same."""
    seen = [f"A test saw: {said}" for result in (*tester.results, *tester.notes) for said in result.unmet]
    if (before / INSPECTION_FILE).is_file():
        seen += [
            "The build before this one had this fault; the Writer has worked on it since. " + inspection.fault_line(item)
            for item in proven_faults(load_inspection_receipt(before))
        ]
    return list(dict.fromkeys(seen))


def _inspect(
    tester: TesterReceipt,
    booted: bool,
    *,
    root: Path,
    qa: Path,
    order: ArchitectOrder,
    receipt: BuildReceipt,
    fingerprint: str,
    llm: Any,
    name: str,
    before: Path,
) -> InspectionReceipt:
    if not booted:
        said = InspectionReceipt(
            build_id=receipt.build_id, fingerprint=fingerprint, status="NOT_RUN", items=[], not_tried=[BOOT_FAILURE_BEHAVIOUR],
        )
        write_inspection_receipt(qa, said, name)
        return said
    plan = parse_plan((root / PLAN_JSON_RELPATH).read_bytes())
    # The second inspector is told nothing: he is to look for himself.
    told = _told(tester, before) if name == INSPECTION_FILE else []
    what = subject(root, qa, order, receipt, plan, fingerprint=fingerprint, told=told, left=left_targets(root, qa, tester))
    opener = partial(open_product, root, receipt, plan, qa_brief.load_start_settings(qa))
    settled: Dict[str, Any] = {}
    for attempt in range(1, ATTEMPTS + 1):
        done = inspection.inspect(what, opener, root, qa, llm, receipt_name=name, attempt=attempt, **settled)
        log.info(
            "inspection %s, attempt %s: %s, %s items, %s answers, %s minutes, used %s",
            name, attempt, done.receipt.status, len(done.receipt.items), done.turns, done.minutes, getattr(llm, "used", None),
        )
        if done.receipt.status != "NOT_RUN":
            break
        settled = {"held_before": done.receipt.items}
    return done.receipt


def inspectors(
    root: Path, qa: Path, order: ArchitectOrder, receipt: BuildReceipt, *, fingerprint: str, llms: Sequence[Any], before: Path
) -> List[Inspector]:
    """One inspector per model, in turn; ``before`` is where the round before this one is kept."""
    return [
        partial(_inspect, root=root, qa=qa, order=order, receipt=receipt, fingerprint=fingerprint, llm=llm, name=name, before=before)
        for llm, name in zip(llms, INSPECTION_FILES)
    ]

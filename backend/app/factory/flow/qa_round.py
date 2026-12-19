"""Step 8 as one round: the Grader, then the Tester, then the round's outcome.

The rule (owner, 12 Dec): the build PASSES when every probe ran and met its
expectation and every grading item was judged met with nothing from a higher
level. Otherwise the Writer gets only the failed behaviour, never the tests,
the build goes back to step 7, and step 8 runs again on the SAME lists. At
most ``max_rounds`` rounds; a failing last round HOLDS the build, with the
specific reasons for the user.

The two seats are independent: the Grader judges the grading list from the
product's files, then the Tester runs the probe list against the rebooted
product. Round 1 is the first round for both; a RETRY returns to step 7 and the
next round runs both again. A round PASS requires both to PASS in the same
round.

The lists are passed in; this module loads nothing and the caller owns them.

The Blind Rule on the feedback: a failed item is told to the Writer as the
texts of what it COVERS in the user's own order and level (a requirement, an
unassigned line, a not-at-this-level item), which the Writer already holds.
No probe, expectation, criterion or evidence of the lists is ever sent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Mapping, Optional, Sequence, Union

from app.factory.flow import grader as grader_mod
from app.factory.flow import tester as tester_mod
from app.factory.flow.architect_order import ArchitectOrder
from app.factory.flow.product_host import HostBoot
from app.factory.flow.qa_brief import GradingItem, TestingItem, cover_key, coverage_targets
from app.factory.flow.qa_receipts import GraderReceipt, TesterReceipt, load_boot_receipt
from app.factory.flow.tester import BuiltProduct

BOOT_FAILURE_BEHAVIOUR = "the product does not start with its declared start command"


class MaxRoundsInvalid(ValueError):
    """``max_rounds`` is not a positive whole number."""


class CoverNotATarget(ValueError):
    """A list item covers a key that is not among the order's and the level's targets,
    so there is no text of the user's own to tell the Writer."""


@dataclass(frozen=True)
class RoundOutcome:
    """``feedback`` is for the Writer: failed behaviour only. ``reasons`` is for
    the user on HOLD: the specific failures, tests included."""

    status: Literal["PASS", "RETRY", "HOLD"]
    round: int
    tester: TesterReceipt
    grader: GraderReceipt
    feedback: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)


def _covered_texts(item: Union[TestingItem, GradingItem], targets: Mapping[str, str]) -> List[str]:
    """What ``item`` covers, as the order's and the level's own texts; never list text."""
    keys = [cover_key(cover) for cover in item.covers]
    unknown = [key for key in keys if key not in targets]
    if unknown:
        raise CoverNotATarget(f"item {item.id!r} covers {unknown} that are not targets of this order and level")
    return [targets[key] for key in keys]


def _failed_behaviour(
    tester: TesterReceipt,
    grader: GraderReceipt,
    testing_items: Sequence[TestingItem],
    grading_items: Sequence[GradingItem],
    booted: bool,
    targets: Mapping[str, str],
) -> List[str]:
    by_test = {item.id: item for item in testing_items}
    by_grade = {item.id: item for item in grading_items}
    lines: List[str] = []
    if not booted:
        lines.append(BOOT_FAILURE_BEHAVIOUR)
    else:
        for result in tester.results:
            if not result.ran or result.unmet:
                lines += _covered_texts(by_test[result.item_id], targets)
    for verdict in grader.verdicts:
        if verdict.verdict != "met":
            lines += _covered_texts(by_grade[verdict.item_id], targets)
    lines += list(grader.level_breaches)
    return list(dict.fromkeys(lines))


def hold_reasons(tester: TesterReceipt, grader: GraderReceipt) -> List[str]:
    """The specific failures a HOLD gives the user, from the round's two
    receipts: each seat's reason, every unmet probe expectation, every item
    the Grader judged not met (with its why) and every level breach; in that
    order, each once, empty ones dropped. ``run_qa_round`` and the status
    page both read a HOLD's reasons through this one rule."""
    reasons = [tester.reason, grader.reason]
    reasons += [u for r in tester.results for u in r.unmet]
    reasons += [f"{v.item_id}: {v.why}" for v in grader.verdicts if v.verdict != "met"]
    reasons += grader.level_breaches
    return [r for r in dict.fromkeys(reasons) if r]


def run_qa_round(
    build: BuiltProduct,
    round_: int,
    product_root: Path,
    qa_root: Path,
    testing_items: Sequence[TestingItem],
    grading_items: Sequence[GradingItem],
    files: Mapping[str, str],
    *,
    order: ArchitectOrder,
    fingerprint: str,
    level_id: str,
    llm: grader_mod.LlmCall,
    reply_returns: int,
    max_rounds: int,
    boot_timeout_s: float,
    http_timeout_s: float,
    host_boot: Optional[HostBoot] = None,
    settings: Optional[Mapping[str, str]] = None,
) -> RoundOutcome:
    """Run the Grader, then the Tester, on the built product and decide the round."""
    if not (isinstance(max_rounds, int) and not isinstance(max_rounds, bool) and max_rounds >= 1):
        raise MaxRoundsInvalid(f"max_rounds must be a whole number of 1 or more, not {max_rounds!r}")
    targets: Dict[str, str] = {t.key: t.text for t in coverage_targets(order, level_id)}
    grader = grader_mod.run_grading(
        build,
        round_,
        qa_root,
        grading_items,
        files,
        fingerprint=fingerprint,
        level_id=level_id,
        llm=llm,
        reply_returns=reply_returns,
    )
    tester = tester_mod.run_testing_list(
        build,
        round_,
        product_root,
        qa_root,
        testing_items,
        fingerprint=fingerprint,
        boot_timeout_s=boot_timeout_s,
        http_timeout_s=http_timeout_s,
        host_boot=host_boot,
        settings=settings,
    )
    return decide_round(
        round_,
        tester,
        grader,
        testing_items,
        grading_items,
        booted=load_boot_receipt(qa_root).booted,
        targets=targets,
        max_rounds=max_rounds,
    )


def decide_round(
    round_: int,
    tester: TesterReceipt,
    grader: GraderReceipt,
    testing_items: Sequence[TestingItem],
    grading_items: Sequence[GradingItem],
    *,
    booted: bool,
    targets: Mapping[str, str],
    max_rounds: int,
) -> RoundOutcome:
    """The round's outcome from its two receipts, decided by the code alone:
    PASS when both passed, HOLD once ``max_rounds`` rounds ran, RETRY with the
    failed behaviour otherwise. The same receipts always give the same outcome,
    so a round kept on disk can be decided again after a restart."""
    if tester.status == "PASS" and grader.status == "PASS":
        return RoundOutcome("PASS", round_, tester, grader)
    feedback = _failed_behaviour(
        tester, grader, testing_items, grading_items, booted, targets
    )
    if round_ >= max_rounds:
        return RoundOutcome("HOLD", round_, tester, grader, feedback, hold_reasons(tester, grader))
    return RoundOutcome("RETRY", round_, tester, grader, feedback)

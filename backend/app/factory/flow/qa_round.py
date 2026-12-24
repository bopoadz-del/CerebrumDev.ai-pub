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
After those texts comes what was found wrong in the product: what a failed
generated test saw, and what the Grader found (the ``why`` of its verdict). The
order's text says what was asked, not what is wrong, and a Writer told only
what was asked has nothing to fix. A finding of the Grader that carries a text
of the sealed lists is left out, so the lists still never reach the Writer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Mapping, Optional, Sequence

from app.factory.flow import grader as grader_mod
from app.factory.flow import qa_tester
from app.factory.flow.architect_order import ArchitectOrder
from app.factory.flow.qa_brief import Cover, GradingItem, cover_key, coverage_targets
from app.factory.flow.qa_receipts import GraderReceipt, TesterReceipt, load_boot_receipt
from app.factory.flow.qa_ground import BuiltProduct

#: A story that did not hold goes with a build that is sent back for something
#: else; it never sends one back.
NOTE_LEAD = "Also seen, and no reason the build came back (change it only where it goes against the plan): "
BOOT_FAILURE_BEHAVIOUR = "the product does not start with its declared start command"
#: What stands before a finding of the Grader in the Writer's feedback.
FOUND_LEAD = "Found in the product: "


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
    #: The tests themselves could not run: nothing was found out about the product.
    unjudged: bool = False


def _texts_for_covers(covers: Sequence, targets: Mapping[str, str], who: str) -> List[str]:
    """The order's and the level's own texts for a list of covers (``Cover`` or
    the manifest's cover dicts); never list text."""
    keys = [cover_key(c if isinstance(c, Cover) else Cover(**c)) for c in covers]
    unknown = [key for key in keys if key not in targets]
    if unknown:
        raise CoverNotATarget(f"{who} covers {unknown} that are not targets of this order and level")
    return [targets[key] for key in keys]


def _test_func(node_id: str) -> str:
    """The test function name from a pytest node id (``file::func[param]`` -> ``func``)."""
    return node_id.rsplit("::", 1)[-1].split("[")[0]


def _failed_behaviour(
    tester: TesterReceipt,
    grader: GraderReceipt,
    testing_manifest: Sequence[dict],
    grading_items: Sequence[GradingItem],
    booted: bool,
    targets: Mapping[str, str],
    withheld: Sequence[str] = (),
) -> List[str]:
    by_grade = {item.id: item for item in grading_items}
    # The lists' own texts: every grading item's criterion and evidence, and
    # what the caller names beside them (``withheld``: the sealed start values
    # the Writer does not hold).
    sealed = [text for item in grading_items for text in (item.criterion, item.evidence)] + list(withheld)
    covers_of_test = {entry["id"]: entry.get("covers", []) for entry in testing_manifest}
    lines: List[str] = []
    if not booted:
        lines.append(BOOT_FAILURE_BEHAVIOUR)
    else:
        for result in tester.results:
            if not result.ran or result.unmet:
                func = _test_func(result.item_id)
                lines += _texts_for_covers(covers_of_test.get(func, []), targets, f"generated test {func!r}")
                # What the generated test saw, in its own words: the route (the
                # Writer's own plan names it) and what it answered. A route no
                # capability maps (a health route, the sign-in) has no order
                # text, so without this its failure would reach the Writer as
                # nothing at all.
                lines += list(result.unmet)
        lines += [NOTE_LEAD + said for note in tester.notes for said in note.unmet]
    for verdict in grader.verdicts:
        if verdict.verdict != "met":
            lines += _texts_for_covers(by_grade[verdict.item_id].covers, targets, f"grading item {verdict.item_id!r}")
            # What the Grader found, in its own words, on one line. Seat run
            # (pilot): three items came back as their requirement lines alone
            # and all three were still not met after the Writer's second pass.
            found = " ".join(verdict.why.split())
            if found and not any(text and text in found for text in sealed):
                lines.append(FOUND_LEAD + found)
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
    testing_module: str,
    testing_manifest: Sequence[dict],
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
    settings: Optional[Mapping[str, str]] = None,
    withheld: Sequence[str] = (),
) -> RoundOutcome:
    """Run the Grader, then the code-generated Tester in-process, on the built
    product and decide the round. ``testing_module`` is the sealed pytest module
    and ``testing_manifest`` its coverage. A module that cannot be collected
    (``could_not_run``) is a QA fault: the round HOLDs with the reason and sends
    the Writer no feedback, never charging the product."""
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
    tested = qa_tester.run_generated_round(
        build,
        round_,
        product_root,
        qa_root,
        testing_module,
        [entry["id"] for entry in testing_manifest],
        fingerprint=fingerprint,
        tests_timeout_s=boot_timeout_s,
        settings=settings,
    )
    if tested.could_not_run:
        return RoundOutcome("HOLD", round_, tested.receipt, grader, [], hold_reasons(tested.receipt, grader), unjudged=True)
    return decide_round(
        round_,
        tested.receipt,
        grader,
        testing_manifest,
        grading_items,
        booted=load_boot_receipt(qa_root).booted,
        targets=targets,
        max_rounds=max_rounds,
        withheld=withheld,
    )


def decide_round(
    round_: int,
    tester: TesterReceipt,
    grader: GraderReceipt,
    testing_manifest: Sequence[dict],
    grading_items: Sequence[GradingItem],
    *,
    booted: bool,
    targets: Mapping[str, str],
    max_rounds: int,
    withheld: Sequence[str] = (),
) -> RoundOutcome:
    """The round's outcome from its two receipts, decided by the code alone. A
    story that did not hold is a note in the Tester's receipt and decides nothing:
    PASS when both passed, HOLD once ``max_rounds`` rounds ran, RETRY with the
    failed behaviour otherwise. The same receipts always give the same outcome,
    so a round kept on disk can be decided again after a restart."""
    if tester.status == "PASS" and grader.status == "PASS":
        return RoundOutcome("PASS", round_, tester, grader)
    feedback = _failed_behaviour(
        tester, grader, testing_manifest, grading_items, booted, targets, withheld
    )
    if round_ >= max_rounds:
        return RoundOutcome("HOLD", round_, tester, grader, feedback, hold_reasons(tester, grader))
    return RoundOutcome("RETRY", round_, tester, grader, feedback)

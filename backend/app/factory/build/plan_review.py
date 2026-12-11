"""Step 5, the Architect's review of the Writer's plan: contract 4, ``plan_review.v1``.

The review is the Architect LLM's judgment. This module never judges a plan:
it reads the LLM's reply into a typed record, checks that the reply is whole
and agrees with itself, and enforces the order of the gate (ruling 6.2):

* ``approved`` -- the Writer receives APPROVED and only then may write code.
* ``revise``   -- the Architect's feedback goes to the Writer, verbatim, under
  a header; the Writer revises the plan ONCE.
* ``hold``     -- the build holds (``PLAN_BLOCKED``); the chat tells the user
  the Architect's reason and suggests a restart.

A plan still not approved after its one revision is ``PLAN_BLOCKED`` too
(3a.2): there is no guaranteed pass and no third round.

A plan the reader (``work_plan``) refuses is not whole and never reaches the
Architect (ruling 6.32 Q32). It goes back to the Writer ONCE with the
reader's exact fault text; that repair of form is counted apart from the
Architect's one revision of content, so neither spends the other. A plan still
not whole after its repair is ``PLAN_BLOCKED``. With no review at all
the gate fails closed; nothing here ever approves on the LLM's behalf.

Each of the three checks (level adherence, block usage, solves what the user
asked in the user's own words) is ``{"ok": bool, "note": str}``: the LLM's
verdict on that check and its reason. An ``approved`` reply with a check the
LLM itself marked not ok contradicts itself and is refused, as is a
``revise`` or ``hold`` with no feedback, because the Writer or the user would
be handed nothing to act on.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Sequence

SCHEMA = "plan_review.v1"

VERDICT_APPROVED = "approved"
VERDICT_REVISE = "revise"
VERDICT_HOLD = "hold"
VERDICTS = (VERDICT_APPROVED, VERDICT_REVISE, VERDICT_HOLD)

#: The three checks of step 5, in the order of the locked spec.
CHECKS = ("level_adherence", "block_usage", "solves_request")

#: Ruling 6.2: the Writer revises the plan once; the second review is final.
MAX_REVISIONS = 1

#: Ruling 6.32 Q32: a plan that is not whole goes back to the Writer once.
MAX_FORM_REPAIRS = 1

#: What the gate tells the runner after a review round.
OUTCOME_APPROVED = "APPROVED"
OUTCOME_REPAIR_FORM = "REPAIR_FORM"
OUTCOME_REVISE = "REVISE"
OUTCOME_PLAN_BLOCKED = "PLAN_BLOCKED"

#: The header under which the Architect's feedback reaches the Writer verbatim.
FEEDBACK_HEADER = "ARCHITECT'S REVIEW OF YOUR WORK PLAN (revise the plan; no code yet):"

#: The header under which the reader's fault reaches the Writer verbatim.
FORM_FAULT_HEADER = "YOUR WORK PLAN CANNOT BE REVIEWED YET (fix its form; no code yet):"


class PlanReviewError(ValueError):
    """A review reply that cannot be acted on, or a review sequence out of order."""


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    note: str

    def to_json(self) -> Dict[str, Any]:
        return {"ok": self.ok, "note": self.note}


@dataclass(frozen=True)
class PlanReview:
    verdict: str
    level_adherence: CheckResult
    block_usage: CheckResult
    solves_request: CheckResult
    feedback: str

    def checks(self) -> Dict[str, CheckResult]:
        return {name: getattr(self, name) for name in CHECKS}

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"schema": SCHEMA, "verdict": self.verdict}
        for name, result in self.checks().items():
            out[name] = result.to_json()
        out["feedback"] = self.feedback
        return out


def _text(raw: Any, where: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise PlanReviewError(f"{where}: expected non-empty text, got {raw!r}")
    return raw.strip()


def _check(raw: Any, name: str) -> CheckResult:
    if not isinstance(raw, Mapping):
        raise PlanReviewError(f"{name}: expected {{'ok': bool, 'note': text}}, got {raw!r}")
    ok = raw.get("ok")
    if not isinstance(ok, bool):
        raise PlanReviewError(f"{name}.ok: expected true or false, got {ok!r}")
    return CheckResult(ok=ok, note=_text(raw.get("note"), f"{name}.note"))


def parse_review(raw: Any) -> PlanReview:
    """Read one review reply of the Architect LLM; refuse it with the reason if it is not whole."""
    if not isinstance(raw, Mapping):
        raise PlanReviewError(f"a plan review is an object, got {type(raw).__name__}")
    schema = raw.get("schema", SCHEMA)
    if schema != SCHEMA:
        raise PlanReviewError(f"schema: expected {SCHEMA!r}, got {schema!r}")
    verdict = raw.get("verdict")
    if verdict not in VERDICTS:
        raise PlanReviewError(f"verdict: expected one of {', '.join(VERDICTS)}, got {verdict!r}")
    checks = {name: _check(raw.get(name), name) for name in CHECKS}
    feedback_raw = raw.get("feedback", "")
    if not isinstance(feedback_raw, str):
        raise PlanReviewError(f"feedback: expected text, got {feedback_raw!r}")
    feedback = feedback_raw.strip()
    if verdict != VERDICT_APPROVED and not feedback:
        raise PlanReviewError(f"verdict {verdict!r} carries no feedback: nothing to hand on")
    failed = [name for name, result in checks.items() if not result.ok]
    if verdict == VERDICT_APPROVED and failed:
        raise PlanReviewError(
            f"verdict 'approved' contradicts the review's own checks: not ok on {', '.join(failed)}"
        )
    return PlanReview(verdict=verdict, feedback=feedback, **checks)


def decide(reviews: Sequence[PlanReview]) -> str:
    """The gate after the latest review round: APPROVED, REVISE or PLAN_BLOCKED.

    ``reviews`` is every round of this build, oldest first. Only the last may
    be anything but ``revise``: a round after an approval or a hold is out of
    order. No review at all is refused (fail closed, never auto-approve).
    """
    if not reviews:
        raise PlanReviewError("no plan review recorded: the gate does not open without one")
    for earlier in reviews[:-1]:
        if earlier.verdict != VERDICT_REVISE:
            raise PlanReviewError(
                f"a review round follows a {earlier.verdict!r} verdict: the gate had already closed"
            )
    last = reviews[-1]
    if last.verdict == VERDICT_APPROVED:
        return OUTCOME_APPROVED
    if last.verdict == VERDICT_HOLD:
        return OUTCOME_PLAN_BLOCKED
    revisions_used = len(reviews) - 1
    if revisions_used < MAX_REVISIONS:
        return OUTCOME_REVISE
    return OUTCOME_PLAN_BLOCKED


def decide_form(form_faults: Sequence[str]) -> str:
    """The gate after the reader refused a plan: REPAIR_FORM, then PLAN_BLOCKED.

    ``form_faults`` is the reader's fault text for every refused plan of this
    build, oldest first. The first refusal sends the plan back for its one
    repair; a refusal after that is ``PLAN_BLOCKED``. Reviews are not counted
    here: the Architect's revision is ``decide``'s and stays unspent.
    """
    if not form_faults:
        raise PlanReviewError("no reader fault recorded: a whole plan goes to the Architect's review")
    for fault in form_faults:
        _text(fault, "reader fault")
    repairs_used = len(form_faults) - 1
    if repairs_used < MAX_FORM_REPAIRS:
        return OUTCOME_REPAIR_FORM
    return OUTCOME_PLAN_BLOCKED


def form_fault_for_writer(fault: str) -> str:
    """The reader's exact fault text, under its header, for the Writer's one repair."""
    checked = _text(fault, "reader fault")
    return FORM_FAULT_HEADER + "\n" + checked


def feedback_for_writer(review: PlanReview) -> str:
    """The Architect's feedback, verbatim, under its header, for the Writer's revision."""
    if review.verdict != VERDICT_REVISE:
        raise PlanReviewError(f"only a 'revise' verdict goes back to the Writer, not {review.verdict!r}")
    return f"{FEEDBACK_HEADER}\n{review.feedback}"


def plan_hash(plan_text: str) -> str:
    """Content hash of a WORK_PLAN.md, recorded when the plan is approved and frozen (3a.1)."""
    if not isinstance(plan_text, str) or not plan_text.strip():
        raise PlanReviewError("an empty work plan has no hash to freeze")
    return "sha256:" + hashlib.sha256(plan_text.encode("utf-8")).hexdigest()

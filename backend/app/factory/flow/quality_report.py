"""What was tried of a product, what came of it, what was not tried, and how long the tests took.

Written by code after each round of step 8 from the receipts and the plan, for the user: into
``QUALITY_REPORT.json`` beside them and onto the build's page. It judges nothing and holds
nothing. An answer or a rule of the plan counts as tried only where a story that tries it came
to its end; one whose story did not hold through no fault of the product was not tried.

Which rules guard people, money or somebody else's data the Architect says when he writes the
stories (``QaReply.safety``); those that nobody tried come first.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.factory.flow import fault_sorting, own_files, page_findings, plan_review, qa_brief, qa_gen, qa_receipts, qa_story, red_sorting, work_plan
from app.factory.flow.architect_order import load_order

logger = logging.getLogger("cerebrumdev.factory.flow")

NAME = "QUALITY_REPORT.json"
NOT_SHOWN = {
    "plan": "the plan speaks against itself there",
    "story": "the story that tries it expected what is written nowhere",
    "factory": "the way it was tried did not work",
    "product": "the product is wrong there, and the plan and the level are silent on it",
}
NOT_JUDGED = "the story that tries it did not hold, and nobody judged why"
NOT_RUN = "the story that tries it could not be run"
IN_TURN = "the calls sent at the same moment were taken one after another, and all held; two inside the product together were not tried"
NO_STORY = "no story tries it"
ON_A_PAGE = "a story calls routes and presses nothing on a page"
SENT_AT_ONCE = "sent_at_once"
NOT_TOGETHER = "the calls were not taken, never met in the product or did not end in time, or one that was taken was not found"
NOBODY_JUDGED = "nobody judged whose fault it is"


def _tests(receipt: qa_receipts.TesterReceipt, ids: Sequence[str]) -> Dict[str, str]:
    """Each generated test and what came of it: held, failed or not_run."""
    told = {r.item_id.rsplit("::", 1)[-1]: r for r in (*receipt.results, *receipt.notes)}
    came = {name: "held" if name not in told or not told[name].unmet else "failed" if told[name].ran else "not_run" for name in ids}
    return {**came, **{name: "not_run" for name in receipt.not_shown}}


def _in_turn(receipt: qa_receipts.TesterReceipt) -> set:
    """The stories that held in all they expected while their calls sent at once were taken one after another."""
    return {one.item_id.rsplit("::", 1)[-1] for one in receipt.notes
            if not one.ran and one.unmet and all(said.startswith(qa_story.IN_TURN) for said in one.unmet)}


def _count(results: Sequence[str]) -> Dict[str, int]:
    return {what: sum(one == what for one in results) for what in ("held", "failed", "not_run")}


def _why_not(story: qa_story.Story, came: Mapping[str, str], judged: Mapping[str, qa_receipts.JudgedFault]) -> str:
    name = qa_story.test_name(story.id)
    if came[name] == IN_TURN:
        return IN_TURN
    if came[name] == "not_run":
        return NOT_RUN
    return NOT_SHOWN[judged[name].whose] if name in judged else NOT_JUDGED


def untried(plan: work_plan.WorkPlan, brief: qa_brief.QaBrief, came: Mapping[str, str], receipt: qa_receipts.TesterReceipt,
            pages: Optional[Mapping[str, Any]] = None,
            inspections: Sequence[qa_receipts.InspectionReceipt] = ()) -> List[Dict[str, Any]]:
    """Each answer and each door of a rule that nothing has shown, the safety rules first. What was
    taken at the same moment must be kept (owner, 30 Dec): where that was not shown it stands among them.
    What an inspector held on the running product is shown."""
    judged = {one.name: one for one in receipt.judged if one.kind == "story"}
    failed = {name for name, one in judged.items() if one.holds()}  # it was tried, and the product is wrong
    shown = [s for s in brief.stories if came[qa_story.test_name(s.id)] == "held" or qa_story.test_name(s.id) in failed]
    # A story that held while its calls sent at once were taken in turn has shown all it tries but the same moment.
    in_turn = {qa_story.test_name(s.id) for s in brief.stories} & _in_turn(receipt)
    came = {name: IN_TURN if name in in_turn else one for name, one in came.items()}
    together = set(work_plan.same_moment_answers(plan))
    turned = [s.model_copy(update={"tries": [key for key in s.tries if key not in together]}) for s in brief.stories if qa_story.test_name(s.id) in in_turn]
    shown += turned
    others = [s for s in brief.stories if s not in shown and qa_story.test_name(s.id) not in in_turn] + [
        s.model_copy(update={"tries": [key for key in s.tries if key in together]}) for s in brief.stories if qa_story.test_name(s.id) in in_turn]
    safety, said = set(brief.safety or []), {entry.answer: " ".join(entry.why.split()) for entry in brief.not_tried}
    # Why no story could try it, in his one word: what he said does not apply guards nobody here, and is told as his.
    kinds = {entry.answer: entry.kind or "" for entry in brief.not_tried}
    left: List[Dict[str, Any]] = []
    tried = {key for story in shown for key in story.tries}
    for key, line in work_plan.second_time_answers(plan).items():
        if key not in tried:
            whys = [_why_not(story, came, judged) for story in others if key in story.tries]
            kind = kinds.get(key, "")
            left.append({"id": key, "line": line, "why": whys[0] if whys else said.get(key, NO_STORY), "kind": kind,
                         "safety": key in safety and kind != NOT_APPLYING, "guards": key in safety})
    for key, (record, door) in work_plan.rule_doors(plan).items():
        for route in dict.fromkeys(door.routes):
            if not any(qa_story.tries_rule(story, key, route) for story in shown):
                whys = [_why_not(story, came, judged) for story in others if qa_story.tries_rule(story, key, route)]
                kind = kinds.get(f"{key} {route}", kinds.get(key, ""))
                left.append({"id": f"{key} {route}", "line": f"{record}. {' '.join(door.rule.split())} Tried on {route}",
                             "why": whys[0] if whys else said.get(f"{key} {route}", said.get(key, NO_STORY)), "kind": kind,
                             "safety": key in safety and kind != NOT_APPLYING, "guards": key in safety})
        left += [{"id": f"{key} {action}", "line": f"{record}. {' '.join(door.rule.split())} Tried on the page by {action}", "why": ON_A_PAGE,
                  "kind": "", "safety": False, "guards": key in safety} for action in dict.fromkeys(door.page_actions)]
    for one in receipt.judged:
        if one.whose == "product" and not one.holds():
            left.append({"id": one.key, "line": one.said, "why": NOT_SHOWN["product"], "kind": "", "safety": False, "guards": False})
    known = {one.key for one in receipt.judged}
    left += [{"id": one.key, "line": one.said, "why": NOBODY_JUDGED, "kind": "", "safety": False, "guards": False}
             for one in fault_sorting.seen(receipt, pages) if one.key not in known]
    left += [{"id": f"fixed {one['id']}", "line": one["what"], "why": one["why"], "kind": one.get("kind", ""),
              "safety": one.get("kind") != NOT_APPLYING, "guards": True} for one in qa_gen.fixed_untried(brief.fixed, plan)]
    apart = [name.removeprefix(qa_story.TWICE_LEAD) for name, one in came.items() if name.startswith(qa_story.TWICE_LEAD) and one != "held"]
    if apart:
        left.append({"id": SENT_AT_ONCE, "line": f"Sent several times at the same moment, all that was taken is kept: {', '.join(apart)}",
                     "why": NOT_TOGETHER, "kind": "", "safety": True, "guards": True})
    held = {i.key for told in inspections for i in told.items if i.status == "held"}
    left = [one for one in left if plan_key(one["id"]) not in held]
    return sorted(left, key=lambda one: not one["safety"])


#: Why a story left a rule unshown where somebody using the product can still show it.
#: What the Architect said of an answer that does not apply to this product (``qa_brief.NotTried.kind``).
NOT_APPLYING = "does_not_apply"
#: What no story can try for a want of route or room: it is tried on the running product instead.
BY_THE_RUNNING_PRODUCT = ("no_route", "no_room")
BY_USE = frozenset({NOT_SHOWN["story"], NOT_SHOWN["factory"], NOT_JUDGED, NOT_RUN, NO_STORY, NOT_TOGETHER, IN_TURN})


def plan_key(entry_id: str) -> str:
    """The key on the inspector's list of what the stories left of the plan (``untried``'s id)."""
    return qa_receipts.PLAN_KEY + entry_id.replace(":", "_")


def left_by_stories(root: Path | str, qa_root: Path | str, receipt: qa_receipts.TesterReceipt) -> List[Dict[str, Any]]:
    """The safety rules the stories left for a reason of their own, or that the Architect said no story
    can try for want of a route or of room: tried next on the running product. What he said does not
    apply, or where the plan speaks against itself, and what is no safety rule, are not among them."""
    root, qa = Path(root), Path(qa_root)
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    brief, manifest = qa_brief.load_qa_brief(qa), qa_brief.load_testing_manifest(qa)
    came = _tests(receipt, [entry["id"] for entry in manifest])
    return [one for one in untried(plan, brief, came, receipt, page_findings.load(qa))
            if one["safety"] and (one["why"] in BY_USE or one.get("kind") in BY_THE_RUNNING_PRODUCT)]


def _capabilities(plan: work_plan.WorkPlan, order: Any, manifest: Sequence[Mapping[str, Any]], came: Mapping[str, str],
                  grading: Sequence[qa_brief.GradingItem], grader: qa_receipts.GraderReceipt) -> List[Dict[str, Any]]:
    met = {verdict.item_id: verdict.verdict == "met" for verdict in grader.verdicts}
    told = []
    for cap in order.capabilities:
        tests = [entry["id"] for entry in manifest if any(cover.get("capability_id") == cap.id for cover in entry["covers"])]
        read = [met[item.id] for item in grading if item.id in met and any(cover.capability_id == cap.id for cover in item.covers)]
        told.append({
            "id": cap.id, "what": cap.description,
            "routes": _count([came[name] for name in tests if not qa_story.is_story_test(name)]),
            "stories": _count([came[name] for name in tests if qa_story.is_story_test(name)]),
            "read_in_the_code": {"met": sum(read), "not_met": len(read) - sum(read)},
        })
    return told


def made(root: Path | str, qa_root: Path | str, round_: int, models: Mapping[str, str],
         inspections: Sequence[qa_receipts.InspectionReceipt] = ()) -> Dict[str, Any]:
    root, qa = Path(root), Path(qa_root)
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    order, brief, manifest = load_order(root), qa_brief.load_qa_brief(qa), qa_brief.load_testing_manifest(qa)
    receipt, grader = qa_receipts.load_receipts(qa)
    came = _tests(receipt, [entry["id"] for entry in manifest])
    pages = page_findings.load(qa)
    twice = [name for name in came if name.startswith(qa_story.TWICE_LEAD)]
    stories = [qa_story.test_name(story.id) for story in brief.stories]
    left = untried(plan, brief, came, receipt, pages, inspections)
    shown = {one["id"] for one in untried(plan, brief, came, receipt, pages)} - {one["id"] for one in left}
    return {
        "build_id": brief.build_id, "round": round_, "level": brief.level,
        "seconds": receipt.seconds, "limit_s": receipt.limit_s,
        "routes": _count([one for name, one in came.items() if name not in twice and name not in stories]),
        "stories": _count([came[name] for name in stories]),
        "sent_at_once": _count([came[name] for name in twice]),
        "capabilities": _capabilities(plan, order, manifest, came, brief.grading, grader),
        "routes_judged": [
            {"call": red.call, "status": red.status, "whose": one.whose, "why": one.why}
            for n in range(1, round_ + 1) for sorted_ in [red_sorting.load(qa, brief.build_id, n)] if sorted_ is not None
            for number, red in enumerate(sorted_.reds, 1) for one in sorted_.judged if one.number == number
        ],
        "faults": [one.model_dump(exclude={"key"}) for one in receipt.judged],
        "pages": None if pages is None else {"found": pages["counts"], "tried": pages["tried"], "not_tried": len(pages["not_tried"])},
        "untried": left,
        "shown_on_the_running_product": sorted(shown),
        "rules": len(work_plan.second_time_answers(plan)) + len(work_plan.rule_doors(plan)),
        "safety_named": brief.safety is not None and set(brief.safety) <= {*work_plan.second_time_answers(plan), *work_plan.rule_doors(plan)},
        "models": dict(models),
    }


def write(root: Path | str, qa_root: Path | str, round_: int, models: Mapping[str, str], sealed: Sequence[str] = (),
          inspections: Sequence[qa_receipts.InspectionReceipt] = ()) -> None:
    """The report of the round that was just judged. It is told beside the verdict, so what
    keeps it from being made is logged and changes nothing of the build."""
    path = Path(qa_root) / NAME
    path.unlink(missing_ok=True)
    try:
        said = _covered(made(root, qa_root, round_, models, inspections), [text for text in sealed if text])
        own_files.replace_text(path, json.dumps(said, indent=2, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001 — a report that could not be made is not the product's fault
        logger.warning("flow quality report: not made: %s", type(exc).__name__)


def _covered(value: Any, sealed: Sequence[str]) -> Any:
    from app.factory.flow.inspection import hidden

    if isinstance(value, dict):
        return {key: _covered(one, sealed) for key, one in value.items()}
    if isinstance(value, list):
        return [_covered(one, sealed) for one in value]
    return hidden(value, sealed) if isinstance(value, str) else value


def load(qa_root: Path | str, build_id: str) -> Optional[Dict[str, Any]]:
    """This build's last report, or nothing."""
    try:
        said = json.loads((Path(qa_root) / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return said if isinstance(said, dict) and said.get("build_id") == build_id else None

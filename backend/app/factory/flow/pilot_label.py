"""What a finished product may be called. "Pilot ready" is said without more only when
nothing is left that was not proven; otherwise the list goes with it, to the saved build,
into the download and on the screen. It is not said at all while a rule that guards people,
money or somebody else's data was not tried, unless the owner accepted that rule as it is. The conditions and the words are data
(``standards/pilot_ready.json``); this module reads the receipts.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.factory.flow import inspection, level_checks, quality_report
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.build_receipt import BuildReceipt
from app.factory.flow.collector import pulled_blocks
from app.factory.flow.qa_receipts import INSPECTION_FILES, LEVEL_KEY, PLAN_KEY, InspectionReceipt
from app.factory.flow.work_plan import parse_plan

KERNEL_PATH = Path(__file__).resolve().parent / "standards" / "pilot_ready.json"
#: The paper that goes into the download of a finished product.
PAPER = "PILOT-READY.md"
_LIST = "not_proven"


@lru_cache(maxsize=1)
def kernel() -> Dict[str, Any]:
    return json.loads(KERNEL_PATH.read_text(encoding="utf-8"))


def _held(inspections: Sequence[InspectionReceipt], rules: bool) -> bool:
    """Whether the items of the user's own order, or the rules of its records, were all
    tried and held. With none on the list, none was tried. What the plan answers and no
    story showed counts for neither: it stands in the quality report."""
    items = [i for receipt in inspections for i in receipt.items if not i.key.startswith((LEVEL_KEY, PLAN_KEY, inspection.OTHER_KEY))]
    asked = [i for i in items if i.key.startswith("record:") is rules]
    return bool(asked) and all(i.status == "held" for i in asked)


def _met(condition: str, receipt: BuildReceipt, inspections: Sequence[InspectionReceipt]) -> bool:
    if condition == "clean_computer":
        return receipt.selftest.exit_code == 0 and not receipt.selftest.timed_out
    if condition == "no_loss":
        return bool(inspections) and all(said.status == "PASS" for said in inspections)
    return _held(inspections, rules=condition == "record_rules")


def not_proven(root: Path, level_id: str, receipt: BuildReceipt, inspections: Sequence[InspectionReceipt]) -> List[str]:
    """Everything about this product that nobody has shown, in plain words: a condition
    that is not met, what this server cannot try, each item of the level that no
    inspector could try, with his reason, and what the plan itself still has wrong or open."""
    said = kernel()
    lines = [condition["unproven"] for condition in said["conditions"] if not _met(condition["id"], receipt, inspections)]
    plan = parse_plan((Path(root) / PLAN_JSON_RELPATH).read_bytes())
    facts = level_checks.facts_of(plan, level_checks.ProductIntake(has_documents=False, stated_size=None), pulled_blocks(root))
    applies = {check.id: check.requirement for check in level_checks.checks_for(level_id, frozenset(level_checks.Fact))}
    known = {check.id for check in level_checks.checks_for(level_id, facts)}
    lines += [entry["text"] for entry in said["not_here"] if "check" not in entry or entry["check"] in known]
    held = {item.key for told in inspections for item in told.items if item.status == "held"}
    for told in inspections:
        for item in told.items:
            what = applies.get(item.key.removeprefix(LEVEL_KEY)) if item.key.startswith(LEVEL_KEY) else None
            if what and item.status == "could_not_try" and item.key not in held:
                lines.append(said["not_tried"].format(what=what, why=item.seen))
    lines += receipt.plan_open
    return list(dict.fromkeys(lines))


def said_not_to_apply(report: Optional[Mapping[str, Any]]) -> List[str]:
    """The one line that names the rules guarding people, money or data that the Architect said do
    not apply to this product: they keep nothing back, and they are told, never left silent."""
    rules = [one["line"] for one in (report or {}).get("untried", []) if one.get("guards") and one.get("kind") == quality_report.NOT_APPLYING]
    return [kernel()["safety"]["said_not_to_apply"].format(rules="; ".join(rules))] if rules else []


def safety_untried(report: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The safety rules that nobody tried, from the build's quality report. Where nobody can
    say which they are, that itself stands in their place."""
    said = kernel()["safety"]
    if report is None:
        return [{"id": "no_report", "line": said["no_report"], "why": ""}]
    if report["untried"] and not report["safety_named"]:
        return [{"id": "not_named", "line": said["not_named"].format(count=len(report["untried"])), "why": "; ".join(one["line"] for one in report["untried"])}]
    if report.get("rules") == 0:  # a plan from before its records had rules: nothing says what guards people
        return [{"id": "no_rules", "line": said["no_rules"], "why": ""}]
    return [{key: one[key] for key in ("id", "line", "why")} for one in report["untried"] if one["safety"]]


def label(record: Mapping[str, Any], level_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """What a store-green run of a level that is for real users is called: ``text``, the
    list that goes with it, the safety rules that keep it from being called pilot ready
    (``blocked``), and how often it was inspected. None for every other run."""
    said = kernel()
    if record.get("outcome") != "store_green" or level_id not in said["levels"]:
        return None
    left = record.get(_LIST)
    left = [said["earlier"]] if left is None else list(left)
    rules = record.get("safety_untried")
    if rules is None:
        left, rules = [*left, said["safety"]["before"]], []
    blocked = [one for one in rules if not one.get("accepted_at")]
    left += [said["safety"]["accepted"].format(line=one["line"], day=one["accepted_at"]) for one in rules if one.get("accepted_at")]
    rounds = [entry for entry in record["steps"] if entry["step"] == 8]
    looked = {named["file"] for named in rounds[-1]["files"]} & set(INSPECTION_FILES) if rounds else set()
    text = said["words"]["blocked" if blocked else "except" if left else "ready"]
    return {"text": text, "blocked": blocked, _LIST: left, "inspected": said["inspected"][len(looked)]}


def as_text(said: Mapping[str, Any]) -> str:
    """The label and its list as plain lines, for a commit's message and for the paper."""
    blocked = [one["line"] + (f" ({one['why']})" if one["why"] else "") for one in said["blocked"]]
    also = [kernel()["safety"]["also"]] if blocked and said[_LIST] else []
    return "\n".join([f"{said['text']}", *(f"- {line}" for line in blocked), *also, *(f"- {line}" for line in said[_LIST]), f"({said['inspected']})"])


def paper(product: str, said: Mapping[str, Any]) -> bytes:
    text = as_text(said)
    return f"# {product}\n\n{text[0].upper()}{text[1:]}\n".encode("utf-8")

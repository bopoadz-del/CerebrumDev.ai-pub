"""Whose is a story that did not hold, or a thing the pages showed? The Architect says it.

A story and a page finding are facts: something came out otherwise than was expected. The
expectation can be wrong as well as the product. In a trial on two real products most of the
stories that failed did so for another reason than the product: the plan said nothing or two
things of the case, the story guessed, or our own way of trying did something by itself.

So each failure that was not seen before, or that says something else now, goes to the Architect, once in the round, after the
tests' last run. He names whose it is, and of the product's he quotes the rule it breaks: a
line of the plan, or of what the level asks. Code looks whether the words stand there. Only
such a fault fails the round (``JudgedFault.holds``). A product's fault that breaks no written
rule is kept as the plan's silence and holds nothing.

A story that could not run shows nothing of the product and is not asked about. Nor is an id
so short that it may stand there by chance. Whether a failure came from a clock the test could not
move is his to say: he is given the times that were nearer to the real one.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Mapping, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow import page_findings, plan_review, qa_brief, qa_receipts, qa_story, work_plan
from app.factory.flow.architect_order import ArchitectOrder, load_order
from app.factory.flow.brief_compiler import KERNEL_HEADER, KERNEL_RULE, level_kernel_lines
from app.factory.flow.llm import CallStopped, Messages, NoJsonObject, extract_json
from app.factory.flow.qa_receipts import JudgedFault, TesterReceipt

logger = logging.getLogger("cerebrumdev.factory.flow")

#: Times a reply that fails its checks goes back.
RETURNS = 1
#: Fewer words than these are a word out of a rule, and stand in any plan.
RULE_WORDS = 3
NOT_THERE = "The rule he quoted was not found in the plan or in the level."

_TEACHING = """You are the Architect of a software Factory. The product is built from the plan you approved, and it was used as a \
person would use it. Below is each thing that came out otherwise than was expected: a story, which is a piece of work in several \
calls that you or a colleague wrote from the plan, or something its pages showed. You do not see the product's code.

For each one say whose fault it is:
- "product": the product does what a written rule forbids, or leaves out what one asks. Quote that rule, word for word: "from": \
"plan" for a line of the plan or of the user's, "level" for a line of what the product must meet. Read the calls and the answers \
first, and be sure that this very rule covers this very case. Where the product is wrong by good sense but no line says so, give \
"from": "none": it is then kept as a thing the plan is silent on.
- "plan": the plan says two things that cannot both be so, or its own words make the product do this.
- "story": what was expected is written nowhere, or the steps before it do not lead there.
- "factory": the way it was tried did something by itself, or could not do what the step asks. So it is where the failure comes \
from a clock: the test moves the product's clock and cannot move its database's. "nearer_to_real" names the values of an answer \
that were nearer to the real time than to the test's. It is so only when the failure rests on such a value.
A build is held for "product" with a rule, and the Writer then changes the product. So a wrong "product" makes them break what is \
right, and a wrong "story" lets a fault reach the users. An exception you agreed stands over the level's line it names.
In "why" speak of the product and the rule, never of tests or stories: the Writer reads it.

Reply with ONLY a JSON object, with one entry for each number:
{"judged": [{"number": 1, "whose": "product | plan | story | factory", "rule": {"from": "plan | level | none", "words": "<the exact words, or empty>"}, "why": "..."}]}"""


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: Literal["plan", "level", "none"] = Field("none", alias="from")
    words: str = ""


class _Judged(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int
    whose: Literal["product", "plan", "story", "factory"]
    rule: _Rule = Field(default_factory=_Rule)
    why: str = Field(min_length=1)


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    judged: List[_Judged]


class Seen(BaseModel):
    """One thing that came out otherwise. ``key`` tells it from the others, in this round and the next."""

    kind: Literal["story", "page"]
    key: str
    name: str
    said: str
    calls: List[Dict[str, Any]] = Field(default_factory=list)


def seen(receipt: TesterReceipt, pages: Optional[Mapping[str, Any]]) -> List[Seen]:
    """What there is to judge: the stories that ran and did not hold, and the page findings
    that are no matter of chance. The same thing said of two pages is one, named with both."""
    found: List[Seen] = []
    for note in receipt.notes:
        if not note.ran:
            continue
        name, last = note.item_id.rsplit("::", 1)[-1], note.calls[-1] if note.calls else {}
        key = f"{name} | {len(note.calls)} | {last.get('call')} | {last.get('status')}"
        found.append(Seen(kind="story", key=key, name=name, said=" ".join(note.unmet), calls=note.calls))
    shown: Dict[str, List[str]] = {}
    said: Dict[str, str] = {}
    for one in (pages or {}).get("found", []):
        if not one.get("may_be_chance"):
            key = f"{one['check']} | {one.get('about') or ''} | {one['says']}"
            shown.setdefault(key, []).append(one["where"])
            said[key] = one["says"]
    return found + [Seen(kind="page", key=key, name=", ".join(dict.fromkeys(where)), said=said[key]) for key, where in shown.items()]


def is_rule(words: str, lines: Iterable[str]) -> bool:
    """The words stand in one of the lines, and are more than a word or two out of it."""
    return len(plan_review._flat(words).split()) >= RULE_WORDS and plan_review.is_quoted(words, lines)


def _strings(value: Any) -> Iterable[str]:
    for one in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _strings(one)
    if isinstance(value, str):
        yield value


def rules(plan: work_plan.WorkPlan, order: ArchitectOrder) -> Dict[str, List[str]]:
    """The lines a rule may be quoted from."""
    said = [line for lines in plan_review.quotable(order).values() for line in lines]
    level = [line for line in level_kernel_lines(order.level) if line not in ("", KERNEL_HEADER, KERNEL_RULE)]
    return {"plan": [*_strings(plan.model_dump(mode="json")), *said], "level": level}


def _shown(number: int, one: Seen, stories: Mapping[str, qa_story.Story]) -> List[str]:
    if one.kind == "page":
        return [f"{number}. Seen on the pages, at {one.name}: {one.said}"]
    story = stories.get(one.name)
    return [
        f"{number}. {'A story' if story else 'One call, sent several times at the same moment'}: {one.name}",
        *([f"   Its steps: {json.dumps(story.model_dump(mode='json', exclude_defaults=True), ensure_ascii=False)}"] if story else []),
        "   What was called, in this order, with each answer:",
        *(f"   - {json.dumps(call, ensure_ascii=False, sort_keys=True)}" for call in one.calls),
        f"   What was seen: {one.said}",
    ]


def messages(
    root: Path, plan: work_plan.WorkPlan, order: ArchitectOrder, review: plan_review.PlanReview, found: Sequence[Seen],
    stories: Sequence[qa_story.Story],
) -> Messages:
    agreed = [json.dumps(entry.model_dump(), ensure_ascii=False) for entry in plan_review.agreed_exceptions(review)]
    by_test = {qa_story.test_name(story.id): story for story in stories}
    lines = [
        "BUILD_BRIEF.md, with the user's words, the rules and the level:",
        (Path(root) / plan_review.BRIEF_RELPATH).read_text(encoding="utf-8"),
        *plan_review.tests_lines(),
        "The plan in force:", json.dumps(plan.model_dump(mode="json"), ensure_ascii=False), "",
        *level_kernel_lines(order.level), "",
        "Agreed exceptions, where the plan rightly does otherwise than a line of the level:", *(agreed or ["(none)"]), "",
        "WHAT CAME OUT OTHERWISE THAN WAS EXPECTED:",
        *(line for number, one in enumerate(found, 1) for line in _shown(number, one, by_test)),
    ]
    return [{"role": "system", "content": _TEACHING}, {"role": "user", "content": "\n".join(lines)}]


def _taken(reply: _Reply, found: Sequence[Seen], lines: Mapping[str, List[str]]) -> Tuple[List[JudgedFault], List[str]]:
    """What he says of each, and what is wrong in it. A product's fault whose rule is not
    found is taken without one."""
    judged, wrong = [], []
    for number, one in enumerate(found, 1):
        said = [entry for entry in reply.judged if entry.number == number]
        if len(said) != 1:
            wrong.append(f"number {number} is judged {len(said)} times, and must be once")
            continue
        whose, rule, why = said[0].whose, said[0].rule, said[0].why
        source, words = (rule.from_, rule.words.strip()) if whose == "product" else ("none", "")
        if source != "none" and not is_rule(words, lines[source]):
            wrong.append(f"number {number}: the rule is not the exact words of a line of the {source}. Quote the whole line, or say \"none\"")
            source, words, why = "none", "", f"{why} {NOT_THERE}"
        judged.append(JudgedFault(
            kind=one.kind, key=one.key, name=one.name, said=one.said, whose=whose, rule_from=source, rule=words if source != "none" else "", why=why,
        ))
    wrong += [f"there is no number {entry.number}" for entry in reply.judged if not 1 <= entry.number <= len(found)]
    return judged, wrong


def _ask(llm: Any, asked: Messages, found: Sequence[Seen], lines: Mapping[str, List[str]]) -> List[JudgedFault]:
    """His reply, returned once with all that is wrong in it. What was sound in the first stands
    when the second leaves it out or never comes."""
    kept: Dict[str, JudgedFault] = {}
    for again in range(RETURNS + 1):
        raw: Any = None
        try:
            raw = llm(list(asked))
            reply = _Reply.model_validate(extract_json(raw) if isinstance(raw, str) else raw)
        except CallStopped:
            raise
        except NoJsonObject as exc:  # an answer came that could not be read, by the seat or here: he is asked again
            wrong = [str(exc)]
        except ValidationError as exc:
            wrong = ["the reply is not in the form: " + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())]
        except Exception as exc:  # noqa: BLE001 — what he said the first time stands
            if not kept:
                raise
            logger.warning("flow fault sorting: no second answer: %s", type(exc).__name__)
            break
        else:
            judged, wrong = _taken(reply, found, lines)
            # A rule that was found is not given up for one that was not.
            kept.update({one.key: one for one in judged if one.key not in kept or NOT_THERE not in one.why})
        if not wrong or again == RETURNS:
            break
        said = [] if raw is None else [{"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)}]
        asked = [*asked, *said, {"role": "user", "content": "Your reply was returned: " + "; ".join(wrong) + ". Send the whole reply again."}]
    return list(kept.values())


def judge(root: Path | str, qa_root: Path | str, receipt: TesterReceipt, *, llm: Any, before: Sequence[JudgedFault] = ()) -> TesterReceipt:
    """The Tester's receipt with whose each failure is. What was judged in a round ``before``
    keeps its judgment and is not asked again, as long as it says the same: a story stops at the
    first thing that is not so, and with that mended it can fail at the same call for another. When he
    cannot be asked, what stood at that place before stands, and nothing new is judged or held."""
    root, qa = Path(root), Path(qa_root)
    found, known = seen(receipt, page_findings.load(qa)), {one.key: one for one in before}
    same = {(one.key, one.said) for one in before}
    new = [one for one in found if (one.key, one.said) not in same]
    judged: List[JudgedFault] = []
    if new:
        plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
        order, brief = load_order(root), qa_brief.load_qa_brief(qa)
        try:
            judged = _ask(llm, messages(root, plan, order, plan_review.require_approved(root), new, brief.stories), new, rules(plan, order))
        except CallStopped:
            raise
        except Exception as exc:  # noqa: BLE001 — with no answer they stay the notes they were
            logger.warning("flow fault sorting: no answer: %s", type(exc).__name__)
    now = {one.key: one for one in judged}
    judged = [
        now[one.key] if one.key in now else known[one.key].model_copy(update={"said": one.said, "name": one.name})
        for one in found if one.key in known or one.key in now
    ]
    told = receipt.judged_with(judged)
    qa_receipts.write_tester_receipt(qa, told)
    return told

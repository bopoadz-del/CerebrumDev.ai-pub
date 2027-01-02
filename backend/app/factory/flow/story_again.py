"""A story that did not hold through its own fault is written again, once.

A story is written at step 6, before any product exists. Where it expects a figure that is
written nowhere, or its steps do not lead where it means to go, it stops at the first thing that
is not so, and every answer and rule it was to try stays untried. In a real build seven such
stories left forty safety rules untried.

After the tests' first run of a round the Architect says whose each story is that did not hold
(``fault_sorting``). Each that is the story's own he writes again, once in a build, with what was
called and what was answered before him. Code checks the new story as it checked the first
(``qa_story.story_faults``): it keeps its id and what it covers, and it tries nothing it did not
try before. The lists are sealed again and the round starts from there. A story he does not
write again stays as it was, and what it tried is told as not tried.

He judges and he writes; code only checks the form. Nothing of the product, of the plan or of
the Grading List can be set here.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow import fault_sorting, own_files, plan_review, qa_brief, qa_story, work_plan
from app.factory.flow.architect_order import load_order
from app.factory.flow.llm import CallStopped, Messages, NoJsonObject, extract_json
from app.factory.flow.qa_receipts import JudgedFault, TesterReceipt

logger = logging.getLogger("cerebrumdev.factory.flow")

RECORD = "stories_again.json"
#: Times a reply that fails its checks goes back.
RETURNS = 1
LEAD = "THE STORIES TO WRITE AGAIN:"
#: The form of a story, in the words the Architect was given when he wrote the first.
_FORM = qa_brief._TEACHING[qa_brief._TEACHING.index("- A story is {"):qa_brief._TEACHING.index("- The tests have no AI model")]

_TEACHING = """You are the Architect of a software Factory. The product is built from the plan you approved, and it was used as a \
person would use it. Each story below was written from the plan before the product existed. It did not hold, and you have said \
that the fault is the story's own: it expected what is written nowhere, or its steps do not lead where it means to go. A story \
stops at the first thing that is not so, so the answers and rules it was to try were not tried at all.

Write each of them again, once. You see its steps, what was called and what was answered. Keep its "id". It tries what it tried \
before, or less: leave out of "tries" what no call of the plan can try, and name each such answer or rule in "not_tried" with the \
reason. Take the steps to the place where the rule is tried the way the answers show they go: a call that must come first, a field \
a call needs, a person who must be signed in.
Expect a figure only where the user's words, the level or the plan give it from the values the story itself sends, and work it out \
from those very values. What the product answered is no reason to expect it: where nothing written gives a figure, expect none, \
and where it shows what the rule asks compare it with an earlier step's instead. On the way to the step that tries the rule expect \
nothing the rule does not rest on.
A story you cannot write so that it tries its rule you leave out of "stories": it stays as it was, and what it tried is told as \
not tried.

""" + _FORM + """Reply with ONLY a JSON object: {"stories": [{"id", "tries", "steps"}], "not_tried": [{"answer": "<id>", "why": "..."}]}"""


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stories: List[Dict[str, Any]] = Field(default_factory=list)
    not_tried: List[qa_brief.NotTried] = Field(default_factory=list)


class Again(BaseModel):
    """What was done of it in one build. A story is given to him once, whatever came of it."""

    model_config = ConfigDict(extra="forbid")

    build_id: str = Field(min_length=1)
    asked: List[str] = Field(default_factory=list)
    written: List[str] = Field(default_factory=list)
    #: What he said of the run the stories were taken from: a failure that says the same afterwards is not asked again.
    judged: List[JudgedFault] = Field(default_factory=list)


def load(qa_root: Path | str, build_id: str) -> Optional[Again]:
    """This build's record; None when there is none. Of another build it is none."""
    try:
        kept = Again.model_validate_json((Path(qa_root) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return kept if kept.build_id == build_id else None


def judged_before(qa_root: Path | str, build_id: str) -> List[JudgedFault]:
    """What he said of the failures of the run the stories were written again from."""
    kept = load(qa_root, build_id)
    return list(kept.judged) if kept is not None else []


def messages(root: Path, plan: work_plan.WorkPlan, found: Sequence[fault_sorting.Seen], why: Dict[str, str],
             stories: Sequence[qa_story.Story]) -> Messages:
    """What he is given: all that he had when he judged them, and of each story his own reason."""
    told = fault_sorting.messages(root, plan, load_order(root), plan_review.require_approved(root), found, stories)[1]["content"]
    head, seen = told.split("WHAT CAME OUT OTHERWISE THAN WAS EXPECTED:\n")
    lines = [head + LEAD, seen, "", "Why each is the story's own, as you said it:", *(f"- {name}: {said}" for name, said in why.items())]
    return [{"role": "system", "content": _TEACHING}, {"role": "user", "content": "\n".join(lines)}]


def _taken(reply: _Reply, old: Dict[str, qa_story.Story], others: Sequence[qa_story.Story], plan: work_plan.WorkPlan
           ) -> Tuple[Dict[str, qa_story.Story], List[str]]:
    """The stories of a reply that can be run in place of the old ones, and what is wrong with the rest."""
    taken: Dict[str, qa_story.Story] = {}
    wrong: List[str] = []
    for given in reply.stories:
        was = old.get(str(given.get("id")))
        if was is None:
            wrong.append(f"story {given.get('id')!r} is not one of those you were given")
            continue
        try:
            new = qa_story.Story.model_validate({**given, "covers": was.covers})
        except ValidationError as exc:
            wrong.append(f"story {was.id}: " + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
            continue
        more = sorted(set(new.tries) - set(was.tries))
        faults = [f"story {was.id}: tries {', '.join(more)}, which it did not try before"] if more else []
        faults += [fault for fault in qa_story.story_faults([*others, *taken.values(), new], plan) if fault.startswith(f"story {new.id}")]
        if faults:
            wrong += faults
        else:
            taken[was.id] = new
    return taken, wrong


def _ask(llm: Any, asked: Messages, old: Dict[str, qa_story.Story], others: Sequence[qa_story.Story], plan: work_plan.WorkPlan
         ) -> Tuple[Dict[str, qa_story.Story], List[qa_brief.NotTried], bool]:
    """His reply, returned once with all that is wrong in it. What was sound in the first stands
    when the second leaves it out or never comes. The last: whether an answer in the form came."""
    kept: Dict[str, qa_story.Story] = {}
    reasons: List[qa_brief.NotTried] = []
    answered = False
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
        except Exception as exc:  # noqa: BLE001 — what he wrote the first time stands
            logger.warning("flow story again: no answer: %s", type(exc).__name__)
            break
        else:
            taken, wrong = _taken(reply, old, others, plan)
            kept.update(taken)
            reasons, answered = list(reply.not_tried), True
        if not wrong or again == RETURNS:
            break
        said = [] if raw is None else [{"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)}]
        asked = [*asked, *said, {"role": "user", "content": "Your reply was returned: " + "; ".join(wrong) + ". Send the whole reply again."}]
    return kept, reasons, answered


def not_tried_now(before: Sequence[qa_brief.NotTried], said: Sequence[qa_brief.NotTried], stories: Sequence[qa_story.Story]) -> List[qa_brief.NotTried]:
    """The reasons that stand once stories were written again: his last word on each answer and
    rule, and none on what a story tries."""
    tried = {key for story in stories for key in story.tries}
    why = {entry.answer: entry for entry in [*before, *said]}
    return [entry for key, entry in why.items() if key not in tried]


def write_again(root: Path | str, qa_root: Path | str, receipt: TesterReceipt, *, llm: Any, before: Sequence[JudgedFault] = ()) -> bool:
    """Have the Architect say whose each failed story of this run is, and write again those that are
    the story's own. True when one was written again and the lists were sealed again: then the
    tests are to run again. When he cannot be asked nothing is changed."""
    root, qa = Path(root), Path(qa_root)
    brief = qa_brief.load_qa_brief(qa)
    kept = load(qa, brief.build_id) or Again(build_id=brief.build_id)
    open_ = {qa_story.test_name(story.id): story for story in brief.stories if story.id not in kept.asked}
    if not any(one.kind == "story" and one.name in open_ for one in fault_sorting.seen(receipt, None)):
        return False
    told = fault_sorting.judge(root, qa, receipt, llm=llm, before=before)
    own = {one.name: one for one in told.judged if one.kind == "story" and one.whose == "story" and one.name in open_}
    found = [one for one in fault_sorting.seen(told, None) if one.name in own]
    kept = kept.model_copy(update={"judged": list(told.judged)})
    taken: Dict[str, qa_story.Story] = {}
    if found:
        plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
        old = {open_[one.name].id: open_[one.name] for one in found}
        others = [story for story in brief.stories if story.id not in old]
        asked = messages(root, plan, found, {name: one.why for name, one in own.items()}, brief.stories)
        taken, reasons, answered = _ask(llm, asked, old, others, plan)
        if answered:  # a story he was asked of and never answered on is asked again in the next round
            kept = kept.model_copy(update={"asked": [*kept.asked, *old], "written": [*kept.written, *taken]})
        if taken:
            stories = [taken.get(story.id, story) for story in brief.stories]
            qa_brief.seal_again(root, qa, brief.settings, stories=stories, not_tried=not_tried_now(brief.not_tried, reasons, stories))
    own_files.replace_text(qa / RECORD, kept.model_dump_json(indent=2) + "\n")
    return bool(taken)

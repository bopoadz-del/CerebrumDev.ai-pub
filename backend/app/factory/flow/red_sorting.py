"""The first run of the tests in a round, before it is judged: whose is each red?

The tests are written by code from the plan, and the product is started with settings the
Architect sealed. So a test can be red because the plan's own sample, its order of calls or a
setting is wrong, and then no Writer can put it right: he may touch none of them. In a real run
one such sample failed a right product and held 28 further tests.

Every failed test whose last call was the plan's own (``Red``), and a product that did not
start, goes to the Architect once per round and once per failure: one he judged in an earlier
round is not asked again (owner, 30 Dec; it was once per build). He gets it with what was called before, what was sent and
what was answered. Tests that only waited on that call are named with it. The run before the first round is
judged counts as none of the grading rounds, as before. He says of each
whether the product is wrong or what the Factory gave. What is the Factory's he corrects in
the technical part of the plan, by the audit's form and checks (``plan_audit``), or in a start
setting; the plan is locked, settings and tests are sealed again, and the round starts from
there. Everything else goes to the Writer as before.

He judges; code only checks the form. What the user asked, the rules and the Grading List
cannot be set here.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.factory.flow import factory_stamp, own_files, plan_audit, plan_review, qa_brief, qa_story, work_plan, writer_note
from app.factory.flow.architect_order import ArchitectOrder, load_order
from app.factory.flow.collector import Collection, load_collection
from app.factory.flow.inspection import hidden
from app.factory.flow.llm import CallStopped, Messages, NoJsonObject, extract_json
from app.factory.flow.qa_receipts import TesterReceipt
from app.factory.flow.qa_tester import BOOT_TEST_ID

logger = logging.getLogger("cerebrumdev.factory.flow")

RECORD = "red_sorting.json"  # of the first round; a later one has its number in the name
BY = "architect after the first tests"
HEADING = "From the Architect, after the product was tried: corrections of the plan. They win over all that stands above"
START = "the start of the product"
#: Times a reply that fails its checks goes back.
RETURNS = 1

_TEACHING = """You are the Architect of a software Factory. The product is built from the plan you approved, and it was \
tried. Code wrote what is tried from that plan: each route is called on an empty product started with the settings you \
sealed, after the calls the plan names before it, with the plan's own sample, signed in as the plan's sample person. Below is each \
call that did not come out as the plan says, with everything called before it. You do not see the product's code.

For each one ask: would a product built rightly to the plan and to the user's words answer this very call, after these very calls, \
as it was answered here?
- No: the product is wrong. Say "product" and correct nothing. The Writer puts it right.
- Yes: what we gave is wrong, and no Writer can put that right: a sample the product must refuse, a call before it that already did \
what this one does again or that is missing, a setting in a form the product must refuse. Say "ours" and give what puts it right.
Read the answer's own words first: a refusal often names its reason. An error with no reason, or a figure or a field that is \
missing, is the product's. A rule of the user or of a record that the product keeps is right: correct the sample or the calls, never \
the rule, and never make a field open or a check softer so that a call goes through. When you change what is called before a route, \
go through each route that is tried after it, on the records that are there by then, and correct those too.

You may set these fields of the plan and no others. {fields}
Give the whole new value of each field you set. A setting is given by its name in the plan, with its whole new value; keep to what \
a setting may hold. In "why" of a correction speak of the plan and the product only, never of tests, and name no setting's value: \
the Writer reads it.

Reply with ONLY a JSON object, with one entry for each number:
{{"judged": [{{"number": 1, "whose": "product | ours", "why": "...",
  "corrections": [{{"part": "route | file | plan", "name": "<name>", "set": {{"<field>": <its whole new value>}}, "why": "...", "weight": 1}}],
  "settings": [{{"name": "<NAME>", "value": "<value>"}}]}}]}}""".format(
    fields=" ".join(f"Of a {part}: {', '.join(names)}." for part, names in plan_audit.FIELDS.items())
)


class Red(BaseModel):
    """One call that did not come out as the plan says, and the tests it failed or held."""

    call: str
    status: Optional[int] = None
    calls: List[Dict[str, Any]] = Field(default_factory=list)
    said: str
    failed: List[str] = Field(default_factory=list)
    waited: List[str] = Field(default_factory=list)


class Judged(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int
    whose: Literal["product", "ours"]
    why: str = Field(min_length=1)
    corrections: List[plan_audit.Correction] = Field(default_factory=list)
    settings: List[qa_brief.StartSetting] = Field(default_factory=list)


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    judged: List[Judged]


class Sorted(BaseModel):
    """What came of it. ``plan`` is the plan's two files as they are from now on, by their
    path (empty: nothing in the plan was corrected), ``settings`` the start settings."""

    model_config = ConfigDict(extra="forbid")

    build_id: str = Field(min_length=1)
    reds: List[Red]
    judged: List[Judged]
    #: Corrections that could not be taken, with the reason; their call stays the Writer's.
    not_taken: List[str] = Field(default_factory=list)
    plan: Dict[str, str] = Field(default_factory=dict)
    settings: List[qa_brief.StartSetting] = Field(default_factory=list)
    note: List[str] = Field(default_factory=list)

    def ours(self) -> bool:
        return any(entry.whose == "ours" for entry in self.judged)


def _file(qa_root: Path | str, round_: int) -> Path:
    return Path(qa_root) / (RECORD if round_ == 1 else RECORD.replace(".", f"_{round_}.", 1))


def _judged_before(qa_root: Path | str, build_id: str, round_: int) -> set:
    """What was found to be the product's in the rounds before. What was ours and fails all the same
    was not put right, so it is not settled either."""
    earlier = (load(qa_root, build_id, before) for before in range(1, round_))
    return {(red.call, red.status, red.said) for result in earlier if result is not None
            for number, red in enumerate(result.reds, 1) if any(one.number == number and one.whose == "product" for one in result.judged)}


def reds(receipt: TesterReceipt) -> List[Red]:
    """The failed tests by the call that failed them, when it was made as the plan gives it.
    A test that failed on a call the test itself had bent (a field left out, no sign-in, a
    story's own step) is not among them: there the plan gave nothing that could be wrong."""
    found: Dict[Tuple[str, Optional[int]], Red] = {}
    started = not any(result.unmet for result in receipt.results if result.item_id.endswith(f"::{BOOT_TEST_ID}"))
    for result in receipt.results:
        if not result.unmet:
            continue
        last = result.calls[-1] if result.calls else None
        if (started if last is None else not last["as_planned"]):
            continue
        key = (last["call"], last["status"]) if last else (START, None)
        new = Red(call=key[0], status=key[1], calls=result.calls, said=" ".join(result.unmet))
        # A test that ran says more of the call than one that waited on it.
        if key not in found or (result.ran and not found[key].failed):
            old = found.get(key)
            found[key] = new.model_copy(update={"failed": old.failed, "waited": old.waited}) if old else new
        (found[key].failed if result.ran else found[key].waited).append(result.item_id.rsplit("::", 1)[-1])
    return list(found.values())


def _shown(number: int, red: Red) -> str:
    before, last = red.calls[:-1], red.calls[-1] if red.calls else None
    lines = [f"{number}. {red.call}"]
    if last is not None:
        lines.append("   Called before it, in this order: " + ("nothing" if not before else ""))
        lines += [f"   - {json.dumps(call, ensure_ascii=False, sort_keys=True)}" for call in before]
        lines.append(f"   This call: {json.dumps(last, ensure_ascii=False, sort_keys=True)}")
    lines.append(f"   What was seen: {red.said}")
    waited = len(set(red.waited))
    return "\n".join([*lines, *([f"   {waited} more could not be tried, because this call comes before them."] if waited else [])])


def messages(
    root: Path, plan: work_plan.WorkPlan, found: Sequence[Red], settings: Sequence[qa_brief.StartSetting], review: plan_review.PlanReview
) -> Messages:
    agreed = [json.dumps(entry.model_dump(), ensure_ascii=False) for entry in plan_review.agreed_exceptions(review)]
    forms = qa_brief.setting_forms(root, plan)
    lines = [
        "BUILD_BRIEF.md, with the user's words, the rules and the level:",
        (Path(root) / plan_review.BRIEF_RELPATH).read_text(encoding="utf-8"),
        *plan_review.tests_lines(),
        "The plan in force:", json.dumps(plan.model_dump(mode="json"), ensure_ascii=False), "",
        "Agreed exceptions, where the plan rightly does otherwise than a line of the level:", *(agreed or ["(none)"]), "",
        "The settings the product was started with:",
        *([f"- {json.dumps(s.model_dump(exclude_none=True), ensure_ascii=False)}" for s in settings] or ["(none)"]), "",
        *([qa_brief.FORMS_HEADER, *(f"- {line}" for line in forms), ""] if forms else []),
        "WHAT DID NOT COME OUT AS THE PLAN SAYS:", *(_shown(n, red) for n, red in enumerate(found, 1)),
    ]
    return [{"role": "system", "content": _TEACHING}, {"role": "user", "content": "\n".join(lines)}]


class _State:
    """The plan and the settings as corrected so far."""

    def __init__(self, plan: work_plan.WorkPlan, settings: Sequence[qa_brief.StartSetting]) -> None:
        self.plan, self.settings = plan, {setting.name: setting for setting in settings}


def _corrected(
    state: _State, entry: Judged, plan_text: str, order: ArchitectOrder, collection: Collection, stories: Sequence[qa_story.Story],
    money: bool,
) -> _State:
    """The state with all that one entry sets, or ``AuditFault`` with what is wrong with it."""
    if entry.whose == "product":
        if entry.corrections or entry.settings:
            raise plan_audit.AuditFault('it says "product" and corrects what we gave: it is one or the other')
        return state
    if not entry.corrections and not entry.settings:
        raise plan_audit.AuditFault('it says "ours" and gives nothing that puts it right')
    plan, new = state.plan, _State(state.plan, list(state.settings.values()))
    for correction in entry.corrections:
        plan = plan_audit.corrected(plan, correction, order, collection)
    for setting in entry.settings:
        if not qa_brief.names_setting(plan_text, setting.name):
            raise plan_audit.AuditFault(f"setting {setting.name}: the plan names no such setting")
        fault = factory_stamp.money_fault(setting.name, setting.start_value()) if money else ""
        if fault:
            raise plan_audit.AuditFault(f"setting {setting.name}: {fault}")
        new.settings[setting.name] = setting
    broken = [said for said in qa_story.story_faults(stories, plan) if said not in qa_story.story_faults(stories, state.plan)]
    if broken:
        raise plan_audit.AuditFault("with this correction a sealed story can no longer be done: " + "; ".join(broken))
    new.plan = plan
    return new


def _ask(
    llm: Any, asked: Messages, found: Sequence[Red], state: _State, *rest: Any
) -> Optional[Tuple[List[Judged], List[str], _State]]:
    """What he says of each, with what could be taken. A reply goes back once with all that is
    wrong in it; an entry that still cannot be taken leaves its call to the Writer. None: no
    reply could be read."""
    numbers = list(range(1, len(found) + 1))
    came: Optional[Tuple[List[Judged], List[str], _State]] = None
    for again in range(RETURNS + 1):
        raw: Any = None
        try:
            raw = llm(list(asked))
            reply = Reply.model_validate(extract_json(raw) if isinstance(raw, str) else raw)
        except NoJsonObject as exc:
            wrong = [str(exc)]
        except ValidationError as exc:
            wrong = ["the reply is not in the form: " + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())]
        else:
            now, judged, wrong = state, [], []
            for number in numbers:
                entries = [entry for entry in reply.judged if entry.number == number]
                if len(entries) != 1:
                    wrong.append(f"number {number} is judged {len(entries)} times, and must be once")
                    continue
                try:
                    now = _corrected(now, entries[0], *rest)
                    judged.append(entries[0])
                except plan_audit.AuditFault as exc:
                    wrong.append(f"number {number}: {exc}")
            wrong += [f"there is no number {entry.number}" for entry in reply.judged if entry.number not in numbers]
            came = judged, wrong, now
        if not wrong or again == RETURNS:
            break
        said = [] if raw is None else [{"role": "assistant", "content": raw if isinstance(raw, str) else json.dumps(raw)}]
        asked = [*asked, *said, {"role": "user", "content": "Your reply was returned: " + "; ".join(wrong) + ". Send the whole reply again."}]
    return came


def _note(old: work_plan.WorkPlan, new: work_plan.WorkPlan, judged: Sequence[Judged], sealed: Sequence[str], held: str) -> List[str]:
    """What changed in the plan, for the Writer. A setting is sealed and is not told, nor is
    a sealed text in a reason."""
    said = [correction for entry in judged for correction in entry.corrections]
    keep = [text for text in sealed if text not in held]
    return [hidden(plan_audit.change_line(change), keep) for change in plan_audit.changes(old, new, said)]


def sort_out(root: Path | str, qa_root: Path | str, receipt: TesterReceipt, *, llm: Any, round_: int = 1) -> bool:
    """Ask the Architect whose each red is and put what is ours right. True when something was:
    then the tests are to run again. When he cannot be asked, all goes to the Writer as before."""
    root, qa = Path(root), Path(qa_root)
    brief = qa_brief.load_qa_brief(qa)
    before = _judged_before(qa, brief.build_id, round_)
    found = [red for red in reds(receipt) if (red.call, red.status, red.said) not in before]
    if not found:
        return False
    review = plan_review.require_approved(root)
    order, collection = load_order(root), load_collection(root)
    plan = work_plan.parse_plan((root / plan_review.PLAN_JSON_RELPATH).read_bytes())
    plan_text = (root / plan_review.PLAN_RELPATH).read_text(encoding="utf-8")
    try:
        came = _ask(
            llm, messages(root, plan, found, brief.settings, review), found, _State(plan, brief.settings),
            plan_text, order, collection, brief.stories, bool(factory_stamp.money_lines(root)),
        )
    except CallStopped:
        raise
    except Exception as exc:  # noqa: BLE001 — with no answer the reds are the Writer's, as they were before this step
        logger.warning("flow red sorting: no answer: %s", type(exc).__name__)
        return False
    if came is None:
        return False
    judged, not_taken, state = came
    changed = state.plan != plan
    texts = plan_audit.plan_texts(state.plan, order) if changed else {}
    settings = list(state.settings.values())
    sealed = [text for _, text in qa_brief.sealed_pieces(qa)] + [s.value or s.from_value or "" for s in settings]
    result = Sorted(
        build_id=brief.build_id, reds=found, judged=judged, not_taken=not_taken, plan=texts, settings=settings,
        note=_note(plan, state.plan, judged, sealed, "\n".join([plan_text, *texts.values()])),
    )
    qa.mkdir(parents=True, exist_ok=True)
    own_files.replace_text(_file(qa, round_), result.model_dump_json(indent=2, by_alias=True) + "\n")
    return in_force(root, qa, brief.build_id, round_)


def load(qa_root: Path | str, build_id: str, round_: int = 1) -> Optional[Sorted]:
    """This build's sorting in a round; None when it was not made. Of another build it is none."""
    try:
        result = Sorted.model_validate_json(_file(qa_root, round_).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return result if result.build_id == build_id else None


def in_force(root: Path | str, qa_root: Path | str, build_id: str, round_: int = 1) -> bool:
    """Lock the corrected plan, seal settings and tests again and add to the Writer's note, as
    the record says. The record is on disk first, so a run that was cut off here does the same
    again and asks nobody. True when anything of ours was put right."""
    root, qa = Path(root), Path(qa_root)
    result = load(qa, build_id, round_)
    if result is None or not result.ours():
        return False
    if result.plan:
        plan_audit.put_in_force(root, qa, build_id, result.plan)
    qa_brief.seal_again(root, qa, result.settings)
    if result.note:
        writer_note.deliver(root, qa, build_id, by=BY if round_ == 1 else f"{BY}, round {round_}", heading=HEADING, lines=result.note)
    return True

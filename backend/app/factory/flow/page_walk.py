"""The Writer's walk through his own product, done in a real browser when the build closes.

The Writer never starts the product, so he never sees a page of it. In his close
declaration he writes the product's main work once as a walk, in the steps an inspector
uses (``inspection_steps``): the people sign in, open the pages, pick, fill and press.
When the build has closed, code starts the product as he said it starts, does the walk
and says what a person met there: a step that could not be done, a start that failed, a
``shows`` of his own that is not so. That goes back to him once, in the second look
(``build_round``), and what is still open then is a note for the user.

Nothing here judges, and nothing of the QA root is used: the product starts with the
settings the walk itself gives. A walk the Factory could not do, because its browser did
not answer, says nothing about the build and holds none.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from app.factory.flow import inspection, inspection_round, page_findings
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.build_receipt import BuildReceipt
from app.factory.flow.close_declaration import CLOSE_DECLARATION_RELPATH, WALK
from app.factory.flow.inspection_steps import COMPARES, Hand, StepRefused, brief, check_step, names_in, step_of, take_out
from app.factory.flow.live_page import BrowserFailed
from app.factory.flow.outside import PLACES
from app.factory.flow.work_plan import corrected_answers, parse_plan

logger = logging.getLogger(__name__)

MOST_STEPS = 120
#: How often a walk may do one step over: it is one piece of work, not a load.
MOST_TIMES = 30
TIME_S = 240.0
#: How much of what stood on a page he is shown.
SHOWN_CHARS = 1500
#: The steps a walk is written in, and how a later step takes a value of an earlier one.
STEPS_HEADER = "THE STEPS OF A WALK"
START: Dict[str, Any] = {"do": "start", "name": "begin"}
#: What a page step of a walk may say beside what the browser is asked: which answers of the
#: plan it tries, and the step whose list it asks the product about.
OF_THE_WALK = ("tries", "same_records_as")
LEFT_OUT = "The steps after it were not done."


class NoLook(RuntimeError):
    """The Factory's own browser did not answer: nothing was seen, and nothing is said."""


def page_route(root: Path | str) -> str:
    """The route the approved plan names as the product's page, or nothing."""
    plan = parse_plan((Path(root) / PLAN_JSON_RELPATH).read_bytes())
    return str(plan.readiness.get("page_route") or "")


def instructions(root: Path | str) -> List[str]:
    """What the Writer is told about the walk, where the plan names a page; the steps are
    the inspector's own, read from the same file, so the two never part."""
    route = page_route(root)
    if not route:
        return []
    told = inspection.teaching()
    steps = "\n".join(f"- {json.dumps(s['step'], ensure_ascii=False)}\n  {s['what']}" for s in told["steps"])
    more = "\n".join(_second_time(corrected_answers(parse_plan((Path(root) / PLAN_JSON_RELPATH).read_bytes()))))
    return [
        f'In the same file write the walk: "{WALK}": [<step>, ...]. It is the main work of this product done once, right, '
        f"on its pages ({route} is the page the plan names), by the people who do it, each signed in as themselves: they "
        "open the page, pick from its lists, fill its fields and press its buttons, from the first person a new customer "
        "has to the last figure the work ends in. After the steps that matter, write a shows step on what the page then "
        "holds. When the build has closed, the Factory starts the product, does your walk in a real browser and tells you "
        "what a person met. You never start the product yourself; this is how you see its pages. Begin with a start step "
        "that gives the settings your product needs, by the names your product reads them under and with values of your "
        "own. The walk closes no build and stops none: what a person could not do comes back to you once. A page step without "
        '"size" is at the size that person had in their step before; their first one names it.\n' + more,
        f"{STEPS_HEADER}\n{steps}\n{told['values']}",
    ]


def _second_time(answers: Mapping[str, str]) -> List[str]:
    """What the Writer is told of the walk's own words, for what only the pages can show."""
    told = [
        'In a page step of the walk, and only there, two more words may stand. "same_records_as": "<a page step before it>" says that '
        "this step asks the product, in its question box, for the records which that step's page lists. And where a page has a "
        'filter or a search, set it, and do a step with "reload": true after it.'
    ]
    if answers:
        told.append(
            'The plan says below what becomes of a thing when a value is corrected. Choose those where somebody must then decide or '
            "judge again, the ones that do most harm when they are missed first, up to six. Do them on the pages: correct the value, "
            'then take the decision again with its own control, and write its id in that step\'s "tries": ["<id>"]. What no step tries '
            "is told as not tried; that is no fault of yours. The walk goes on after such a step when it could not be done; after any other it ends.\n"
            + "\n".join(f"- [{key}] {line}" for key, line in answers.items())
        )
    return told


def _plain(step: Any) -> Any:
    """The step as the browser is asked, without the walk's own words."""
    if isinstance(step, dict) and step.get("do") == "page":
        return {k: v for k, v in step.items() if k not in OF_THE_WALK}
    return step


def read_walk(root: Path | str) -> Optional[List[Any]]:
    """The walk as the Writer wrote it; ``None`` when there is none to read."""
    try:
        data = json.loads((Path(root) / CLOSE_DECLARATION_RELPATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    steps = data.get(WALK) if isinstance(data, dict) else None
    return steps if isinstance(steps, list) and steps else None


def in_form(steps: Sequence[Any]) -> List[Any]:
    """The walk as it is done: begun by a start, and a page step with no size at the size
    that person had in their step before."""
    begun = bool(steps) and isinstance(steps[0], dict) and steps[0].get("do") == "start"
    sizes: Dict[str, Any] = {}
    done: List[Any] = [] if begun else [START]
    for step in steps:
        if isinstance(step, dict) and step.get("do") == "page":
            who = str(step.get("as") or "")
            if "size" not in step and who in sizes:
                step = {**step, "size": sizes[who]}
            sizes[who] = step.get("size", sizes.get(who))
        done.append(step)
    return done


def _numbered(steps: Sequence[Any]) -> List[Tuple[int, Any]]:
    """Each step as it is done, with its place as the Writer counts them; 0 is the start put in front."""
    done = in_form(steps)
    return list(enumerate(done, 0 if done[0] is START else 1))


def _not_done(step: Mapping[str, Any], done: Set[str]) -> str:
    """The first ``{{...}}`` of *step* that takes a value from a step not done yet, said; "" when there is none."""
    do = step["do"]
    if do == "shows":
        given = [step[k] for k in COMPARES if k in step]
    else:
        given = [v for k, v in step.items() if k not in ("do", "name")] if do in ("start", "send", "together", "page") else []
    known = {*PLACES, "address", *(["n"] if do in ("send", "together") else [])}
    for words in names_in(given):
        if words not in known and step_of(words, done) not in done:
            return f"{{{{{words}}}}} names the step {step_of(words, done)!r}, which was not done since the last start"
    return ""


def _wrong(step: Any, done: Set[str]) -> str:
    """Why *step* cannot be done as it is written, ``done`` being the names before it since the last start."""
    own = {k: step[k] for k in OF_THE_WALK if k in step} if isinstance(step, dict) and step.get("do") == "page" else {}
    step = _plain(step)
    why = check_step(step)
    if why:
        return why
    tries, other = own.get("tries", []), own.get("same_records_as", "")
    if not isinstance(tries, list) or not all(isinstance(one, str) for one in tries):
        return '"tries" is a list of ids'
    if not isinstance(other, str):
        return '"same_records_as" is the name of a step before it'
    if "same_records_as" in own and other not in done:
        return f"same_records_as names the step {other!r}, which was not done since the last start"
    times = step.get("times", 1)
    if times > MOST_TIMES:
        return f"a walk does one step at most {MOST_TIMES} times"
    if step["do"] == "shows" and step["step"] not in done:
        return f"shows names the step {step['step']!r}, which was not done since the last start"
    for part in step.get("steps", []) if step["do"] == "page" else []:
        if not isinstance(part, dict) or not isinstance(part.get("press", part.get("fill")), str):
            return f'a step on a page has "press" or "fill", with the words on the page: {brief(json.dumps(part, ensure_ascii=False))}'
        if "press" not in part and "with" not in part:
            return f'"fill": "{part["fill"]}" has no "with"'
        if "press" in part and "fill" in part:
            return f'a step on a page has "press" or "fill", not both: {brief(json.dumps(part, ensure_ascii=False))}'
    return _not_done(step, done)


def faults(steps: Sequence[Any]) -> List[str]:
    """All that is wrong in how the walk is written, read without starting anything."""
    found = [f"The walk has {len(steps)} steps, and at most {MOST_STEPS} are done."] if len(steps) > MOST_STEPS else []
    done: Set[str] = set()
    for at, step in _numbered(steps):
        why = _wrong(step, done)
        if why:
            found.append(f"{_named(at, step)} cannot be done as it is written: {why}.")
        if not isinstance(step, dict):
            continue
        if step.get("do") == "start":
            done.clear()
        parts = step.get("steps") if step.get("do") == "together" else None
        done.update(str(one.get("name")) for one in [step, *(parts if isinstance(parts, list) else [])] if isinstance(one, dict))
    return found


def form_faults(root: Path | str) -> List[str]:
    """The same of the walk in the close declaration; nothing where there is none."""
    return faults(read_walk(root) or [])


def shown(value: Any) -> str:
    """What stood there, in quotes, and whether it was cut."""
    text = " ".join(str(value).split())
    return f'"{text}"' if len(text) <= SHOWN_CHARS else f'"{text[:SHOWN_CHARS]}" (cut: the first {SHOWN_CHARS} of {len(text)} characters)'


def _several(gave: Mapping[str, Any], where: str) -> List[str]:
    """Where a press found more than one thing with its words: a fact on the walk, for when something is not so."""
    return [
        f'{where} pressed the first of {one["many"]} things that say "{one["says"]}"; "where" names the row or card meant.'
        for one in gave.get("several") or []
    ]


def _named(at: int, step: Any) -> str:
    """Which step of the walk, counted as the Writer wrote them."""
    if at < 1:
        return "The start put in front of the walk"
    name = step.get("name") if isinstance(step, dict) else ""
    return f"Step {at} ({name})" if name else f"Step {at}"


def _on_the_page(step: Mapping[str, Any], gave: Mapping[str, Any]) -> str:
    """What stood on the page when a step of it could not be done, as the browser gave it."""
    parts = [
        f"as {step.get('as') or 'nobody signed in'}, at the size of a {step.get('size')}, on {gave.get('at') or step.get('path') or 'the page'}: "
        f"{gave['stopped']}.",
        f"The page showed: {shown(gave.get('text') or '')}.",
        "Its buttons: " + (", ".join(str(b) for b in gave.get("buttons") or []) or "none") + ".",
        "Its fields: " + (", ".join(f"{f.get('label')} ({f.get('type')})" for f in gave.get("fields") or []) or "none") + ".",
    ]
    if gave.get("errors"):
        parts.append("The page reported: " + "; ".join(str(e) for e in gave["errors"][:5]) + ".")
    if gave.get("refused_calls"):
        parts.append("Calls of the page that were refused: " + ", ".join(str(c) for c in gave["refused_calls"][:8]) + ".")
    return " ".join(parts)


def _measured(gave: Mapping[str, Any], step: Mapping[str, Any]) -> str:
    """What the product gave where the walk says something else, with the page it stood on."""
    said = f"{step['step']}: {step['field']} is {shown(take_out(gave, step['field']))}."
    return f"{said} The page showed: {shown(gave['text'])}." if "text" in gave and step["field"] != "text" else said


def met(hand: Hand, steps: Sequence[Any], clock: Callable[[], float] = time.monotonic, watch: Optional[page_findings.Watch] = None) -> List[str]:
    """Do the walk and say what a person met that the walk did not expect, as facts. A
    step that could not be done ends it: the steps after it rest on it. Only one that tries a
    decision again does not, so that the first that is missing hides no other. ``watch`` is shown
    each page as it stood; what it makes of it is no part of these facts."""
    facts: List[str] = []
    several: List[str] = []

    def told(fact: str) -> List[str]:
        """The facts with one more, and with the presses before it that had a choice."""
        facts.append(" ".join([fact, *several]))
        several.clear()
        return facts

    end = clock() + TIME_S
    for at, step in _numbered(steps):
        where = _named(at, step)
        if clock() > end:
            return told(f"{where} was not begun: the walk had taken {TIME_S:.0f} seconds. {LEFT_OUT}")
        try:
            gave = hand.do(_plain(step))
        except StepRefused as exc:
            if isinstance(exc.__cause__, BrowserFailed):
                raise NoLook(str(exc)) from exc
            return told(f"{where} could not be done: {exc}. {LEFT_OUT}")
        if gave.get("started") is False:
            return told(f"{where}: the product did not start: {brief(gave.get('why'), SHOWN_CHARS)}. {LEFT_OUT}")
        if step["do"] == "page":
            several += _several(gave, where)
            if watch is not None:
                watch.page(where, step, gave, getattr(hand.live, "heard", {}))
            if gave.get("stopped") and step.get("tries"):
                told(f"{where}, {_on_the_page(step, gave)}")
            elif gave.get("stopped"):
                return told(f"{where}, {_on_the_page(step, gave)} {LEFT_OUT}")
        if step["do"] == "shows" and not gave["so"]:
            told(f"{where}: what the walk says is not so on the running product: {_measured(hand.gave[step['step']], step)}")
    return facts


def seen(root: Path | str, receipt: BuildReceipt, opener: Optional[Callable[[], Any]] = None, report: Optional[Path] = None) -> List[str]:
    """What the Writer's walk met on the built product, as facts for him; nothing when the
    plan names no page and he wrote no walk. ``opener`` gives the running product. ``report``
    is where the page findings are written (``page_findings``); they are not told to him."""
    root = Path(root)
    if report is not None:
        report.unlink(missing_ok=True)  # a walk that is not done leaves no findings of an earlier one
    route, steps = page_route(root), read_walk(root)
    if steps is None:
        return [f'The plan names a page ({route}) and the close declaration has no "{WALK}": nobody has opened a page of this product.'] if route else []
    if route and not any(isinstance(step, dict) and step.get("do") == "page" for step in steps):
        return [f'The "{WALK}" has no page step: no page of the product was opened ({route} is the page the plan names).']
    wrong = faults(steps)
    if wrong:
        return [*wrong, "The walk was not begun."]
    plan = parse_plan((root / PLAN_JSON_RELPATH).read_bytes())
    if opener is None:
        opener = lambda: inspection_round.open_product(root, receipt, plan, {})  # noqa: E731 - the one way in
    try:
        with opener() as live:
            watch = page_findings.Watch(plan, steps)
            facts = met(Hand(live, {}, root), steps, watch=watch)
            if report is not None:
                page_findings.write(report, watch)
            return facts
    except Exception as exc:  # noqa: BLE001 - a walk the Factory could not do is no fact about the build
        logger.warning("the walk was not done: %s: %s", type(exc).__name__, exc)
        return []

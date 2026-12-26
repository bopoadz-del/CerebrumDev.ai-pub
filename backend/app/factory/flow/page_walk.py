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
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from app.factory.flow import inspection, inspection_round
from app.factory.flow.build_facts import PLAN_JSON_RELPATH
from app.factory.flow.build_receipt import BuildReceipt
from app.factory.flow.close_declaration import CLOSE_DECLARATION_RELPATH, WALK
from app.factory.flow.inspection_steps import Hand, StepRefused, brief
from app.factory.flow.live_page import BrowserFailed
from app.factory.flow.work_plan import parse_plan

logger = logging.getLogger(__name__)

MOST_STEPS = 60
#: How often a walk may do one step over: it is one piece of work, not a load.
MOST_TIMES = 30
TIME_S = 240.0
SHOWN_CHARS = 600
#: The steps a walk is written in, and how a later step takes a value of an earlier one.
STEPS_HEADER = "THE STEPS OF A WALK"
START: Dict[str, Any] = {"do": "start", "name": "begin"}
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
    return [
        f'In the same file write the walk: "{WALK}": [<step>, ...]. It is the main work of this product done once, right, '
        f"on its pages ({route} is the page the plan names), by the people who do it, each signed in as themselves: they "
        "open the page, pick from its lists, fill its fields and press its buttons, from the first person a new customer "
        "has to the last figure the work ends in. After the steps that matter, write a shows step on what the page then "
        "holds. When the build has closed, the Factory starts the product, does your walk in a real browser and tells you "
        "what a person met. You never start the product yourself; this is how you see its pages. Begin with a start step "
        "that gives the settings your product needs, by the names your product reads them under and with values of your "
        "own. The walk closes no build and stops none: what a person could not do comes back to you once.",
        f"{STEPS_HEADER}\n{steps}\n{told['values']}",
    ]


def read_walk(root: Path | str) -> Optional[List[Any]]:
    """The walk as the Writer wrote it; ``None`` when there is none to read."""
    try:
        data = json.loads((Path(root) / CLOSE_DECLARATION_RELPATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    steps = data.get(WALK) if isinstance(data, dict) else None
    return steps if isinstance(steps, list) and steps else None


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
        f'The page showed: "{brief(gave.get("text") or "", SHOWN_CHARS)}".',
        "Its buttons: " + (", ".join(str(b) for b in gave.get("buttons") or []) or "none") + ".",
        "Its fields: " + (", ".join(f"{f.get('label')} ({f.get('type')})" for f in gave.get("fields") or []) or "none") + ".",
    ]
    if gave.get("errors"):
        parts.append("The page reported: " + "; ".join(str(e) for e in gave["errors"][:5]) + ".")
    if gave.get("refused_calls"):
        parts.append("Calls of the page that were refused: " + ", ".join(str(c) for c in gave["refused_calls"][:8]) + ".")
    return " ".join(parts)


def met(hand: Hand, steps: Sequence[Any], clock: Callable[[], float] = time.monotonic) -> List[str]:
    """Do the walk and say what a person met that the walk did not expect, as facts. A
    step that could not be done ends it: the steps after it rest on it."""
    steps = list(steps)[:MOST_STEPS]
    begun = bool(steps) and isinstance(steps[0], dict) and steps[0].get("do") == "start"
    facts: List[str] = []
    end = clock() + TIME_S
    for at, step in enumerate(steps if begun else [START, *steps], 1 if begun else 0):
        where = _named(at, step)
        if clock() > end:
            return [*facts, f"{where} was not begun: the walk had taken {TIME_S:.0f} seconds. {LEFT_OUT}"]
        if isinstance(step, dict) and isinstance(step.get("times"), int) and step["times"] > MOST_TIMES:
            return [*facts, f"{where} could not be done: a walk does one step at most {MOST_TIMES} times. {LEFT_OUT}"]
        try:
            gave = hand.do(step)
        except StepRefused as exc:
            if isinstance(exc.__cause__, BrowserFailed):
                raise NoLook(str(exc)) from exc
            return [*facts, f"{where} could not be done: {exc}. {LEFT_OUT}"]
        if gave.get("started") is False:
            return [*facts, f"{where}: the product did not start: {brief(gave.get('why'), SHOWN_CHARS)}. {LEFT_OUT}"]
        if step["do"] == "page" and gave.get("stopped"):
            return [*facts, f"{where}, {_on_the_page(step, gave)} {LEFT_OUT}"]
        if step["do"] == "shows" and not gave["so"]:
            facts.append(f"{where}: what the walk says is not so on the running product: {gave['measured']}")
    return facts


def seen(root: Path | str, receipt: BuildReceipt, opener: Optional[Callable[[], Any]] = None) -> List[str]:
    """What the Writer's walk met on the built product, as facts for him; nothing when the
    plan names no page and he wrote no walk. ``opener`` gives the running product."""
    root = Path(root)
    route, steps = page_route(root), read_walk(root)
    if steps is None:
        return [f'The plan names a page ({route}) and the close declaration has no "{WALK}": nobody has opened a page of this product.'] if route else []
    if route and not any(isinstance(step, dict) and step.get("do") == "page" for step in steps):
        return [f'The "{WALK}" has no page step: no page of the product was opened ({route} is the page the plan names).']
    if opener is None:
        plan = parse_plan((root / PLAN_JSON_RELPATH).read_bytes())
        opener = lambda: inspection_round.open_product(root, receipt, plan, {})  # noqa: E731 - the one way in
    try:
        with opener() as live:
            return met(Hand(live, {}, root), steps)
    except Exception as exc:  # noqa: BLE001 - a walk the Factory could not do is no fact about the build
        logger.warning("the walk was not done: %s: %s", type(exc).__name__, exc)
        return []

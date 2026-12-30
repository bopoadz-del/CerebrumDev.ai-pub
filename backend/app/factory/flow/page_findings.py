"""What the Writer's walk shows of the pages beside what he asked of it: a report, and nothing more.

``page_walk`` does the walk in a real browser and hands every page here as it stood, with
what the page's own calls were answered and the files it gave to keep. Four things are
counted, from the running product and the plan; the product's code is never read:

- a decision that the plan asks again after a correction, and whether its control was there;
- a record's internal id (the plan types it ``id_ref``) that a person reads on a page or in a file;
- a field that a page forgets when its reader comes back to it;
- an answer of the question box that names other records than the list it was asked about.

Each is a fact. Whether one is the product's fault, and by which rule, the Architect says in
step 8 (``fault_sorting``); only then does it hold a build and reach the Writer. What no step tried is told as not tried.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.factory.flow.moments import moment
from app.factory.flow.work_plan import PlannedRoute, WorkPlan, corrected_answers

NAME = "PAGE_FINDINGS.json"
AGAIN, IDS, RELOAD, QUESTION = "asked_again", "internal_id", "after_a_reload", "question_and_list"
CHECKS = (AGAIN, IDS, RELOAD, QUESTION)
#: An id shorter than this stands on many pages by chance, as a number of something else.
SHORT = 5
#: A record is told from the others by a value this long at least.
TELLS = 3


def stands_in(value: str, text: str) -> bool:
    """Whether *value* stands in *text* as a word of its own."""
    return re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", text) is not None


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, Mapping):
        value = list(value.values())
    if isinstance(value, list):
        for one in value:
            yield from _strings(one)
    elif isinstance(value, str):
        yield value


def _lists(body: Any) -> Iterable[List[Dict[str, Any]]]:
    """The lists of records in an answer: the answer itself, or one of its fields."""
    for one in [body, *(body.values() if isinstance(body, dict) else ())]:
        if isinstance(one, list) and one and all(isinstance(row, dict) for row in one):
            yield one


def _told_apart_by(answers: List[List[Dict[str, Any]]], page: str, ids: Mapping[str, Any], states: Set[str]) -> List[str]:
    """The fields by which a reader tells the records of these lists apart: in each list every
    record has its own value, a record keeps it from one list to the next, it is no moment, no
    internal id and no state, and the page shows one."""
    rows = [row for answer in answers for row in answer]
    if max(len(answer) for answer in answers) < 2:
        return []  # one record alone does not show what sets it apart
    own = [name for name in rows[0] if all(str(row.get(name)) in ids for row in rows) and _each_its_own(name, answers)]
    return [
        name for name in rows[0]
        if all(isinstance(v, str) and len(v) >= TELLS and moment(v) is None and v not in ids and v.lower() not in states
               for v in (row.get(name) for row in rows))
        and _each_its_own(name, answers)
        and all(len({(row[key], row[name]) for row in rows}) == len({row[key] for row in rows}) for key in own)
        and any(stands_in(row[name], page) for row in rows)
    ]


def _each_its_own(name: str, answers: List[List[Dict[str, Any]]]) -> bool:
    return all(len({str(row[name]) for row in answer}) == len(answer) for answer in answers)


class Watch:
    """Looks on while the walk is done, and says at the end what it saw."""

    def __init__(self, plan: WorkPlan, walk: Sequence[Any] = ()) -> None:
        self.answers = corrected_answers(plan)
        self.asked = {key for step in walk if isinstance(step, Mapping) for key in step.get("tries") or []}
        self.states = {state.name.lower() for record in plan.records for state in record.states}
        self.refused = ""  # the last call that was to change something, when it was refused
        self.routes: List[Tuple[re.Pattern, PlannedRoute]] = [
            (re.compile("/".join(re.escape(part) if not part.startswith("{") else "[^/]+" for part in route.path.split("/")) + "/?"), route)
            for route in plan.routes
        ]
        self.ids: Dict[str, str] = {}  # each internal id the product answered with, and the field of the plan it is
        self.read: List[Tuple[str, str]] = []  # what a person read, and where
        self.lists: Dict[str, List[List[Dict[str, Any]]]] = {}  # each list a call was answered with, by the call
        self.pages: Dict[str, Tuple[str, List[Mapping[str, Any]]]] = {}  # each step's page and answers, by its name
        self.unread: List[str] = []
        self.found: List[Dict[str, Any]] = []
        self.tried: Dict[str, int] = dict.fromkeys(CHECKS, 0)
        self.taken_again: set = set()
        self.not_tried: List[str] = []

    def page(self, where: str, step: Mapping[str, Any], gave: Mapping[str, Any], heard: Mapping[str, Any]) -> None:
        text, replies = str(gave.get("text") or ""), list(heard.get("replies") or [])
        self.read.append((where, text))
        for saved in heard.get("saved") or []:
            if saved.get("text") is None:
                self.unread.append(f"{where}: the file {saved.get('name')!r} holds no words that could be read")
            else:
                self.read.append((f"{where}, in the file {saved.get('name')!r}", saved["text"]))
        before = self.refused
        for reply in replies:
            self._learn(reply)
        self.pages[str(step.get("name") or "")] = (text, replies)
        self._asked_again(where, step, gave, before)
        self._reloaded(where, step, gave)
        if step.get("same_records_as") and not gave.get("stopped"):
            self._question(where, str(step["same_records_as"]), replies)

    def _learn(self, reply: Mapping[str, Any]) -> None:
        method, path, body = reply.get("method"), str(reply.get("path") or ""), reply.get("body")
        if method != "GET":
            self.refused = f"{method} {path} answered {reply['status']}" if reply.get("status", 0) >= 400 else ""
        route = next((r for pattern, r in self.routes if r.method.value == method and pattern.fullmatch(path)), None)
        for row in body if isinstance(body, list) else [body]:
            for name, kind in route.reply_types.items() if route is not None and isinstance(row, dict) else ():
                value = row.get(name)
                if kind == "id_ref" and isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
                    self.ids.setdefault(str(value), f"{name} of {route.key()}")
        for rows in _lists(body):
            self.lists.setdefault(f"{method} {path}", []).append(rows)

    def _tell(self, check: str, where: str, says: str, **more: Any) -> None:
        self.found.append({"check": check, "where": where, "says": says, **more})

    def _asked_again(self, where: str, step: Mapping[str, Any], gave: Mapping[str, Any], refused: str) -> None:
        for key in dict.fromkeys(step.get("tries") or []):
            if key not in self.answers:
                continue
            self.tried[AGAIN] += 1
            self.taken_again.add(key)
            if gave.get("stopped"):
                self._tell(AGAIN, where, about=key, says=f"{self.answers[key]} On the page this could not be done: {gave['stopped']}"
                           + (f" But the last change before it was refused ({refused}), so the decision may not have been due." if refused else ""))

    def _reloaded(self, where: str, step: Mapping[str, Any], gave: Mapping[str, Any]) -> None:
        if not step.get("reload"):
            return
        now: Dict[str, List[Any]] = {}
        for field in gave.get("fields") or []:
            now.setdefault(field.get("label"), []).append(field.get("value"))
        for field in gave.get("before") or []:
            said = field.get("value")
            if said in ("", "false", None):
                continue
            self.tried[RELOAD] += 1
            if said not in now.get(field.get("label"), []):
                held = ", ".join(repr(v) for v in now.get(field.get("label"), [])) or "no such field"
                self._tell(RELOAD, where, about=str(field.get('label')), says=f"the field {field.get('label')!r} held {said!r}; after the page was loaded again it holds {held}")

    def _question(self, where: str, listed: str, replies: List[Mapping[str, Any]]) -> None:
        """The records an answer names against those the list showed. The answer is what the calls
        of this step were answered, without the call that fills the list."""
        page, before = self.pages.get(listed, ("", []))
        calls = {f"{reply.get('method')} {reply.get('path')}": reply for reply in before if any(True for _ in _lists(reply.get("body")))}
        said = " ".join(s for r in replies if f"{r.get('method')} {r.get('path')}" not in calls for s in _strings(r.get("body")))
        tried = False
        for call in calls if said else ():
            shown = [set(rows[0]) for rows in _lists(calls[call].get("body"))]  # one call may list records of several kinds
            answers = [rows for rows in self.lists[call] if set(rows[0]) in shown]
            names = _told_apart_by(answers, page, self.ids, self.states)
            if not names:
                continue
            tried = True
            rows = list({row[names[0]]: row for answer in answers for row in answer}.values())

            def named(text: str) -> List[str]:
                return [row[names[0]] for row in rows if any(stands_in(row[name], text) for name in names)]

            on_page, in_answer = named(page), named(said)
            only_answer, only_page = [n for n in in_answer if n not in on_page], [n for n in on_page if n not in in_answer]
            if only_answer or only_page:
                self._tell(QUESTION, where, about=listed, says="; ".join([
                    *([f"the answer names {', '.join(only_answer)}, which the list of {listed!r} does not show"] if only_answer else []),
                    *([f"the list of {listed!r} shows {', '.join(only_page)}, which the answer does not name"] if only_page else [])]))
        if tried:
            self.tried[QUESTION] += 1
        else:
            self.not_tried.append(f"{where}: the answer could not be set beside the list of {listed!r}: no call of the page shows which records either holds")

    def report(self) -> Dict[str, Any]:
        """What was found, how often each thing was tried, and what was not."""
        found, tried = list(self.found), {**self.tried, IDS: len(self.ids)}
        for value, field in self.ids.items():
            places = [where for where, text in self.read if stands_in(value, text)]
            if places:
                found.append({"check": IDS, "where": places[0], "says": f"a person reads {value!r}, the {field}", "about": field, "times": len(places),
                              "may_be_chance": len(value) < SHORT})
        left = [
            f"{line} {'The walk ended before the step that takes it' if key in self.asked else 'No step of the walk takes it on a page'}"
            for key, line in self.answers.items() if key not in self.taken_again
        ]
        none = {IDS: "no call of a page was answered with an internal id", RELOAD: "no page with a filled field was loaded again",
                QUESTION: "no answer of a question box was set beside a list"}
        left += [f"{check}: {why}" for check, why in none.items() if not tried[check]]
        return {
            "found": found, "tried": tried, "not_tried": [*left, *self.not_tried, *self.unread],
            "counts": {check: sum(one["check"] == check for one in found) for check in CHECKS},
            "ids_that_may_be_chance": sum(bool(one.get("may_be_chance")) for one in found),
        }


def write(path: Path, watch: Watch) -> None:
    path.write_text(json.dumps(watch.report(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load(qa_root: Path | str) -> Optional[Dict[str, Any]]:
    """The findings of the last walk that was done, or nothing."""
    path = Path(qa_root) / NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

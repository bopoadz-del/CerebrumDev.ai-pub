"""What an inspector may do to a running product, as data: each step is one JSON object,
code does it and keeps what came of it under the step's name.

``Hand`` does steps on one ``LiveProduct``. A later step takes a value out of an earlier
one by writing ``{{<step>.<path>}}``. A ``shows`` step compares what a step gave with
what is expected, so the same list of steps can be done again from a clean start and
says by itself whether the same thing happened (``replay``). No step runs a command.
"""

from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Container, Dict, Iterable, List, Mapping, Sequence, Tuple

from app.factory.flow.live_page import SIZES, BrowserFailed
from app.factory.flow.live_product import DidNotStart, LiveProduct, NotAsked
from app.factory.flow.llm import CallStopped
from app.factory.flow.outside import BEHAVIOURS

MOST_TIMES = 500
MOST_TOGETHER = 20
MAIL_WAIT_S = 6.0
#: What each step may hold beside ``do`` and ``name``.
STEPS: Dict[str, frozenset] = {
    "start": frozenset({"settings"}),
    "restart": frozenset(),
    "send": frozenset({"as", "method", "path", "query", "json", "form", "files", "headers", "times"}),
    "together": frozenset({"steps"}),
    "page": frozenset({"as", "size", "path", "steps", "picture", "reload"}),
    "mail": frozenset({"at_least"}),
    "outside": frozenset(),
    "service": frozenset({"mail", "web"}),
    "read": frozenset({"file"}),
    "shows": frozenset({"step", "field", "equals", "not_equals", "contains", "lacks", "more_than", "less_than", "count", "there"}),
}
_WHOLE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
#: What no request carries in a file's name.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PART = re.compile(r"\[[^\]]*\]|[^.\[\]]+")


class StepRefused(ValueError):
    """A step that cannot be done as it is written; the message says why."""


class _Missing:
    def __repr__(self) -> str:
        return "nothing"


MISSING = _Missing()


def names_in(value: Any) -> List[str]:
    """What every ``{{...}}`` in *value* names, in order."""
    if isinstance(value, dict):
        return [name for one in value.values() for name in names_in(one)]
    if isinstance(value, list):
        return [name for one in value for name in names_in(one)]
    return _WHOLE.findall(value) if isinstance(value, str) else []


def step_of(words: str, done: Iterable[str]) -> str:
    """The step that *words* take a value from. A name may hold a dot itself: the longest
    name that was done is the one meant."""
    return next((name for name in sorted(done, key=len, reverse=True) if words.startswith(f"{name}.")), words.partition(".")[0])


def _in_list(rows: Sequence[Any], part: str) -> Any:
    """One of a list: by its place, by ``[field=value]``, or a page's field by its label."""
    if re.fullmatch(r"-?\d+", part):
        at = int(part)
        return rows[at] if -len(rows) <= at < len(rows) else MISSING
    if part.startswith("[") and "=" in part:
        name, _, value = part[1:-1].partition("=")
        return next((r for r in rows if isinstance(r, dict) and str(r.get(name.strip())) == value.strip()), MISSING)
    return next((r for r in rows if isinstance(r, dict) and part in (r.get("label"), r.get("name"))), MISSING)


def take_out(value: Any, path: str) -> Any:
    """What stands at *path* in *value*, or ``MISSING``."""
    for part in _PART.findall(path):
        if isinstance(value, dict):
            value = value.get(part.strip("[]"), MISSING)
        elif isinstance(value, list):
            value = _in_list(value, part)
        else:
            return MISSING
        if value is MISSING:
            return MISSING
    return value


def _number(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _same(one: Any, other: Any) -> bool:
    if one == other:
        return True
    a, b = _number(one), _number(other)
    return a is not None and a == b


def _size(value: Any) -> int:
    return len(value) if isinstance(value, (list, dict, str)) else -1


def _holds(value: Any, wanted: Any) -> bool:
    if isinstance(value, list):
        return any(_same(one, wanted) or (isinstance(one, str) and str(wanted) in one) for one in value)
    return value is not MISSING and str(wanted) in str(value)


def _than(value: Any, wanted: Any, right: Callable[[float, float], bool]) -> bool:
    a, b = _number(value), _number(wanted)
    return a is not None and b is not None and right(a, b)


COMPARES: Dict[str, Callable[[Any, Any], bool]] = {
    "equals": lambda v, w: v is not MISSING and _same(v, w),
    "not_equals": lambda v, w: v is not MISSING and not _same(v, w),
    "contains": _holds,
    "lacks": lambda v, w: v is not MISSING and not _holds(v, w),
    "more_than": lambda v, w: _than(v, w, lambda a, b: a > b),
    "less_than": lambda v, w: _than(v, w, lambda a, b: a < b),
    "count": lambda v, w: _same(_size(v), w),
    "there": lambda v, w: (v is not MISSING) is bool(w),
}


def _one_of(value: Any, words: Container[str]) -> bool:
    """Whether *value* is one of *words*; a list or an object where a word belongs is not."""
    return isinstance(value, str) and value in words


def check_step(step: Any, *, inside: bool = False) -> str:
    """Why *step* is no step, or an empty string."""
    if not isinstance(step, dict) or not _one_of(step.get("do"), STEPS):
        return f"\"do\" is one of {', '.join(sorted(STEPS))}"
    do = step["do"]
    name = step.get("name")
    if do != "shows" and (not isinstance(name, str) or not name.strip()):
        return f"a {do} step needs a \"name\""
    strange = sorted(set(step) - STEPS[do] - {"do", "name"})
    if strange:
        return f"a {do} step does not take {', '.join(strange)}"
    if inside and do != "send":
        return "only send steps are done together"
    if do == "send" and not (isinstance(step.get("path"), str) and isinstance(step.get("method"), str)):
        return "a send step needs a \"method\" and a \"path\""
    if do == "send" and not (isinstance(step.get("times", 1), int) and 1 <= step.get("times", 1) <= MOST_TIMES):
        return f"\"times\" is a whole number from 1 to {MOST_TIMES}"
    if do == "page" and not _one_of(step.get("size"), SIZES):
        return f"a page step needs a \"size\": {' or '.join(SIZES)}"
    if do == "page" and not isinstance(step.get("steps", []), list):
        return "the \"steps\" of a page are a list"
    if do == "page" and not isinstance(step.get("reload", False), bool):
        return "\"reload\" is true or false"
    if do == "service" and any(not _one_of(step[k], BEHAVIOURS) for k in ("mail", "web") if k in step):
        return f"a service is one of {', '.join(BEHAVIOURS)}"
    if do == "together":
        parts = step.get("steps")
        if not isinstance(parts, list) or not 2 <= len(parts) <= MOST_TOGETHER:
            return f"together needs 2 to {MOST_TOGETHER} send steps"
        return next((why for why in (check_step(part, inside=True) for part in parts) if why), "")
    if do == "shows":
        asked = [k for k in COMPARES if k in step]
        if len(asked) != 1 or not isinstance(step.get("step"), str) or not isinstance(step.get("field"), str):
            return f"a shows step needs \"step\", \"field\" and one of {', '.join(COMPARES)}"
    return ""


class Hand:
    """Does steps on one running product and keeps what each gave, by its name."""

    def __init__(self, live: LiveProduct, files: Mapping[str, str], root: Path) -> None:
        self.live, self.files, self.root = live, files, Path(root)
        self.gave: Dict[str, Any] = {}

    def _fill(self, value: Any, more: Mapping[str, Any]) -> Any:
        """*value* with every ``{{...}}`` in it replaced by what it names."""
        if isinstance(value, dict):
            return {k: self._fill(v, more) for k, v in value.items()}
        if isinstance(value, list):
            return [self._fill(v, more) for v in value]
        if not isinstance(value, str):
            return value
        whole = _WHOLE.fullmatch(value.strip())
        if whole:
            return self._named(whole.group(1), more)
        return _WHOLE.sub(lambda m: str(self._named(m.group(1), more)), value)

    def _named(self, words: str, more: Mapping[str, Any]) -> Any:
        places = {**self.live.places(), **more}
        if words in places:
            return places[words]
        step = step_of(words, self.gave)
        path = words[len(step) + 1:]
        if step not in self.gave:
            raise StepRefused(f"{{{{{words}}}}} names the step {step!r}, which was not done since the last start")
        found = take_out(self.gave[step], path)
        if found is MISSING:
            raise StepRefused(f"{{{{{words}}}}} is not in what the step {step!r} gave")
        return found

    def do(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        """Do one step; what came of it. A step that cannot be done is ``StepRefused``."""
        why = check_step(step)
        if why:
            raise StepRefused(why)
        try:
            gave = getattr(self, f"_{step['do']}")(step)
        except CallStopped:
            raise
        except (NotAsked, BrowserFailed) as exc:
            raise StepRefused(str(exc)) from exc
        except StepRefused:
            raise
        except Exception as exc:  # his to write again; it ends no inspection
            raise StepRefused(f"{type(exc).__name__}: {brief(exc, 300)}") from exc
        if step.get("name"):
            self.gave[step["name"]] = gave
        return gave

    # ---- one method for each kind of step; none decides anything

    def _start(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        settings = self._fill(step.get("settings") or {}, {})
        self.gave.clear()
        try:
            return self.live.clean_start(settings)
        except DidNotStart as exc:
            return {"started": False, "why": str(exc)}

    def _restart(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            return self.live.restart()
        except DidNotStart as exc:
            return {"started": False, "why": str(exc)}

    def _one(self, step: Mapping[str, Any], more: Mapping[str, Any]) -> Dict[str, Any]:
        asked = self._fill({k: v for k, v in step.items() if k not in ("do", "name", "times")}, more)
        return self.live.send(
            str(asked.get("as") or ""), asked["method"], asked["path"], query=asked.get("query"), body=asked.get("json"),
            form=asked.get("form"), files=_carried(asked.get("files")), headers=asked.get("headers"),
        )

    def _send(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        times = step.get("times", 1)
        if times == 1:
            return self._one(step, {"n": 1})
        every = [self._one(step, {"n": n}) for n in range(1, times + 1)]
        counted: Dict[str, int] = {}
        for one in every:
            counted[str(one["status"])] = counted.get(str(one["status"]), 0) + 1
        return {"times": times, "statuses": counted, "all": every, **every[-1]}

    def _together(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        parts = step["steps"]
        ready = threading.Barrier(len(parts))

        def one(part: Mapping[str, Any]) -> Dict[str, Any]:
            ready.wait(30)
            return self._one(part, {"n": 1})

        with ThreadPoolExecutor(max_workers=len(parts)) as pool:
            answers = list(pool.map(one, parts))
        self.gave.update({part["name"]: answer for part, answer in zip(parts, answers)})
        counted: Dict[str, int] = {}
        for answer in answers:
            counted[str(answer["status"])] = counted.get(str(answer["status"]), 0) + 1
        return {"statuses": counted, "all": answers}

    def _page(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        asked = self._fill({k: v for k, v in step.items() if k not in ("do", "name")}, {})
        return self.live.page(
            str(asked.get("as") or ""), asked["size"], asked.get("path"), steps=asked.get("steps") or [], picture=bool(asked.get("picture")),
            **({"reload": True} if asked.get("reload") else {}),
        )

    def _mail(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        assert self.live.outside is not None
        kept = self.live.outside.messages(at_least=int(step.get("at_least", 1)), wait_s=MAIL_WAIT_S)
        return {"messages": kept, "number": len(kept)}

    def _outside(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        assert self.live.outside is not None
        return {"sent": self.live.outside.sent()}

    def _service(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        assert self.live.outside is not None
        self.live.outside.behave(mail=step.get("mail", ""), web=step.get("web", ""))
        return {"mail": self.live.outside.mail, "web": self.live.outside.web}

    def _read(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        name = str(step.get("file") or "")
        if name in self.files:
            return {"text": self.files[name]}
        path = (self.root / name).resolve()
        if self.root.resolve() not in path.parents or not path.is_file():
            raise StepRefused(f"the product has no file {name!r}")
        return {"text": path.read_text(encoding="utf-8", errors="replace")}

    def _shows(self, step: Mapping[str, Any]) -> Dict[str, Any]:
        if step["step"] not in self.gave:
            raise StepRefused(f"shows names the step {step['step']!r}, which was not done since the last start")
        value = take_out(self.gave[step["step"]], step["field"])
        compare = next(k for k in COMPARES if k in step)
        return {
            "so": COMPARES[compare](value, self._fill(step[compare], {})),
            "measured": f"{step['step']}: {step['field']} is {brief(value)}",
        }


def _carried(files: Any) -> Any:
    """The files of a request as they are sent. A file name that holds what no request can carry
    is refused: sent, it would read as the product giving no answer."""
    for field, one in (files or {}).items():
        if isinstance(one, Mapping) and _CONTROL.search(str(one.get("filename", field))):
            raise StepRefused(f"the file name of {field!r} holds a character no request can carry")
    return files


def brief(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit] + " ..."


def replay(hand: Hand, steps: Sequence[Mapping[str, Any]]) -> Tuple[bool, str, List[str]]:
    """Do *steps* again from a clean start. Whether every ``shows`` in them holds again,
    why not, and what each measured."""
    measured: List[str] = []
    # A start that fails or a page that lacks a button may itself be what was found.
    looked_at = {(step.get("step"), step.get("field")) for step in steps if step.get("do") == "shows"}
    for at, step in enumerate(steps, 1):
        try:
            gave = hand.do(step)
        except StepRefused as exc:
            return False, f"step {at} could not be done again: {exc}", measured
        if gave.get("started") is False and (step.get("name"), "started") not in looked_at:
            return False, f"step {at}: {gave['why']}", measured
        if gave.get("stopped") and (step.get("name"), "stopped") not in looked_at:
            return False, f"step {at}, on the page: {gave['stopped']}", measured
        if step["do"] == "shows":
            measured.append(gave["measured"])
            if not gave["so"]:
                return False, f"it did not happen again: {gave['measured']}", measured
    return True, "", measured

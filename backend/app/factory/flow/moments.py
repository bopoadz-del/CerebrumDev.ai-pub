"""A date or a time of a sample, told from the day it is sent.

A plan is written once and its tests run on another day, again and again. A sample with a
fixed date is then in the wrong week: a rule that something must have waited, or may not be
in the future, refuses a right product or has to be left out. ``{"day": -8}`` says "eight
days before the day of the test" and is true on every day.

The sealed test module is one file by itself, so ``qa_gen`` puts the source of these three
functions into it: what the plan check accepts here is what the tests send there.
"""

from __future__ import annotations

import inspect
from datetime import datetime, time, timedelta, timezone


def at(value, type_name, now):
    """``value`` as it is sent when it is ``now``: a relative form of a date or datetime field
    as text, at most ten years away, anything else as it is. ValueError when the form is not one of
    {"day": n}, {"day": n, "time": "10:30"} (a datetime only, UTC)."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now carries no time zone")
    if type_name not in ("date", "datetime") or not isinstance(value, dict):
        return value
    if "day" not in value or set(value) - {"day", "time"} or (type_name == "date" and "time" in value):
        raise ValueError(value)
    if type(value["day"]) is not int or abs(value["day"]) > 3660:
        raise ValueError(value)
    day = now.astimezone(timezone.utc) + timedelta(days=value["day"])
    if type_name == "date":
        return day.date().isoformat()
    if "time" in value:
        clock = time.fromisoformat(value["time"]) if isinstance(value["time"], str) else None
        if clock is None or clock.tzinfo is not None:
            raise ValueError(value)
        day = datetime.combine(day.date(), clock, tzinfo=timezone.utc)
    return day.isoformat()


def resolved(fields, types, now):
    """A request as it is sent when it is ``now``; ``types`` is the plan's type of each field."""
    return {name: at(value, types.get(name), now) for name, value in fields.items()}


def moment(text):
    """The moment a written datetime means, one without a zone read as UTC; None when it is none."""
    try:
        read = datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return read.replace(tzinfo=timezone.utc) if read is not None and read.tzinfo is None else read


def fits(value, type_name) -> bool:
    """Whether ``value`` is a relative form that the tests can send for the type."""
    try:
        return isinstance(value, dict) and isinstance(at(value, type_name, datetime(2000, 1, 1, tzinfo=timezone.utc)), str)
    except ValueError:
        return False


def today_line() -> str:
    """The day, for whoever writes or reads a plan."""
    return f"Today is {datetime.now(timezone.utc).date().isoformat()}."


def source() -> str:
    """The functions as the sealed module carries them."""
    return "\n\n".join(inspect.getsource(function) for function in (at, resolved, moment))

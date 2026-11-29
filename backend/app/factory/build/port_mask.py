"""The round's own grading port, in a text two rounds are compared on.

The grading boot takes a fresh port each round. A failure that quotes the
address it was graded on would otherwise never equal the same failure one
round later. Two things are done here, and neither rewrites a finding:
``mask_port`` makes the comparison key, and ``cut_for_port`` decides where a
long failure text is cut so that the cut does not depend on the port.
"""

from __future__ import annotations

from typing import Any, List, Optional

#: Stands in a comparison key where the round's own port number stood.
PORT_MARK = "<grader-port>"

#: What one whole quote of the round's port counts as when a text is cut. A
#: fixed width, so two rounds whose ports have different numbers of digits
#: are cut after the same words.
PORT_WIDTH = 5


def _whole_quotes(text: str, mark: str) -> List[int]:
    """Where ``mark`` stands in ``text`` as a whole number (no digit either
    side), left to right."""
    found: List[int] = []
    at = text.find(mark)
    while at >= 0:
        end = at + len(mark)
        whole = not text[at - 1:at].isdigit() and not text[end:end + 1].isdigit()
        if whole:
            found.append(at)
        # The search always moves on: no change to the rule above can stall it.
        at = text.find(mark, end if whole else at + 1)
    return found


def mask_port(text: Any, port: Optional[int]) -> str:
    """``text`` with ``port`` replaced by ``PORT_MARK`` wherever it stands as
    a whole number (no digit either side). ``text`` unchanged when no port is
    known (None, or 0, which no boot grades on)."""
    text = str(text)
    if not port:
        return text
    mark = str(int(port))
    out: List[str] = []
    start = 0
    for at in _whole_quotes(text, mark):
        out.append(text[start:at])
        out.append(PORT_MARK)
        start = at + len(mark)
    out.append(text[start:])
    return "".join(out)


def _up_to(piece: str, room: int) -> str:
    """The first ``room`` characters of ``piece``, less any number the limit
    falls inside: a number is never split. So what is kept never ends in
    digits that go on in the text, digits a later reading of the kept text
    alone would take for a whole number of their own (the port's, when they
    happen to be its digits)."""
    if room >= len(piece):
        return piece
    room = max(0, room)
    if room and piece[room - 1].isdigit() and piece[room].isdigit():
        while room and piece[room - 1].isdigit():
            room -= 1
    return piece[:room]


def cut_for_port(text: Any, port: Optional[int], chars: int) -> str:
    """The start of ``text``, as long as ``chars`` allows, cut where the
    round's ``port`` cannot change the cut: each whole quote of the port
    counts as ``PORT_WIDTH`` characters whatever its digits, a quote the
    limit falls inside is kept whole, and any other number the limit falls
    inside is left out whole. So the same failure on two ports is cut after
    the same words, the port stands whole in the kept text exactly where it
    stood whole in the text, and what is kept is always the run's own text
    from its first character. With no port known this is ``text[:chars]``."""
    text = str(text)
    if not port:
        return text[:chars]
    mark = str(int(port))
    out: List[str] = []
    used = 0
    start = 0
    for at in _whole_quotes(text, mark):
        piece = text[start:at]
        if used + len(piece) >= chars:
            out.append(_up_to(piece, chars - used))
            return "".join(out)
        out.append(piece)
        out.append(mark)
        used += len(piece) + PORT_WIDTH
        start = at + len(mark)
        if used >= chars:
            return "".join(out)
    out.append(_up_to(text[start:], chars - used))
    return "".join(out)

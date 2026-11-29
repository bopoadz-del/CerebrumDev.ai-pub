"""The round's own grading port, masked in a text two rounds are compared on.

The grading boot takes a fresh port each round. A failure that quotes the
address it was graded on would otherwise never equal the same failure one
round later. Only a comparison key is made here: no finding is rewritten.
"""

from __future__ import annotations

from typing import Any, List, Optional

#: Stands in a comparison key where the round's own port number stood.
PORT_MARK = "<grader-port>"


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
    while True:
        at = text.find(mark, start)
        if at < 0:
            out.append(text[start:])
            return "".join(out)
        end = at + len(mark)
        whole = not text[at - 1:at].isdigit() and not text[end:end + 1].isdigit()
        out.append(text[start:at])
        out.append(PORT_MARK if whole else mark)
        start = end

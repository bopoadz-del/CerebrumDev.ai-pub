"""Recording-only: the grader's whole exchange, round by round.

``grade.json`` is overwritten each round, so the hand-offs between writer
and grader -- what the grader was shown, what it was asked, what it replied
verbatim, what was handed to the writer -- were not reconstructible from the
record. This appender writes one JSON line per grade round to
``<root>/grader_exchange.jsonl``:

* the round index (1-based line number of this append),
* the build level the grade ran under ("" when the caller declared none),
* the rendered-product file list with sizes and the withheld map,
* the shown customer brief text,
* every Layer-2 call: the exact messages sent and the raw reply received,
  per question group, with the questions asked and the ones not asked and
  why,
* the full grade record for the round,
* the findings handed to the writer, with their stable keys.

It only records: it never reads the file to decide anything, and a write
failure is logged by the caller, never raised into the grade.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Union

EXCHANGE_JSONL = "grader_exchange.jsonl"
SCHEMA = "grader_exchange.v1"


def exchange_path(root: Union[Path, str]) -> Path:
    return Path(root) / EXCHANGE_JSONL


def _round_index(path: Path) -> int:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return sum(1 for _ in fh) + 1
    except OSError:
        return 1


def append_exchange(root: Union[Path, str], entry: Mapping[str, Any]) -> int:
    """Append one round entry; returns the round index it was written as."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = exchange_path(root)
    record = dict(entry)
    record["schema"] = SCHEMA
    record["round"] = _round_index(path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, default=str, sort_keys=True) + "\n")
    return record["round"]


def read_exchange(root: Union[Path, str]) -> List[Dict[str, Any]]:
    """Every recorded round, in order. A missing or broken file is no
    rounds, never an error the reader must guess about."""
    path = exchange_path(root)
    if not path.is_file():
        return []
    rounds: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                rounds.append(parsed)
    return rounds

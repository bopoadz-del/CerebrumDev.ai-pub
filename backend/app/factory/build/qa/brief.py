"""``qa_brief.v1``: the Testing List and the Grading List of ONE build.

The Architect LLM writes the lists (step 6). This module holds no list
content and chooses nothing: it checks the SHAPE of what the LLM wrote
(unique ids, every entry names a capability, every probe kind is one the
Tester can run), stores it where the Writer cannot reach
it, and reads it back. The ids it returns are the ONLY source of pass and
fail on behaviour (``brief_gates``).

Shape::

    {"schema": "qa_brief.v1", "level": "<level id>",
     "testing_list": [{"id", "capability_id", ...probe fields...}],
     "grading_list": [{"id", "capability_id", "question"}]}
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, FrozenSet, List, Optional, Tuple

SCHEMA = "qa_brief.v1"
BRIEF_FILE = "QA_BRIEF.json"
RECEIPTS_FILE = "QA_RECEIPTS.json"
RECEIPTS_SCHEMA = "qa_receipts.v1"
VERDICTS = ("PASS", "FAIL", "ERROR")
# The probe kinds the Tester can run (contract 5). A probe of any other kind
# is refused; the lists themselves have no size cap (coverage rules them).
PROBE_KINDS = ("http", "reload", "ui")


class QABriefError(ValueError):
    """The QA brief is not a valid ``qa_brief.v1``; the message names why."""


class BlindRuleBreach(QABriefError):
    """The QA root is a place the Writer's confinement may be granted."""


def _overlaps(granted: Path, target: Path) -> bool:
    g = Path(os.path.realpath(granted))
    return g == target or g in target.parents or target in g.parents


def _writer_can_reach(root: Path, workspace: Path) -> Optional[Path]:
    """The first path the coding agent's spawn may be granted (for any role,
    in the build of ``workspace``) that equals, contains or sits inside
    ``root``; ``None`` when the Writer cannot reach ``root`` at all.

    Everything the spawn's confinement grants (``agent_confine.
    confinement_grants``) is tested, from the same sources the spawn reads:
    the read-write roots (``runner.agent_rw_roots_for``), the pass's scratch
    (a fresh ``WRITER_SCRATCH_PREFIX`` directory under
    ``codewhale_worker.scratch_base``) and the read-execute paths
    (``agent_confine.system_rx_paths`` of ``coder_session.
    agent_cli_executable``)."""
    from app.factory.build.agent_confine import system_rx_paths
    from app.factory.build.codewhale_worker import WRITER_SCRATCH_PREFIX, scratch_base
    from app.factory.build.coder_session import agent_cli_executable
    from app.factory.build.runner import agent_rw_roots_for

    target = Path(os.path.realpath(root))
    for granted in (*agent_rw_roots_for(workspace), *system_rx_paths(agent_cli_executable())):
        if _overlaps(Path(granted), target):
            return Path(granted)
    base = Path(os.path.realpath(scratch_base()))
    if target == base or target in base.parents:
        return base
    if base in target.parents:
        first = target.relative_to(base).parts[0]
        if first.startswith(WRITER_SCRATCH_PREFIX):
            return base / first
    return None


def qa_root(workspace: Any) -> Path:
    """Where the QA files live: the grader's own root
    (``grader.default_grader_root``), a sibling of the Writer's workspace
    and never inside it (the grader vault is proven writer-blind by
    ``vault.write_vault``).

    The Blind Rule is access control: the path is refused with
    :class:`BlindRuleBreach` when any path the Writer's spawn may be granted
    equals, contains or sits inside it."""
    from app.factory.build.grader import default_grader_root

    ws = Path(workspace)
    root = default_grader_root(ws)
    reached = _writer_can_reach(root, ws)
    if reached is not None:
        raise BlindRuleBreach(
            f"QA root {root} is reachable by the Writer through {reached}"
        )
    return root


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _entries(data: Any, key: str, required: Tuple[str, ...]) -> List[dict]:
    rows = data.get(key)
    if not isinstance(rows, list):
        raise QABriefError(f"{key} must be a list")
    out: List[dict] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise QABriefError(f"{key}[{index}] must be an object")
        for field in required:
            if not str(row.get(field) or "").strip():
                raise QABriefError(f"{key}[{index}] has no {field}")
        out.append(row)
    return out


def validate(
    data: Any,
    *,
    capability_ids: Optional[Any] = None,
) -> dict:
    """``data`` when it is a valid ``qa_brief.v1``, else :class:`QABriefError`.

    ``capability_ids``: the approved plan's capability ids; when given,
    every entry must name one of them. An empty Testing List is invalid: a
    build with no tests proves nothing.
    """
    if not isinstance(data, dict):
        raise QABriefError("QA brief must be an object")
    if data.get("schema") != SCHEMA:
        raise QABriefError(f"schema must be {SCHEMA}")
    if not str(data.get("level") or "").strip():
        raise QABriefError("level is missing")
    probes = _entries(data, "testing_list", ("id", "capability_id", "kind"))
    criteria = _entries(data, "grading_list", ("id", "capability_id", "question"))
    if not probes:
        raise QABriefError("testing_list is empty")
    seen = set()
    for row in probes + criteria:
        key = _norm(row["id"])
        if key in seen:
            raise QABriefError(f"duplicate id {row['id']!r}")
        seen.add(key)
    for row in probes:
        if _norm(row["kind"]) not in PROBE_KINDS:
            raise QABriefError(
                f"{row['id']!r} has kind {row['kind']!r}, not one of {PROBE_KINDS}"
            )
    if capability_ids is not None:
        known = {_norm(c) for c in capability_ids}
        for row in probes + criteria:
            if _norm(row["capability_id"]) not in known:
                raise QABriefError(
                    f"{row['id']!r} names capability {row['capability_id']!r} "
                    "that the plan does not have"
                )
    return data


def store(brief: dict, root: Any, *, capability_ids: Optional[Any] = None) -> Path:
    """Validate and write ``QA_BRIEF.json`` under ``root`` (atomically)."""
    validate(brief, capability_ids=capability_ids)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / BRIEF_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(brief, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return path


def load(root: Any) -> Optional[dict]:
    """The stored brief, or ``None`` when there is none. A file that exists
    but is not a valid brief raises :class:`QABriefError` (never a silent
    empty brief)."""
    path = Path(root) / BRIEF_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise QABriefError(f"{BRIEF_FILE} unreadable: {exc}") from exc
    return validate(data)


def defined_ids(brief: Optional[dict]) -> FrozenSet[str]:
    """Every probe id and criterion id of the brief, normalised. This set is
    what makes a failure QA-defined."""
    if not brief:
        return frozenset()
    rows = list(brief.get("testing_list") or []) + list(brief.get("grading_list") or [])
    return frozenset(_norm(r.get("id")) for r in rows if _norm(r.get("id")))


def write_receipts(root: Any, tester: dict, grader: Optional[dict] = None) -> Path:
    """``QA_RECEIPTS.json`` (``qa_receipts.v1``): ``{tester: {verdict}, grader:
    {verdict}}``. A record with no verdict, or a verdict outside PASS, FAIL,
    ERROR, is refused: a receipt with no verdict is not a receipt. ``grader``
    is ``None`` only before the Grader has run; its key is then absent."""
    body: dict = {"schema": RECEIPTS_SCHEMA, "tester": tester}
    if grader is not None:
        body["grader"] = grader
    for who in ("tester", "grader"):
        if who not in body:
            continue
        record = body[who]
        verdict = record.get("verdict") if isinstance(record, dict) else None
        if verdict not in VERDICTS:
            raise QABriefError(f"{who} verdict {verdict!r} is not one of {VERDICTS}")
        body[who] = dict(record)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / RECEIPTS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_receipts(root: Any) -> Optional[dict]:
    path = Path(root) / RECEIPTS_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise QABriefError(f"{RECEIPTS_FILE} unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != RECEIPTS_SCHEMA:
        raise QABriefError(f"receipts schema must be {RECEIPTS_SCHEMA}")
    return data

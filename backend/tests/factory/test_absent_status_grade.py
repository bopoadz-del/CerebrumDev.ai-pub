"""grade_workspace reads a ledger only when the caller passes no status."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.factory.build.authority import BuildRole
from app.factory.build.ledger import BuildLedger, EventKind
from app.factory.build.level_grade import Level, grade_workspace


def _terminal_ledger(root: Path, *, kind: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    ledger = BuildLedger(root / "build_ledger.jsonl")
    ledger.start_run(product_id="sample", inputs_hash="h1")
    ledger.append(EventKind.PHASE_STARTED, role=BuildRole.WRITER, detail="WRITER")
    if kind == "succeeded":
        ledger.append(
            EventKind.RUN_SUCCEEDED,
            role=BuildRole.WRITER,
            detail="CODE PASS — suite",
            payload={"outcome": "SUCCESS", "cycle": "code", "pilot_ready": False},
        )
        return
    ledger.append(
        EventKind.RUN_FAILED,
        role=BuildRole.WRITER,
        detail="phase stopped",
        payload={"outcome": "FAILED_ROLE_ERROR", "cycle": "code", "pilot_ready": False},
    )


@pytest.mark.parametrize(
    ("kind", "loaded_state", "loaded_level"),
    [
        ("succeeded", "succeeded", Level.CODE_GREEN.value),
        ("failed", "failed", Level.SCAFFOLD.value),
    ],
)
def test_omitted_status_follows_the_ledger_and_a_supplied_status_does_not(
    tmp_path, kind, loaded_state, loaded_level
):
    """No status: the ledger's grade. The same facts passed in: the same grade.

    A different status on that same tree grades from the argument, so the
    ledger read is what changed the grade.
    """
    root = tmp_path / "workspace"
    _terminal_ledger(root, kind=kind)
    loaded = grade_workspace(root)
    assert loaded["state"] == loaded_state
    assert loaded["level"] == loaded_level

    unknown = {"state": "unknown", "pilot_ready": False, "detail": ""}
    defaulted = grade_workspace(root, status=unknown)
    assert defaulted["state"] == "unknown"
    assert defaulted["level"] == Level.SCAFFOLD.value
    assert (loaded["state"], loaded["level"]) != (
        defaulted["state"],
        defaulted["level"],
    )

    supplied = grade_workspace(
        root,
        status={
            "state": loaded_state,
            "cycle": "code",
            "pilot_ready": False,
            "detail": "",
        },
    )
    assert supplied["state"] == loaded["state"]
    assert supplied["level"] == loaded["level"]

"""Shared by the tests of the new engine."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_wait_between_tries(monkeypatch):
    """The driver waits before it runs a failed step again; a test need not."""
    from app.factory.flow import run_flow

    monkeypatch.setattr(run_flow, "WAITS_S", (0.0, 0.0))

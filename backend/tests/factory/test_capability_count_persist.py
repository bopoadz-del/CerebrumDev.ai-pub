"""The persisted blueprint keeps a stated count, or the plan's when none is given."""

from __future__ import annotations

import json

import pytest

from app.factory.build.authorship import persist_required_capability_inputs


_BLUEPRINT_IDS = ("cap_a", "cap_b", "cap_c")


@pytest.mark.parametrize(
    ("stated", "plan_ids", "expected"),
    [
        (None, ("cap_a", "cap_b"), 2),
        (None, ("cap_a", "cap_b", "cap_c", "cap_d"), 4),
        (5, ("cap_a",), 5),
        (8, ("cap_a", "cap_b", "cap_c"), 8),
    ],
)
def test_persist_writes_the_blueprint_and_keeps_stated_or_plan_count(
    tmp_path, stated, plan_ids, expected
):
    """An explicit count is written as given. With none, the plan's count is written."""
    blueprint = {"capabilities": [{"id": cid} for cid in _BLUEPRINT_IDS]}
    plan = {"capabilities": [{"id": cid} for cid in plan_ids]}
    persist_required_capability_inputs(
        tmp_path,
        blueprint=blueprint,
        plan=plan,
        n_required=stated,
    )
    path = tmp_path / "docs" / "blueprint" / "product_blueprint.json"
    assert path.is_file()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert [item["id"] for item in payload["capabilities"]] == list(_BLUEPRINT_IDS)
    assert payload.get("n_required") == expected

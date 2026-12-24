"""What the Factory says a user can add is in the Store it is pinned to.

A list of block names kept here went on offering blocks the Store had taken out.
"""
from __future__ import annotations

import json

import pytest

from app.core.chain_generator import _build_system_prompt
from app.core.session_store import create_session
from app.factory.dual_registry import _factory_shelf_path, not_cleared_block_ids
from tests.factory.blocks_root import real_blocks_root


@pytest.fixture
def held():
    root = real_blocks_root()
    if root is None:
        pytest.fail("no Store checkout: set CEREBRUM_BLOCKS_ROOT")
    return {p.parent.name for p in (root / "block_registry").glob("*/block.json")}


@pytest.mark.parametrize("session_id", ["sess_blocks_offered", "sess_blocks_again"])
def test_the_blocks_a_user_can_add_are_the_store_s(client, held, session_id):
    session = create_session(session_id=session_id, user_id="anonymous")
    offered = client.get(f"/v1/sessions/{session.session_id}/config/optional-blocks").json()["optional_blocks"]
    assert offered == sorted(held - set(not_cleared_block_ids()))


@pytest.mark.parametrize("kit", ["platform", "private_estate_operations"])
def test_the_committed_shelf_names_blocks_the_store_has(held, kit):
    rows = json.loads(_factory_shelf_path().read_text(encoding="utf-8"))["blocks"]
    shelf = {b["id"] for b in rows if b["kit"] == kit}
    assert shelf and sorted(shelf - held) == []


@pytest.mark.parametrize("name", ["zq_ledger", "zq_reader"])
def test_the_old_chat_is_told_of_the_blocks_there_are_and_no_others(name):
    prompt = _build_system_prompt([{"name": name, "description": "does one thing"}], "construction", "")
    assert f"Blocks of the Store the user can add:\n- {name}: does one thing\n\n" in prompt
    assert "- (none)" in _build_system_prompt([], "construction", "")

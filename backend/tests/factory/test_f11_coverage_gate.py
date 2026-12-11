"""A declared block the handler never calls is the Writer's choice.

The locked flow (section F) removes forced reuse: the listed Store blocks are
suggestions, and the Writer decides which to call. `_validate_body` no longer
refuses a body that leaves a declared block uncalled, and the coder prompt no
longer orders "every id in BLOCK_IDS". The checks that a body returns and
never puts the action inside the payload still stand.
"""

import pytest

from app.factory.coder import CoderError, _validate_body

LIVE_PAIRS = [
    ("crew_dashboard", ["dashboard", "database"]),
    ("daily_log_management", ["capture", "document_engine"]),
]


def _loop_body():
    return (
        "results = {}\n"
        "for block_id in BLOCK_IDS:\n"
        "    results[block_id] = execute(block_id, payload)\n"
        'return {"ok": True, "capability": CAPABILITY_ID, "results": results}'
    )


def _literal_body(block_ids):
    lines = [
        "r%d = execute(%r, payload)" % (i, b) for i, b in enumerate(block_ids)
    ]
    lines.append('return {"ok": True, "capability": CAPABILITY_ID}')
    return "\n".join(lines)


@pytest.mark.parametrize("cap,blocks", LIVE_PAIRS)
def test_iterating_block_ids_is_accepted(cap, blocks):
    assert _validate_body(_loop_body(), cap, blocks)


@pytest.mark.parametrize("cap,blocks", LIVE_PAIRS)
def test_naming_every_block_literally_is_accepted(cap, blocks):
    assert _validate_body(_literal_body(blocks), cap, blocks)


@pytest.mark.parametrize("cap,blocks", LIVE_PAIRS)
def test_skipping_one_declared_block_is_accepted(cap, blocks):
    """Only the first block is called: the Writer chose not to use the rest."""
    body = _literal_body(blocks[:1])
    assert _validate_body(body, cap, blocks)


@pytest.mark.parametrize(
    "cap,blocks", [("record_intake", ["workflow"]), ("item_review", ["team", "analytics"])]
)
def test_calling_no_declared_block_is_accepted(cap, blocks):
    body = 'return {"ok": True, "capability": CAPABILITY_ID}'
    assert _validate_body(body, cap, blocks)


def test_no_declared_blocks_means_no_coverage_requirement():
    body = 'return {"ok": True, "capability": CAPABILITY_ID}'
    assert _validate_body(body, "x", [])
    assert _validate_body(body, "x", None)


def test_coverage_runs_after_the_existing_gates():
    """A body that never returns must still fail for THAT reason first."""
    body = "x = execute('dashboard', payload)"
    with pytest.raises(CoderError) as exc:
        _validate_body(body, "crew_dashboard", ["dashboard", "database"])
    assert "never returns" in str(exc.value)


@pytest.mark.parametrize(
    "forced",
    ["EVERY id in BLOCK_IDS", "still invoke it", "for block_id in BLOCK_IDS:` is the simplest"],
)
def test_prompt_does_not_force_reuse(forced):
    """The prompt and the code agree: the blocks are suggestions."""
    from app.factory.coder import _PLATFORM_SYSTEM

    assert forced not in _PLATFORM_SYSTEM
    assert "You decide which blocks to call." in _PLATFORM_SYSTEM


def test_prompt_forbids_action_inside_the_payload():
    """Live makerspace: the prompt must state the dispatch contract."""
    from app.factory.coder import _PLATFORM_SYSTEM

    assert 'NEVER put "action" inside the payload dict' in _PLATFORM_SYSTEM
    assert "action=BLOCK_DEFAULT_ACTIONS.get(block_id)" in _PLATFORM_SYSTEM


def test_action_inside_execute_payload_is_rejected():
    """Regression: the exact makerspace coder shape must fail statically."""
    body = (
        "body = dict(payload)\n"
        "body['action'] = 'render'\n"
        "res = execute('dashboard', {'action': 'render', 'name': payload.get('name')})\n"
        "return {'ok': True, 'capability': CAPABILITY_ID, 'res': res}\n"
    )
    with pytest.raises(CoderError) as exc:
        _validate_body(body, "dashboards_and_reports", ["dashboard"])
    assert "puts 'action' inside the execute() payload" in str(exc.value)
    assert "action=" in str(exc.value)


def test_merged_dict_with_action_key_is_rejected():
    body = (
        "res = execute(BLOCK_IDS[0], {**payload, 'action': 'insert'})\n"
        "return {'ok': True, 'capability': CAPABILITY_ID, 'res': res}\n"
    )
    with pytest.raises(CoderError) as exc:
        _validate_body(body, "equipment_inventory_and_maintenance", ["database"])
    assert "puts 'action' inside the execute() payload" in str(exc.value)


def test_action_as_keyword_is_accepted():
    body = (
        "results = {}\n"
        "for block_id in BLOCK_IDS:\n"
        "    results[block_id] = execute(\n"
        "        block_id, payload, action=BLOCK_DEFAULT_ACTIONS.get(block_id)\n"
        "    )\n"
        "return {'ok': True, 'capability': CAPABILITY_ID, 'results': results}\n"
    )
    assert _validate_body(body, "dashboards_and_reports", ["dashboard", "analytics"])

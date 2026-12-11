"""A suggested-block row the Writer leaves without a handler is a NOTE, not a halt.

The forced-reuse cut removed the WRITER's REUSE handler halt
(``check:reuse_handler``). The blocks are suggestions; the row's fact is
recorded on the ledger and the build goes on.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.factory.build.coder_session as coder_session
import app.factory.build.roles_handlers as roles_handlers
from app.factory.build.authority import BuildRole
from app.factory.build.brief_compiler import compile_brief
from app.factory.build.persist_accept import persist_handler_rel
from app.factory.build.roles_models import RoleContext
from app.factory.build.workspace import RoleWorkspace


def _ctx(tmp_path: Path, notes: list, plan=None, blueprint=None) -> RoleContext:
    dest = tmp_path / "dest"
    dest.mkdir(exist_ok=True)
    return RoleContext(
        role=BuildRole.WRITER,
        workspace=RoleWorkspace(BuildRole.WRITER, dest, staging=tmp_path / "staging"),
        blueprint=blueprint,
        plan=plan,
        progress=lambda detail, payload: notes.append((detail, dict(payload))),
    )


def _item(cid: str, reuse: bool):
    return SimpleNamespace(capability_id=cid, is_reuse=reuse)


@pytest.mark.parametrize(
    "inventory, without_handler, expected",
    [
        (
            [_item("cap_a", True), _item("cap_b", False), _item("cap_c", True)],
            ["cap_a", "cap_b"],
            ["cap_a"],
        ),
        (
            [_item("orders", True), _item("ledger", True), _item("export", False)],
            ["orders", "export", "ledger"],
            ["orders", "ledger"],
        ),
    ],
)
def test_each_reuse_row_without_a_handler_is_one_note(
    tmp_path, inventory, without_handler, expected
):
    notes: list = []
    ctx = _ctx(tmp_path, notes)
    brief = SimpleNamespace(inventory=inventory)
    noted = roles_handlers.note_suggested_rows_without_handler(
        ctx, brief, without_handler
    )
    assert noted == expected
    assert [p["capability"] for _, p in notes] == expected
    assert [d for d, _ in notes] == [
        roles_handlers.SUGGESTED_ROW_WITHOUT_HANDLER_NOTE.format(cid=cid)
        for cid in expected
    ]
    assert all(cid in d for (d, _), cid in zip(notes, expected))
    assert {p["stage"] for _, p in notes} == {"handlers"}


@pytest.mark.parametrize(
    "inventory, without_handler",
    [
        ([_item("cap_a", True)], []),
        ([_item("cap_a", False), _item("cap_b", False)], ["cap_a", "cap_b"]),
    ],
)
def test_no_note_when_no_reuse_row_lacks_a_handler(
    tmp_path, inventory, without_handler
):
    notes: list = []
    noted = roles_handlers.note_suggested_rows_without_handler(
        _ctx(tmp_path, notes), SimpleNamespace(inventory=inventory), without_handler
    )
    assert noted == []
    assert notes == []


# ---- the real WRITER path (FACTORY_CODE_CLI dispatch; Linux only) ---------

_STORE_IDS = {"database", "event_bus", "workflow", "notification", "dashboard"}


class _Cap:
    def __init__(self, cid, block_ids):
        self.capability_id = cid
        self.block_ids = list(block_ids)
        self.strategy = "REUSE"
        self.notes = cid


class _Plan:
    def __init__(self, *caps):
        self.capabilities = caps


def _blueprint(name: str):
    return SimpleNamespace(
        product_name=name,
        product_id=name.lower().replace(" ", "-"),
        vertical="general",
        summary="sample plan",
    )


def _arm_failing_cli(tmp_path: Path, monkeypatch) -> None:
    from tests.factory.test_coder_session import _require_cli, _usable_kimi_toml

    script = tmp_path / "cli"
    script.write_text("#!/bin/sh\necho 'provider refused'\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    home = tmp_path / "cli-home"
    home.mkdir()
    (home / "config.toml").write_text(_usable_kimi_toml(), encoding="utf-8")
    _require_cli(monkeypatch)
    monkeypatch.setenv("FACTORY_CODE_CLI", str(script))
    monkeypatch.setenv("KIMI_CODE_HOME", str(home))
    monkeypatch.setenv("FACTORY_BRIEF_DISPATCH", "1")
    monkeypatch.delenv("FACTORY_BRIEF_HTTP_ONESHOT", raising=False)


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="the WRITER's CLI dispatch needs Linux (landlock); runs in CI",
)
@pytest.mark.parametrize(
    "rows, dropped",
    [
        ({"cap_a": ["database"], "cap_b": ["event_bus", "workflow"]}, "cap_b"),
        ({"intake": ["notification"], "board": ["dashboard"], "store": ["database"]}, "intake"),
    ],
)
def test_writer_goes_on_and_notes_a_reuse_row_left_without_a_handler(
    tmp_path, monkeypatch, rows, dropped
):
    _arm_failing_cli(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "app.factory.coder.generate_from_compiled_brief",
        lambda **kw: {"specs": {}, "handlers": {}, "model": "x"},
    )
    plan = _Plan(*(_Cap(cid, bids) for cid, bids in rows.items()))
    blueprint = _blueprint("Product " + dropped)
    compiled = compile_brief(blueprint, plan, store_ids=_STORE_IDS)
    assert all(item.is_reuse for item in compiled.inventory)
    monkeypatch.setattr(
        "app.factory.build.brief_compiler.compile_brief_from_ctx",
        lambda _ctx: compiled,
    )
    original_emit = coder_session.emit_factory_grounded_reuse_keep_path

    def emit_then_drop_one(root, *args, **kwargs):
        emitted = original_emit(root, *args, **kwargs)
        target = Path(root) / persist_handler_rel(dropped)
        if target.is_file():
            target.unlink()
        return emitted

    monkeypatch.setattr(
        coder_session, "emit_factory_grounded_reuse_keep_path", emit_then_drop_one
    )
    notes: list = []
    ctx = _ctx(tmp_path, notes, plan=plan, blueprint=blueprint)
    # The row the removed halt caught: recorded as landed by an earlier
    # round, its handler file gone, so the WRITER's walk writes none for it.
    ctx.state.update(
        {
            "resolved_blocks": tuple(_STORE_IDS),
            "vendored_blocks": tuple(_STORE_IDS),
            "landed_capabilities": (dropped,),
        }
    )
    stopped = ""
    try:
        roles_handlers.run_writer(ctx)
    except roles_handlers.RoleError as exc:
        stopped = str(exc)
    # The removed halt named the row and stopped the WRITER here.
    assert "check:reuse_handler" not in stopped
    expected = roles_handlers.SUGGESTED_ROW_WITHOUT_HANDLER_NOTE.format(cid=dropped)
    assert expected in [d for d, _ in notes]
    kept = [cid for cid in rows if cid != dropped]
    assert not any(
        roles_handlers.SUGGESTED_ROW_WITHOUT_HANDLER_NOTE.format(cid=cid) == d
        for d, _ in notes
        for cid in kept
    )

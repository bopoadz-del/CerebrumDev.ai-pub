"""Every level check reads the level ids from the level data.

The level data (``standards/build_levels.json``, read by
``app.factory.build.level_specs``) is the one list of build levels. The
fourth level the Floor once offered is gone: the bars, the Floor's typed
action, the run-action refusal, the chat's "climb higher" line and the repro
pool all take their ids from the data. Where a test changes the data's list,
it shows the reader follows the data and keeps no list of its own.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

import app.factory.build.build_level as build_level
import app.factory.build.level_specs as level_specs
import app.factory.floor_actions as floor_actions
import app.factory.platform_chat_flow as platform_chat_flow

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "view",
    [
        lambda: [level.value for level in build_level.BuildLevel],
        lambda: [level.value for level in build_level.BARS],
    ],
    ids=["enum", "bars"],
)
def test_the_bars_cover_exactly_the_levels_in_the_data(view):
    assert view() == level_specs.level_ids()


@pytest.mark.parametrize("raw", ["light", "  enterprise "])
def test_a_level_the_data_does_not_hold_is_refused(raw):
    with pytest.raises(build_level.BuildLevelError) as exc:
        build_level.parse_build_level(raw)
    for level_id in level_specs.level_ids():
        assert level_id in str(exc.value)


@pytest.mark.parametrize("dropped", ["pilot", "production"])
def test_the_data_decides_which_level_exists(monkeypatch, dropped):
    kept = [i for i in level_specs.level_ids() if i != dropped]
    monkeypatch.setattr(level_specs, "level_ids", lambda: list(kept))
    with pytest.raises(build_level.BuildLevelError):
        build_level.parse_build_level(dropped)
    for level_id in kept:
        assert build_level.parse_build_level(f" {level_id}").value == level_id


@pytest.mark.parametrize("dropped", ["prototype", "production"])
def test_the_floor_action_offers_the_data_levels(monkeypatch, dropped):
    shape = floor_actions.action_spec()["actions"]["set_build_level"]["value"]
    assert shape["one_of"] == level_specs.level_ids()
    kept = [i for i in level_specs.level_ids() if i != dropped]
    monkeypatch.setattr(floor_actions, "level_ids", lambda: list(kept))
    shape = floor_actions.action_spec()["actions"]["set_build_level"]["value"]
    assert shape["one_of"] == kept
    assert list(shape["sentences"]) == kept


@pytest.mark.parametrize("renamed", [("pilot", "trial"), ("production", "estate")])
def test_the_no_level_refusal_names_the_data_levels(monkeypatch, renamed):
    old, new = renamed
    real = floor_actions.require_build_level(object())
    assert real is not None
    for level_id in level_specs.level_ids():
        assert level_id in real["summary"]
    assert "light" not in real["summary"]
    ids = [new if i == old else i for i in level_specs.level_ids()]
    monkeypatch.setattr(floor_actions, "level_ids", lambda: list(ids))
    patched = floor_actions.require_build_level(object())
    assert new in patched["summary"] and old not in patched["summary"]


@pytest.mark.parametrize(
    "level_id, above",
    [("prototype", ["pilot", "production"]), ("pilot", ["production"]), ("production", [])],
)
def test_the_levels_above_come_from_the_data(level_id, above):
    assert platform_chat_flow._levels_above(level_id) == above


@pytest.mark.parametrize(
    "order, level_id, above",
    [
        # A level after the asked one that stops at CODE is not "above" it.
        (["pilot", "prototype", "production"], "pilot", ["production"]),
        (["production", "pilot"], "production", ["pilot"]),
    ],
)
def test_the_levels_above_follow_the_data_order_and_the_bars(monkeypatch, order, level_id, above):
    monkeypatch.setattr(level_specs, "level_ids", lambda: list(order))
    assert platform_chat_flow._levels_above(level_id) == above


def _repro_pool():
    spec = importlib.util.spec_from_file_location("repro_pool_levels", REPO / "scripts" / "repro_pool.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("raw, held", [("light", False), ("pilot", True), ("production", True)])
def test_the_repro_pool_checks_the_level_against_the_data(raw, held):
    pool = _repro_pool()
    assert list(pool.BUILD_LEVELS) == level_specs.level_ids()
    doc = {
        "schema": pool.BLUEPRINT_SCHEMA,
        "id": "zq_pool",
        "name": "Zq pool",
        "vertical": "zq",
        "country": "ZQ",
        "currency": "ZQX",
        "build_level": raw,
        "brief": "A brief.",
    }
    if held:
        assert pool._check_blueprint(doc, "zq_pool.json")["build_level"] == raw
    else:
        with pytest.raises(pool.PoolError) as exc:
            pool._check_blueprint(doc, "zq_pool.json")
        assert ", ".join(level_specs.level_ids()) in str(exc.value)

"""Chain: a real tmp Store -> step 3 pulls and stamps -> the stamped files are
read and used -> the Writer's prompt names them -> a touched file is refused.

Modules: app.factory.flow.factory_stamp (stamp, render_constraints,
money_applies, writer_lines), app.factory.flow.factory_owned (owned_record,
owned_changes), app.factory.flow.money_settings (country, currency, tax_rate,
rate), app.factory.flow.collector (collect).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.factory.flow import collector, factory_stamp, levels, money_settings
from app.factory.flow.architect_order import validate_order
from app.factory.flow.build_run import writer_prompt
from app.factory.flow.factory_owned import owned_changes, owned_record
from app.factory.flow.prompt import FACTORY_FILES_HEADER
from app.factory.flow.store import MANIFEST, REGISTRY
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_run import _approve

REQUIREMENTS = Path(__file__).resolve().parents[3] / "requirements.txt"


def _collect(tmp_path, level_id, files):
    folder = tmp_path / "store" / REGISTRY / "alpha"
    folder.mkdir(parents=True)
    (folder / MANIFEST).write_text(json.dumps({"id": "alpha", "description": "d"}), encoding="utf-8")
    for name, body in files.items():
        (folder / name).write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
    order = validate_order({
        "level": level_id, "product_name": "P",
        "capabilities": [{"id": "c1", "description": "d", "origin": "architect",
                          "blocks": [{"block_id": "alpha", "usage": "whole", "suggestion": ""}]}],
    })
    ws = tmp_path / "ws"
    collector.collect(order, tmp_path / "store", ws)
    return ws


def _pins(ws):
    text = (ws / factory_stamp.STAMPED_RELPATH / factory_stamp.CONSTRAINTS_NAME).read_text(encoding="utf-8")
    return dict(line.split("==") for line in text.splitlines())


def _stamped_settings(ws):
    spec = importlib.util.spec_from_file_location("stamped_money", ws / factory_stamp.STAMPED_RELPATH / factory_stamp.MONEY_NAME)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("requirement,dropped", [("pydantic<2\n", "pydantic"), ("# own\n-r x.txt\nFastAPI<0.1  # why\n", "fastapi")])
def test_a_pulled_blocks_own_bound_drops_only_that_pin(tmp_path, requirement, dropped):
    ws = _collect(tmp_path, "prototype", {"requirements.txt": requirement, "block.py": "A = 1\n"})
    got = _pins(ws)
    everything = json.loads(factory_stamp.DATA_PATH.read_text(encoding="utf-8"))["pins"]
    assert set(everything) - set(got) == {dropped}
    assert all(got[name] == everything[name] for name in got)


@pytest.mark.parametrize("requirement", ["pydantic>=2\nunknown-thing<1\n", "uvicorn\n"])
def test_a_bound_the_pin_satisfies_keeps_every_pin(tmp_path, requirement):
    ws = _collect(tmp_path, "prototype", {"requirements.txt": requirement})
    assert _pins(ws) == json.loads(factory_stamp.DATA_PATH.read_text(encoding="utf-8"))["pins"]


@pytest.mark.parametrize("name", ["requirements.txt", "requirements-dev.txt"])
def test_an_unreadable_requirements_file_is_refused_by_name(tmp_path, name):
    with pytest.raises(factory_stamp.StampError, match=name):
        _collect(tmp_path, "prototype", {name: b"\xff\xfe\x00bad"})


@pytest.mark.parametrize("name", ["fastapi", "uvicorn", "pydantic", "sqlalchemy", "alembic", "httpx", "pytest"])
def test_the_pins_are_the_versions_the_factory_itself_runs(name):
    declared = dict(
        line.split("==") for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines() if "==" in line and "[" not in line
    )
    assert factory_stamp.render_constraints([]).splitlines().count(f"{name}=={declared[name].split()[0]}") == 1


@pytest.mark.parametrize("level_id,money", [("prototype", False), ("pilot", True), ("production", True)])
def test_money_files_come_from_the_named_level_up(tmp_path, level_id, money):
    assert level_id in levels.level_ids()
    assert factory_stamp.money_applies(level_id) is money
    ws = _collect(tmp_path, level_id, {"block.py": "A = 1\n"})
    assert (ws / factory_stamp.STAMPED_RELPATH / factory_stamp.MONEY_NAME).is_file() is money
    assert any("MoneySettingMissing" in line for line in factory_stamp.writer_lines(ws)) is money


@pytest.mark.parametrize("country,currency", [("ae", "aed"), ("KE", "KES")])
def test_the_declared_pair_is_what_the_stamped_settings_serve(tmp_path, monkeypatch, country, currency):
    monkeypatch.delenv("PLATFORM_COUNTRY", raising=False)
    monkeypatch.delenv("PLATFORM_CURRENCY", raising=False)
    written = factory_stamp.stamp(tmp_path, "pilot", locale={"country": country, "currency": currency})
    assert f"factory_stamped/{factory_stamp.LOCALE_NAME}" in written
    settings = _stamped_settings(tmp_path)
    assert (settings.country(), settings.currency()) == (country.upper(), currency.upper())
    monkeypatch.setenv("PLATFORM_CURRENCY", "CHF")
    assert settings.currency() == "CHF"


@pytest.mark.parametrize("locale", [{"country": "Kenya", "currency": "KES"}, {"country": "KE", "currency": "K3S"}])
def test_a_pair_that_is_not_codes_is_refused_and_nothing_is_stamped(tmp_path, locale):
    with pytest.raises(factory_stamp.StampError):
        factory_stamp.stamp(tmp_path, "pilot", locale=locale)
    assert not (tmp_path / factory_stamp.STAMPED_RELPATH).exists()


@pytest.mark.parametrize("read,setting", [("country", "PLATFORM_COUNTRY"), ("currency", "PLATFORM_CURRENCY"), ("tax_rate", "PLATFORM_TAX_RATE")])
def test_a_setting_nobody_declared_refuses_naming_it(monkeypatch, read, setting):
    monkeypatch.delenv(setting, raising=False)
    with pytest.raises(money_settings.MoneySettingMissing, match=setting):
        getattr(money_settings, read)()


@pytest.mark.parametrize("name,value", [("late_fee", "2.5"), ("fx", "0.125")])
def test_a_named_rate_is_the_operators_setting(monkeypatch, name, value):
    monkeypatch.setenv(f"PLATFORM_RATE_{name.upper()}", value)
    monkeypatch.setenv("PLATFORM_TAX_RATE", value)
    assert money_settings.rate(name) == float(value) == money_settings.tax_rate()
    monkeypatch.delenv(f"PLATFORM_RATE_{name.upper()}")
    with pytest.raises(money_settings.MoneySettingMissing, match=name.upper()):
        money_settings.rate(name)


@pytest.mark.parametrize("name", ["Late", "a b"])
def test_a_rate_name_that_is_not_lower_snake_case_is_refused(name):
    with pytest.raises(ValueError, match="lower_snake_case"):
        money_settings.rate(name)


@pytest.mark.parametrize("paths,level_id", [(["svc/a.py"], "prototype"), (["pkg/x.py", "pkg/y.py"], "pilot")])
def test_the_writers_prompt_names_the_stamped_files(tmp_path, paths, level_id):
    make_root(tmp_path, paths, level=level_id)
    _approve(tmp_path, level=level_id)
    assert FACTORY_FILES_HEADER not in writer_prompt(tmp_path, facts=[])
    factory_stamp.stamp(tmp_path, level_id)
    prompt = writer_prompt(tmp_path, facts=[])
    assert FACTORY_FILES_HEADER in prompt
    assert all(f"- {line}" in prompt for line in factory_stamp.writer_lines(tmp_path))


@pytest.mark.parametrize(
    "target,how",
    [
        ("vendor/blocks/alpha/block.py", "modified"),
        ("vendor/blocks/alpha/extra.py", "created"),
        ("vendor/packs/new/page.html", "created"),
        ("factory_stamped/constraints.txt", "deleted"),
        ("factory_stamped/money_settings.py", "modified"),
    ],
)
def test_a_touched_factory_file_is_refused_by_name(tmp_path, target, how):
    ws = _collect(tmp_path, "pilot", {"block.py": "A = 1\n"})
    record = owned_record(ws)
    (ws / "app").mkdir()
    (ws / "app" / "own.py").write_text("B = 1\n", encoding="utf-8")
    cache = ws / "vendor" / "blocks" / "alpha" / "__pycache__"
    cache.mkdir()
    (cache / "block.cpython-311.pyc").write_bytes(b"x")
    assert owned_changes(ws, record) == []
    path = ws / target
    if how == "deleted":
        path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("changed\n", encoding="utf-8")
    assert owned_changes(ws, record) == [f"{target} was {how}: it is Factory-owned, leave it as the Factory made it"]


@pytest.mark.parametrize("folder", ["vendor/blocks", "factory_stamped"])
def test_a_file_in_place_of_a_factory_folder_is_named(tmp_path, folder):
    path = tmp_path / folder
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    assert list(owned_record(tmp_path)) == [folder]


@pytest.mark.parametrize("name", ["a.py", "b.txt"])
def test_a_link_is_recorded_as_a_link_and_never_followed(tmp_path, name):
    ws = _collect(tmp_path, "prototype", {name: "A = 1\n"})
    record = owned_record(ws)
    outside = tmp_path / name
    outside.write_text("A = 1\n", encoding="utf-8")
    inside = ws / "vendor" / "blocks" / "alpha" / name
    inside.unlink()
    try:
        inside.symlink_to(outside)
    except OSError:
        pytest.skip(reason="this host cannot make links")
    assert [line.split(":")[0] for line in owned_changes(ws, record)] == [f"vendor/blocks/alpha/{name} was modified"]

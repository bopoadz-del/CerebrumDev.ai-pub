"""Chain: a real tmp Store -> step 3 pulls and stamps -> the stamped files are
read and used -> the Writer's prompt names them -> a touched file is refused.

Modules: app.factory.flow.factory_stamp (stamp, render_constraints,
money_applies, writer_lines), app.factory.flow.factory_owned (owned_record,
owned_copy, owned_changes, refuse_changes), app.factory.flow.money_settings
(country, currency, tax_rate, rate), app.factory.flow.collector (collect),
app.factory.flow.runner (_step).

The Factory-owned guard that once ran inside ``build_loop.run_writer_loop`` is
now in the step-7 adapter (``build_round.run_step7_round``), so its
through-the-build cases live in ``test_build_round_chain``; this file keeps the
``factory_owned`` unit cases and the stamping chain.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

from app.factory.flow import collector, factory_stamp, levels, money_settings, runner
from app.factory.flow.architect_order import validate_order
from app.factory.flow.build_run import execution_handoff
from app.factory.flow.factory_owned import OWNED_RELPATHS, owned_changes, owned_copy, owned_record, refuse_changes
from app.factory.flow.ledger import Ledger
from app.factory.flow.prompt import FACTORY_FILES_HEADER
from app.factory.flow.store import MANIFEST, REGISTRY
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_run import _approve
from tests.factory.flow.store_certificates import certify

REQUIREMENTS = Path(__file__).resolve().parents[3] / "requirements.txt"


def _collect(tmp_path, level_id, files):
    folder = tmp_path / "store" / REGISTRY / "alpha"
    folder.mkdir(parents=True)
    digests = {MANIFEST: "0" * 64}
    digests.update({
        name: hashlib.sha256(body if isinstance(body, bytes) else body.encode("utf-8")).hexdigest()
        for name, body in files.items()
    })
    manifest = {"id": "alpha", "description": "d", "digests": digests}
    (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    certify(folder)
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


def _stamp_data():
    return json.loads(factory_stamp.DATA_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("requirement,named", [
    ("pydantic<2\n", "pydantic"),
    ("# own\n-r x.txt\nFastAPI<0.1  # why\n", "fastapi"),
    ("\ufefffastapi>=0.100,<0.110\n", "fastapi"),
    ("sqlalchemy<2\t# old\n", "sqlalchemy"),
    ("httpx<0.28 \\\n    --hash=sha256:00\n", "httpx"),
    ("pytest<8 --no-binary=:all:\n", "pytest"),
])
def test_a_bound_the_pin_misses_drops_its_whole_group_and_no_other(tmp_path, requirement, named):
    ws = _collect(tmp_path, "prototype", {"requirements.txt": requirement, "block.py": "A = 1\n"})
    got, data = _pins(ws), _stamp_data()
    dropped = {member for group in data["pinned_together"] if named in group for member in group}
    assert named in dropped and len(dropped) > 1
    assert set(data["pins"]) - set(got) == dropped
    assert got and all(got[name] == data["pins"][name] for name in got)


@pytest.mark.parametrize("have,need", [("pins", "grouped"), ("grouped", "pins")])
def test_every_pin_is_in_a_group_and_every_group_member_is_a_pin(have, need):
    data = _stamp_data()
    names = {"pins": set(data["pins"]), "grouped": {m for group in data["pinned_together"] for m in group}}
    assert names[have] and names[have] - names[need] == set()


@pytest.mark.parametrize("requirement", ["pydantic>=2\nunknown-thing<1\n", "uvicorn\n"])
def test_a_bound_the_pin_satisfies_keeps_every_pin(tmp_path, requirement):
    ws = _collect(tmp_path, "prototype", {"requirements.txt": requirement})
    assert _pins(ws) == json.loads(factory_stamp.DATA_PATH.read_text(encoding="utf-8"))["pins"]


@pytest.mark.parametrize("name,body", [
    ("requirements.txt", b"\xff\xfe\x00bad"),
    ("requirements-dev.txt", "fastapi<1\n".encode("utf-16-le")),
])
def test_an_unreadable_requirements_file_is_refused_by_name(tmp_path, name, body):
    with pytest.raises(factory_stamp.StampError, match=name):
        _collect(tmp_path, "prototype", {name: body})


@pytest.mark.parametrize("name", ["requirements.txt", "requirements-dev.txt"])
def test_a_refused_stamp_is_recorded_as_a_refused_step(tmp_path, name):
    ledger = Ledger(tmp_path)
    with pytest.raises(factory_stamp.StampError):
        runner._step(ledger, runner.COLLECT_STEP, lambda: _collect(tmp_path, "prototype", {name: b"\xff\xfe"}))
    last = ledger.read()[-1]
    assert last["event"] == "STEP_REFUSED" and last["detail"].startswith(f"StampError: {name}")


@pytest.mark.parametrize("higher,lower", [("pilot", "prototype"), ("production", "prototype")])
def test_a_lower_stamp_leaves_no_higher_level_file(tmp_path, higher, lower):
    factory_stamp.stamp(tmp_path, higher, locale={"country": "KE", "currency": "KES"})
    written = factory_stamp.stamp(tmp_path, lower)
    left = sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / factory_stamp.STAMPED_RELPATH).iterdir())
    assert left == sorted(written) == ["factory_stamped/constraints.txt"]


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


@pytest.mark.parametrize("level_id,money", [("prototype", False), ("pilot", True), ("production", True)])
def test_the_writer_is_told_the_name_of_every_setting_the_money_file_reads(tmp_path, level_id, money):
    """Seat run, pilot: the plan named no money setting, so the product was started
    without one and a report route answered 503. Every setting name written in the
    stamped file is in what the Writer is told, and only where the file is stamped."""
    source = Path(money_settings.__file__).read_text(encoding="utf-8")
    read = set(re.findall(r'"(PLATFORM_[A-Z_]+)', source))
    assert {"PLATFORM_COUNTRY", "PLATFORM_CURRENCY", "PLATFORM_TAX_RATE", "PLATFORM_RATE_"} <= read
    ws = _collect(tmp_path, level_id, {"block.py": "A = 1\n"})
    told = " ".join(factory_stamp.writer_lines(ws))
    assert all((name in told) is money for name in read)
    assert ("the settings the plan names and with no other" in told) is money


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


@pytest.mark.parametrize("name,value", [("late_fee", "0.5"), ("fx", "0.125")])
def test_a_named_rate_is_the_operators_setting(monkeypatch, name, value):
    monkeypatch.setenv(f"PLATFORM_RATE_{name.upper()}", value)
    monkeypatch.setenv("PLATFORM_TAX_RATE", value)
    assert money_settings.rate(name) == float(value) == money_settings.tax_rate()
    monkeypatch.delenv(f"PLATFORM_RATE_{name.upper()}")
    with pytest.raises(money_settings.MoneySettingMissing, match=name.upper()):
        money_settings.rate(name)


@pytest.mark.parametrize("value", ["nan", "inf", "1e400", "-1", "-0.01", "five", "1.01"])
def test_a_tax_rate_that_is_no_usable_figure_is_refused_by_name(monkeypatch, value):
    monkeypatch.setenv("PLATFORM_TAX_RATE", value)
    with pytest.raises(money_settings.MoneySettingMissing, match="PLATFORM_TAX_RATE must be a finite number from 0 to 1"):
        money_settings.tax_rate()


@pytest.mark.parametrize("value", ["nan", "-inf", "1e400", "-2", "2,5"])
def test_a_named_rate_that_is_no_usable_figure_is_refused_by_name(monkeypatch, value):
    monkeypatch.setenv("PLATFORM_RATE_FX", value)
    with pytest.raises(money_settings.MoneySettingInvalid, match="PLATFORM_RATE_FX must be a finite number 0 or more"):
        money_settings.rate("fx")


@pytest.mark.parametrize("tax,fee", [("0", "0"), ("1", "1450.5")])
def test_the_ends_of_a_range_are_figures(monkeypatch, tax, fee):
    monkeypatch.setenv("PLATFORM_TAX_RATE", tax)
    monkeypatch.setenv("PLATFORM_RATE_FEE", fee)
    assert (money_settings.tax_rate(), money_settings.rate("fee")) == (float(tax), float(fee))


@pytest.mark.parametrize("name", ["Late", "a b"])
def test_a_rate_name_that_is_not_lower_snake_case_is_refused(name):
    with pytest.raises(ValueError, match="lower_snake_case"):
        money_settings.rate(name)


@pytest.mark.parametrize("paths,level_id", [(["svc/a.py"], "prototype"), (["pkg/x.py", "pkg/y.py"], "pilot")])
def test_the_writers_prompt_names_the_stamped_files(tmp_path, paths, level_id):
    make_root(tmp_path, paths, level=level_id)
    _approve(tmp_path, level=level_id)
    assert FACTORY_FILES_HEADER not in execution_handoff(tmp_path, facts=[])
    factory_stamp.stamp(tmp_path, level_id)
    prompt = execution_handoff(tmp_path, facts=[])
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


# NOTE: the "guard through the Writer's loop" cases drove the retired JSON loop
# (build_loop.run_writer_loop). The guard now runs in the step-7 adapter, so its
# through-the-build behaviour -- a pass that writes a Factory-owned file is taken
# back and not closed as built, and a self-test that touches one leaves no
# receipt -- is proven in test_build_round_chain. The factory_owned unit cases
# stay here.


@pytest.mark.parametrize("folder", ["vendor/blocks/alpha", "factory_stamped"])
def test_refused_changes_are_taken_back_whatever_their_shape(tmp_path, folder):
    top = tmp_path / folder
    (top / "sub").mkdir(parents=True)
    (top / "sub" / "one.py").write_bytes(b"1")
    (top / "two.py").write_bytes(b"2")
    record = owned_record(tmp_path)
    copy = owned_copy(tmp_path, record)
    (top / "two.py").unlink()
    (top / "two.py").mkdir()
    (top / "two.py" / "inside.py").write_bytes(b"x")
    (top / "sub" / "one.py").unlink()
    (top / "sub").rmdir()
    (top / "sub").write_bytes(b"a file where a folder was")
    assert len(refuse_changes(tmp_path, record, copy)) == 4
    assert owned_record(tmp_path) == record and owned_changes(tmp_path, record) == []
    assert refuse_changes(tmp_path, record, copy) == []


@pytest.mark.parametrize("folder,left", [("factory_stamped", False), ("factory_stamped", True), ("vendor/blocks", False)])
def test_a_folder_made_for_what_is_taken_back_goes_with_it(tmp_path, folder, left):
    top = tmp_path / next(rel for rel in OWNED_RELPATHS if rel.as_posix().startswith(folder))
    (top / "sub").mkdir(parents=True)
    (top / "sub" / "one.py").write_bytes(b"1")
    record = owned_record(tmp_path)
    copy = owned_copy(tmp_path, record)
    (top / "new" / "deeper").mkdir(parents=True)
    for name in ("new/a.py", "new/deeper/b.py", "new/deeper/c.py", "sub/d.py"):
        (top / name).write_bytes(b"x")
    if left:  # byte code is not counted and not taken away, so its folder stays too
        (top / "new" / "__pycache__").mkdir()
        (top / "new" / "__pycache__" / "a.pyc").write_bytes(b"x")
    assert len(refuse_changes(tmp_path, record, copy)) == 4
    assert (top / "new").exists() is left and not (top / "new" / "deeper").exists()
    assert sorted(path.name for path in (top / "sub").iterdir()) == ["one.py"]
    (top / "sub" / "one.py").unlink()
    (top / "sub").rmdir()
    (top / "only.py").write_bytes(b"x")
    if not left:
        assert len(refuse_changes(tmp_path, {}, {})) == 1 and top.is_dir() and not list(top.iterdir())

"""build_levels.json and app.factory.build.level_specs: shape, stacking, no repeated figures."""
import json
import re
from pathlib import Path

import pytest

from app.factory.build import level_specs as ls

RAW = json.loads(ls.LEVELS_PATH.read_text(encoding="utf-8"))


def test_file_loads_with_schema_and_rules():
    assert RAW["schema"] == "build_levels.v1"
    assert ls.golden_rules() == RAW["golden_rules"] and len(ls.golden_rules()) == 4
    assert ls.level_question() == RAW["level_question"]


def test_three_levels_in_order():
    assert [x["id"] for x in ls.load_levels()] == ["prototype", "pilot", "production"]
    assert ls.level_ids() == ["prototype", "pilot", "production"]


def test_question_counts_come_from_the_file_and_stack():
    qs = {i: ls.questions_for(i) for i in ls.level_ids()}
    texts = {i: [q["text"] for q in v] for i, v in qs.items()}
    assert [len(qs[i]) for i in qs] == [len(x["questions"]) for x in RAW["levels"]]
    assert len(qs["prototype"]) < len(qs["pilot"]) < len(qs["production"])
    tester = next(q["text"] for q in qs["prototype"] if q["id"] == "one_tester")
    for t in texts["prototype"]:
        if t != tester:
            assert t in texts["pilot"]
    assert tester not in texts["pilot"] and tester not in texts["production"]
    for t in texts["pilot"]:
        assert t in texts["production"]
    for v in qs.values():
        assert len({q["id"] for q in v}) == len(v)


def test_figures_are_read_from_file():
    for item in RAW["levels"]:
        assert ls.max_capabilities(item["id"]) == item["max_capabilities"]
        assert ls.not_at_this_level(item["id"]) == item["not_at_this_level"]
        text = ls.specs_text(item["id"])
        assert str(item["max_capabilities"]) in text
        for spec in item["specs"]:
            assert spec["topic"] in text and spec["text"] in text
    caps = [ls.max_capabilities(i) for i in ls.level_ids()]
    assert caps == sorted(caps) and len(set(caps)) == 3


def test_unknown_level_refused():
    for bad in ("light", "", None):
        with pytest.raises(KeyError):
            ls.level(bad)


def test_loader_returns_copies():
    first = ls.golden_rules()
    first.append("x")
    assert len(ls.golden_rules()) == 4
    ls.questions_for("pilot")[0]["text"] = "changed"
    assert ls.questions_for("pilot")[0]["text"] != "changed"


def test_malformed_data_refused(tmp_path, monkeypatch):
    for body in ("{", json.dumps({"schema": "other", "levels": [1]}), json.dumps({"schema": "build_levels.v1", "levels": []})):
        p = tmp_path / "b.json"
        p.write_text(body, encoding="utf-8")
        monkeypatch.setattr(ls, "LEVELS_PATH", p)
        ls._load.cache_clear()
        with pytest.raises(ls.LevelDataError):
            ls._load()
    monkeypatch.undo()
    ls._load.cache_clear()
    assert ls.level_ids()


def test_code_repeats_no_figure_from_the_file():
    src = Path(ls.__file__).read_text(encoding="utf-8")
    nums = {str(x["max_capabilities"]) for x in RAW["levels"]} | {str(len(x["questions"])) for x in RAW["levels"]}
    found = set(re.findall(r"\b\d+\b", src))
    assert not (nums & found)

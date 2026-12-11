"""build_levels.json and app.factory.build.level_specs: shape, stacking, no repeated figures."""
import copy
import itertools
import json
import re
from pathlib import Path

import pytest

import app.factory.build.level_specs as ls

RAW = json.loads(ls.LEVELS_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "reader,key",
    [(ls.golden_rules, "golden_rules"), (ls.level_question, "level_question")],
)
def test_file_loads_with_schema_and_rules(reader, key):
    assert RAW["schema"] == "build_levels.v1"
    assert reader() == RAW[key] and reader()


@pytest.mark.parametrize(
    "reader",
    [lambda: [x["id"] for x in ls.load_levels()], ls.level_ids],
    ids=["load_levels", "level_ids"],
)
def test_three_levels_in_order(reader):
    assert reader() == ["prototype", "pilot", "production"]


@pytest.mark.parametrize(
    "lower,higher,dropped",
    [
        ("prototype", "pilot", {"one_tester"}),
        ("pilot", "production", set()),
        ("prototype", "production", {"one_tester"}),
    ],
)
def test_questions_stack(lower, higher, dropped):
    low = ls.questions_for(lower)
    high_texts = [q["text"] for q in ls.questions_for(higher)]
    assert dropped <= {q["id"] for q in low}
    for q in low:
        assert (q["text"] in high_texts) == (q["id"] not in dropped)
    assert len(low) < len(high_texts)


@pytest.mark.parametrize("level_id", ["prototype", "pilot", "production"])
def test_figures_are_read_from_file(level_id):
    item = next(x for x in RAW["levels"] if x["id"] == level_id)
    qs = ls.questions_for(level_id)
    assert len(qs) == len(item["questions"])
    assert len({q["id"] for q in qs}) == len(qs)
    assert ls.max_capabilities(level_id) == item["max_capabilities"]
    assert ls.not_at_this_level(level_id) == item["not_at_this_level"]
    assert ls.environment_for(level_id) == item["environment"] and item["environment"]
    assert [q["id"] for q in qs] == [q["id"] for q in item["questions"]]
    text = ls.specs_text(level_id)
    assert str(item["max_capabilities"]) in text
    for spec in item["specs"]:
        assert spec["topic"] in text and spec["text"] in text


@pytest.mark.parametrize(
    "lower,higher,dropped",
    [("prototype", "pilot", {"one_tester"}), ("pilot", "production", set())],
)
def test_lower_questions_are_the_head_of_the_higher_list(lower, higher, dropped):
    kept = [q["id"] for q in ls.questions_for(lower) if q["id"] not in dropped]
    assert [q["id"] for q in ls.questions_for(higher)][: len(kept)] == kept


@pytest.mark.parametrize("lower,higher", [("prototype", "pilot"), ("pilot", "production")])
def test_environment_items_stack(lower, higher):
    high = ls.environment_for(higher)
    assert all(item in high for item in ls.environment_for(lower))
    assert len(high) >= len(ls.environment_for(lower))


@pytest.mark.parametrize("lower,higher", [("prototype", "pilot"), ("pilot", "production")])
def test_capabilities_rise_with_level(lower, higher):
    assert ls.max_capabilities(lower) < ls.max_capabilities(higher)


def _edit_rules(v):
    v.append("x")


def _edit_question(v):
    v[0]["text"] = "changed"


@pytest.mark.parametrize(
    "reader,edit",
    [(ls.golden_rules, _edit_rules), (lambda: ls.questions_for("pilot"), _edit_question)],
    ids=["golden_rules", "questions_for"],
)
def test_loader_returns_copies(reader, edit):
    before = copy.deepcopy(reader())
    edit(reader())
    assert reader() == before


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


@pytest.mark.parametrize(
    "reader",
    [
        ls.level,
        ls.questions_for,
        ls.specs_text,
        ls.not_at_this_level,
        ls.environment_for,
        ls.max_capabilities,
    ],
)
@pytest.mark.parametrize("bad", ["no-such-level", "PROTOTYPE", ""])
def test_unknown_level_is_refused(reader, bad):
    """A level id the data does not hold is refused by every reader, never answered."""
    with pytest.raises(KeyError):
        reader(bad)


@pytest.mark.parametrize("level_id", ls.level_ids())
def test_environment_items_are_id_and_text_from_the_file(level_id):
    item = next(x for x in RAW["levels"] if x["id"] == level_id)
    got = ls.environment_for(level_id)
    assert got == item["environment"] and got
    assert all(set(e) == {"id", "text"} and e["id"] and e["text"] for e in got)
    assert len({e["id"] for e in got}) == len(got)
    got[0]["text"] = "changed by a caller"
    assert ls.environment_for(level_id) == item["environment"]


@pytest.mark.parametrize("pair", list(itertools.combinations(ls.level_ids(), 2)))
def test_one_environment_id_means_one_text_on_every_level(pair):
    """Two levels that hold the same item id hold the same text for it."""
    low, high = ({e["id"]: e["text"] for e in ls.environment_for(x)} for x in pair)
    shared = low.keys() & high.keys()
    assert shared
    assert {i: low[i] for i in shared} == {i: high[i] for i in shared}


@pytest.mark.parametrize(
    "bad",
    [
        ["Dockerized and boots cleanly."],
        [{"id": "a"}],
        [{"id": "", "text": "t"}],
        [{"id": "a", "text": "  "}],
        [{"id": "a", "text": "t", "extra": 1}],
        [{"id": "a", "text": "t"}, {"id": "a", "text": "u"}],
        [],
        None,
    ],
)
def test_a_malformed_environment_item_is_refused(monkeypatch, bad):
    monkeypatch.setattr(ls, "level", lambda level_id: {"id": level_id, "environment": bad})
    with pytest.raises(ls.LevelDataError):
        ls.environment_for(ls.level_ids()[0])

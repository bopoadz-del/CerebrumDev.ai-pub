"""flow/standards/build_levels.json and app.factory.flow.levels: shape, stacking, no repeated figures."""
import copy
import json
import re
from pathlib import Path

import pytest

import app.factory.flow.levels as ls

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
    assert ls.environment_items(level_id) == item["environment"] and item["environment"]
    assert ls.environment_for(level_id) == [e["text"] for e in item["environment"]]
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


@pytest.mark.parametrize("level_id", ["prototype", "pilot", "production"])
def test_chat_uploads_is_read_from_the_levels_own_flag(level_id):
    item = next(x for x in RAW["levels"] if x["id"] == level_id)
    assert ls.chat_uploads(level_id) is item["chat_uploads"]


@pytest.mark.parametrize("level_id,expected", [("pilot", False), ("production", True)])
def test_only_a_level_whose_data_allows_uploads_reads_them(level_id, expected):
    assert ls.chat_uploads(level_id) == expected


@pytest.mark.parametrize("flag", [None, "yes", 1])
def test_a_level_without_a_true_false_uploads_flag_is_malformed(monkeypatch, flag):
    item = {"id": "made_up"} if flag is None else {"id": "made_up", "chat_uploads": flag}
    monkeypatch.setattr(ls, "level", lambda level_id: dict(item))
    with pytest.raises(ls.LevelDataError, match="chat_uploads"):
        ls.chat_uploads("made_up")


@pytest.mark.parametrize(
    "level_id,expected",
    [
        ("prototype", ["docker_boot"]),
        ("pilot", ["docker_boot", "deploy_scripts", "env_settings"]),
    ],
)
def test_environment_items_carry_ids(level_id, expected):
    assert [item["id"] for item in ls.environment_items(level_id)] == expected


@pytest.mark.parametrize(
    "environment,message",
    [
        ([{"id": "docker_boot"}], "without an id and text"),
        ([{"id": "", "text": "Boots."}], "without an id and text"),
        (["Boots."], "without an id and text"),
        ([{"id": "a", "text": "One."}, {"id": "a", "text": "Two."}], "repeats an environment item id"),
        ([{"id": "a", "text": "One.", "proof": ""}], "has an empty proof"),
        ([{"id": "a", "text": "One.", "proof": 7}], "has an empty proof"),
    ],
)
def test_malformed_environment_items_are_refused(monkeypatch, environment, message):
    data = copy.deepcopy(RAW)
    data["levels"][0]["environment"] = environment
    monkeypatch.setattr(ls, "_load", lambda: data)
    with pytest.raises(ls.LevelDataError, match=message):
        ls.environment_items(data["levels"][0]["id"])


@pytest.mark.parametrize("level_id", ["prototype", "pilot", "production"])
def test_the_item_a_receipt_proves_is_named_by_the_data(level_id):
    """Each level's data names which environment item the boot receipt
    proves, and environment_items passes it on; the other items carry none."""
    item = next(x for x in RAW["levels"] if x["id"] == level_id)
    got = ls.environment_items(level_id)
    assert [e.get("proof") for e in got] == [e.get("proof") for e in item["environment"]]
    assert [e["id"] for e in got if e.get("proof") == "boot_receipt"] == [
        e["id"] for e in item["environment"] if e.get("proof") == "boot_receipt"] != []


@pytest.mark.parametrize(
    "environment",
    [
        [{"id": "a", "text": "One.", "proof": "receipt_a"}, {"id": "b", "text": "Two."}],
        [{"id": "a", "text": "One."}, {"id": "b", "text": "Two.", "proof": "receipt_b"}],
    ],
)
def test_a_proof_is_passed_on_only_where_the_data_gives_one(monkeypatch, environment):
    data = copy.deepcopy(RAW)
    data["levels"][0]["environment"] = copy.deepcopy(environment)
    monkeypatch.setattr(ls, "_load", lambda: data)
    assert ls.environment_items(data["levels"][0]["id"]) == environment


@pytest.mark.parametrize("asking", [{}, [], {"idea": "x"}, {"idea": "x", "steps": ["s"]}, {"idea": "x", "steps": ["s"], "examples": []},
                                    {"idea": "x", "steps": [], "examples": [{"business": "b", "talk": [["User", "a"]], "reached": "r"}]},
                                    {"idea": "x", "steps": ["s"], "examples": [{"business": "b", "talk": [], "reached": "r"}]}])
def test_a_half_teaching_of_how_to_ask_is_malformed_data(monkeypatch, asking):
    monkeypatch.setattr(ls, "level", lambda level_id: {"id": level_id, "asking": asking})  # none of these has all of it
    with pytest.raises(ls.LevelDataError, match="how to ask"):
        ls.asking_for("production")
    monkeypatch.setattr(ls, "level", lambda level_id: {"id": level_id})
    assert ls.asking_for("production") is None

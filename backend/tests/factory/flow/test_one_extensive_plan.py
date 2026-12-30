"""One extensive plan: its table of states has no dead end, and its size is told once.

Two unlike products throughout: a tool library whose loan waits for a repair, and a clinic
whose visit waits for a referral.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.factory.flow import levels, plan_review, plan_size, rules, work_plan
from app.factory.flow.architect_order import validate_order
from app.factory.flow.collector import Collection
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted, plan_text, verdict, write_inputs

NOTHING = Collection(uses=[], pulled={}, from_scratch=[])


def _order(record, level="pilot", features=("one",)):
    return validate_order({
        "level": level, "product_name": "p",
        "capabilities": [{"id": f, "description": f, "requirements": [f"the user wants {f}"], "origin": "user", "blocks": []} for f in features],
        "records": [{"record": record, "ends": ["it is closed once"]}],
    })


def _plan(records, paths):
    routes = [{"method": "POST", "path": path, "file": "app.py", "purpose": "does it"} for path in paths]
    return {"files": [{"path": "app.py", "purpose": "the app"}], "routes": routes, "data_dir_setting": "HOME_DIR", "app_entry": "app:app",
            "capabilities": [{"capability_id": "one", "files": ["app.py"], "routes": [f"POST {p}" for p in paths], "approach": "x"}],
            "records": [{**record, "rules": second_time(record["record"])} for record in records]}


def _state(name, end=False, moves=(), blocks=()):
    return {"name": name, "end": end, "moves": [dict(zip(("to", "by", "route"), m)) for m in moves],
            "blocks": [dict(zip(("record", "what", "lifted_by", "route"), b)) for b in blocks]}


PRODUCTS = {
    "tools": ("repair", _plan([
        {"record": "repair", "states": [
            _state("asked", moves=[("done", "the mechanic", "POST /repairs/done"), ("given up", "the mechanic", "POST /repairs/give-up")],
                   blocks=[("loan", "is not handed out", "the repair is done or given up", None)]),
            _state("done", end=True),
            _state("given up", end=True, blocks=[("loan", "is not handed out", "another tool is put on the loan", "POST /loans/swap")])]},
        {"record": "loan", "states": [_state("open", moves=[("back", "the clerk", "POST /loans/return")]), _state("back", end=True)]},
    ], ["/repairs/done", "/repairs/give-up", "/loans/swap", "/loans/return"])),
    "clinic": ("referral", _plan([
        {"record": "visit", "states": [_state("booked", moves=[("held", "the nurse", "POST /visits/hold")]), _state("held", end=True)]},
        {"record": "referral", "states": [
            _state("sent", moves=[("refused", "the doctor", "POST /referrals/refuse"), ("run out", "nobody: thirty days pass", None)]),
            _state("run out", end=True),
            _state("refused", end=True, blocks=[("visit", "cannot be held", "a new referral for the same visit", "POST /referrals/again")])]},
    ], ["/visits/hold", "/referrals/refuse", "/referrals/again"])),
}


def _faults(name, change=None):
    record, raw = PRODUCTS[name]
    raw = copy.deepcopy(raw)
    if change:
        change(raw, {(r["record"], s["name"]): s for r in raw["records"] for s in r["states"]})
    try:
        work_plan.check_plan(work_plan.parse_plan(raw), _order(record), NOTHING)
    except work_plan.PlanError as err:
        return str(err)
    return ""


#: product: its first state, the state that blocks, what it blocks, and another record it has.
WHERE = {"tools": (("repair", "asked"), ("repair", "given up"), "loan"), "clinic": (("referral", "sent"), ("referral", "refused"), "visit")}


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_sound_table_passes_and_is_shown_to_whoever_reads_the_plan(name):
    assert _faults(name) == ""
    record, raw = PRODUCTS[name]
    plan = work_plan.parse_plan(raw)
    text = work_plan.render_plan(plan, _order(record))
    shown = text.split(f"## {work_plan.STATES_SECTION}\n")[1].split("\n\n")[0].splitlines()
    assert len([x for x in shown if ", `" in x.split(".")[0]]) == sum(len(r["states"]) for r in raw["records"])
    (rec, state), what = WHERE[name][1], WHERE[name][2]
    line = next(x for x in shown if x.startswith(f"- {rec}, `{state}` (an end)."))
    assert f"Blocks {what}: " in line and "; lifted by " in line and "(`POST /" in line
    moved = next(x for x in shown if x.startswith(f"- {WHERE[name][0][0]}, `{WHERE[name][0][1]}`. Moves: to `"))
    assert " by the " in moved
    plan_review.read_work_plan(text)  # the review still reads the four sections beside it


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("fault, said", [
    ("no way out", "is no end and has no move out"),
    ("only to itself", "is no end and has no move out"),
    ("no lift", "does not say how that is lifted"),
    ("an end that lifts itself", "name the route that lifts it"),
    ("no such route", "names a route the plan does not have: POST /nowhere"),
    ("no such lift route", "names a route the plan does not have: POST /nowhere"),
    ("no such state", "moves to a state the record does not have: elsewhere"),
    ("no such record", "which is no record of the plan"),
    ("a state twice", "gives these states more than once"),
    ("a record twice", "these records are given more than once"),
    ("the record left out", "have no states in \"records\""),
])
def test_a_planted_dead_end_goes_back_to_the_writer(name, fault, said):
    first, last, _other = WHERE[name]

    def change(raw, states):
        if fault == "no way out":
            states[last].update(end=False)
        elif fault == "only to itself":
            states[last].update(end=False, moves=[{"to": last[1], "by": "anybody"}])
        elif fault == "no lift":
            states[last]["blocks"][0]["lifted_by"] = " "
        elif fault == "an end that lifts itself":
            states[last]["blocks"][0]["route"] = None
        elif fault == "no such route":
            states[first]["moves"][0]["route"] = "POST /nowhere"
        elif fault == "no such lift route":
            states[last]["blocks"][0]["route"] = "POST /nowhere"
        elif fault == "no such state":
            states[first]["moves"][0]["to"] = "elsewhere"
        elif fault == "no such record":
            states[last]["blocks"][0]["record"] = "a thing nobody keeps"
        elif fault == "a state twice":
            next(r for r in raw["records"] if r["record"] == last[0])["states"].append(copy.deepcopy(states[last]))
        elif fault == "a record twice":
            raw["records"].append(copy.deepcopy(raw["records"][0]))
        else:
            raw["records"] = []

    told = _faults(name, change)
    assert said in told
    if fault not in ("a record twice", "the record left out"):
        assert repr(last[0]) in told or repr(first[0]) in told


@pytest.mark.parametrize("name", ["tools", "clinic"])
def test_a_plan_with_no_table_is_still_read_and_shown_as_before(name):
    record, raw = PRODUCTS[name]
    plan = work_plan.parse_plan({k: v for k, v in raw.items() if k != "records"})
    assert plan.records == [] and work_plan.STATES_SECTION not in work_plan.render_plan(plan, _order(record))


# ---- the size ------------------------------------------------------------------


@pytest.mark.parametrize("features, words, files, routes", [(1, 4000, 23, 4), (6, 4000, 33, 24), (12, 7800, 45, 48), (17, 11050, 55, 68), (20, 12000, 55, 80)])
def test_the_aim_follows_the_number_of_features(features, words, files, routes):
    assert levels.plan_size("pilot", features) == {"words": words, "files": files, "routes": routes}


@pytest.mark.parametrize("features", [3, 30])
def test_a_level_without_an_aim_tells_and_measures_nothing(features):
    assert levels.plan_size("production", features) is None and plan_size.aim_lines("production", features) == []
    assert plan_size.measure("a b", None, "production", features, None) is None


@pytest.mark.parametrize("data", [{"words_per_feature": 650}, [], "large", {k: 0 for k in levels._PLAN_SIZE}, {k: True for k in levels._PLAN_SIZE}])
def test_an_aim_that_is_not_whole_is_refused(monkeypatch, data):
    monkeypatch.setattr(levels, "level", lambda level_id: {"plan_size": data})
    with pytest.raises(levels.LevelDataError, match="plan_size"):
        levels.plan_size("pilot", 3)


@pytest.mark.parametrize("ids", [("lending", "repairs"), ("visits", "referrals", "bills")])
def test_the_writer_is_told_the_aim_before_he_plans(ids):
    told = "\n".join(plan_size.aim_lines("pilot", len(ids)))
    assert f"For the {len(ids)} features" in told and f"{4 * len(ids)} routes" in told and "4000 words" in told
    assert '"size_reason"' in told and '"size_reason"' in rules.PLAN_RULES and '"records"' in rules.PLAN_RULES


def _review(tmp_path, ids, monkeypatch, aim, reason=None, replies=None):
    monkeypatch.setattr(levels, "plan_size", lambda level_id, features: aim)
    write_inputs(tmp_path, ids=ids, plan=plan_text(ids))
    if reason:
        target = tmp_path / work_plan.PLAN_JSON_RELPATH
        target.write_text(json.dumps({**json.loads(target.read_text(encoding="utf-8")), "size_reason": reason}), encoding="utf-8")
    sent = []
    seat = Scripted(replies or [verdict("feedback"), verdict("feedback"), verdict("pass")])
    done = plan_review.review_plan(tmp_path, build_id="b", reviewer=seat, writer_revise=sent.append, reply_returns=0)
    return done, sent, seat


@pytest.mark.parametrize("ids", [("lending", "repairs"), ("visits", "referrals", "bills")])
def test_a_plan_over_its_aim_is_told_so_once_and_goes_on(tmp_path, monkeypatch, ids):
    aim = {"words": 10, "files": 1, "routes": 1}
    done, sent, seat = _review(tmp_path, ids, monkeypatch, aim, reason="each one has its own page")
    n, words = len(ids), len(plan_text(ids).split())
    assert done.decision == "approved" and len(sent) == 2
    assert sent[0].startswith("fix the capability mapping\n\nTHE SIZE OF THE PLAN")
    assert f"{words} words against 10 ({words - 10} over)" in sent[0]
    assert f"{n} files against 1 ({n - 1} over)" in sent[0] and f"{n} routes against 1 ({n - 1} over)" in sent[0]
    assert "Words by part: " in sent[0] and "Block execution (" in sent[0]
    assert "The longest lines: " in sent[0] and f"The features with the most routes: {ids[0]} (1)" in sent[0]
    assert sent[1] == "fix the capability mapping"  # once
    stored = plan_review.load_review(tmp_path)
    assert stored.rounds[0].size_note == sent[0].split("\n\n", 1)[1] and stored.rounds[1].size_note is None
    last = stored.rounds[-1].facts.size
    assert last.over["words"] == words - 10 and last.reason == "each one has its own page"
    assert '"reason": "each one has its own page"' in seat.prompts[-1][1]["content"]  # the Architect sees it too


@pytest.mark.parametrize("ids", [("lending", "repairs"), ("visits", "referrals", "bills")])
def test_a_plan_at_its_aim_is_told_nothing_of_it(tmp_path, monkeypatch, ids):
    n, words = len(ids), len(plan_text(ids).split())
    done, sent, _seat = _review(tmp_path, ids, monkeypatch, {"words": words, "files": n, "routes": n})
    assert sent == ["fix the capability mapping"] * 2
    assert done.rounds[0].size_note is None and done.rounds[0].facts.size.over == {}


@pytest.mark.parametrize("over, said, unsaid", [
    ({"words": 1, "files": 99, "routes": 99}, "Words by part", "most routes"),
    ({"words": 9999, "files": 99, "routes": 1}, "most routes", "Words by part"),
    ({"words": 9999, "files": 1, "routes": 99}, "files against 1", "Words by part"),
])
def test_only_what_is_over_is_named(over, said, unsaid):
    text = plan_text(("lending", "repairs"))
    read = plan_review.read_work_plan(text)
    is_ = {"words": len(text.split()), "files": 2, "routes": 2}
    size = plan_size.PlanSize(is_=is_, aim=over, over={k: is_[k] - over[k] for k in over if is_[k] > over[k]})
    note = plan_size.over_note(text, read, size)
    assert said in note and unsaid not in note and "Drop nothing the user asked for" in note


@pytest.mark.parametrize("word, long", [("part", 6), ("visit", 2)])
def test_the_longest_come_first_and_only_a_few_are_named(word, long):
    ids = [f"{word}{n}" for n in range(8)]
    text = plan_text(ids).replace(f"serves {word}{long}", f"serves {word}{long} " + "and so on " * 20)
    size = plan_size.PlanSize(is_={"words": 500}, aim={"words": 1}, over={"words": 499})
    longest = plan_size.over_note(text, plan_review.read_work_plan(text), size).split("The longest lines: ")[1].split(".\n")[0]
    assert longest.startswith(f"File manifest: `app/{word}{long}.py` (") and longest.count("; ") == plan_size.NAMED - 1


@pytest.mark.parametrize("says", ["a refused referral stays refused", "a tool that is given up blocks the loan for good"])
def test_a_finding_may_name_the_states_and_the_architect_is_told_to_judge_them(says):
    said = plan_review.Finding(check="user_ask", section=work_plan.STATES_SECTION, says=says)
    assert said.section == work_plan.STATES_SECTION and work_plan.STATES_SECTION in plan_review._TEACHING
    assert "you judge whether each answer is a real one" in plan_review._TEACHING


# ---- "never" is an answer, and what the states come to is counted ----

WHY = {"tools": "a tool given up is never lent again; the owner wrote so", "clinic": "never; a visit needs a new referral of its own"}


def _never(name, **more):
    """The block of the product's end state lasts for good, and says why."""
    def change(raw, states):
        states[WHERE[name][1]]["blocks"][0].update({"lifted_by": "", "route": None, "never_lifted": WHY[name], **more})
    return change


def _changed(name, change):
    raw = copy.deepcopy(PRODUCTS[name][1])
    change(raw, {(r["record"], s["name"]): s for r in raw["records"] for s in r["states"]})
    return work_plan.parse_plan(raw)


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_never_and_that_is_meant_passes_and_stands_in_the_plan_and_in_the_facts(name):
    assert _faults(name, _never(name)) == ""
    plan = _changed(name, _never(name))
    (record, state), what = WHERE[name][1], WHERE[name][2]
    line = next(x for x in work_plan.render_plan(plan, _order(PRODUCTS[name][0])).splitlines() if x.startswith(f"- {record}, `{state}` (an end)."))
    assert line.endswith(f"; never lifted: {WHY[name]}.") and "lifted by" not in line
    (fact,) = work_plan.record_facts(plan)
    assert fact.startswith(f"record {record!r}, state {state!r}: blocks {what!r} (") and fact.endswith(f"is never lifted, the Writer says: {WHY[name]}")


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("more, said", [
    ({"lifted_by": "a new one"}, "names what lifts it too"), ({"route": "the plan's"}, "names what lifts it too"),
    ({"never_lifted": " "}, "does not say how that is lifted"), ({"never_lifted": "", "lifted_by": "never; a new one is needed"}, "name the route that lifts it"),
])
def test_never_with_a_lift_and_a_never_that_is_not_said_in_its_place_go_back(name, more, said):
    if "route" in more:
        more = {"route": "POST " + {"tools": "/loans/swap", "clinic": "/referrals/again"}[name]}
    told = _faults(name, _never(name, **more))
    assert said in told and repr(WHERE[name][1][1]) in told


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_a_table_with_nothing_odd_has_no_facts(name):
    assert work_plan.record_facts(work_plan.parse_plan(PRODUCTS[name][1])) == []


ODD = {
    "a state nobody can reach": (lambda r: r["states"].append(_state("mislaid", end=True)), "no move leads to {first!r}, 'mislaid': it begins in one of them"),
    "two states nobody can come to": (lambda r: r["states"].extend([_state("lost", moves=[("found", "x", None)]), _state("found", moves=[("lost", "x", None)])]),
                                      "no way leads to 'lost', 'found' from where it begins"),
    "a way round with no end": (lambda r: (r["states"][0]["moves"].append({"to": "waits", "by": "x"}), r["states"].extend([_state("waits", moves=[("asks", "x", None)]), _state("asks", moves=[("waits", "x", None)])])),
                                "from 'waits', 'asks' no way leads to an end"),
}


@pytest.mark.parametrize("name", list(PRODUCTS))
@pytest.mark.parametrize("odd", list(ODD))
def test_what_is_odd_in_the_states_is_a_fact_and_returns_no_plan(name, odd):
    record, first = WHERE[name][0]
    change, said = ODD[odd]

    def at(raw, _states):
        change(next(r for r in raw["records"] if r["record"] == record))

    assert _faults(name, at) == ""
    facts = work_plan.record_facts(_changed(name, at))
    assert any(fact.startswith(f"record {record!r}: ") and said.format(first=first) in fact for fact in facts)


@pytest.mark.parametrize("states, said", [
    ([_state("on", moves=[("off", "x", None)]), _state("off", moves=[("on", "x", None)])], ["record 'lamp': from 'on', 'off' no way leads to an end"]),
    ([_state("open", moves=[("held", "x", None), ("open", "x", None)]), _state("held", moves=[("open", "x", None), ("shut", "x", None)]), _state("shut", end=True)], []),
])
def test_a_record_that_only_goes_round_begins_where_the_plan_names_it_first(states, said):
    raw = {**copy.deepcopy(PRODUCTS["tools"][1]), "records": [{"record": "lamp", "states": states}]}
    assert work_plan.record_facts(work_plan.parse_plan(raw)) == said


@pytest.mark.parametrize("told, words", [
    (rules.PLAN_RULES, 'say that in "never_lifted" with the reason'), (rules.PLAN_RULES, "never name a route that does not really lift it"),
    (plan_review._TEACHING, "whether a route that is said to lift a block really does"), (plan_review._TEACHING, "(``record_facts``); any of them may be right"),
])
def test_both_seats_are_told_that_never_is_an_answer(told, words):
    assert words in " ".join(told.split())


@pytest.mark.parametrize("name", list(PRODUCTS))
def test_the_architect_gets_the_facts_and_code_returns_no_plan_for_them(tmp_path, name):
    raw = json.loads(_changed(name, _never(name)).model_dump_json())["records"]
    raw.append({"record": "lamp", "states": [_state("on", moves=[("off", "x", None)]), _state("off", moves=[("on", "x", None)])]})
    ids = ("lending", "repairs") if name == "tools" else ("visits", "referrals")
    write_inputs(tmp_path, ids=ids, plan=plan_text(ids))
    target = tmp_path / work_plan.PLAN_JSON_RELPATH
    target.write_text(json.dumps({**json.loads(target.read_text(encoding="utf-8")), "records": raw}), encoding="utf-8")
    seat = Scripted([verdict("feedback"), verdict("pass")])
    sent = []
    done = plan_review.review_plan(tmp_path, build_id="b", reviewer=seat, writer_revise=sent.append, reply_returns=0)
    assert done.decision == "approved" and len(sent) == 1 and "lamp" not in sent[0] and WHY[name] not in sent[0]
    facts = done.rounds[-1].facts.record_facts
    assert len(facts) == 2 and WHY[name] in facts[0] and facts[1] == "record 'lamp': from 'on', 'off' no way leads to an end"
    assert all(json.dumps(fact, ensure_ascii=False) in seat.prompts[0][1]["content"] for fact in facts)

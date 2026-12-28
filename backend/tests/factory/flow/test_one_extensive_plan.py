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
            "records": records}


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
    assert len(shown) == sum(len(r["states"]) for r in raw["records"])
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

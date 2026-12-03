"""A finding handed to the writer says what was checked and what came back.

A failed screen step carries what its kind expected and the failure text the
run recorded; a failed function carries why, what it was called with and what
it answered. A finding handed back word for word after the writer's last
round is marked unchanged, in the handback and in the log.

Every product id, capability id, step target and message below is invented.
"""

from __future__ import annotations

import pytest

import app.factory.build.grader as grader
import app.factory.build.grader_findings as gf
import app.factory.build.product_grader.function_grader as fg
import app.factory.build.product_grader.ui_grader as ug
from app.factory.build import runner as runner_mod
from tests.factory.test_a_grader import (  # noqa: F401
    IDS,
    READS_INPUT,
    WRITER_RUN,
    _bp,
    _fake_pass,
    _fake_pass_harness,
    _workspace,
    independent_grader,
    smoke_blueprint,
)

BPS = [
    {"product_id": "quillon-desk", "product_name": "Quillon Desk", "summary": "parcel files",
     "ui_modules": ["dock_board"], "capabilities": [{"id": "parcel_tally", "description": "Tally parcels."}]},
    {"product_id": "verrin_ops", "product_name": "Verrin Ops", "summary": "kiln logs",
     "ui_modules": ["kiln_wall", "map"], "capabilities": [{"id": "kiln_cycle", "description": "Log kiln cycles."}]},
]
NO_DOCS = {"ask": "Run the floor.", "documents": {"file_types": [], "uploads": False}}


def _report(results_by_title):
    """A Playwright JSON report: title -> list of result dicts."""
    return {"suites": [{"specs": [
        {"title": title, "tests": [{"results": results}]} for title, results in results_by_title.items()
    ]}]}


def _passed(names):
    return {n: [{"status": "passed"}] for n in names}


# --- report_failures --------------------------------------------------------

@pytest.mark.parametrize("message, want", [
    ("\x1b[31mError: expect(locator).toBeVisible() failed\x1b[39m\n\nLocator:  getByText(/zeta/i).first()",
     "Error: expect(locator).toBeVisible() failed Locator: getByText(/zeta/i).first()"),
    ("Expected: 200\nReceived: 404", "Expected: 200 Received: 404"),
])
def test_failure_text_is_the_runs_own_message_cleaned(message, want):
    report = _report({"bind:name": [{"status": "failed", "error": {"message": message}}]})
    assert ug.report_failures(report) == {"bind:name": want}


@pytest.mark.parametrize("field", ["error", "errors"])
def test_failure_text_is_read_from_error_or_errors(field):
    result = {"status": "failed"}
    result[field] = {"message": "boom one"} if field == "error" else [{"message": ""}, {"message": "boom two"}]
    got = ug.report_failures(_report({"route:/v1/a": [result]}))
    assert got == {"route:/v1/a": "boom one" if field == "error" else "boom two"}


@pytest.mark.parametrize("secret", ["tok-alpha-123", "tok-beta-987"])
def test_failure_text_redacts_the_bearer(secret):
    msg = f"GET /v1/x Authorization: Bearer {secret} -> 500"
    got = ug.report_failures(_report({"route:/v1/x": [{"status": "failed", "error": {"message": msg}}]}), secret)
    assert secret not in got["route:/v1/x"] and ug.REDACTED in got["route:/v1/x"]


@pytest.mark.parametrize("extra", [0, 1])
def test_failure_text_is_cut_at_the_boundary(extra):
    msg = "x" * (ug.FAILURE_CHARS + extra)
    got = ug.report_failures(_report({"s": [{"status": "failed", "error": {"message": msg}}]}))
    assert len(got["s"]) == ug.FAILURE_CHARS


@pytest.mark.parametrize("report", [
    _report(_passed(["load:/", "bind:name"])),
    _report({"bind:name": [{"status": "failed"}]}),          # failed, no message
    _report({"bind:name": [{"status": "failed", "error": {"message": "   "}}]}),
    [],
    "not a report",
])
def test_no_failure_text_where_none_was_recorded(report):
    assert ug.report_failures(report) == {}


@pytest.mark.parametrize("first, second", [("first", "second"), ("retry one", "retry two")])
def test_failure_text_first_failing_result_wins_and_nested_suites_are_read(first, second):
    report = {"suites": [{"suites": [{"specs": [{"title": "s", "tests": [{"results": [
        {"status": "passed"},
        {"status": "failed", "error": {"message": first}},
        {"status": "failed", "error": {"message": second}},
    ]}]}]}]}]}
    assert ug.report_failures(report) == {"s": first}


# --- parse_report rows ------------------------------------------------------

@pytest.mark.parametrize("bp", BPS)
def test_a_failed_step_row_carries_expected_and_saw(bp):
    names = [s.name for s in ug.ui_plan(bp, NO_DOCS)]
    statuses = _passed(names)
    statuses["bind:name"] = [{"status": "failed", "error": {"message": f"no text {bp['product_id']}"}}]
    grade = ug.parse_report(_report(statuses), bp, NO_DOCS)
    rows = {r["name"]: r for r in grade.steps}
    assert rows["bind:name"]["expected"] == f"the first page shows the product name '{bp['product_name']}' " \
        "as text a user can read (case-insensitive; any run of spaces matches)"
    assert rows["bind:name"]["saw"] == f"no text {bp['product_id']}"
    for name, row in rows.items():
        if name != "bind:name":
            assert "expected" not in row and "saw" not in row, name


@pytest.mark.parametrize("bp", BPS)
def test_a_failed_step_with_no_text_says_so(bp):
    names = [s.name for s in ug.ui_plan(bp, NO_DOCS)]
    route = next(n for n in names if n.startswith("route:"))
    statuses = _passed([n for n in names if n != route])   # route absent from the report
    grade = ug.parse_report(_report(statuses), bp, NO_DOCS)
    row = next(r for r in grade.steps if r["name"] == route)
    assert row["saw"] == ug.NO_FAILURE_TEXT
    assert row["expected"] == f"GET {row['target']} with the grading bearer answers 200"


@pytest.mark.parametrize("secret", ["sekret-one-aa", "sekret-two-bb"])
def test_parse_report_redacts_the_bearer_it_is_given(secret):
    bp = BPS[0]
    names = [s.name for s in ug.ui_plan(bp, NO_DOCS)]
    statuses = _passed(names)
    statuses["load:/"] = [{"status": "failed", "error": {"message": f"header {secret}"}}]
    rows = {r["name"]: r for r in ug.parse_report(_report(statuses), bp, NO_DOCS, secret=secret).steps}
    assert rows["load:/"]["saw"] == f"header {ug.REDACTED}"


@pytest.mark.parametrize("bp", BPS)
def test_a_not_run_chain_step_carries_no_evidence(bp):
    brief = {"ask": "Read files.", "documents": {"file_types": ["pdf"], "uploads": True}}
    names = [s.name for s in ug.ui_plan(bp, brief)]
    statuses = _passed(names)
    statuses["attach:pdf"] = [{"status": "failed", "error": {"message": "no + button"}}]
    statuses["parsed:status"] = [{"status": "skipped"}]
    rows = {r["name"]: r for r in ug.parse_report(_report(statuses), bp, brief).steps}
    assert rows["parsed:status"]["status"] == ug.NOT_RUN and "saw" not in rows["parsed:status"]
    assert rows["attach:pdf"]["saw"] == "no + button"


@pytest.mark.parametrize("target", ["/t", "/v1/other"])
def test_every_step_kind_has_an_expectation(target):
    kinds = set(ug.KIND_JS)
    assert kinds == set(ug.KIND_EXPECTS)
    assert all(ug.expectation(ug.UiStep("n", k, target)) for k in kinds)
    assert target in ug.expectation(ug.UiStep("n", "route", target))
    assert ug.expectation(ug.UiStep("n", "no_such_kind", target)) == ""


@pytest.mark.parametrize("row, want", [
    ({"expected": "A", "saw": "B"}, "expected: A; saw: B"),
    ({"expected": "C"}, "expected: C"),
    ({"saw": "D"}, "saw: D"),
    ({}, ""),
])
def test_step_evidence(row, want):
    assert ug.step_evidence(row) == want


# --- function evidence ------------------------------------------------------

@pytest.mark.parametrize("inputs, answers", [
    ([{"qty": 3}, {"qty": 4}], ["{'total': 9}", "{'total': 9}"]),
    ([{"rate": 0.5}, {"rate": 0.75}], ["1", "1"]),
])
def test_function_evidence_names_why_inputs_and_answers(inputs, answers):
    r = fg.FunctionResult("cap_x", False, [], ["field_dependence"], fg.ONE_RESULT,
                          probe={"inputs": inputs, "corrections": [], "answers": answers})
    ev = fg.function_evidence(r)
    assert ev.startswith(f"why: {fg.ONE_RESULT}; called with: ")
    assert fg._cut(inputs) in ev and fg._cut(answers) in ev


@pytest.mark.parametrize("passed_kind", ["two", "one"])
def test_a_survived_mutant_says_no_field_moved_the_answer(passed_kind):
    r = fg.FunctionResult("cap_y", passed_kind == "two", [], ["field_dependence"], "",
                          one_input_passed=passed_kind == "one")
    assert fg.function_evidence(r) == "why: no single input field it declares changed its answer"


@pytest.mark.parametrize("detail, want", [("", ""), ("rc=1", "why: rc=1"), ("rc=9", "why: rc=9")])
def test_function_evidence_leaves_out_parts_it_lacks(detail, want):
    assert fg.function_evidence(fg.FunctionResult("cap_z", False, [], [], detail)) == want


@pytest.mark.parametrize("n, cut", [(fg.EVIDENCE_CHARS, False), (fg.EVIDENCE_CHARS + 1, True)])
def test_evidence_cut_boundary(n, cut):
    got = fg._cut("y" * n)
    assert len(got) == fg.EVIDENCE_CHARS and got.endswith("...") is cut


@pytest.mark.parametrize("bad_id, detail", [("cap_bad", "rc=2"), ("cap_worse", "rc=3")])
def test_grade_evidence_is_for_failing_functions_only(bad_id, detail):
    good = fg.FunctionResult("cap_ok", True, ["field_dependence"], [], "")
    bad = fg.FunctionResult(bad_id, False, [], ["field_dependence"], detail)
    grade = fg.FunctionGrade([good, bad], min_functions=1)
    assert grade.evidence(bad_id) == f"why: {detail}"
    assert grade.evidence("cap_ok") == "" and grade.evidence("nope") == ""


# --- the item and its row ---------------------------------------------------

@pytest.mark.parametrize("item, evidence, rule, where", [
    ("UI step FAIL: bind:name", "expected: the first page shows the text qq; saw: none", "screen_walk", "bind:name"),
    ("UI step FAIL: route:/v1/kiln_cycle", "expected: GET /v1/kiln_cycle answers 200", "screen_walk",
     "route:/v1/kiln_cycle"),
    ("function grade FAIL: parcel_tally", "why: two inputs gave one result", "function_check", "parcel_tally"),
    ("function grade FAIL: kiln_cycle", "why: rc=1; answered: [\"x\"]", "function_check", "kiln_cycle"),
])
def test_the_row_locates_the_finding_by_name_not_by_its_evidence(item, evidence, rule, where):
    full = grader._with_evidence(item, evidence)
    assert full == f"{item}{grader.EVIDENCE_SEP}{evidence}"
    row = gf.finding_row(full, gf.WRITER, features={"parcel_tally", "kiln_cycle"})
    assert (row["rule"], row["where"]) == (rule, where)
    assert evidence.split(":")[0] in row["quote"]


@pytest.mark.parametrize("item", ["UI step FAIL: load:/", "function grade FAIL: kiln_cycle"])
def test_no_evidence_leaves_the_item_bare(item):
    assert grader._with_evidence(item, "") == item


@pytest.mark.parametrize("prefix", ["UI step FAIL: ", "function grade FAIL: "])
def test_the_findings_separator_is_the_graders(prefix):
    seps = {shape[0]: shape[3] for shape in gf.ITEM_SHAPES}
    assert seps[prefix] == grader.EVIDENCE_SEP


class _Fns:
    def __init__(self, text):
        self.text = text

    def evidence(self, name):
        return f"{self.text}:{name}"


@pytest.mark.parametrize("fns, want", [(_Fns("a"), "a:c1"), (_Fns("b"), "b:c1"), (object(), "")])
def test_fn_evidence_reads_the_grade_or_nothing(fns, want):
    assert grader._fn_evidence(fns, "c1") == want


# --- unchanged findings -----------------------------------------------------

@pytest.mark.parametrize("items, last, unchanged", [
    (["A", "B"], ["A"], ["A"]),
    (["C", "D"], ["C", "D"], ["C", "D"]),
    (["E"], [], []),
    (["F"], ["F -- other observation"], []),
    ([], ["G"], []),
])
def test_mark_unchanged(items, last, unchanged):
    handed, same = runner_mod.mark_unchanged(items, last)
    assert same == unchanged
    assert handed == [i + runner_mod.UNCHANGED_NOTE if i in unchanged else i for i in items]


def _run_rounds(monkeypatch, tmp_path, blueprint, verdicts):
    from app.factory.build.authority import BuildRole
    from app.factory.build.runner import RoleRunner

    monkeypatch.delenv(grader.DISABLE_ENV, raising=False)
    seq = iter(verdicts)
    monkeypatch.setattr(grader, "run_grader", lambda **kw: next(seq))
    roles = _fake_pass_harness(monkeypatch)
    handed: list = []

    def writer(ctx):
        handed.append(tuple(str(i) for i in ctx.work_list))
        return _fake_pass(ctx)

    roles[BuildRole.WRITER] = writer
    r = RoleRunner(blueprint, tmp_path / "build", roles=roles,
                   brief='{"ask": "Count the items on hand.", "documents": {"file_types": [], "uploads": false}}')
    r.run()
    return r, handed


def _nc(item):
    return grader.GraderVerdict(tier=grader.NOT_CERTIFIED, items=(item,), writer_items=(item,))


@pytest.mark.parametrize("item", [
    "UI step FAIL: bind:name -- expected: the first page shows the text zz; saw: not visible",
    "function grade FAIL: plinket_check -- why: two inputs gave one result",
])
def test_a_finding_repeated_word_for_word_is_handed_back_marked_and_logged(
    smoke_blueprint, tmp_path, monkeypatch, item  # noqa: F811
):
    from app.factory.build.ledger import EventKind

    r, handed = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, [_nc(item)] * 6)
    reworks = [h for h in handed if h]
    assert reworks[0] == (item,)
    assert all(h == (item + runner_mod.UNCHANGED_NOTE,) for h in reworks[1:]) and len(reworks) >= 2
    events = [e for e in r.ledger.events() if e.kind is EventKind.REWORK
              and (e.payload or {}).get("gate") == grader.GRADER_GATE]
    assert all(e.payload["failure_names"] == [item] for e in events)
    notes = [e for e in r.ledger.events() if e.kind is EventKind.NOTE and (e.payload or {}).get("unchanged")]
    assert len(notes) == len(reworks) - 1 and notes[0].payload["unchanged"] == [item]


@pytest.mark.parametrize("stem", ["UI step FAIL: bind:name -- saw: ", "function grade FAIL: plinket_check -- answered: "])
def test_a_finding_whose_observation_changed_is_not_marked(smoke_blueprint, tmp_path, monkeypatch, stem):  # noqa: F811
    from app.factory.build.ledger import EventKind

    verdicts = [_nc(f"{stem}{n}") for n in range(6)]
    r, handed = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, verdicts)
    reworks = [h for h in handed if h]
    assert len(reworks) >= 2
    assert not any(runner_mod.UNCHANGED_NOTE in i for h in reworks for i in h)
    # No round had an unchanged finding: no NOTE carries the key at all.
    assert not [e for e in r.ledger.events() if e.kind is EventKind.NOTE and "unchanged" in (e.payload or {})]


# --- verdict stability ------------------------------------------------------


@pytest.mark.parametrize("layer, identity", [("function", "cap_a"), ("layer2", "invented question B")])
def test__writer_finding_key_uses_the_typed_layer_and_identity(layer, identity):
    key = grader._writer_finding_key(layer, identity)
    assert identity in key
    assert key != grader._writer_finding_key(f"other-{layer}", identity)


@pytest.mark.parametrize("item, typed", [
    ("function grade FAIL: cap_a -- why: observation", "typed-a"),
    ("UI step FAIL: load:/ -- saw: observation", "typed-b"),
])
def test_grader_writer_keys_prefers_the_typed_identity(item, typed):
    verdict = grader.GraderVerdict(
        tier=grader.NOT_CERTIFIED, items=(item,), writer_items=(item,), writer_keys=(typed,)
    )
    assert runner_mod.grader_writer_keys(verdict) == (typed,)
    legacy = grader.GraderVerdict(
        tier=grader.NOT_CERTIFIED, items=(item,), writer_items=(item,), writer_keys=(typed, "extra")
    )
    assert runner_mod.grader_writer_keys(legacy) == (item,)


@pytest.mark.parametrize("payload, expected", [
    ({"observed_failure_keys": ["new-a"], "failure_keys": ["active-a", "active-b"]}, ["new-a"]),
    ({"observed_failure_keys": [], "failure_keys": ["active-b"]}, []),
])
def test_round_observed_keys_excludes_contested_rows(payload, expected):
    assert runner_mod.round_observed_keys(payload) == expected


@pytest.mark.parametrize("first, second", [
    ("re-run writer on: invented question A -- grader FAIL: \"first evidence\"",
     "re-run writer on: invented question B -- grader FAIL: \"second evidence\""),
    ("function grade FAIL: cap_a -- why: first observation",
     "UI step FAIL: route:/v1/cap_b -- saw: second observation"),
])
def test_a_finding_leaves_only_after_two_consecutive_passes(first, second):
    first_key, second_key = f"key:{first}", f"key:{second}"
    previous = {
        "failure_names": [first, second],
        "failure_keys": [first_key, second_key],
        "contested_keys": [second_key],
    }
    once = runner_mod.stabilize_grader_verdict(
        grader.GraderVerdict(tier=grader.CERTIFIED), previous
    )
    assert once.tier == grader.NOT_CERTIFIED
    assert once.writer_items == (first,)
    assert once.writer_keys == (first_key,)
    assert once.contested_keys == (first_key,)
    twice = runner_mod.stabilize_grader_verdict(
        grader.GraderVerdict(tier=grader.CERTIFIED),
        {"failure_names": list(once.writer_items), "failure_keys": list(once.writer_keys),
         "contested_keys": list(once.contested_keys)},
    )
    assert twice.tier == grader.CERTIFIED
    assert twice.writer_items == () and twice.contested_keys == ()


@pytest.mark.parametrize("old, new", [
    ("re-run writer on: invented question -- grader FAIL: \"old evidence\"",
     "re-run writer on: invented question -- grader FAIL: \"new evidence\""),
    ("function grade FAIL: cap_q -- why: old observation",
     "function grade FAIL: cap_q -- why: new observation"),
])
def test_a_refailing_contested_finding_resets_its_pass_streak(old, new):
    key = "typed-finding-identity"
    previous = {"failure_names": [old], "failure_keys": [key], "contested_keys": [key]}
    current = grader.GraderVerdict(
        tier=grader.NOT_CERTIFIED, items=(new,), writer_items=(new,), writer_keys=(key,)
    )
    stabilized = runner_mod.stabilize_grader_verdict(current, previous)
    assert stabilized.writer_items == (new,)
    assert stabilized.writer_keys == (key,)
    assert stabilized.contested_keys == ()


@pytest.mark.parametrize("item, gap", [
    ("re-run writer on: invented question -- grader FAIL: \"evidence\"", "layer not read"),
    ("UI step FAIL: load:/ -- saw: refused", "screen walk not run"),
])
def test_an_ungraded_round_is_not_a_pass(item, gap):
    previous = {"failure_names": [item], "failure_keys": [item], "contested_keys": [item]}
    current = grader.GraderVerdict(
        tier=grader.NOT_CERTIFIED, items=(gap,), ungraded=(gap,)
    )
    stabilized = runner_mod.stabilize_grader_verdict(current, previous)
    assert stabilized.writer_items == (item,)
    assert stabilized.contested_keys == (item,)
    assert stabilized.ungraded == (gap,)


@pytest.mark.parametrize("item", [
    "re-run writer on: invented question -- grader FAIL: \"quoted evidence\"",
    "function grade FAIL: cap_q -- why: two inputs gave one result",
])
def test_one_clean_sample_hands_the_finding_back_contested_and_the_second_releases_it(
    smoke_blueprint, tmp_path, monkeypatch, item  # noqa: F811
):
    from app.factory.build.ledger import EventKind

    clean = grader.GraderVerdict(tier=grader.CERTIFIED)
    r, handed = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, [_nc(item), clean, clean])
    assert handed == [(), (item,), (item + runner_mod.CONTESTED_NOTE,)]
    assert runner_mod.UNCHANGED_NOTE not in handed[-1][0]
    reworks = [e for e in r.ledger.events() if e.kind is EventKind.REWORK
               and (e.payload or {}).get("gate") == grader.GRADER_GATE]
    assert reworks[-1].payload["contested_keys"] == [item]
    assert reworks[-1].payload["contested_findings"] == [item]
    assert any(e.kind is EventKind.RUN_SUCCEEDED for e in r.ledger.events())


# --- run_grader: the public path ------------------------------------------

@pytest.mark.parametrize("step, saw, cap, why", [
    ("load:/", "Timeout 5000ms exceeded", "invoice_total", "rc=2"),
    ("route:/v1/visit_log", "status 404", "visit_log", "two inputs gave one result"),
])
def test_run_grader_hands_each_failure_on_with_its_evidence(
    tmp_path, independent_grader, monkeypatch, step, saw, cap, why  # noqa: F811
):
    row = {"name": step, "status": "failed", "expected": "GET answers 200", "saw": saw}

    class _Ui:
        ran = True
        errors: list = []
        ok = False
        failing = [step]
        not_run: list = []
        steps = [row, {"name": "other:step", "status": "passed"}]

        def to_dict(self):
            return {"ok": False, "ran": True, "failing": [step], "steps": self.steps}

    monkeypatch.setattr(
        grader, "_grade_ui", lambda blueprint, root, gradroot, base_url, brief=None: (_Ui(), True, ""),
    )
    real = fg.grade_functions

    def graded(*a, **kw):
        grade = real(*a, **kw)
        bad = fg.FunctionResult(cap, False, [], [], why, probe={"inputs": [{"n": 1}], "answers": [{"t": 7}]})
        grade.functions = [f for f in grade.functions if f.capability_id != cap] + [bad]
        return grade

    monkeypatch.setattr(fg, "grade_functions", graded)
    ws = _workspace(tmp_path, {i: READS_INPUT for i in IDS})
    verdict = grader.run_grader(
        plan_capabilities=IDS, blueprint=_bp(IDS), workspace=ws, product_id="invented-product",
        writer_run=WRITER_RUN,
    )
    assert f"UI step FAIL: {step} -- expected: GET answers 200; saw: {saw}" in verdict.writer_items
    fn_item = (f"function grade FAIL: {cap} -- why: {why}; "
               'called with: [{"n": 1}]; answered: [{"t": 7}]')
    assert fn_item in verdict.writer_items
    assert len(verdict.writer_keys) == len(verdict.writer_items)
    assert len(set(verdict.writer_keys)) == len(verdict.writer_keys)
    assert not any(i.startswith("UI step FAIL: other:step") for i in verdict.writer_items)


@pytest.mark.parametrize("bp, words", [(BPS[0], "header"), (BPS[1], "sent Bearer")])
def test_grade_ui_redacts_its_own_bearer_from_the_failure_text(tmp_path, bp, words):
    import json
    from pathlib import Path

    names = [st.name for st in ug.ui_plan(bp, NO_DOCS)]
    seen = {}

    def fake(cmd, **kw):
        env = kw["env"]
        seen["bearer"] = env[ug.BEARER_ENV]
        results = {n: [{"status": "passed"}] for n in names}
        results[names[0]] = [{"status": "failed", "error": {"message": f"{words} {env[ug.BEARER_ENV]}"}}]
        Path(env["PLAYWRIGHT_JSON_OUTPUT_NAME"]).write_text(json.dumps(_report(results)), encoding="utf-8")

    g = ug.grade_ui(bp, tmp_path, base_url="http://x", run=fake, brief=NO_DOCS)
    row = {r["name"]: r for r in g.steps}[names[0]]
    assert seen["bearer"] and seen["bearer"] not in row["saw"]
    assert row["saw"] == f"{words} {ug.REDACTED}"


@pytest.mark.parametrize("a, b", [("UI step FAIL: load:/ -- saw: x", "UI step FAIL: load:/ -- saw: y"),
                                  ("function grade FAIL: cap_q -- why: rc=1", "function grade FAIL: cap_q -- why: rc=4")])
def test_unchanged_is_against_the_round_just_before_not_an_older_one(
    smoke_blueprint, tmp_path, monkeypatch, a, b  # noqa: F811
):
    r, handed = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, [_nc(a), _nc(b), _nc(a), _nc(a)] + [_nc(a)] * 2)
    reworks = [h for h in handed if h]
    observed = [tuple(i.replace(runner_mod.UNCHANGED_NOTE, "") for i in h
                      if runner_mod.CONTESTED_NOTE not in i) for h in reworks]
    assert observed[:3] == [(a,), (b,), (a,)]


# --- test debt named by the #324 verdicts -----------------------------------

@pytest.mark.parametrize("secret, message, want", [
    ("tok-XYZ", "Bearer tok-\x1b[2mXYZ", "Bearer {}"),
    ("dev-local-token", "sent dev-\x1b[1mlocal-token\x1b[22m twice", "sent {} twice"),
])
def test_a_bearer_split_by_a_colour_code_is_still_redacted(secret, message, want):
    got = ug.report_failures(_report({"s": [{"status": "failed", "error": {"message": message}}]}), secret)
    assert got == {"s": want.format(ug.REDACTED)}


@pytest.mark.parametrize("first, other", [("E", "S"), ("from error", "from errors")])
def test_the_error_field_wins_over_the_errors_list(first, other):
    result = {"status": "failed", "error": {"message": first}, "errors": [{"message": other}]}
    assert ug.report_failures(_report({"s": [result]})) == {"s": first}


#: Each kind's sentence must say what its body checks: a fragment of the
#: Playwright body and the words for it in the sentence.
@pytest.mark.parametrize("kind, js, words", [
    ("load", "toBe(200)", "answers 200"),
    ("load", "expect(errs).toEqual([])", "no console error"),
    ("screen", "toBe(200)", "answers 200"),
    ("route", "toBe(200)", "answers 200"),
    ("parsed", "timeout: 60000", "within 60 s"),
    ("cited_answer", "timeout: 90000", "within 90 s"),
    ("attach_pdf", "name: '+'", "'+' button"),
    ("attach_xlsx", "setInputFiles", "file input"),
])
def test_each_kinds_sentence_says_what_its_body_checks(kind, js, words):
    assert js in ug.KIND_JS[kind]
    assert words in ug.expectation(ug.UiStep("n", kind, "/t"))


@pytest.mark.parametrize("target", ["/v1/parcel_tally", "/v1/kiln_cycle"])
def test_the_honest_error_sentence_names_the_statuses_its_body_accepts(target):
    said = ug.expectation(ug.UiStep("n", "honest_error", target))
    assert said.startswith(f"POST {target} ")
    assert " or ".join(str(c) for c in ug.HONEST_ERROR_STATUSES) in said
    assert all(str(c) in ug.KIND_JS["honest_error"] for c in ug.HONEST_ERROR_STATUSES)
    assert said.endswith("never 200") and "answers 200" not in said


@pytest.mark.parametrize("detail, want", [
    ("line one\n\n   line two", "why: line one line two"),
    ("tab\tseparated\t\tdetail\n", "why: tab separated detail"),
])
def test_function_evidence_collapses_whitespace(detail, want):
    assert fg.function_evidence(fg.FunctionResult("cap_w", False, [], [], detail)) == want


@pytest.mark.parametrize("cap, detail", [("cap_ok", "stale detail"), ("cap_fine", "rc=0 earlier")])
def test_a_passing_function_has_no_evidence_even_with_a_detail_and_probe(cap, detail):
    good = fg.FunctionResult(cap, True, ["m"], [], detail, probe={"inputs": [{"a": 1}], "answers": ["2"]})
    assert fg.FunctionGrade([good], min_functions=1).evidence(cap) == ""


@pytest.mark.parametrize("length", [401, 700])
def test_the_unchanged_note_is_cut_but_its_payload_is_whole(smoke_blueprint, tmp_path, monkeypatch, length):  # noqa: F811
    from app.factory.build.ledger import EventKind

    stem = "UI step FAIL: load:/ -- saw: "
    item = stem + "q" * (length - len(stem))
    r, _handed = _run_rounds(monkeypatch, tmp_path, smoke_blueprint, [_nc(item)] * 6)
    notes = [e for e in r.ledger.events() if e.kind is EventKind.NOTE and "unchanged" in (e.payload or {})]
    assert notes and all(n.payload["unchanged"] == [item] for n in notes)
    head = "GRADER: 1 finding(s) unchanged two rounds running, handed back marked as unchanged: "
    assert all(n.detail == head + item[:400] for n in notes)


@pytest.mark.parametrize("payload, expected", [
    ({"failure_keys": ["legacy-a"], "failure_names": ["item-a"]}, ["legacy-a"]),
    ({"failure_names": ["legacy-b"]}, ["legacy-b"]),
])
def test_round_observed_keys_falls_back_to_the_legacy_round(payload, expected):
    assert runner_mod.round_observed_keys(payload) == expected

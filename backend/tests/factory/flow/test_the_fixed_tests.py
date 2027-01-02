"""The fixed tests: one body for every product, each run only where the product has what it is about.

The first: whatever is sent in place of a value, the product answers. It takes it or it
refuses it, and it never breaks. Three right products pass it (``test_qa_gen``); here each is
broken in one place and only that test says so.

The others the Architect answers in the QA list he seals: each runs on the route and field he
names, or its reason stands on the report. The first of them: a made-up proof is refused.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.factory.flow import qa_brief, qa_gen, quality_report
from app.factory.flow.qa_gen import FIXED_LEAD, ODD_TEST_ID, FixedUse, generate_testing
from app.factory.flow.qa_receipts import ProbeResult, TesterReceipt
from app.factory.flow.qa_tester import run_generated_round
from tests.factory.flow import audited_products as running
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted
from tests.factory.flow.test_qa_gen import PRODUCTS, SEED, _Build, _by_key, _failed, _not_run, _order, _run, _Start
from tests.factory.flow.test_stories_of_the_second_time import _root
from tests.factory.flow.test_the_first_administrator_proves_it import CODE, PROOFS

#: What rounds an amount that came as text, as money is rounded: more figures than it can hold end in ``otherwise``.
ROUNDED = """    import decimal
    if isinstance({word}, str) and {word}.isdigit():
        try:
            decimal.Decimal({word}).quantize(decimal.Decimal("0.01"))
        except decimal.InvalidOperation:
            {otherwise}
"""
#: Where that is put in the two products: the line it stands before.
KEPT = '    pid = "paper-%d" % (len(PAPERS) + 1)\n'
RANGE = "        if not 0 <= metres <= 15:\n"

#: A fault planted in a right product: the file, what stands there, what is put in its place, and what the test says.
BREAKS = {
    "a secret longer than what hashes it takes": (
        "sites", "main.py", '    users = store.load("users")\n    if b.email in users:',
        '    if len(b.password.encode()) > 72:\n        raise ValueError("the hash takes 72 bytes")\n    users = store.load("users")\n    if b.email in users:',
        'POST /users answered 500 to password="' + "x" * 39 + "... (5000 letters)"),
    "a figure too large to round": (
        "tides", "app.py", 'float(sent["metres"])', 'round(float(sent["metres"]) * 1000) / 1000',
        "POST /readings raised OverflowError: cannot convert float infinity to integer on metres=1e+308"),
    "an id nobody made": (
        "sites", "main.py", '    if site_id not in sites:\n        raise HTTPException(status_code=404, detail="no site")\n    return sites[site_id]',
        "    return sites[site_id]", "GET /sites/{site_id} answered 500 to site_id="),
    "a name in letters a cookie cannot hold": (
        "shelf", "shelf.py", '"seat-of-" + quote(name))', '"seat-of-" + name)', 'POST /session answered 500 to name="' + chr(0x0634) * 39 + "... (100 letters)"),
    "an empty file of the kind it takes": (
        "shelf", "shelf.py", '"size": len(await scan.read())}', '"size": len((await scan.read()).splitlines()[0])}',
        'POST /papers answered 500 to scan=an empty file named "deed.csv"'),
    "a long name of the kind it takes": (
        "shelf", "shelf.py", "    pid = \"paper-%d\" % (len(PAPERS) + 1)", "    if len(scan.filename) > 255:\n        raise OSError(\"File name too long\")\n    pid = \"paper-%d\" % (len(PAPERS) + 1)",
        'POST /papers answered 500 to scan=a file of 8 letters named "xxxxxxxx'),
    "an amount sent as text that is too long to round": (
        "shelf", "shelf.py", KEPT, ROUNDED.format(word="title", otherwise="raise") + KEPT,
        'POST /papers answered 500 to title="' + "9" * 30 + '"'),
    "a count of three hundred figures": (
        "sites", "main.py", '    sid = "s%d" % (len(sites) + 1)', '    if b.floors > 10 ** 100:\n        raise OverflowError("too many figures")\n    sid = "s%d" % (len(sites) + 1)',
        'POST /sites answered 500 to floors="' + "9" * 39 + "... (300 letters)"),
    "a number sent as text that is too long to round": (
        "tides", "app.py", RANGE, ROUNDED.format(word='sent["metres"]', otherwise="raise").replace("    ", "        ") + RANGE,
        "POST /readings raised InvalidOperation: [<class 'decimal.InvalidOperation'>] on metres=\"" + "9" * 30 + '"'),
}


@pytest.mark.parametrize("fault", list(BREAKS))
def test_what_breaks_a_product_is_caught_by_the_one_test_of_it(tmp_path, fault):
    name, file, old, new, said = BREAKS[fault]
    product = PRODUCTS[name]
    assert product.files[file].count(old) == 1, f"the anchor of {fault!r} is not in the product once"
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert receipt.status == "FAIL" and _failed(receipt) == {ODD_TEST_ID} and not _not_run(receipt)
    told = next(r for r in receipt.results if r.item_id.endswith(ODD_TEST_ID))
    assert said in " ".join(told.unmet)
    # Only the calls that broke are kept, and none of them is the plan's own: nobody is asked whose fault it is.
    assert told.calls and told.calls[-1]["as_planned"] is False and told.calls[-1]["status"] >= 500


@pytest.mark.parametrize("name", ["deed of the north yard and the two plots behind it.csv", "deed.v1.signed by both.csv"])
def test_a_crash_on_an_empty_file_is_told_with_its_whole_name(tmp_path, name):
    product, (_, file, old, new, _said) = PRODUCTS["shelf"], BREAKS["an empty file of the kind it takes"]
    plan = product.plan()
    _by_key(plan, "POST /papers").sample["scan"]["filename"] = name
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)}, plan=plan)
    told = next(r for r in receipt.results if r.item_id.endswith(ODD_TEST_ID))
    assert f'answered 500 to scan=an empty file named "{name}"' in " ".join(told.unmet)
    assert {"scan": f'an empty file named "{name}"'} in [call["sent"] for call in told.calls]


@pytest.mark.parametrize("name, file, line, word, refuse", [
    ("shelf", "shelf.py", KEPT, "title", 'raise HTTPException(status_code=422, detail="too long")'),
    ("tides", "app.py", RANGE, 'sent["metres"]', 'return _answer(start_response, "422 Unprocessable Entity", {"detail": "too long"})'),
])
def test_a_product_that_refuses_a_number_too_long_to_round_passes(tmp_path, name, file, line, word, refuse):
    product = PRODUCTS[name]
    rounds = ROUNDED.format(word=word, otherwise=refuse)
    rounds = rounds.replace("    ", "        ") if name == "tides" else rounds
    assert product.files[file].count(line) == 1
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(line, rounds + line)})
    assert receipt.status == "PASS" and not _failed(receipt) and not _not_run(receipt)


@pytest.mark.parametrize("routes, written", [(None, True), (1, False)], ids=["a route takes a value", "no route takes one"])
def test_it_is_written_only_where_a_route_takes_a_value(routes, written):
    product = PRODUCTS["tides"]
    plan = product.plan()
    plan = plan if routes is None else plan.model_copy(update={"routes": plan.routes[:routes]})
    made = generate_testing(plan, _order("tides", product.caps), product.level, SEED)
    assert (ODD_TEST_ID in [entry["id"] for entry in made.manifest]) is written
    assert (f"def {ODD_TEST_ID}(" in made.module_text) is written


def _proof_round(tmp_path, name, any_will_do):
    """The product of ``PROOFS`` with its proof, run with the fixed test on the route and field that take it."""
    product = PRODUCTS[name]
    key, setting, field, file, edits = PROOFS[name]
    plan = product.plan()
    route = _by_key(plan, key)
    route.request.append(field)
    route.required.append(field)
    route.request_types[field] = "text"
    route.sample[field] = CODE
    root = tmp_path / "product"
    root.mkdir()
    for path, text in product.files.items():
        for old, new in edits if path == file else []:
            assert text.count(old) == 1
            text = text.replace(old, new)
        if any_will_do and path == file:
            compared = "not secrets.compare_digest("
            assert text.count(compared) == 1
            text = text.replace(compared, "False and (")
        (root / path).write_text(text, encoding="utf-8")
    qa = tmp_path / "qa"
    qa.mkdir()
    gen = generate_testing(plan, _order(name, product.caps), product.level, SEED, fixed=[FixedUse(id="made_up_proof", route=key, field=field)])
    build = _Build(build_id="b" * 32, round=1, status="BUILT", start=_Start(argv=["x"], port=8000, health="/health"))
    done = run_generated_round(build, 1, root, qa, gen.module_text, [e["id"] for e in gen.manifest],
                               fingerprint="f" * 64, settings={setting: CODE}, tests_timeout_s=300)
    assert done.could_not_run is False, done.receipt.reason
    return done.receipt, [e["id"] for e in gen.manifest if e["id"].startswith(FIXED_LEAD)]


@pytest.mark.parametrize("name", list(PROOFS))
@pytest.mark.parametrize("any_will_do", [False, True], ids=["refuses", "takes any"])
def test_a_route_that_takes_any_proof_fails_its_fixed_test_and_no_other(tmp_path, name, any_will_do):
    receipt, fixed = _proof_round(tmp_path, name, any_will_do)
    assert len(fixed) == 1 and not _not_run(receipt)
    assert _failed(receipt) == (set(fixed) if any_will_do else set())
    assert receipt.status == ("FAIL" if any_will_do else "PASS")


#: An answer of the Architect that code cannot run on the plan of ``sites``, and what he is told.
WRONG = [
    ([{"id": "no_such"}], "there is no such test"),
    ([{"id": "made_up_proof", "route": "POST /nowhere", "field": "email"}], "is not a route of the plan"),
    ([{"id": "made_up_proof", "route": "POST /sites", "field": "floors"}], "is not a text field"),
    ([{"id": "made_up_proof", "route": "POST /users", "field": "no_field"}], "is not a text field"),
    ([{"id": "made_up_proof", "route": "POST /sites/{site_id}/seal", "field": "site_id"}], "refuses the person the tests sign in"),
    ([{"id": "made_up_proof", "route": "POST /users", "field": "email", "not_here": "none"}], "give one of the two"),
    ([{"id": "made_up_proof", "route": "POST /users", "field": "email"}, {"id": "made_up_proof", "not_here": "none"}], "give one of the two"),
    ([{"id": "made_up_proof", "route": "POST /users", "field": "email"}] * 2, "given twice"),
]


@pytest.mark.parametrize("given, said", WRONG)
def test_an_answer_code_cannot_run_is_named(given, said):
    plan, uses = PRODUCTS["sites"].plan(), [FixedUse(**one) for one in given]
    faults = qa_gen.fixed_faults(uses, plan)
    assert len(faults) == 1 and said in faults[0]


@pytest.mark.parametrize("name, asked", [("sites", ["made_up_proof"]), ("shelf", ["made_up_proof"]), ("tides", [])])
def test_a_product_is_asked_only_for_what_its_plan_can_have(name, asked):
    plan = PRODUCTS[name].plan()
    assert list(qa_gen.fixed_asked(plan)) == asked
    # with no sign-in there is nobody to prove anything: no test, and no line on the report either
    assert [one["id"] for one in qa_gen.fixed_untried([], plan)] == asked


@pytest.mark.parametrize("name, kind", [("sites", "does_not_apply"), ("shelf", "no_route"), ("sites", None), ("shelf", None)])
def test_a_fixed_test_not_here_says_what_kind_of_reason_it_is(name, kind):
    """The kind of the Architect's reason comes back beside it; with no kind, the entry is as it was."""
    plan = PRODUCTS[name].plan()
    given = {"id": "made_up_proof", "not_here": "nobody signs up here"}
    uses = [FixedUse(**given, **({"kind": kind} if kind else {}))]
    assert qa_gen.fixed_faults(uses, plan) == []
    (entry,) = qa_gen.fixed_untried(uses, plan)
    same = {"id": "made_up_proof", "what": qa_gen.fixed_asked(plan)["made_up_proof"], "why": "nobody signs up here"}
    assert entry == ({**same, "kind": kind} if kind else same)


def _with_a_proof(monkeypatch, name):
    """The audited product with the proof of ``PROOFS`` in its plan: the use that runs on it, and the start setting that holds it."""
    key, setting, field, _file, _edits = PROOFS[name]
    product = running.PRODUCTS[name]

    def plan():
        made = product.plan()
        route = _by_key(made, key)
        route.request.append(field)
        route.required.append(field)
        route.request_types[field] = "text"
        route.sample[field] = CODE
        route.purpose += f" The first administrator proves it with the setup code that the deploy setting {setting} holds."
        return made

    monkeypatch.setitem(running.PRODUCTS, name, SimpleNamespace(caps=product.caps, level=product.level, files=product.files, plan=plan))
    return {"id": "made_up_proof", "route": key, "field": field}, {"name": setting, "value": CODE}


def _held():
    return TesterReceipt(build_id=running.BUILD, fingerprint="f", status="PASS", results=[ProbeResult(item_id="t", ran=True, observation="")])


@pytest.mark.parametrize("name", list(PROOFS))
@pytest.mark.parametrize("answer, why", [("run", None), ("not_here", "one keeper, named by the owner"), ("left out", "no reason was given")])
def test_the_architects_answer_becomes_a_test_or_a_line_of_the_report(tmp_path, monkeypatch, name, answer, why):
    use, setting = _with_a_proof(monkeypatch, name)
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["settings"] = [setting]
    if answer == "run":
        reply["fixed"] = [use]
    elif answer == "not_here":
        reply["fixed"] = [{"id": "made_up_proof", "not_here": "one keeper,\n named by the owner"}]
    seat = Scripted([reply])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=0)
    system, user = (m["content"] for m in seat.prompts[0])
    assert user.count(f"{qa_brief.FIXED_HEADER}\n- [made_up_proof] {qa_gen.FIXED['made_up_proof'].what}\n") == 1 and '"fixed"' in system
    brief, plan = qa_brief.load_qa_brief(qa), running.PRODUCTS[name].plan()
    written = [entry["id"] for entry in qa_brief.load_testing_manifest(qa) if entry["id"].startswith(FIXED_LEAD)]
    assert len(written) == (1 if answer == "run" else 0)
    came = {qa_gen.qa_story.test_name(story.id): "held" for story in brief.stories}
    left = [one for one in quality_report.untried(plan, brief, came, _held()) if one["id"] == "fixed made_up_proof"]
    assert [(one["why"], one["safety"], one["line"]) for one in left] == ([] if why is None else [(why, True, qa_gen.FIXED["made_up_proof"].what)])
    # sealed again on the same plan, the answer stands as it was
    qa_brief.seal_again(root, qa, brief.settings)
    assert qa_brief.load_qa_brief(qa).fixed == brief.fixed
    assert [entry["id"] for entry in qa_brief.load_testing_manifest(qa) if entry["id"].startswith(FIXED_LEAD)] == written


#: For each product, a text field of a route that no deploy setting holds: the test may not be bent to it.
OTHER = {"sites": {"route": "POST /users", "field": "email"}, "shelf": {"route": "POST /session", "field": "name"}}


@pytest.mark.parametrize("name", list(PROOFS))
@pytest.mark.parametrize("settings, kept", [(True, True), (False, False)], ids=["the setting holds it", "no setting holds it"])
def test_an_answer_that_is_wrong_falls_away_alone(tmp_path, monkeypatch, name, settings, kept):
    use, setting = _with_a_proof(monkeypatch, name)
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["settings"] = [setting] if settings else []
    reply["fixed"] = [{"id": "made_up_proof", "route": "POST /nowhere", "field": "x"}, {"id": "made_up_proof", **OTHER[name]}, use]
    qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
    brief = qa_brief.load_qa_brief(qa)
    assert [one.model_dump(exclude_defaults=True) for one in brief.fixed] == ([use] if kept else [])
    assert [story.id for story in brief.stories] == ["tried_twice"]


@pytest.mark.parametrize("held, said", [("another value", ["no start setting holds the value"]), ("the sample", []), (None, [])])
def test_a_test_for_what_a_setting_holds_takes_no_other_field(held, said):
    plan = PRODUCTS["sites"].plan()
    sample = _by_key(plan, "POST /users").sample["email"]
    values = None if held is None else {sample if held == "the sample" else held}
    faults = qa_gen.fixed_faults([FixedUse(id="made_up_proof", route="POST /users", field="email")], plan, values)
    assert len(faults) == len(said) and all(words in fault for words, fault in zip(said, faults))


@pytest.mark.parametrize("settings", [7, True, "x", [7], [{"name": "K", "value": ["a"]}], [{"name": "K", "value": {"a": 1}}], [{"name": "K", "from_value": ["a"]}]])
def test_settings_in_no_shape_end_no_build(settings):
    assert qa_brief._sound_fixed([], PRODUCTS["sites"].plan(), settings) == []


@pytest.mark.parametrize("name", list(qa_brief.QaReply.model_fields))
def test_the_reply_he_is_shown_names_every_list_he_may_answer(name):
    shown = qa_brief._TEACHING.rpartition("Reply with one JSON object ")[2]
    assert f'"{name}": [' in shown


@pytest.mark.parametrize("shape", ['{"id", "route", "field"}', '{"id", "not_here", "kind"}'])
def test_the_reply_he_is_shown_has_both_shapes_of_an_answer_on_a_fixed_test(shape):
    assert shape in qa_brief._TEACHING.rpartition("Reply with one JSON object ")[2]


@pytest.mark.parametrize("kind", ["does_not_apply", "no_route"])
def test_he_is_taught_to_say_in_one_word_why_a_fixed_test_is_not_here(kind):
    taught = " ".join(qa_brief._TEACHING.split())
    assert '{"id", "not_here", "kind"}' in taught and f'"{kind}"' in taught.split('{"id", "not_here", "kind"}')[1].split("Never bend")[0]


@pytest.mark.parametrize("name", ["sites", "shelf"])
@pytest.mark.parametrize("field", ["stories", "fixed"])
@pytest.mark.parametrize("given", [7, True, "x", {"id": "one"}])
def test_a_list_given_as_something_else_goes_back_and_ends_no_build(tmp_path, monkeypatch, name, field, given):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    bad = {**reply, field: given}
    with pytest.raises(qa_brief.QaError) as refused:
        qa_brief.check_qa_reply(bad, [])
    assert str(refused.value) == f"{field} must be a list"
    seat = Scripted([bad, reply])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert f"{field} must be a list" in seat.prompts[1][-1]["content"]
    assert [s.id for s in qa_brief.load_qa_brief(qa).stories] == ["tried_twice"]


@pytest.mark.parametrize("name", ["sites", "shelf"])
@pytest.mark.parametrize("field, kept", [("stories", []), ("fixed", ["tried_twice"])])
@pytest.mark.parametrize("given", [7, True])
def test_after_the_last_return_what_is_no_list_falls_away_alone(tmp_path, monkeypatch, name, field, kept, given):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    qa_brief.write_qa_brief(root, qa, Scripted([{**reply, field: given}]), build_id=running.BUILD, reply_returns=0)
    brief = qa_brief.load_qa_brief(qa)
    assert [s.id for s in brief.stories] == kept and brief.fixed == []

"""The Architect is shown the form of the start settings he seals, a money value that is no
use comes back to him, and what a refused call answered reaches the Writer.

Two real builds were started with a value that could not work: a sign-in secret shorter than
its block takes, and a tax rate given as 13.5 where the Factory's own file reads 0.135. No
Writer can put a sealed setting right, so both bent the product. Two products here: a tool
library and a flower shop.
"""

from __future__ import annotations

import json
import os

import pytest

from app.factory.flow import collector, factory_stamp, inspection, money_settings, qa_brief, qa_round, rules
from app.factory.flow.qa_gen import ODD_TEST_ID
from app.factory.flow.qa_receipts import GraderReceipt, ProbeResult, TesterReceipt

from . import plan_review_fixtures as fixtures
from .plan_review_fixtures import Reviser, Scripted, plan_text, verdict, write_inputs
from .test_flow_run_step6 import _reply
from .test_qa_gen import PRODUCTS, _failed, _not_run, _run

#: The block, what its card reads, its rule on the secret, the secret's name, a money setting, a bad and a good value.
TOOLS = ("member_door", [{"kind": "credential", "scope": "env:DOOR_SECRET"}], "without a secret of 32 characters nobody gets in",
         "DOOR_SECRET", "PLATFORM_TAX_RATE", "20", "0.2")
FLOWERS = ("order_bell", [{"kind": "env", "scope": "BELL_WORD"}, {"kind": "caller", "scope": "input"}], "a word under 16 letters rings nothing",
           "BELL_WORD", "PLATFORM_RATE_RIBBON", "-3", "3")


def _card(row, reads=None):
    return {"block": {"id": row[0], "description": f"{row[0]} lets people in.", "reads": row[1] if reads is None else reads,
                      "acceptance": [{"id": "short", "check": row[2], "status": "refused"}]}}


def _product(tmp_path, monkeypatch, row, level="pilot", decision="use_whole"):
    """An approved plan that uses the row's block and one that reads no setting."""
    root = tmp_path / "product"
    write_inputs(root, level)
    plain = fixtures.json_plan
    named = [(row[0], decision), ("plain_list", "use_whole")]
    blocks = [{"block_id": bid, "decision": what, "how": "as it is"} for bid, what in named]
    monkeypatch.setattr(fixtures, "json_plan", lambda *a, **k: {**plain(*a, **k), "blocks": blocks})
    pulled = {row[0]: _card(row), "plain_list": _card(("plain_list", [{"kind": "caller", "scope": "input"}], "an empty list is said to be empty"))}
    (root / collector.COLLECTION_RELPATH).write_text(json.dumps({"pulled": pulled}), encoding="utf-8")
    factory_stamp.stamp(root, level)
    text = plan_text(extra_files=["app/config.py"]).replace("extra file", f"reads {row[3]}, {row[4]} and PLATFORM_COUNTRY")
    qa_brief.plan_review.review_plan(root, build_id="b1", reviewer=Scripted([verdict("feedback"), verdict("pass")]),
                                     writer_revise=Reviser(root, [text]), reply_returns=0)
    return root


class Seat:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def __call__(self, messages):
        if messages[-1]["content"] == qa_brief._READING:
            return {"corrections": []}
        self.asked.append(messages)
        return self.replies[min(len(self.asked), len(self.replies)) - 1]


def _seal(root, tmp_path, *settings):
    replies = [{**_reply(root), "settings": [{"name": n, "value": v} for n, v in one.items()]} for one in settings]
    seat = Seat(*replies)
    qa_brief.write_qa_brief(root, tmp_path / "qa", seat, build_id="b1", reply_returns=1)
    return seat


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=["tools", "flowers"])
def test_a_money_value_that_is_no_use_goes_back_before_anything_is_sealed(tmp_path, monkeypatch, row):
    root = _product(tmp_path, monkeypatch, row)
    seat = _seal(root, tmp_path, {row[4]: row[5]}, {row[4]: row[6]})
    assert len(seat.asked) == 2
    back = seat.asked[1][-1]["content"]
    assert f"setting {row[4]}: {row[4]} must be a finite number" in back and repr(row[5]) in back
    assert qa_brief.load_start_settings(tmp_path / "qa") == {row[4]: row[6]}


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=["tools", "flowers"])
def test_with_a_value_that_stays_wrong_nothing_is_sealed(tmp_path, monkeypatch, row):
    root = _product(tmp_path, monkeypatch, row)
    with pytest.raises(qa_brief.QaRefused, match=row[4]):
        _seal(root, tmp_path, {row[4]: row[5]})
    assert not (tmp_path / "qa" / qa_brief.QA_BRIEF_NAME).exists()


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=["tools", "flowers"])
def test_his_real_message_holds_the_form_of_the_settings(tmp_path, monkeypatch, row):
    root = _product(tmp_path, monkeypatch, row)
    told = _seal(root, tmp_path, {row[3]: "x"}).asked[0][1]["content"]
    forms = told.split(qa_brief.FORMS_HEADER)[1].split("\n\n")[0]
    assert f"- {row[2]}\n" in forms + "\n" and f"- {row[0]} lets people in." in forms and row[3] in forms
    assert all(f"- {line}" in forms for line in factory_stamp.money_lines(root)) and "0.15 is 15 per cent" in forms
    assert "plain_list" not in forms and "said to be empty" not in forms and "caller" not in forms
    # The Writer's own lines are the same lines.
    assert set(factory_stamp.money_lines(root)) <= set(factory_stamp.writer_lines(root))


@pytest.mark.parametrize("row", [TOOLS, FLOWERS], ids=["tools", "flowers"])
def test_a_block_the_plan_leaves_out_and_a_level_without_money_say_nothing(tmp_path, monkeypatch, row):
    root = _product(tmp_path, monkeypatch, row, level="prototype", decision="not_used")
    # With no money file of the Factory's, a setting of that name is the product's own.
    seat = _seal(root, tmp_path, {row[4]: row[5]})
    assert len(seat.asked) == 1 and qa_brief.FORMS_HEADER not in seat.asked[0][1]["content"]
    assert qa_brief.load_start_settings(tmp_path / "qa") == {row[4]: row[5]}


@pytest.mark.parametrize("name, value, good", [
    ("PLATFORM_TAX_RATE", "13.5", False), ("PLATFORM_TAX_RATE", "0.135", True), ("PLATFORM_TAX_RATE", "1", True),
    ("PLATFORM_TAX_RATE", "", False), ("PLATFORM_TAX_RATE", "nan", False), ("PLATFORM_RATE_FEE", "20", True),
    ("PLATFORM_RATE_FEE", "-1", False), ("PLATFORM_COUNTRY", "IE", True), ("PLATFORM_COUNTRY", "Ireland", False),
    ("PLATFORM_CURRENCY", "EUR", True), ("PLATFORM_CURRENCY", "€", False), ("PLATFORM_TIMEZONE", "UTC", True), ("DOOR_SECRET", "x", True),
])
def test_the_check_takes_what_the_product_s_own_file_takes(monkeypatch, name, value, good):
    fault = factory_stamp.money_fault(name, value)
    assert (fault == "") is good and (good or name in fault)
    if name.startswith("PLATFORM_TAX") or name.startswith("PLATFORM_RATE"):
        monkeypatch.setenv(name, value)
        read = money_settings.tax_rate if name.endswith("TAX_RATE") else lambda: money_settings.rate("fee")
        if good:
            assert read() == float(os.environ[name])
        else:
            with pytest.raises(money_settings.MoneySettingMissing):
                read()


@pytest.mark.parametrize("card, said", [
    ({"reads": [{"kind": "config", "scope": "runtime"}]}, ["b reads: config runtime"]),
    ({"reads": [{"kind": "env"}, {"kind": "file", "scope": "folder"}], "acceptance": [{"id": "x"}, "odd"]}, ["b reads: env"]),
    ({"reads": ["odd"], "description": "d"}, []), ({"description": "names A_SETTING"}, []),
])
def test_a_card_speaks_of_settings_only_where_it_states_that_it_reads_one(card, said):
    assert collector.settings_said("b", card) == said


# ---- what the tests saw ----------------------------------------------------------


@pytest.mark.parametrize("name, file, old, new, broken", [
    ("sites", "main.py", 'return {"token": user["token"]}', 'raise HTTPException(status_code=500, detail="the secret is too short")', "test_route_post_login"),
    ("shelf", "shelf.py", '    response.set_cookie("seat", "seat-of-" + quote(name))\n    return {"name": name}',
     '    raise HTTPException(status_code=500, detail="the seat has no word")', "test_route_post_session"),
])
def test_the_words_of_the_answer_stand_with_every_test_they_stopped(tmp_path, name, file, old, new, broken):
    product = PRODUCTS[name]
    words = new.split('detail="')[1].split('"')[0]
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    assert _failed(receipt) - {ODD_TEST_ID} == {broken} and _not_run(receipt)
    assert all(words in said for r in receipt.results for said in r.unmet if r.unmet and not r.item_id.endswith(ODD_TEST_ID))


@pytest.mark.parametrize("name, file, old, new, seen", [
    ("sites", "main.py", 'return {"token": user["token"]}',
     'from fastapi.responses import HTMLResponse\n    return HTMLResponse("<!doctype html>\\n<html>\\n  <h1>the secret is too short</h1>\\n</html>\\n", 500)', "<h1>the secret is too short</h1>"),
    ("shelf", "shelf.py", '    response.set_cookie("seat", "seat-of-" + quote(name))\n    return {"name": name}',
     '    from fastapi.responses import PlainTextResponse\n    return PlainTextResponse("{\\n  \\"why\\": \\"the seat has no word\\"\\n}" + "\\n." * 300, 500)', '"why": "the seat has no word"'),
])
def test_an_answer_of_several_lines_is_told_whole_and_a_cut_is_marked(tmp_path, name, file, old, new, seen):
    product = PRODUCTS[name]
    assert old in product.files[file]
    receipt = _run(tmp_path, product, files={**product.files, file: product.files[file].replace(old, new)})
    said = [one for r in receipt.results for one in r.unmet if r.unmet and not r.item_id.endswith(ODD_TEST_ID)]
    assert said and all(seen in one and "\n" not in one for one in said)
    assert all((inspection.CUT in one) is (name == "shelf") and len(one) < 400 for one in said)


@pytest.mark.parametrize("value", ["Zq9-sealed-value-Zq9", 'a "quoted" long  word'])
def test_the_beginning_of_a_sealed_value_before_a_cut_is_covered(value):
    for shown in (json.dumps(value)[1:-1], " ".join(value.split())):
        for end in range(1, len(shown) + 1):
            line = inspection.hidden(f"bad: {shown[:end]}{inspection.CUT} (after GET /a)", ["other", value])
            whole = f"bad: {shown[:end]}{inspection.CUT} (after GET /a)"
            assert (line == whole) is (end < inspection.PART_CHARS), (end, line)
            assert end < inspection.PART_CHARS or line == f"bad: {inspection.REDACTED}{inspection.CUT} (after GET /a)"
    # Without a cut the beginning of a value is a word like any other.
    assert inspection.hidden(f"bad: {value[:6]} here", [value]) == f"bad: {value[:6]} here"


@pytest.mark.parametrize("value, seen", [("Bell-9", "Bell-9 is under 16 letters"), ("tiny secret", "refused: tiny secret, 32 are needed")])
def test_a_sealed_value_the_answer_repeats_is_covered(value, seen):
    result = ProbeResult(item_id="t::test_route_get_a", ran=True, observation="outcome=failed", unmet=[f"GET /a answered 500: {seen}"])
    tester = TesterReceipt.model_construct(results=[result], notes=[result])
    grader = GraderReceipt.model_construct(verdicts=[], level_breaches=[], advisory=[])
    lines = qa_round._failed_behaviour(tester, grader, [], [], True, {}, [value])
    assert len(lines) == 2 and not any(value in line for line in lines)
    assert all(seen.replace(value, inspection.REDACTED) in line for line in lines)


@pytest.mark.parametrize("words", ["A rule of a block about a secret or a sign-in is never made softer", "that block's row of the sheet, as its \"cannot\""])
def test_the_build_rules_say_a_sign_in_rule_is_never_softened(words):
    assert words in " ".join(rules.BUILD_RULES_BLOCK.split())

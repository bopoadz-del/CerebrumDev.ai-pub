"""Chain tests for step 8's round (qa_round.py): a real product driven by a
code-generated Testing List run in-process, a scripted reply for the Grader, the
outcome read as the Writer and the user would. ``run_qa_round`` and
``_failed_behaviour`` are named here.

The generated module is built here by hand from small ``_probe`` specs: one
pytest function per spec (``test_<id>``) that calls a route and asserts 200, plus
``test_the_app_boots``. The coverage manifest maps each function name to what it
covers, so a failing route test maps back to the order's own text (the Blind
Rule). The product serves ``/ping`` and ``/health`` and 404s everything else, so
a spec on ``/missing`` fails only its own route test; a product that cannot be
imported fails ``test_the_app_boots`` (the boot fact)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

import app.factory.flow.levels as levels
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.qa_receipts as qa_receipts
import app.factory.flow.qa_round as qa_round
from app.factory.flow.architect_order import ArchitectOrder, DocumentPart
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from tests.factory.flow.test_step8_grader_chain import quoted

LEVEL = levels.level_ids()[0]
REQUIREMENTS = ["first requirement of cap one", "second requirement of cap one"]
LOOSE = "a loose requirement line"
CRITERION = "criterion text of the grading item"
EVIDENCE = "evidence text of the grading item"

REQ0 = {"capability_id": "cap1", "requirement": 0}
REQ1 = {"capability_id": "cap1", "requirement": 1}

#: The product under test: an importable app serving /ping and /health, 404 else.
_APP = '''
from fastapi import FastAPI
app = FastAPI()
@app.get("/ping")
def ping():
    return {}
@app.get("/health")
def health():
    return {}
'''
#: A product that cannot be imported (the "does not boot" case).
_BROKEN_APP = 'raise RuntimeError("the product does not import")\n'

_MODULE_HEAD = '''
import importlib
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    import server
    importlib.reload(server)
    return TestClient(server.app)


def test_the_app_boots(client):
    assert client.get("/health").status_code == 200
'''


def _order() -> ArchitectOrder:
    return ArchitectOrder.model_validate(
        {
            "level": LEVEL,
            "product_name": "unit",
            "capabilities": [
                {"id": "cap1", "description": "d", "requirements": REQUIREMENTS, "origin": "user"}
            ],
            "unassigned_requirements": [LOOSE],
        }
    )


def _probe(item_id, path, cover):
    """A small spec for one generated route test: its id, the path it calls and
    what it covers. (The name is kept from the probe era; it is no longer a probe.)"""
    return {"id": item_id, "path": path, "cover": cover}


def _module(specs) -> str:
    parts = [_MODULE_HEAD]
    for spec in specs:
        parts.append(
            f'\n\ndef test_{spec["id"]}(client):\n'
            f'    r = client.get("{spec["path"]}")\n'
            f'    assert r.status_code == 200\n'
        )
    return "".join(parts)


def _manifest(specs):
    entries = [{"id": "test_the_app_boots", "covers": []}]
    entries += [{"id": f'test_{spec["id"]}', "covers": [spec["cover"]]} for spec in specs]
    return entries


def _grading(cover):
    return {"id": "g1", "covers": [cover], "criterion": CRITERION, "evidence": EVIDENCE}


def _seal_for_blind(qa: Path, grading, settings=()):
    """Seal a grading-only brief so ``blind_leaks`` can read the grading list
    (the round takes its lists as arguments; this is only for the blind check)."""
    sha = "t" * 64
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA, build_id="b1", level=LEVEL, seed="s", approved_plan_sha256="h",
        testing_sha256=sha, fingerprint=qa_brief.fingerprint(grading, list(settings), sha), grading=grading, settings=list(settings))
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True, indent=2), encoding="utf-8")


@dataclass
class Start:
    argv: list
    port: int
    health: str


@dataclass
class Build:
    build_id: str
    round: int
    status: str
    start: Optional[Start]


def _world(tmp_path: Path, round_=1, broken=False):
    product = tmp_path / "product"
    product.mkdir()
    (product / "server.py").write_text(_BROKEN_APP if broken else _APP, encoding="utf-8")
    return Build("b1", round_, "BUILT", Start([sys.executable, "server.py"], 0, "/health")), product, tmp_path / "qa"


def _llm(verdict="met", why="absent"):
    return lambda messages: {
        "verdicts": [{"item_id": "g1", "verdict": verdict, **(quoted(messages) if verdict == "met" else {"evidence": ""}), "why": why}]
    }


def _round(tmp_path, specs, llm, round_=1, max_rounds=2, grading_cover=None, broken=False, withheld=()):
    build, product, qa = _world(tmp_path, round_, broken=broken)
    qa.mkdir(parents=True, exist_ok=True)
    grading = [qa_brief.GradingItem(**_grading(grading_cover or {"unassigned": 0}))]
    _seal_for_blind(qa, grading)
    out = qa_round.run_qa_round(
        build, round_, product, qa, _module(specs), _manifest(specs), grading, {"f.txt": "alpha is the first of them all"},
        order=_order(), fingerprint="fp1", level_id=LEVEL, llm=llm, reply_returns=1,
        max_rounds=max_rounds, boot_timeout_s=60, withheld=withheld,
    )
    return out, qa


@pytest.mark.parametrize("probes", [["p1"], ["p1", "p2"]])
def test_run_qa_round_passes_when_tester_and_grader_both_pass(tmp_path, probes):
    out, _ = _round(tmp_path, [_probe(i, "/ping", REQ0) for i in probes], _llm())
    assert (out.status, out.feedback, out.reasons) == ("PASS", [], [])


@pytest.mark.parametrize("verdict, probe_path", [("met", "/missing"), ("not_met", "/ping")])
def test_failed_behaviour_sends_the_covered_order_text_and_never_list_text(tmp_path, verdict, probe_path):
    """The Blind Rule: one seat fails in turn; the Writer's feedback holds the
    order's own covered text and what the failed generated test itself saw (a
    test written from the Writer's own plan), and never the Architect's Grading
    List: no criterion, no evidence, no item id."""
    specs = [_probe("p1", probe_path, REQ0), _probe("p2", "/ping", REQ1)]
    out, qa = _round(tmp_path, specs, _llm(verdict), grading_cover={"unassigned": 0})
    assert out.status == "RETRY"
    sent = "\n".join(out.feedback)
    for list_text in (CRITERION, EVIDENCE, "g1"):
        assert list_text not in sent
    assert ("assert 404 == 200" in out.feedback) == (probe_path == "/missing")
    assert (REQUIREMENTS[0] in out.feedback) == (probe_path == "/missing")
    assert REQUIREMENTS[1] not in out.feedback
    assert (LOOSE in out.feedback) == (verdict == "not_met")
    # What the Grader found follows the text it covers; a met item sends nothing.
    assert (qa_round.FOUND_LEAD + "absent" in out.feedback) == (verdict == "not_met")
    assert qa_brief.blind_leaks(sent + "\n" + BLIND_SENTENCE, qa) == []


START_VALUE = "a start value only the sealed brief holds"


@pytest.mark.parametrize(
    ("why", "withheld", "sent"),
    [
        ("the listing page shows\n  no owner column", (), "the listing page shows no owner column"),
        ("no page does it", (START_VALUE,), "no page does it"),
        (f"it does not hold: {CRITERION}", (), None),
        (f"nothing to look at ({EVIDENCE})", (), None),
        (f"the page prints {START_VALUE}", (START_VALUE,), None),
    ],
)
def test_what_the_grader_found_is_sent_unless_it_carries_text_of_the_sealed_lists(tmp_path, why, withheld, sent):
    """Seat run (pilot): the Writer got a not-met item's requirement line alone,
    with nothing of what was wrong, and left it not met. The finding is sent on
    one line after the covered text. A finding that carries a criterion, an
    evidence text or a withheld start value is left out; the covered text still goes."""
    specs = [_probe("p1", "/ping", REQ0), _probe("p2", "/ping", REQ1)]
    out, qa = _round(tmp_path, specs, _llm("not_met", why), grading_cover={"unassigned": 0}, withheld=withheld)
    assert out.status == "RETRY"
    assert out.feedback == [LOOSE] + ([qa_round.FOUND_LEAD + sent] if sent else [])
    assert all(text not in "\n".join(out.feedback) for text in (CRITERION, EVIDENCE, START_VALUE))
    assert qa_brief.blind_leaks("\n".join(out.feedback) + "\n" + BLIND_SENTENCE, qa) == []


@pytest.mark.parametrize(
    ("stated", "where", "text"),
    [
        ({"value": "a plain start value"}, "value", "a plain start value"),
        ({"from_value": "a value to hash", "method": "bcrypt"}, "from_value", "a value to hash"),
    ],
)
def test_a_sealed_start_value_is_withheld_whichever_way_the_architect_states_it(tmp_path, stated, where, text):
    """A start setting gives its value plainly or as the value a method computes
    from. Either text is the sealed brief's own: it is listed, a prompt that
    holds it is a leak naming the setting, and one that does not is clean."""
    grading = [qa_brief.GradingItem(**_grading({"unassigned": 0}))]
    settings = [qa_brief.StartSetting(name="FIRST", value="another value"), qa_brief.StartSetting(name="SECOND", **stated)]
    _seal_for_blind(tmp_path, grading, settings)
    named = f"setting SECOND: {where}"
    assert qa_brief.sealed_pieces(tmp_path) == [
        ("g1: criterion", CRITERION), ("g1: evidence", EVIDENCE), ("setting FIRST: value", "another value"), (named, text)]
    prompt = f"{BLIND_SENTENCE}\nthe page prints {text}"
    assert qa_brief.blind_leaks(prompt, tmp_path) == [f"{named} appears in the Writer prompt"]
    assert qa_brief.blind_leaks(prompt, tmp_path, order_text=text) == []
    assert qa_brief.blind_leaks(f"{BLIND_SENTENCE}\nthe page prints nothing", tmp_path) == []


@pytest.mark.parametrize(
    ("probe_id", "cover", "text"),
    [("p1", REQ0, REQUIREMENTS[0]), ("q7", {"unassigned": 0}, LOOSE)],
)
def test_run_qa_round_the_last_round_holds_with_the_specific_reasons(tmp_path, probe_id, cover, text):
    specs = [_probe(probe_id, "/missing", cover), _probe("p9", "/ping", REQ1)]
    out, _ = _round(tmp_path, specs, _llm("not_met"), round_=2, grading_cover=REQ0)
    assert out.status == "HOLD"
    assert "g1: absent" in out.reasons and any(probe_id in r for r in out.reasons)
    assert text in out.feedback and REQUIREMENTS[0] in out.feedback
    assert CRITERION not in out.feedback


@pytest.mark.parametrize("count", [2, 3])
def test_failed_behaviour_a_product_that_does_not_boot_is_named_once_not_per_test(tmp_path, count):
    specs = [_probe(f"p{i}", "/ping", REQ0) for i in range(count)] + [_probe("px", "/ping", REQ1)]
    out, _ = _round(tmp_path, specs, _llm(), broken=True)
    assert out.status == "RETRY"
    assert out.feedback == [qa_round.BOOT_FAILURE_BEHAVIOUR]


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "2"])
def test_run_qa_round_refuses_an_invalid_max_rounds_before_anything_runs(tmp_path, bad):
    build, product, qa = _world(tmp_path)
    qa.mkdir(parents=True, exist_ok=True)
    specs = [_probe("p1", "/ping", REQ0), _probe("p2", "/ping", REQ1)]
    with pytest.raises(qa_round.MaxRoundsInvalid):
        qa_round.run_qa_round(
            build, 1, product, qa, _module(specs), _manifest(specs),
            [qa_brief.GradingItem(**_grading({"unassigned": 0}))], {},
            order=_order(), fingerprint="f", level_id=LEVEL, llm=_llm(), reply_returns=1,
            max_rounds=bad, boot_timeout_s=1,
        )
    assert not (qa / qa_receipts.TESTER_FILE).exists() and not (qa / qa_receipts.GRADER_FILE).exists()


@pytest.mark.parametrize("index", [0, 1])
def test_failed_behaviour_a_level_item_is_told_as_the_level_own_text(tmp_path, index):
    entries = levels.not_at_this_level(LEVEL)
    assert len(entries) > index, "the level data must list the item this test covers"
    specs = [_probe("p1", "/missing", {"level_item": index}), _probe("p2", "/ping", REQ0), _probe("p3", "/ping", REQ1)]
    out, _ = _round(tmp_path, specs, _llm())
    assert out.feedback == [entries[index], "assert 404 == 200"]


@pytest.mark.parametrize(
    ("probe_cover", "grading_cover", "verdict", "key"),
    [
        ({"unassigned": 7}, {"unassigned": 0}, "met", "unassigned:7"),
        (REQ0, {"capability_id": "cap9", "requirement": 0}, "not_met", "cap9"),
    ],
)
def test_failed_behaviour_a_cover_that_is_not_a_target_is_a_typed_error(
    tmp_path, probe_cover, grading_cover, verdict, key
):
    """A failed item whose cover is not among the order's and level's targets has no
    user text to send: the round raises CoverNotATarget naming the item and the key,
    never a raw KeyError."""
    specs = [_probe("p1", "/missing", probe_cover), _probe("p2", "/ping", REQ1)]
    with pytest.raises(qa_round.CoverNotATarget) as err:
        _round(tmp_path, specs, _llm(verdict), grading_cover=grading_cover)
    assert key in str(err.value)
    assert not isinstance(err.value, KeyError)


# ---- owner oracle: Grader then Tester; two independent seats; PASS needs both -----


@pytest.mark.parametrize(
    "specs",
    [
        [_probe("p1", "/ping", REQ0)],
        [_probe("p1", "/ping", REQ0), _probe("p2", "/ping", REQ0)],
    ],
)
def test_the_grader_runs_before_the_tester(tmp_path, monkeypatch, specs):
    calls = []
    tester = qa_round.qa_tester.run_generated_round
    grader = qa_round.grader_mod.run_grading

    def record_grader(*args, **kwargs):
        calls.append("grader")
        return grader(*args, **kwargs)

    def record_tester(*args, **kwargs):
        calls.append("tester")
        return tester(*args, **kwargs)

    monkeypatch.setattr(qa_round.grader_mod, "run_grading", record_grader)
    monkeypatch.setattr(qa_round.qa_tester, "run_generated_round", record_tester)
    out, _ = _round(tmp_path, specs, _llm())
    assert calls == ["grader", "tester"]
    assert out.status == "PASS"


@pytest.mark.parametrize("round_, expected", [(1, "RETRY"), (2, "HOLD")])
def test_a_grader_pass_with_a_tester_fail_never_passes_the_round(tmp_path, round_, expected):
    out, _ = _round(tmp_path, [_probe("p1", "/missing", REQ0)], _llm("met"), round_=round_)
    assert (out.grader.status, out.tester.status) == ("PASS", "FAIL")
    assert out.status == expected


@pytest.mark.parametrize("round_, expected", [(1, "RETRY"), (2, "HOLD")])
def test_a_tester_pass_with_a_grader_fail_never_passes_the_round(tmp_path, round_, expected):
    out, _ = _round(tmp_path, [_probe("p1", "/ping", REQ0)], _llm("not_met"), round_=round_)
    assert (out.tester.status, out.grader.status) == ("PASS", "FAIL")
    assert out.status == expected


@pytest.mark.parametrize("round_, expected", [(1, "PASS"), (2, "PASS")])
def test_both_seats_pass_in_the_same_round_is_a_round_pass(tmp_path, round_, expected):
    out, _ = _round(tmp_path, [_probe("p1", "/ping", REQ0)], _llm("met"), round_=round_)
    assert (out.grader.status, out.tester.status) == ("PASS", "PASS")
    assert out.status == expected


@pytest.mark.parametrize("part_id, words", [("the_sum", "water = flour x 0.68"), ("the_steps", "weigh first, then fold")])
def test_the_grader_is_shown_a_document_parts_own_words_and_a_fault_in_it_goes_back_with_them(tmp_path, monkeypatch, part_id, words):
    """The words the product must hold are what the Grader compares with, and what the
    Writer is told when it does not; a target without a document part is shown as before."""
    part = {"id": part_id, "kind": "formula", "document": "dough.md", "capability_id": "cap1", "use": "each order", "words": words}
    order = _order().model_copy(update={"document_parts": [DocumentPart(**part)]})
    monkeypatch.setitem(globals(), "_order", lambda: order)
    seen, answer = [], _llm("not_met")

    def grader(messages):
        seen.append(messages[1]["content"])
        return answer(messages)

    out, _ = _round(tmp_path, [_probe("p1", "/ping", REQ0)], grader, grading_cover={"document_part": part_id})
    assert words in seen[0] and LOOSE not in seen[0]
    assert out.status == "RETRY" and any(words in line for line in out.feedback)


@pytest.mark.parametrize(
    "note, sent",
    [
        ("the list has\n  no pages", "the list has no pages"),
        ("the reset link has no address", "the reset link has no address"),
        (f"it asks for more: {CRITERION}", None),
    ],
)
@pytest.mark.parametrize("verdict", ["met", "not_met"])
def test_the_graders_notes_go_to_the_writer_and_hold_no_build(tmp_path, verdict, note, sent):
    """A pilot was held in its last round for two things that were notes in the first; the
    Writer had never been told of either. A note with a text of the sealed lists stays out."""
    judged = _llm(verdict)

    def llm(messages):
        return {**judged(messages), "advisory": [{"item_id": "", "note": note}]}

    failing = [_probe("p1", "/missing" if verdict == "met" else "/ping", REQ0), _probe("p2", "/ping", REQ1)]
    out, qa = _round(tmp_path, failing, llm)
    assert out.status == "RETRY"
    assert [line for line in out.feedback if line.startswith(qa_round.NOTE_LEAD)] == ([qa_round.NOTE_LEAD + sent] if sent else [])
    assert qa_brief.blind_leaks("\n".join(out.feedback) + "\n" + BLIND_SENTENCE, qa) == []


@pytest.mark.parametrize("note", ["the list has no pages", "an unused helper stands in the code"])
def test_a_note_alone_holds_no_build(tmp_path, note):
    judged = _llm()
    out, _ = _round(tmp_path, [_probe("p1", "/ping", REQ0)],
                    lambda messages: {**judged(messages), "advisory": [{"item_id": "", "note": note}]})
    assert (out.status, out.feedback, out.grader.advisory) == ("PASS", [], [note])


@pytest.mark.parametrize("sealed", ["each loan shows\n  the day it is due", "the price of a loaf  is shown in the shop's own money"])
@pytest.mark.parametrize("place", ["note", "why"])
def test_a_sealed_text_written_over_two_lines_still_stays_out(tmp_path, sealed, place):
    said = "the page is missing it: " + " ".join(sealed.split())
    judged = _llm("not_met")

    def llm(messages):
        reply = judged(messages)
        if place == "why":
            return {**reply, "verdicts": [{**v, "why": said} for v in reply["verdicts"]]}
        return {**reply, "advisory": [{"item_id": "", "note": said}]}

    out, _ = _round(tmp_path, [_probe("p1", "/ping", REQ0)], llm, withheld=[sealed])
    assert out.status == "RETRY" and not any(said in line for line in out.feedback)
    (tmp_path / "told").mkdir()
    told, _ = _round(tmp_path / "told", [_probe("p1", "/ping", REQ0)], llm)
    assert any(said in line for line in told.feedback)

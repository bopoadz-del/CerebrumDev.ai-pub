"""Chain tests for step 8's round (qa_round.py): a real ``QA_BRIEF.json``
written in step 6's form and read back with ``load_testing_list`` /
``load_grading_list``, a real product booted by the Tester, a scripted reply
for the Grader, the outcome read as the Writer and the user would.
``run_qa_round`` and ``_failed_behaviour`` are named here."""

from __future__ import annotations

import socket
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

import app.factory.flow.levels as levels
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.qa_round as qa_round
from app.factory.flow.architect_order import ArchitectOrder
from app.factory.flow.brief_compiler import BLIND_SENTENCE

SERVER = textwrap.dedent(
    """
    import json, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            code = 200 if self.path in ("/health", "/ping") else 404
            raw = b"{}"
            self.send_response(code); self.send_header("Content-Length", "2")
            self.end_headers(); self.wfile.write(raw)
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)
LEVEL = levels.level_ids()[0]
REQUIREMENTS = ["first requirement of cap one", "second requirement of cap one"]
LOOSE = "a loose requirement line"
CRITERION = "criterion text of the grading item"
EVIDENCE = "evidence text of the grading item"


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
    return {
        "id": item_id,
        "covers": [cover],
        "probe": {"kind": "http", "method": "GET", "path": path},
        "expect": {"status": 200, "body_contains": "{}"},
    }


def _grading(cover):
    return {"id": "g1", "covers": [cover], "criterion": CRITERION, "evidence": EVIDENCE}


REQ0 = {"capability_id": "cap1", "requirement": 0}
REQ1 = {"capability_id": "cap1", "requirement": 1}


def _brief(qa: Path, testing, grading):
    """Write QA_BRIEF.json exactly as step 6's writer does, then load the lists back."""
    reply = qa_brief.QaReply.model_validate({"testing": testing, "grading": grading})
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA, build_id="b1", level=LEVEL, seed="s",
        approved_plan_sha256="h", fingerprint=qa_brief.fingerprint(reply.testing, reply.grading),
        testing=reply.testing, grading=reply.grading,
    )
    qa.mkdir(parents=True, exist_ok=True)
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    return qa_brief.load_testing_list(qa), qa_brief.load_grading_list(qa)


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


def _world(tmp_path: Path, round_=1, argv_tail=None):
    product = tmp_path / "product"
    product.mkdir()
    (product / "server.py").write_text(SERVER, encoding="utf-8")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    argv = [sys.executable, *(argv_tail or ["server.py", str(port)])]
    return Build("b1", round_, "BUILT", Start(argv, port, "/health")), product, tmp_path / "qa"


def _llm(verdict="met"):
    evidence = "alpha" if verdict == "met" else ""
    return lambda messages: {
        "verdicts": [{"item_id": "g1", "verdict": verdict, "evidence": evidence, "why": "absent"}]
    }


def _round(tmp_path, tests, llm, round_=1, max_rounds=2, grading_cover=None, **world):
    build, product, qa = _world(tmp_path, round_, **world)
    testing, grading = _brief(qa, tests, [_grading(grading_cover or {"unassigned": 0})])
    return qa_round.run_qa_round(
        build, round_, product, qa, testing, grading, {"f.txt": "alpha"},
        order=_order(), fingerprint="fp1", level_id=LEVEL, llm=llm, reply_returns=1,
        max_rounds=max_rounds, boot_timeout_s=3 if world else 20, http_timeout_s=5,
    ), qa


@pytest.mark.parametrize("probes", [["p1"], ["p1", "p2"]])
def test_run_qa_round_passes_when_tester_and_grader_both_pass(tmp_path, probes):
    out, _ = _round(tmp_path, [_probe(i, "/ping", REQ0) for i in probes], _llm())
    assert (out.status, out.feedback, out.reasons) == ("PASS", [], [])


@pytest.mark.parametrize("verdict, probe_path", [("met", "/missing"), ("not_met", "/ping")])
def test_failed_behaviour_sends_the_covered_order_text_and_never_list_text(tmp_path, verdict, probe_path):
    """The Blind Rule: one item of each kind fails in turn; the Writer's feedback holds the
    order's own covered text and no probe path, expectation, criterion or evidence."""
    tests = [_probe("p1", probe_path, REQ0), _probe("p2", "/ping", REQ1)]
    out, qa = _round(tmp_path, tests, _llm(verdict), grading_cover={"unassigned": 0})
    assert out.status == "RETRY"
    sent = "\n".join(out.feedback)
    for list_text in (probe_path, "/ping", "200", "status", "{}", CRITERION, EVIDENCE, "p1", "g1"):
        assert list_text not in sent
    assert (REQUIREMENTS[0] in out.feedback) == (probe_path == "/missing")
    assert REQUIREMENTS[1] not in out.feedback
    assert (LOOSE in out.feedback) == (verdict == "not_met")
    assert qa_brief.blind_leaks(sent + "\n" + BLIND_SENTENCE, qa) == []


@pytest.mark.parametrize(
    ("probe_id", "cover", "text"),
    [("p1", REQ0, REQUIREMENTS[0]), ("q7", {"unassigned": 0}, LOOSE)],
)
def test_run_qa_round_the_last_round_holds_with_the_specific_reasons(tmp_path, probe_id, cover, text):
    tests = [_probe(probe_id, "/missing", cover), _probe("p9", "/ping", REQ1)]
    out, _ = _round(tmp_path, tests, _llm("not_met"), round_=2, grading_cover=REQ0)
    assert out.status == "HOLD"
    assert "g1: absent" in out.reasons and any(probe_id in r for r in out.reasons)
    assert text in out.feedback and REQUIREMENTS[0] in out.feedback
    assert CRITERION not in out.feedback


@pytest.mark.parametrize("count", [2, 3])
def test_failed_behaviour_a_product_that_does_not_boot_is_named_once_not_per_probe(tmp_path, count):
    tests = [_probe(f"p{i}", "/ping", REQ0) for i in range(count)] + [_probe("px", "/ping", REQ1)]
    out, _ = _round(tmp_path, tests, _llm(), argv_tail=["-c", "raise SystemExit(3)"])
    assert out.status == "RETRY"
    assert out.feedback == [qa_round.BOOT_FAILURE_BEHAVIOUR]


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "2"])
def test_run_qa_round_refuses_an_invalid_max_rounds_before_anything_runs(tmp_path, bad):
    build, product, qa = _world(tmp_path)
    testing, grading = _brief(qa, [_probe("p1", "/ping", REQ0), _probe("p2", "/ping", REQ1)], [_grading({"unassigned": 0})])
    with pytest.raises(qa_round.MaxRoundsInvalid):
        qa_round.run_qa_round(
            build, 1, product, qa, testing, grading, {}, order=_order(), fingerprint="f",
            level_id=LEVEL, llm=_llm(), reply_returns=1, max_rounds=bad,
            boot_timeout_s=1, http_timeout_s=1,
        )
    assert sorted(p.name for p in qa.iterdir()) == [qa_brief.QA_BRIEF_NAME]


@pytest.mark.parametrize("index", [0, 1])
def test_failed_behaviour_a_level_item_is_told_as_the_level_own_text(tmp_path, index):
    entries = levels.not_at_this_level(LEVEL)
    assert len(entries) > index, "the level data must list the item this test covers"
    tests = [_probe("p1", "/missing", {"level_item": index}), _probe("p2", "/ping", REQ0), _probe("p3", "/ping", REQ1)]
    out, _ = _round(tmp_path, tests, _llm())
    assert out.feedback == [entries[index]]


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
    tests = [_probe("p1", "/missing", probe_cover), _probe("p2", "/ping", REQ1)]
    with pytest.raises(qa_round.CoverNotATarget) as err:
        _round(tmp_path, tests, _llm(verdict), grading_cover=grading_cover)
    assert key in str(err.value)
    assert not isinstance(err.value, KeyError)


# ---- owner oracle: Grader then Tester; two independent seats; PASS needs both -----


@pytest.mark.parametrize(
    "tests",
    [
        [_probe("p1", "/ping", REQ0)],
        [_probe("p1", "/ping", REQ0), _probe("p2", "/ping", REQ0)],
    ],
)
def test_the_grader_runs_before_the_tester(tmp_path, monkeypatch, tests):
    calls = []
    tester = qa_round.tester_mod.run_testing_list
    grader = qa_round.grader_mod.run_grading

    def record_grader(*args, **kwargs):
        calls.append("grader")
        return grader(*args, **kwargs)

    def record_tester(*args, **kwargs):
        calls.append("tester")
        return tester(*args, **kwargs)

    monkeypatch.setattr(qa_round.grader_mod, "run_grading", record_grader)
    monkeypatch.setattr(qa_round.tester_mod, "run_testing_list", record_tester)
    out, _ = _round(tmp_path, tests, _llm())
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

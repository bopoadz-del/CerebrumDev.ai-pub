"""Chain tests for step 8's round (qa_round.py): a real product booted by the
Tester, a scripted reply for the Grader, the outcome read as the Writer and
the user would. ``run_qa_round`` and ``_failed_behaviour`` are named here."""

from __future__ import annotations

import socket
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

import app.factory.flow.levels as levels
import app.factory.flow.qa_round as qa_round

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
GRADING = [{"id": "g1", "text": "the screen lists orders"}]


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


def _probe(item_id, path, behaviour=None):
    item = {
        "id": item_id,
        "probe": {"kind": "http", "method": "GET", "path": path},
        "expect": {"status": 200},
    }
    if behaviour:
        item["behaviour"] = behaviour
    return item


def _llm(verdict="met"):
    evidence = "alpha" if verdict == "met" else ""
    return lambda messages: {
        "verdicts": [{"item_id": "g1", "verdict": verdict, "evidence": evidence, "why": "absent"}]
    }


def _round(tmp_path, tests, llm, round_=1, max_rounds=2, **world):
    build, product, qa = _world(tmp_path, round_, **world)
    return qa_round.run_qa_round(
        build, round_, product, qa, tests, GRADING, {"f.txt": "alpha"},
        fingerprint="fp1", level_id=LEVEL, llm=llm, reply_returns=1,
        max_rounds=max_rounds, boot_timeout_s=3 if world else 20, http_timeout_s=5,
    )


@pytest.mark.parametrize("probes", [["p1"], ["p1", "p2"]])
def test_run_qa_round_passes_when_tester_and_grader_both_pass(tmp_path, probes):
    out = _round(tmp_path, [_probe(i, "/ping") for i in probes], _llm())
    assert (out.status, out.feedback, out.reasons) == ("PASS", [], [])


@pytest.mark.parametrize("verdict, probe_path", [("met", "/missing"), ("not_met", "/ping")])
def test_run_qa_round_either_failing_gives_retry_with_failed_behaviour_only(tmp_path, verdict, probe_path):
    tests = [_probe("p1", probe_path, "orders can be fetched")]
    out = _round(tmp_path, tests, _llm(verdict))
    assert out.status == "RETRY"
    sent = " ".join(out.feedback)
    assert probe_path not in sent and "200" not in sent and "status" not in sent
    assert ("orders can be fetched" in out.feedback) == (probe_path == "/missing")
    assert ("the screen lists orders" in out.feedback) == (verdict == "not_met")


@pytest.mark.parametrize(
    ("probe_id", "behaviour"), [("p1", "orders can be fetched"), ("q7", "a total is shown")]
)
def test_run_qa_round_the_last_round_holds_with_the_specific_reasons(tmp_path, probe_id, behaviour):
    out = _round(tmp_path, [_probe(probe_id, "/missing", behaviour)], _llm("not_met"), round_=2)
    assert out.status == "HOLD"
    assert "g1: absent" in out.reasons and any(probe_id in r for r in out.reasons)
    assert behaviour in out.feedback


@pytest.mark.parametrize("count", [2, 3])
def test_failed_behaviour_a_product_that_does_not_boot_is_named_once_not_per_probe(tmp_path, count):
    tests = [_probe(f"p{i}", "/ping", f"b{i}") for i in range(count)]
    out = _round(tmp_path, tests, _llm(), argv_tail=["-c", "raise SystemExit(3)"])
    assert out.status == "RETRY"
    assert out.feedback == [qa_round.BOOT_FAILURE_BEHAVIOUR]


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "2"])
def test_run_qa_round_refuses_an_invalid_max_rounds_before_anything_runs(tmp_path, bad):
    build, product, qa = _world(tmp_path)
    with pytest.raises(qa_round.MaxRoundsInvalid):
        qa_round.run_qa_round(
            build, 1, product, qa, [_probe("p1", "/ping")], GRADING, {}, fingerprint="f",
            level_id=LEVEL, llm=_llm(), reply_returns=1, max_rounds=bad,
            boot_timeout_s=1, http_timeout_s=1,
        )
    assert not qa.exists()


@pytest.mark.parametrize("item_id", ["p9", "z3"])
def test_failed_behaviour_falls_back_to_the_item_id_when_a_probe_states_no_behaviour(tmp_path, item_id):
    out = _round(tmp_path, [_probe(item_id, "/missing")], _llm())
    assert out.feedback == [f"the behaviour checked by {item_id} does not hold"]

"""Chain tests for the real-run calibration (12 Dec): the probe ``carry`` form
(step 6 writes it, step 8's Tester resolves it) and the Grader's return and
teaching wording. The real model's replies saved from that run are replayed
from ``fixtures/``; no model is called and no product literal is typed here."""

from __future__ import annotations

import json
import socket
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest
from pydantic import ValidationError

import app.factory.flow.grader as grader
import app.factory.flow.probe_run as probe_run
import app.factory.flow.qa_receipts as qa_receipts
import app.factory.flow.tester as tester
from app.factory.flow.qa_brief import QaReply

FIXTURES = Path(__file__).parent / "fixtures"


def _real_qa() -> dict:
    return json.loads((FIXTURES / "real_qa_reply_12dec.json").read_text(encoding="utf-8"))


def _real_grader() -> dict:
    return json.loads((FIXTURES / "real_grader_reply_12dec.json").read_text(encoding="utf-8"))


def _http_ids(reply: dict) -> list:
    return [t["id"] for t in reply["testing"] if t["probe"]["kind"] == "http"]


def _command_id(reply: dict) -> str:
    return next(t["id"] for t in reply["testing"] if t["probe"]["kind"] == "command")


def _carry(source: str) -> dict:
    return {"from_probe": source, "reply_json_path": ["token"], "into": "header", "name": "X-T"}


# ---- step 6: the real reply, with and without a carry ----------------------


@pytest.mark.parametrize("source, holder", [(0, 1), (2, -1)])
def test_the_real_qa_reply_still_parses_and_a_carry_from_an_earlier_http_probe_is_kept(
    source, holder
):
    """Pins ``QaReply._carries_point_back`` on the real reply: a carry backwards is kept."""
    reply = _real_qa()
    plain = QaReply.model_validate(reply)
    assert all(getattr(t.probe, "carry", []) == [] for t in plain.testing)
    first, later = _http_ids(reply)[source], _http_ids(reply)[holder]
    target = next(t for t in reply["testing"] if t["id"] == later)
    target["probe"]["carry"] = [_carry(first)]
    carried = QaReply.model_validate(reply)
    kept = next(t for t in carried.testing if t.id == later)
    assert kept.probe.carry[0].from_probe == first


@pytest.mark.parametrize("pick", ["later", "command", "unknown", "self"])
def test_a_carry_that_does_not_point_back_to_an_earlier_http_probe_is_refused(pick):
    """``QaReply._carries_point_back`` refuses each way a carry can fail to point back."""
    reply = _real_qa()
    ids = _http_ids(reply)
    holder, source = {
        "later": (ids[0], ids[1]),
        "command": (ids[-1], _command_id(reply)),
        "unknown": (ids[1], ids[0] + "-absent"),
        "self": (ids[1], ids[1]),
    }[pick]
    target = next(t for t in reply["testing"] if t["id"] == holder)
    target["probe"]["carry"] = [_carry(source)]
    order = [t["id"] for t in reply["testing"]]
    assert pick != "command" or order.index(source) < order.index(holder)
    with pytest.raises(ValidationError) as exc:
        QaReply.model_validate(reply)
    assert f"a carry comes from an earlier http probe of this list; {source!r} is not one" in str(
        exc.value
    )


@pytest.mark.parametrize(
    "carry",
    [
        {"from_probe": "a", "into": "header", "name": "X"},
        {
            "from_probe": "a",
            "reply_json_path": ["t"],
            "reply_header": "h",
            "into": "cookie",
            "name": "X",
        },
    ],
)
def test_a_carry_names_exactly_one_reply_source(carry):
    """``Carry._one_source``: neither source, or both, is refused."""
    reply = _real_qa()
    reply["testing"][1]["probe"]["carry"] = [carry]
    with pytest.raises(ValidationError) as exc:
        QaReply.model_validate(reply)
    assert "exactly one of reply_json_path or reply_header" in str(exc.value)


# ---- step 8: the Tester resolves only what the probe declares --------------

SERVER = textwrap.dedent(
    """
    import json, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    SECRET = sys.argv[2]
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, doc, extra=()):
            raw = json.dumps(doc).encode()
            self.send_response(code)
            for k, v in extra: self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def _allowed(self):
            return (self.headers.get("X-Pass") == "Tok " + SECRET
                    or ("s=" + SECRET) in (self.headers.get("Cookie") or "").split("; "))
        def do_GET(self):
            if self.path == "/health": return self._send(200, {"ok": True})
            if self.path == "/mine":
                return self._send(200, {"mine": True}) if self._allowed() else self._send(401, {})
            self._send(404, {})
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0)); self.rfile.read(n)
            jar = [("Set-Cookie", "s=" + SECRET + "; HttpOnly; Path=/")]
            if self.path == "/in2": jar.append(("Set-Cookie", "csrf=zzz; Path=/"))
            code = 403 if self.path == "/deny" else 200
            self._send(code, {"auth": {"token": SECRET}}, [("X-Session", SECRET)] + jar)
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)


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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _items(carry: list, sign_in: str = "/in", answer: int = 200) -> list:
    reply = {
        "testing": [
            {
                "id": "in",
                "covers": [{"unassigned": 0}],
                "probe": {"kind": "http", "method": "POST", "path": sign_in, "body": {"u": "x"}},
                "expect": {"status": answer},
            },
            {
                "id": "own",
                "covers": [{"capability_id": "c", "requirement": 0}],
                "probe": {"kind": "http", "method": "GET", "path": "/mine", "carry": carry},
                "expect": {"status": 200, "json_path_equals": {"path": ["mine"], "value": True}},
            },
        ],
        "grading": [{"id": "g", "covers": [{"unassigned": 0}], "criterion": "c", "evidence": "e"}],
    }
    return QaReply.model_validate(reply).testing


def _run(tmp_path: Path, items: list, secret: str):
    product = tmp_path / "product"
    product.mkdir()
    (product / "server.py").write_text(SERVER, encoding="utf-8")
    port = _free_port()
    build = Build(
        "b1", 1, "BUILT", Start([sys.executable, "server.py", str(port), secret], port, "/health")
    )
    qa = tmp_path / "qa"
    receipt = tester.run_testing_list(
        build, 1, product, qa, items, fingerprint="f", boot_timeout_s=20, http_timeout_s=5
    )
    return receipt, json.loads((qa / qa_receipts.TESTER_FILE).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "carry, secret, status, why",
    [
        (
            [
                {
                    "from_probe": "in",
                    "reply_json_path": ["auth", "token"],
                    "into": "header",
                    "name": "X-Pass",
                    "prefix": "Tok ",
                }
            ],
            "k1",
            "PASS",
            "",
        ),
        (
            [{"from_probe": "in", "reply_header": "X-Session", "into": "cookie", "name": "s"}],
            "k2",
            "PASS",
            "",
        ),
        ([], "k3", "FAIL", "status was 401"),
        (
            [
                {
                    "from_probe": "in",
                    "reply_json_path": ["auth", "absent"],
                    "into": "header",
                    "name": "X-Pass",
                }
            ],
            "k4",
            "FAIL",
            "carry could not be resolved",
        ),
    ],
)
def test_the_tester_carries_the_sign_in_reply_only_as_declared(
    tmp_path, carry, secret, status, why
):
    receipt, on_disk = _run(tmp_path, _items(carry), secret)
    assert receipt.status == status
    own = next(r for r in receipt.results if r.item_id == "own")
    assert why in " ".join(own.unmet)
    assert (own.ran is False) == ("carry" in why)
    assert on_disk["status"] == status and on_disk["build_id"] == "b1"


@pytest.mark.parametrize("ran_first", [True, False])
def test_a_carry_from_a_probe_that_did_not_run_does_not_run(ran_first):
    item = _items(
        [{"from_probe": "in", "reply_header": "x-session", "into": "header", "name": "X"}]
    )[1]
    earlier = {"in": probe_run.Observation(ran_first, status=200, headers={"x-session": ["v"]})}
    if ran_first:
        assert probe_run.carried_headers(item.probe, earlier) == {"X": "v"}
    else:
        with pytest.raises(probe_run.CarryUnresolved):
            probe_run.carried_headers(item.probe, earlier)
    with pytest.raises(probe_run.CarryUnresolved):
        probe_run.carried_headers(item.probe, {})


@pytest.mark.parametrize(
    "carry, expected",
    [
        (
            [
                {"from_probe": "in", "reply_header": "a", "into": "cookie", "name": "p"},
                {
                    "from_probe": "in",
                    "reply_json_path": ["b", 0],
                    "into": "cookie",
                    "name": "q",
                    "prefix": "z",
                },
            ],
            {"Cookie": "p=1; q=z7"},
        ),
        (
            [
                {"from_probe": "in", "reply_header": "A", "into": "header", "name": "H"},
                {"from_probe": "in", "reply_json_path": ["b", 0], "into": "cookie", "name": "q"},
            ],
            {"H": "1", "Cookie": "q=7"},
        ),
    ],
)
def test_carried_values_go_where_the_probe_declares(carry, expected):
    item = _items(carry)[1]
    earlier = {"in": probe_run.Observation(True, body='{"b": [7]}', headers={"a": ["1"]})}
    assert probe_run.carried_headers(item.probe, earlier) == expected


# ---- step 8: a sign-in that answers with a cookie (the Grader's fault F1 on #415) ----

SET_COOKIE = {"from_probe": "in", "reply_header": "Set-Cookie", "into": "cookie", "name": "s"}


@pytest.mark.parametrize(
    "sign_in, answer, carry, secret, status, why",
    [
        ("/in", 200, [SET_COOKIE], "k5", "PASS", ""),
        ("/in2", 200, [SET_COOKIE], "k6", "PASS", ""),
        ("/deny", 403, [SET_COOKIE], "k7", "PASS", ""),
        (
            "/in2",
            200,
            [dict(SET_COOKIE, name="absent")],
            "k8",
            "FAIL",
            "carry could not be resolved: the reply of in has no cookie absent in its Set-Cookie",
        ),
    ],
)
def test_the_tester_carries_a_cookie_sign_in_by_its_name_alone(
    tmp_path, sign_in, answer, carry, secret, status, why
):
    """End to end through ``_http`` and ``carried_headers``: one Set-Cookie, two where the
    wanted one is not the last, and an error reply that sets the cookie."""
    receipt, _ = _run(tmp_path, _items(carry, sign_in, answer), secret)
    assert receipt.status == status
    own = next(r for r in receipt.results if r.item_id == "own")
    assert why in " ".join(own.unmet)


@pytest.mark.parametrize(
    "set_cookies, name, sent",
    [
        (["sid=abc123; HttpOnly; Path=/"], "sid", "sid=abc123"),
        (["sid=abc123; HttpOnly; Path=/", "csrf=zzz; Path=/"], "sid", "sid=abc123"),
        (["csrf=zzz; Path=/", "sid=abc123; Secure"], "csrf", "csrf=zzz"),
        (["sid=old; Path=/", "sid=new; Path=/"], "sid", "sid=new"),
        (['sid="a b"; Path=/'], "sid", 'sid="a b"'),
    ],
)
def test_set_cookie_carry_sends_name_and_value_only(set_cookies, name, sent):
    """``probe_run._set_cookie_value`` through ``carried_headers``: no attribute is sent,
    a cookie that is not the last is found, and a later value replaces an earlier one."""
    carry = [dict(SET_COOKIE, name=name), {**_carry("in"), "into": "cookie", "name": "q"}]
    item = _items(carry)[1]
    earlier = {
        "in": probe_run.Observation(True, body='{"token": 7}', headers={"set-cookie": set_cookies})
    }
    assert probe_run.carried_headers(item.probe, earlier) == {"Cookie": sent + "; q=7"}
    assert probe_run._set_cookie_value(set_cookies, "other") is None


@pytest.mark.parametrize(
    "values, into, expected",
    [
        (["v"], "header", {"X": "v"}),
        (["a", "b"], "header", {"X": "a, b"}),
        (["sid=v; Path=/"], "header", {"X": "sid=v; Path=/"}),
        (["v"], "cookie", {"Cookie": "X=v"}),
    ],
)
def test_a_carry_from_any_other_header_is_unchanged(values, into, expected):
    """Only a cookie carry read from Set-Cookie is parsed; every other header is sent as
    the reply gave it, repeated values joined as HTTP joins them."""
    header = "Set-Cookie" if values[0].startswith("sid=") else "X-Session"
    carry = [{"from_probe": "in", "reply_header": header, "into": into, "name": "X"}]
    item = _items(carry)[1]
    earlier = {"in": probe_run.Observation(True, headers={header.lower(): values})}
    assert probe_run.carried_headers(item.probe, earlier) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        (
            "Set-Cookie: a=1\r\nX-One: y\r\nSet-Cookie: b=2\r\n\r\n",
            {"set-cookie": ["a=1", "b=2"], "x-one": ["y"]},
        ),
        ("Content-Length: 0\r\n\r\n", {"content-length": ["0"]}),
    ],
)
def test_reply_headers_keep_every_value_of_a_repeated_header(raw, expected):
    """``probe_run._reply_headers`` on the message type urllib returns."""
    import email
    import http.client

    message = email.message_from_string(raw, _class=http.client.HTTPMessage)
    assert probe_run._reply_headers(message) == expected


@pytest.mark.parametrize("name", ["sid", "session"])
def test_the_qa_teaching_shows_the_cookie_sign_in_carry_and_it_is_a_valid_carry(name):
    """``qa_brief._TEACHING`` (through ``qa_brief.qa_messages``' system text) names the
    Set-Cookie form, and that form with a cookie name is accepted by ``Carry``."""
    from app.factory.flow import qa_brief

    shown = '{"reply_header": "Set-Cookie", "into": "cookie", "name": <that cookie\'s name>}'
    assert shown in qa_brief._TEACHING
    carry = qa_brief.Carry.model_validate(dict(SET_COOKIE, name=name))
    assert (carry.reply_header, carry.into, carry.name) == ("Set-Cookie", "cookie", name)


# ---- step 8: the Grader's return and teaching, on the real reply -----------


def _real_met() -> dict:
    return next(
        v for v in _real_grader()["verdicts"] if v["verdict"] == "met" and "html=" in v["evidence"]
    )


@pytest.mark.parametrize("case_fixed", [False, True])
def test_the_real_miscased_quote_is_returned_with_how_to_copy_it(case_fixed):
    verdict = dict(_real_met())
    true_line = verdict["evidence"].replace("html=true", "html=True")
    if case_fixed:
        verdict["evidence"] = true_line
    files = {"app/main.py": "x = 1\n" + true_line + "\n"}
    problem = grader._check_reply(
        {"verdicts": [verdict], "level_breaches": [], "advisory": []}, [verdict["item_id"]], files
    )
    if case_fixed:
        assert problem == ""
    else:
        assert "copy it character for character (case counts) from one file" in problem


@pytest.mark.parametrize("path", ["app/one.py", "web/two.js"])
def test_the_grader_is_told_the_file_frame_is_not_product_text(path):
    frame_quote = next(
        v["evidence"] for v in _real_grader()["verdicts"] if v["evidence"].startswith("===")
    )
    item = QaReply.model_validate(_real_qa()).grading[0]
    messages = grader.grading_messages("prototype", [item], {path: "body"})
    assert f"=== {path} ===" in messages[1]["content"]
    assert frame_quote.split()[0] in messages[0]["content"]
    assert "lines are the frame around each file, not product text" in messages[0]["content"]

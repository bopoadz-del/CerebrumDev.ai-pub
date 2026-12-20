"""Step 6 to step 8 on the product's start settings, as one chain: the
Architect's reply names the deploy settings its probes stand on, step 6 checks
each against the approved plan and seals them in the brief, and step 8 starts
the product and its command probes with them and with nothing else."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
import tempfile
import textwrap
from pathlib import Path
from urllib.parse import quote

import bcrypt

import pytest

import app.factory.flow.flow_run as flow_run
import app.factory.flow.build_selftest as build_selftest
import app.factory.flow.grader as grader
import app.factory.flow.probe_run as probe_run
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.tester as tester
from app.factory.flow.build_receipt import RECEIPT_RELPATH, BuildReceipt
from app.factory.flow.build_selftest import PASSTHROUGH, SET_BY_START, SelfTestResult, minimal_env, packages_dir
from app.factory.flow.qa_receipts import load_boot_receipt
from tests.factory.flow.test_flow_run_step8_9 import _run
from tests.factory.flow.test_qa_brief_chain import Scripted, _full_reply, _make
from tests.factory.flow.test_step7_requirements_install_chain import _wheel
from tests.factory.flow.test_step8_tester_chain import ProcessHost, _host_boot

BUILD_ID = "b" * 32
STRAY = "STRAY_OF_THE_FACTORY"
# /health always answers. /held/<NAME> answers 200 with the value the process
# was started with, 503 when it was started without it. Every other path is 200.
SERVER = textwrap.dedent(
    """
    import os, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            code, body = 200, b"{}"
            if self.path.startswith("/held/"):
                value = os.environ.get(self.path[len("/held/"):])
                code, body = (503, b"not set") if value is None else (200, value.encode())
            self.send_response(code)
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _plan(names):
    lines = "".join(f"- `{name}`: read from the deploy environment.\n" for name in names)
    return f"# WORK_PLAN\n## File manifest\n- `server.py`: x. Capability: cap_1\n## Settings\n{lines}"


def _reply(order, level, settings):
    """A reply covering every target, plus for each setting one http probe and
    one command probe that pass only where the product holds that value."""
    reply = _full_reply(order, level)
    cover = reply["testing"][0]["covers"]
    for n, (name, value) in enumerate(settings.items()):
        code = f"import os, sys; sys.exit(0 if os.environ.get({name!r}) == {value!r} and {STRAY!r} not in os.environ else 4)"
        reply["testing"] += [
            {"id": f"s{n}", "covers": cover, "probe": {"kind": "http", "method": "GET", "path": f"/held/{name}"},
             "expect": {"status": 200, "body_contains": value}},
            {"id": f"c{n}", "covers": cover, "probe": {"kind": "command", "argv": [sys.executable, "-c", code], "timeout_s": 20},
             "expect": {"exit_code": 0}},
        ]
    return reply


def _built(tmp_path, level, plan_names):
    product, qa, order, _ = _make(tmp_path, level, 2, 3, BUILD_ID, plan=_plan(plan_names))
    (product / "server.py").write_text(SERVER, encoding="utf-8")
    port = _port()
    receipt = BuildReceipt(
        build_id=BUILD_ID, round=1, status="BUILT", level=level,
        work_plan_sha256="a" * 64, build_brief_sha256="c" * 64, files_written=["server.py"], manifest_missing=[],
        selftest=SelfTestResult(argv=["x"], exit_code=0, timed_out=False, output_tail="", seconds=0.1),
        start={"argv": [sys.executable, "server.py", str(port)], "port": port, "health": "/health"},
    )
    (product / RECEIPT_RELPATH).write_text(json.dumps(receipt.model_dump(by_alias=True)), encoding="utf-8")
    return product, qa, order


def _grader(reply):
    def llm(messages):
        return {"verdicts": [{"item_id": g["id"], "verdict": "met", "evidence": "serve_forever", "why": "w"}
                             for g in reply["grading"]]}
    return llm


def _step8(product, qa, reply):
    _run(product, [(5, "approved"), (6, "written"), (7, "BUILT")])
    return flow_run.run_step8(product, qa, llm=_grader(reply), evidence_max_bytes=200_000, boot_timeout_s=20, http_timeout_s=5)


CHAIN = [
    ("prototype", {"APP_SIGNIN_SECRET": "probe-secret-1"}),
    ("pilot", {"APP_SIGNIN_USER": "qa.person", "APP_STORE_DIR": "data/qa store"}),
]


@pytest.mark.parametrize("level,settings", CHAIN)
def test_settings_the_architect_names_reach_the_product_step_8_starts(tmp_path, monkeypatch, level, settings):
    monkeypatch.setenv(STRAY, "1")
    product, qa, order = _built(tmp_path, level, list(settings))
    reply = _reply(order, level, settings)
    reply["settings"] = [{"name": name, "value": value} for name, value in settings.items()]
    llm = Scripted([json.dumps(reply)])
    qa_brief.write_qa_brief(product, qa, llm, build_id=BUILD_ID, reply_returns=0)
    asked = llm.seen[0][0]["content"] + llm.seen[0][1]["content"]
    assert '"settings"' in asked and qa_brief.STATED_VALUES_RULE in asked
    assert qa_brief.load_start_settings(qa) == settings
    record, round_ = _step8(product, qa, reply)
    assert (round_.status, record["steps"][-1]["status"]) == ("PASS", "PASS")
    assert load_boot_receipt(qa).booted is True
    # the values stay behind the wall: none is in the run record or the Writer's side
    on_disk = (product / flow_run.FLOW_RUN_RELPATH).read_text(encoding="utf-8")
    assert not [value for value in settings.values() if value in on_disk]
    blind = f"# brief\n{qa_brief.BLIND_SENTENCE}\n"
    first = next(iter(settings))
    assert f"setting {first}: value appears in the Writer prompt" in qa_brief.blind_leaks(blind + settings[first], qa)
    assert qa_brief.blind_leaks(blind + first, qa) == []


@pytest.mark.parametrize("level,settings", CHAIN)
def test_a_brief_without_the_settings_starts_the_product_without_them(tmp_path, level, settings):
    """The control: same product, same probes, no settings in the reply. The
    product starts with the Tester's own variables only and each probe that
    stands on a setting fails; the round goes back, it does not pass."""
    product, qa, order = _built(tmp_path, level, list(settings))
    reply = _reply(order, level, settings)
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    assert qa_brief.load_start_settings(qa) == {}
    brief = qa_brief.load_qa_brief(qa)
    assert brief.fingerprint == qa_brief.fingerprint(brief.testing, brief.grading)
    _, round_ = _step8(product, qa, reply)
    assert round_.status == "RETRY"
    failed = {r.item_id for r in round_.tester.results if r.unmet}
    assert failed == {f"{kind}{n}" for n in range(len(settings)) for kind in "sc"}


@pytest.mark.parametrize("level,settings", CHAIN)
def test_a_setting_the_plan_does_not_name_goes_back_and_is_never_sealed(tmp_path, level, settings):
    product, qa, order = _built(tmp_path, level, list(settings))
    good = _reply(order, level, settings)
    good["settings"] = [{"name": name, "value": value} for name, value in settings.items()]
    guessed = json.loads(json.dumps(good))
    guessed["settings"][0]["name"] = "GUESSED_" + guessed["settings"][0]["name"]
    llm = Scripted([json.dumps(guessed), json.dumps(good)])
    qa_brief.write_qa_brief(product, qa, llm, build_id=BUILD_ID, reply_returns=1)
    assert f"setting {guessed['settings'][0]['name']}: the WORK_PLAN names no such setting" in llm.seen[1][-1]["content"]
    assert qa_brief.load_start_settings(qa) == settings
    with pytest.raises(qa_brief.QaError):
        qa_brief.write_qa_brief(product, tmp_path / "qa2", Scripted([json.dumps(guessed)]), build_id=BUILD_ID, reply_returns=0)
    assert not (tmp_path / "qa2" / qa_brief.QA_BRIEF_NAME).exists()


REFUSED = [
    ([{"name": PASSTHROUGH[0], "value": "/x"}], "variable of the Tester's own start"),
    ([{"name": SET_BY_START[0].lower(), "value": "/x"}], "variable of the Tester's own start"),
    ([{"name": "TWO WORDS", "value": "v"}], "not an environment variable name"),
    ([{"name": "9LIVES", "value": "v"}], "not an environment variable name"),
    ([{"name": "APP_ONE", "value": "a"}, {"name": "APP_ONE", "value": "b"}], "given twice"),
    ([{"name": "APP_ONE"}], "value"),
    ([{"name": "APP_ONE", "value": "v", "from_value": "p", "method": "bcrypt"}], "give one form"),
    ([{"name": "APP_ONE", "from_value": "p"}], "needs both a from_value and a method"),
    ([{"name": "APP_ONE", "from_value": "p", "method": "md5"}], "'md5' is not one the Tester computes"),
    ([{"name": "APP_ONE", "from_value": "p", "method": "BCRYPT"}], "'BCRYPT' is not one the Tester computes"),
]


@pytest.mark.parametrize("settings,reason", REFUSED)
def test_a_setting_that_is_no_setting_is_refused_with_its_reason(tmp_path, settings, reason):
    product, qa, order = _built(tmp_path, "prototype", ["APP_ONE"])
    reply = _full_reply(order, "prototype")
    reply["settings"] = settings
    with pytest.raises(qa_brief.QaError, match=reason):
        qa_brief.check_qa_reply(reply, qa_brief.coverage_targets(order, "prototype"), _plan(["APP_ONE"]))


@pytest.mark.parametrize("change", [
    lambda doc: doc["settings"][0].update(value="another value"),
    lambda doc: doc["settings"][0].update(name="APP_OTHER"),
    lambda doc: doc.update(settings=[]),
])
def test_the_seal_covers_the_settings(tmp_path, change):
    settings = {"APP_SIGNIN_SECRET": "probe-secret-1"}
    product, qa, order = _built(tmp_path, "prototype", list(settings))
    reply = _reply(order, "prototype", settings)
    reply["settings"] = [{"name": name, "value": value} for name, value in settings.items()]
    path = qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    assert qa_brief.load_start_settings(qa) == settings
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(qa_brief.QaError, match="the fingerprint does not match the lists"):
        qa_brief.load_qa_brief(qa)


@pytest.mark.parametrize("level,settings", CHAIN)
def test_a_host_boot_is_refused_when_the_brief_names_settings(tmp_path, level, settings):
    """A host takes no variable today: a product that needs the settings is
    not run without them, and nothing is written as if it had been tested."""
    product, qa, order = _built(tmp_path, level, list(settings))
    reply = _reply(order, level, settings)
    reply["settings"] = [{"name": name, "value": value} for name, value in settings.items()]
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    _run(product, [(5, "approved"), (6, "written"), (7, "BUILT")])
    before = (product / flow_run.FLOW_RUN_RELPATH).read_bytes()
    with pytest.raises(tester.HostStartSettingsNotCarried):
        flow_run.run_step8(product, qa, llm=_grader(reply), evidence_max_bytes=200_000, boot_timeout_s=20,
                           http_timeout_s=5, host_boot=_host_boot(ProcessHost([sys.executable, "server.py"])))
    assert (product / flow_run.FLOW_RUN_RELPATH).read_bytes() == before
    assert not (qa / "TESTER_RECEIPT.json").exists()


@pytest.mark.parametrize("level,settings", CHAIN)
def test_a_brief_with_no_settings_keeps_the_fingerprint_of_its_two_lists(tmp_path, level, settings):
    """Briefs sealed before settings existed still load: with none, the
    fingerprint is the sha256 of the two lists alone, worked out here by hand;
    with settings it is another."""
    product, _, order = _built(tmp_path, level, list(settings))
    reply = qa_brief.check_qa_reply(_reply(order, level, settings), qa_brief.coverage_targets(order, level))
    body = {
        "testing": [item.model_dump(mode="json", exclude={"id"}) for item in reply.testing],
        "grading": [item.model_dump(mode="json", exclude={"id"}) for item in reply.grading],
    }
    by_hand = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    assert qa_brief.fingerprint(reply.testing, reply.grading) == by_hand
    assert qa_brief.fingerprint(reply.testing, reply.grading, []) == by_hand
    named = [qa_brief.StartSetting(name=name, value=value) for name, value in settings.items()]
    assert qa_brief.fingerprint(reply.testing, reply.grading, named) != by_hand


# A product that keeps what it is sent: POST /register stores the user under
# the folder its start setting names and answers 409 to a user it holds already.
STORE_SERVER = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path
    from http.server import BaseHTTPRequestHandler, HTTPServer
    RAW = os.environ["APP_DATA_DIR"]
    for lead in ("sqlite://", "dir="):
        RAW = RAW[len(lead):] if RAW.startswith(lead) else RAW
    STORE = Path(RAW)
    def held(user):
        if STORE.suffix == ".json":
            return STORE.exists() and user in json.loads(STORE.read_text())
        return (STORE / (user + ".json")).exists()
    def keep(sent):
        if STORE.suffix == ".json":
            STORE.parent.mkdir(parents=True, exist_ok=True)
            users = json.loads(STORE.read_text()) if STORE.exists() else []
            return STORE.write_text(json.dumps(users + [sent["user"]]))
        STORE.mkdir(parents=True, exist_ok=True)
        (STORE / (sent["user"] + ".json")).write_text(json.dumps(sent))
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _answer(self, code, body):
            self.send_response(code)
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_GET(self):
            self._answer(200, b"{}")
        def do_POST(self):
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if held(sent["user"]):
                return self._answer(409, b"An account already exists")
            keep(sent)
            self._answer(200, b"registered")
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)
STORE_WHERE = [
    ("prototype", lambda product: "data/accounts"),
    ("pilot", lambda product: str(product / "var" / "store") + "/"),
]


def _store_product(tmp_path, level, where):
    product, qa, order = _built(tmp_path, level, ["APP_DATA_DIR"])
    (product / "server.py").write_text(STORE_SERVER, encoding="utf-8")
    reply = _full_reply(order, level)
    reply["testing"].append({
        "id": "reg", "covers": reply["testing"][0]["covers"],
        "probe": {"kind": "http", "method": "POST", "path": "/register", "body": {"user": "qa.person"}},
        "expect": {"status": 200, "body_contains": "registered"},
    })
    reply["settings"] = [{"name": "APP_DATA_DIR", "value": where(product)}]
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    return product, qa, reply


def _files(product):
    return {
        str(path.relative_to(product)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(product.rglob("*"))
        if path.is_file()
    }


def _scratch(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    return scratch


def _rounds(product, qa, rounds=(1, 2)):
    built = BuildReceipt.model_validate_json((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    brief = qa_brief.load_qa_brief(qa)
    for round_ in rounds:
        receipt = tester.run_testing_list(
            built.model_copy(update={"round": round_}), round_, product, qa, qa_brief.load_testing_list(qa),
            fingerprint=brief.fingerprint, boot_timeout_s=20, http_timeout_s=5,
            settings=qa_brief.load_start_settings(qa),
        )
        assert receipt.status == "PASS", (round_, receipt.reason, [r.observation for r in receipt.results if r.unmet])


@pytest.mark.parametrize("level,where", STORE_WHERE)
def test_a_second_tester_round_starts_on_clean_ground_and_passes_as_the_first(tmp_path, monkeypatch, level, where):
    product, qa, _ = _store_product(tmp_path, level, where)
    scratch = _scratch(tmp_path, monkeypatch)
    _rounds(product, qa)
    assert not list(product.rglob("qa.person.json"))
    assert list(scratch.iterdir()) == []  # each round's copy is gone when the round ends


@pytest.mark.parametrize("level,where", [
    ("prototype", lambda product: str(product.parent / "outside" / "accounts")),
    ("pilot", lambda product: str(product.parent / "outside" / "accounts.json")),
])
def test_a_setting_outside_the_product_that_the_product_makes_goes_with_the_round(tmp_path, monkeypatch, level, where):
    product, qa, _ = _store_product(tmp_path, level, where)
    scratch = _scratch(tmp_path, monkeypatch)
    _rounds(product, qa)
    assert not (product.parent / "outside").exists()  # nothing at the original outside path
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("level,where", [
    ("prototype", lambda product: "sqlite://" + str(product / "var" / "db")),
    ("pilot", lambda product: "dir=" + str(product / "var" / "db")),
])
def test_the_product_root_inside_a_longer_setting_is_moved_into_the_round_copy(tmp_path, monkeypatch, level, where):
    product, qa, _ = _store_product(tmp_path, level, where)
    scratch = _scratch(tmp_path, monkeypatch)
    _rounds(product, qa)
    assert not list(product.rglob("qa.person.json"))
    assert list(scratch.iterdir()) == []


def _link_data(product, kind):
    (product / "realdata").mkdir()
    (product / "data").symlink_to(product / "realdata" if kind == "absolute" else "realdata", target_is_directory=True)


@pytest.mark.parametrize("level,kind", [("prototype", "absolute"), ("pilot", "relative")])
def test_a_link_into_the_product_root_does_not_write_through_from_the_round_copy(tmp_path, monkeypatch, level, kind):
    product, qa, _ = _store_product(tmp_path, level, lambda product: "data/accounts")
    _link_data(product, kind)
    scratch = _scratch(tmp_path, monkeypatch)
    _rounds(product, qa)
    assert list((product / "realdata").iterdir()) == []
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("kind", ["absolute", "relative"])
def test_the_round_copy_keeps_a_link_and_points_it_into_the_copy(tmp_path, monkeypatch, kind):
    product = tmp_path / "product"
    product.mkdir()
    _link_data(product, kind)
    _scratch(tmp_path, monkeypatch)
    with probe_run.round_ground(product, {}) as (ground, _):
        assert (ground / "data").is_symlink()
        assert (ground / "data").resolve() == (ground / "realdata").resolve()


def _socket(folder):
    folder.mkdir(parents=True, exist_ok=True)
    held = socket.socket(socket.AF_UNIX)
    held.bind("agent.sock")  # relative: a unix socket path has a short length limit
    return held


@pytest.mark.parametrize("relpath", [".codewhale-home/agent.sock", "assets/pipe"])
def test_a_round_boots_past_a_socket_or_a_pipe_and_copies_neither(tmp_path, monkeypatch, relpath):
    product, qa, _ = _store_product(tmp_path, "prototype", lambda product: "data/accounts")
    target = product / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(target.parent)
    held = _socket(target.parent) if relpath.endswith(".sock") else None
    if held is None:
        os.mkfifo(target.name)
    try:
        scratch = _scratch(tmp_path, monkeypatch)
        with probe_run.round_ground(product, {}) as (ground, _):
            assert not os.path.lexists(ground / relpath)
            assert not (ground / probe_run.WORKER_CLI_HOME_DIR).exists()
        _rounds(product, qa, rounds=(1,))
        assert list(scratch.iterdir()) == []
    finally:
        if held is not None:
            held.close()
    assert probe_run.ROUND_SKIP_DIRS == grader.WORKSPACE_DIRS - {"node_modules", ".venv", "venv"}


@pytest.mark.parametrize("where,error", [("run_probe", RuntimeError), ("start_product", OSError)])
def test_the_round_copy_is_removed_when_the_round_raises(tmp_path, monkeypatch, where, error):
    product, qa, _ = _store_product(tmp_path, "prototype", lambda product: "data/accounts")
    scratch = _scratch(tmp_path, monkeypatch)

    def broken(*_args, **_kwargs):
        raise error("broken on purpose")

    monkeypatch.setattr(tester, where, broken)
    with pytest.raises(error):
        _rounds(product, qa, rounds=(1,))
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("installed", [True, False])
def test_the_round_copy_imports_the_packages_installed_beside_the_product_root(tmp_path, monkeypatch, installed):
    product = tmp_path / "product"
    product.mkdir()
    if installed:
        packages_dir(product).mkdir()
        (packages_dir(product) / "kept.py").write_text("X = 1\n", encoding="utf-8")
    _scratch(tmp_path, monkeypatch)
    with probe_run.round_ground(product, {}) as (ground, _):
        paths = [Path(part).resolve() for part in minimal_env(ground)["PYTHONPATH"].split(os.pathsep)]
        assert paths == ([ground.resolve(), packages_dir(ground).resolve()] if installed else [ground.resolve()])
        copied = packages_dir(ground) / "kept.py"
        assert (copied.is_file() and not copied.is_symlink() and not packages_dir(ground).is_symlink()) is installed
        assert not installed or copied.resolve() != (packages_dir(product) / "kept.py").resolve()
    assert (packages_dir(product) / "kept.py").is_file() is installed


@pytest.mark.parametrize("level,name", [("prototype", "roundpkg_alpha"), ("pilot", "roundpkg_beta")])
def test_a_round_boots_a_product_whose_requirements_the_factory_installed(tmp_path, monkeypatch, level, name):
    """#455 installs the product's requirements beside the root; a round runs
    the product from its copy, so the copy must carry them: the product imports
    a package made in the test (no network) and boots in both rounds, the
    installed folder is left as it was, and the round's holder is gone."""
    product, qa, _ = _store_product(tmp_path, level, lambda product: "data/accounts")
    _wheel(tmp_path / "wheels", name, "1.0")
    (product / build_selftest.REQUIREMENTS_NAME).write_text(
        f"--no-index\n--find-links {(tmp_path / 'wheels').as_posix()}\n{name}==1.0\n", encoding="utf-8")
    server = product / "server.py"
    server.write_text(f"import {name}\nassert {name}.ANSWER == 42\n" + server.read_text(encoding="utf-8"), encoding="utf-8")
    installed = build_selftest.install_requirements(product, 120)
    assert installed is not None and installed.exit_code == 0, installed
    before = _files(packages_dir(product))
    scratch = _scratch(tmp_path, monkeypatch)
    _rounds(product, qa)
    assert _files(packages_dir(product)) == before
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("level,where", STORE_WHERE)
def test_a_tester_round_leaves_the_product_folder_as_it_found_it(tmp_path, level, where):
    product, qa, reply = _store_product(tmp_path, level, where)
    _run(product, [(5, "approved"), (6, "written"), (7, "BUILT")])
    before = _files(product)
    record, round_ = flow_run.run_step8(
        product, qa, llm=_grader(reply), evidence_max_bytes=200_000, boot_timeout_s=20, http_timeout_s=5
    )
    assert (round_.status, record["steps"][-1]["status"]) == ("PASS", "PASS")
    after = _files(product)
    record_file = str(flow_run.FLOW_RUN_RELPATH)  # the step's own record, written by step 8 itself
    assert before.pop(record_file) != after.pop(record_file)
    assert after == before


@pytest.mark.parametrize("value,expect", [
    ("{root}/var/store", "{ground}/var/store"),
    ("{root}/var/store/", "{ground}/var/store/"),
    ("{root}", "{ground}"),
    ("{other}/elsewhere", "{other}/elsewhere"),
    ("sqlite://{root}/var/db", "sqlite://{ground}/var/db"),
    ("dir={root}/var/db", "dir={ground}/var/db"),
    ("{root}2/x", "{root}2/x"),
    ("data", "data"),
    ("probe-secret-1", "probe-secret-1"),
])
def test_only_a_value_that_is_a_path_inside_the_product_root_is_moved_into_the_round_copy(tmp_path, monkeypatch, value, expect):
    root, ground, other = tmp_path / "product", tmp_path / "copy" / "product", tmp_path / "other"
    root.mkdir()
    monkeypatch.chdir(root)  # a relative value is the started product's to resolve, never the Factory's
    fill = {"root": str(root), "ground": str(ground), "other": str(other)}
    assert probe_run.repoint_setting(root, ground, value.format(**fill)) == expect.format(**fill)


@pytest.mark.parametrize("value", ["/qa_prefix_no_such_folder", "/qa_static_no_such_folder/"])
def test_an_absolute_value_with_no_folder_below_the_filesystem_root_is_not_a_store_and_stays(tmp_path, value):
    """A URL prefix or a route is an absolute value too. Nothing of it exists
    below the filesystem root, so the round leaves it as written; a path under
    an existing outside folder still goes with the round."""
    root, ground, holder = tmp_path / "product", tmp_path / "holder" / "product", tmp_path / "holder"
    for folder in (root, ground):
        folder.mkdir(parents=True)
    assert probe_run.repoint_setting(root, ground, value, holder) == value
    assert not (holder / "outside").exists()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    stored = str(outside / value.strip("/"))
    moved = probe_run.repoint_setting(root, ground, stored, holder)
    assert moved != stored and Path(moved).is_relative_to(holder / "outside")


@pytest.mark.parametrize("level,prefix", [("prototype", "/api"), ("pilot", "/v1")])
def test_a_round_starts_the_product_with_a_url_prefix_setting_as_the_brief_wrote_it(tmp_path, monkeypatch, level, prefix):
    """A setting that is a URL prefix is an absolute value and no stored path:
    the product is started with it as written, so the probes written on that
    prefix reach it, in both rounds."""
    product, qa, order = _built(tmp_path, level, ["APP_DATA_DIR", "API_PREFIX"])
    gate = "        if not self.path.startswith(os.environ['API_PREFIX'] + '/'):\n            return self._answer(404, b'no')\n"
    anchor = "    def do_POST(self):\n"
    assert STORE_SERVER.count(anchor) == 1
    (product / "server.py").write_text(STORE_SERVER.replace(anchor, anchor + gate), encoding="utf-8")
    reply = _full_reply(order, level)
    reply["testing"].append({
        "id": "reg", "covers": reply["testing"][0]["covers"],
        "probe": {"kind": "http", "method": "POST", "path": prefix + "/register", "body": {"user": "qa.person"}},
        "expect": {"status": 200, "body_contains": "registered"},
    })
    reply["settings"] = [{"name": "APP_DATA_DIR", "value": "data/accounts"}, {"name": "API_PREFIX", "value": prefix}]
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    scratch = _scratch(tmp_path, monkeypatch)
    _rounds(product, qa)
    assert list(scratch.iterdir()) == []


# /signin/<password> answers 200 when the password matches the bcrypt hash the
# product was started with in the setting named on its command line, 401 when it
# does not; every other path is 200.
SIGNIN_SERVER = textwrap.dedent(
    """
    import os, sys
    from urllib.parse import unquote
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import bcrypt
    NAME = sys.argv[2]
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            code = 200
            if self.path.startswith("/signin/"):
                sent = unquote(self.path[len("/signin/"):]).encode()
                held = os.environ.get(NAME, "").encode()
                try:
                    code = 200 if bcrypt.checkpw(sent, held) else 401
                except ValueError:
                    code = 401
            self.send_response(code)
            self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
    """
)

COMPUTED = [
    ("prototype", "APP_ADMIN_PASSWORD_HASH", "probe-password-1"),
    ("pilot", "APP_SIGNIN_HASH", "another secret 2"),
]


def _signin_built(tmp_path, level, name):
    product, qa, order = _built(tmp_path, level, [name])
    (product / "server.py").write_text(SIGNIN_SERVER, encoding="utf-8")
    path = product / RECEIPT_RELPATH
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["start"]["argv"] = [*receipt["start"]["argv"], name]
    path.write_text(json.dumps(receipt), encoding="utf-8")
    return product, qa, order


def _signin_reply(order, level, password, setting):
    reply = _full_reply(order, level)
    reply["testing"].append({
        "id": "signin", "covers": reply["testing"][0]["covers"],
        "probe": {"kind": "http", "method": "GET", "path": f"/signin/{quote(password)}"},
        "expect": {"status": 200},
    })
    reply["settings"] = [setting]
    return reply


@pytest.mark.parametrize("level,name,password", COMPUTED)
def test_a_setting_the_tester_computes_lets_the_sign_in_probe_pass(tmp_path, level, name, password):
    product, qa, order = _signin_built(tmp_path, level, name)
    reply = _signin_reply(order, level, password, {"name": name, "from_value": password, "method": "bcrypt"})
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    first, second = qa_brief.load_start_settings(qa)[name], qa_brief.load_start_settings(qa)[name]
    assert first != second  # salted: computed afresh for each round
    assert all(bcrypt.checkpw(password.encode(), held.encode()) for held in (first, second))
    record, round_ = _step8(product, qa, reply)
    assert (round_.status, record["steps"][-1]["status"]) == ("PASS", "PASS")
    on_disk = (product / flow_run.FLOW_RUN_RELPATH).read_text(encoding="utf-8")
    assert password not in on_disk and "$2b$" not in on_disk
    blind = f"# brief\n{qa_brief.BLIND_SENTENCE}\n"
    assert qa_brief.blind_leaks(blind + password, qa) == [f"setting {name}: from_value appears in the Writer prompt"]
    assert qa_brief.blind_leaks(blind + name, qa) == []


@pytest.mark.parametrize("level,name,password", COMPUTED)
def test_a_stated_value_that_does_not_match_the_password_fails_the_sign_in_as_before(tmp_path, level, name, password):
    product, qa, order = _signin_built(tmp_path, level, name)
    other = bcrypt.hashpw(b"not-" + password.encode(), bcrypt.gensalt()).decode()
    reply = _signin_reply(order, level, password, {"name": name, "value": other})
    qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    assert qa_brief.load_start_settings(qa) == {name: other}
    _, round_ = _step8(product, qa, reply)
    assert round_.status == "RETRY"
    assert {r.item_id for r in round_.tester.results if r.unmet} == {"signin"}


@pytest.mark.parametrize("level,settings", CHAIN)
def test_a_brief_with_stated_settings_keeps_its_fingerprint(tmp_path, level, settings):
    """Briefs sealed with stated settings before computed ones existed still load:
    the fingerprint is worked out here by hand over {name, value} only."""
    product, _, order = _built(tmp_path, level, list(settings))
    reply = qa_brief.check_qa_reply(_reply(order, level, settings), qa_brief.coverage_targets(order, level))
    named = [qa_brief.StartSetting(name=name, value=value) for name, value in settings.items()]
    body = {
        "testing": [item.model_dump(mode="json", exclude={"id"}) for item in reply.testing],
        "grading": [item.model_dump(mode="json", exclude={"id"}) for item in reply.grading],
        "settings": [{"name": name, "value": value} for name, value in settings.items()],
    }
    by_hand = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    assert qa_brief.fingerprint(reply.testing, reply.grading, named) == by_hand
    computed = [qa_brief.StartSetting(name=name, from_value=value, method="bcrypt") for name, value in settings.items()]
    assert qa_brief.fingerprint(reply.testing, reply.grading, computed) != by_hand


@pytest.mark.parametrize("change", [
    lambda doc: doc["settings"][0].update(from_value="another password"),
    lambda doc: doc["settings"][0].update(from_value=None, method=None, value="probe-password-1"),
])
def test_the_seal_covers_a_computed_setting(tmp_path, change):
    level, name, password = COMPUTED[0]
    product, qa, order = _signin_built(tmp_path, level, name)
    reply = _signin_reply(order, level, password, {"name": name, "from_value": password, "method": "bcrypt"})
    path = qa_brief.write_qa_brief(product, qa, Scripted([json.dumps(reply)]), build_id=BUILD_ID, reply_returns=0)
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(qa_brief.QaError, match="the fingerprint does not match the lists"):
        qa_brief.load_qa_brief(qa)


class _Held:
    """Another process's server on a port: it answers every GET with 200 and
    counts what reached it."""

    def __init__(self, port):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        held = self
        self.requests = 0

        class Other(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                held.requests += 1
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_POST = do_GET

        self.server = HTTPServer(("127.0.0.1", port), Other)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.mark.parametrize("level,where", STORE_WHERE)
def test_a_declared_port_another_process_holds_is_not_taken_for_the_product(tmp_path, monkeypatch, level, where):
    """The product's declared port is held by another server that answers the
    health path (the Factory's own, where the two share a port number). The
    product is started on a free port and every probe reaches the product: the
    other server gets none, in both rounds."""
    product, qa = _store_product(tmp_path, level, where)[:2]
    built = BuildReceipt.model_validate_json((product / RECEIPT_RELPATH).read_text(encoding="utf-8"))
    held = _Held(built.start.port)
    try:
        _scratch(tmp_path, monkeypatch)
        _rounds(product, qa)
        boot = load_boot_receipt(qa)
    finally:
        held.close()
    assert held.requests == 0
    assert boot.booted and str(built.start.port) not in boot.start_argv


@pytest.mark.parametrize("level,where", STORE_WHERE)
def test_a_held_port_the_start_command_does_not_carry_is_a_failed_boot_with_the_fact(tmp_path, monkeypatch, level, where):
    """The start command does not carry the declared port, so it cannot be
    moved: the boot fails with the fact, and the other server's health answer
    is not taken for the product's."""
    product, qa = _store_product(tmp_path, level, where)[:2]
    receipt_path = product / RECEIPT_RELPATH
    built = json.loads(receipt_path.read_text(encoding="utf-8"))
    port = built["start"]["port"]
    (product / "server.py").write_text(STORE_SERVER.replace("int(sys.argv[1])", str(port)), encoding="utf-8")
    built["start"]["argv"] = [sys.executable, "server.py"]
    receipt_path.write_text(json.dumps(built), encoding="utf-8")
    held = _Held(port)
    try:
        _scratch(tmp_path, monkeypatch)
        receipt = tester.run_testing_list(
            BuildReceipt.model_validate(built), 1, product, qa, qa_brief.load_testing_list(qa),
            fingerprint=qa_brief.load_qa_brief(qa).fingerprint, boot_timeout_s=20, http_timeout_s=5,
            settings=qa_brief.load_start_settings(qa),
        )
        boot = load_boot_receipt(qa)
    finally:
        held.close()
    assert receipt.status == "FAIL" and not boot.booted
    assert f"port {port} is held by another process" in receipt.reason
    assert held.requests == 0

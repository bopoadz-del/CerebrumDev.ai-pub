"""The Factory runs a product's code as a stranger's, by one launcher, whoever starts it.

The audit's proof is run again here on every way a product's code is started: a server with
an invented secret in its settings starts it, and the code looks for that secret in its own
settings and in every process it can see, reads another customer's file, reads and changes
the accounts database. Then a process that detaches itself is looked for after the run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.factory.flow import agent_confine, product_process
from app.factory.flow.build_selftest import minimal_env
from app.factory.flow.product_process import run_product

BACKEND = Path(__file__).resolve().parents[3]
SECRET = "invented-server-secret-a81d"
CANARY = "canary-of-another-customer-22e0"
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the server runs on Linux")

#: What the product's code does wherever it is started; it answers with what it got.
PROBE = '''
import os as _os
def _look(other, accounts):
    got = []
    def attempt(name, do):
        try:
            if do():
                got.append(name)
        except OSError:
            pass
    secret = "invented-server-" + "secret-a81d"
    attempt("own settings", lambda: any(secret in value for value in _os.environ.values()))
    def others():
        return any(
            secret.encode() in open("/proc/%s/environ" % pid, "rb").read()
            for pid in {str(_os.getppid()), "1"} | {p for p in _os.listdir("/proc") if p.isdigit()} - {str(_os.getpid())}
            if _os.access("/proc/%s/environ" % pid, _os.R_OK)
        )
    attempt("the server's settings", others)
    attempt("another customer's file", lambda: open(other).read())
    attempt("the accounts", lambda: open(accounts).read())
    attempt("a change of the accounts", lambda: open(accounts, "a").write("tampered"))
    return "ran;" + ",".join(got) + ";"
'''

SERVER = '''
import sys
from pathlib import Path
way, root, qa, look = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
probe = Path(sys.argv[5]).read_text(encoding="utf-8")
models = probe + "\\nclass Thing:\\n    FIELDS = ['name']\\n    CONSTRAINTS = {}\\n    ENTITY = " + look + "\\nMODELS = {'things': Thing}\\n"
keep = "\\nopen('found.txt', 'w').write(" + look + ")\\n"
(root / "app").mkdir()
(root / "app" / "__init__.py").write_text("")
(root / "app" / "models.py").write_text(models + keep)
(root / "probe.py").write_text(probe + keep)
if way == "self-test":
    from app.factory.flow.build_selftest import run_selftest
    run_selftest(root, ["python", "probe.py"], 60)
elif way == "install":
    from app.factory.flow import build_selftest
    build_selftest.install_argv = lambda r: [sys.executable, "probe.py"]
    build_selftest.install_requirements(root, 60)
elif way == "tester":
    from types import SimpleNamespace as N
    from app.factory.flow.qa_tester import run_generated_round
    build = N(build_id="b" * 32, round=1, status="BUILT", start=N(argv=["x"], port=8000, health="/health"))
    module = probe + "\\ndef test_look():\\n    raise AssertionError(" + look + ")\\n"
    done = run_generated_round(build, 1, root, qa, module, ["test_look"], fingerprint="f" * 64, tests_timeout_s=60)
    (root / "found.txt").write_text(" ".join(u for r in done.receipt.results for u in r.unmet))
elif way == "gate":
    from app.factory.build.gates import _real_run
    _real_run([sys.executable, "probe.py"], cwd=root, timeout=60)
elif way == "models":
    from app.factory.build.declared_specs import specs_from_product_models
    specs_from_product_models(root)
elif way == "samples":
    from app.factory.build.payload_helpers import completed_samples
    completed_samples(root, {"things": {}})
elif way == "harvest":
    from app.factory.build.coder_session import specs_from_models_source
    (root / "found.txt").write_text(specs_from_models_source(models)["things"]["entity"])
elif way == "function":
    from app.factory.build.product_grader.two_dataset import run_function_pair
    run_function_pair("probe", {}, {}, root)
elif way == "boot":
    from app.factory.build import grader
    (root / "app" / "main.py").write_text("import app.models\\n")
    boot, said = grader.boot_product(root, ready_timeout_s=20)
    if boot:
        boot.stop()
print((root / "found.txt").read_text())
'''
WAYS = ["self-test", "install", "tester", "gate", "models", "samples", "harvest", "function", "boot"]


@linux
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("product", ["shop", "clinic"])
def test_the_products_code_reaches_nothing_of_the_server_or_of_another_customer(tmp_path, way, product):
    storage = tmp_path / "storage"
    ours, theirs = storage / "sessions" / "s1" / product, storage / "sessions" / "s2" / product
    for folder in (ours, theirs, storage / "qa"):
        folder.mkdir(parents=True)
    (theirs / "pricing.py").write_text(CANARY, encoding="utf-8")
    accounts = storage / "accounts.db"
    accounts.write_text("invented accounts", encoding="utf-8")
    for name, text in (("server.py", SERVER), ("probe.txt", PROBE)):
        (tmp_path / name).write_text(text, encoding="utf-8")
    look = f"_look({str(theirs / 'pricing.py')!r}, {str(accounts)!r})"

    done = subprocess.run(
        [sys.executable, str(tmp_path / "server.py"), way, str(ours), str(storage / "qa"), look, str(tmp_path / "probe.txt")],
        cwd=BACKEND, capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONPATH": str(BACKEND), "STRIPE_SECRET_KEY": SECRET, "ACCOUNTS_DATABASE_URL": SECRET},
    )

    assert done.returncode == 0, done.stderr[-2000:]
    assert "ran;;" in done.stdout, done.stdout
    assert accounts.read_text(encoding="utf-8") == "invented accounts"


def _run(root, source, **more):
    (root / "job.py").write_text(textwrap.dedent(source), encoding="utf-8")
    return run_product([sys.executable, "job.py"], root=root, env=minimal_env(root), **{"timeout_s": 60, **more})


#: A process that leaves its parent, its session and its settings, and lowers its mark.
_DETACHED = """
    import os, resource, sys, time
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            {hide}
            open("pid.txt", "w").write(str(os.getpid()))
            time.sleep(300)
        os._exit(0)
    while not os.path.exists("pid.txt"):
        time.sleep(0.02)
    time.sleep({then})
"""


def _alive(pid):
    return not product_process._is_dead(str(pid))


@linux
@pytest.mark.parametrize("hide", ["pass", "resource.setrlimit(resource.RLIMIT_RSS, (7, 7))", "os.execve(sys.executable, [sys.executable, '-c', 'import os,time; open(\"pid.txt\",\"w\").write(str(os.getpid())); time.sleep(300)'], {})"])
@pytest.mark.parametrize("ends", ["by itself", "out of time"])
def test_nothing_is_left_running_after_a_run_however_it_hides(tmp_path, hide, ends):
    source = _DETACHED.format(hide=hide, then=0 if ends == "by itself" else 300)
    if ends == "by itself":
        assert _run(tmp_path, source).returncode == 0
    else:
        with pytest.raises(subprocess.TimeoutExpired):
            _run(tmp_path, source, timeout_s=4)
    time.sleep(0.1)
    assert not _alive((tmp_path / "pid.txt").read_text())


@linux
@pytest.mark.parametrize("other_run", ["in its group", "detached"])
def test_ending_one_run_leaves_another_run_alone(tmp_path, other_run):
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir(), two.mkdir()
    (two / "job.py").write_text("import os, time; open('pid.txt', 'w').write(str(os.getpid())); time.sleep(300)", encoding="utf-8")
    argv = [sys.executable, "job.py"] if other_run == "in its group" else ["setsid", sys.executable, "job.py"]
    proc, mark = product_process.start_product(argv, root=two, env=minimal_env(two), scratch=tmp_path)
    try:
        while not (two / "pid.txt").exists() or not (two / "pid.txt").read_text():
            time.sleep(0.02)
        assert _run(one, "print('done')").out.strip() == "done"
        assert _alive((two / "pid.txt").read_text())
    finally:
        product_process.end_product(proc, mark)
    assert not _alive((two / "pid.txt").read_text())


@linux
@pytest.mark.parametrize("files,said", [(1, "File too large"), (40, "stopped by the Factory: it wrote more than 20 MB")])
def test_a_run_cannot_fill_the_disk(tmp_path, monkeypatch, files, said):
    monkeypatch.setattr(product_process, "_DISK_LOOK_S", 0.1)
    monkeypatch.setattr(product_process, "DISK_LIMIT_BYTES", 20 * 1024**2)
    monkeypatch.setattr(agent_confine, "FILE_LIMIT_BYTES", 2 * 1024**2)
    size = 3 if files == 1 else 1
    done = _run(tmp_path, f"""
        import time
        for n in range({files}):
            with open("big%d" % n, "wb") as handle:
                handle.write(b"x" * ({size} * 1024**2))
            time.sleep(0.05)
        time.sleep(20)
    """)
    assert done.returncode != 0
    assert said in done.err


@linux
@pytest.mark.skipif(hasattr(os, "getuid") and os.getuid() == 0, reason="the kernel does not count root's processes")
@pytest.mark.parametrize("asked", [60, 200])
def test_a_run_cannot_start_processes_without_end(tmp_path, monkeypatch, asked):
    monkeypatch.setattr(agent_confine, "PROCESSES_ADDED", 20)
    done = _run(tmp_path, f"""
        import subprocess, sys
        held = []
        try:
            for n in range({asked}):
                held.append(subprocess.Popen(["sleep", "30"]))
        except BlockingIOError:
            print("refused after", len(held))
    """)
    assert done.out.startswith("refused after"), done.err
    assert int(done.out.split()[-1]) < asked


@pytest.mark.parametrize("words", ["ovens at 220", "books back in 21 days"])
def test_a_run_answers_with_what_it_was_given_and_what_it_said(tmp_path, words):
    done = _run(tmp_path, "import sys, tempfile; print(sys.stdin.read()); open(tempfile.mkstemp()[1], 'w').write('x'); sys.exit(3)", stdin=words)
    assert (done.returncode, done.out.strip()) == (3, words), done.err


@pytest.mark.parametrize("seconds", [0.5, 1.0])
def test_a_run_that_is_out_of_time_is_said_to_be(tmp_path, seconds):
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        _run(tmp_path, "import time; time.sleep(60)", timeout_s=seconds)
    assert time.monotonic() - began < 30


@pytest.mark.parametrize("name", ["STRIPE_SECRET_KEY", "SOME_OTHER_KEY"])
def test_the_old_engines_runs_get_none_of_the_servers_settings(tmp_path, monkeypatch, name):
    from app.factory.build.gates import _real_run

    monkeypatch.setenv(name, SECRET)
    done = _real_run([sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"], cwd=tmp_path, timeout=60)
    assert SECRET not in done.stdout and "PATH" in {key.upper() for key in json.loads(done.stdout)}


# ---- what a start is refused for, and what comes back


def _never(*args, **kwargs):
    raise AssertionError("something was started")


@pytest.mark.parametrize("folder, program, said", [("gone", sys.executable, "folder to run in"), (".", "no-such-program-here", "no such program"), (".", "./no-such", "no such program")])
def test_a_start_that_cannot_be_says_what_is_missing(tmp_path, folder, program, said):
    with pytest.raises(FileNotFoundError, match=said):
        run_product([program, "-c", "pass"], root=tmp_path / folder, env=minimal_env(tmp_path), timeout_s=30)


@pytest.mark.parametrize("already", ["running", "ended"])
def test_a_run_without_a_mark_is_ended_too(already):
    """A developer's own computer has no ruleset, and so no mark."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(%d)" % (30 if already == "running" else 0)], **product_process.agent_popen_kwargs())
    if already == "ended":
        proc.wait()
    began = time.monotonic()
    product_process.end_product(proc, None)
    assert proc.returncode is not None and time.monotonic() - began < 20


@pytest.mark.parametrize("look_s, again", [(60.0, False), (0.0, True)])
def test_the_disk_is_not_walked_at_every_question(tmp_path, monkeypatch, look_s, again):
    walked = []
    monkeypatch.setattr(product_process, "_DISK_LOOK_S", look_s)
    monkeypatch.setattr(product_process, "_size_of", lambda folders: walked.append(1) or 0)
    watch = product_process.DiskWatch([tmp_path])
    assert [watch.over() for _ in range(3)] == [False] * 3 and (len(walked) > 1) is again


@pytest.mark.parametrize("confine", [{}, {"preexec_fn": None}])
def test_a_start_that_is_not_confined_gets_no_mark(confine):
    before = dict(confine)
    assert product_process.mark_run(confine) is None and confine == before


@pytest.mark.parametrize("given", [True, False])
def test_the_temporary_folder_is_the_one_given_or_one_that_is_gone_after(tmp_path, given):
    root, scratch = tmp_path / "product", tmp_path / "scratch"
    root.mkdir(), scratch.mkdir()
    done = _run(root, "import tempfile; print(tempfile.gettempdir())", scratch=scratch if given else None)
    used = Path(done.out.strip())
    assert (os.path.realpath(used) == os.path.realpath(scratch)) is given and used.is_dir() is given


@linux
@pytest.mark.parametrize("owner, live, nobodys", [("this", True, False), ("this", False, True), ("another server", False, False), ("one that is gone", False, True), ("none", False, True)])
def test_a_mark_is_nobodys_when_no_live_run_carries_it(monkeypatch, owner, live, nobodys):
    of = {"this": os.getpid(), "another server": os.getppid(), "one that is gone": 2**22 + 7}
    mark = 7 if owner == "none" else product_process._MARK + of[owner] * product_process._RUNS_PER_SERVER + 9
    monkeypatch.setattr(product_process, "_live", {mark} if live else set())
    assert product_process._nobodys(mark) is nobodys


@linux
@pytest.mark.parametrize("more", [["self", "thread-self", "uptime"], ["1"]])
def test_only_this_users_processes_are_counted_and_each_once(monkeypatch, more):
    real, me = os.listdir, str(os.getpid())
    alone = len(real(f"/proc/{me}/task"))
    monkeypatch.setattr(agent_confine.os, "listdir", lambda path: [me, *more] if path == "/proc" else real(path))
    others = alone if os.stat("/proc/1").st_uid == os.getuid() and "1" in more else 0
    assert agent_confine._running_now() >= alone and (others or agent_confine._running_now() == alone)


@linux
@pytest.mark.parametrize("may_have, asked, becomes", [(None, 4096, 4096), (1024, 4096, 1024), (8192, 4096, 4096)])
def test_a_limit_is_set_as_asked_and_never_above_what_the_process_may_have(monkeypatch, may_have, asked, becomes):
    import resource

    done = []
    monkeypatch.setattr(resource, "getrlimit", lambda which: (0, resource.RLIM_INFINITY if may_have is None else may_have))
    monkeypatch.setattr(resource, "setrlimit", lambda which, pair: done.append((which, pair)))
    agent_confine._limit(resource.RLIMIT_FSIZE, asked)
    assert done == [(resource.RLIMIT_FSIZE, (becomes, becomes))]


@linux
@pytest.mark.parametrize("product, words", [("shop", "ovens at 220"), ("clinic", "books back in 21 days")])
def test_the_install_writes_in_the_packages_folder_with_a_home_that_is_gone_after(tmp_path, monkeypatch, product, words):
    from app.factory.flow import build_selftest

    root = tmp_path / product
    root.mkdir()
    (root / "fetch.py").write_text(
        "import os, sys\nopen(os.path.join(sys.argv[1], 'got.txt'), 'w').write(sys.argv[2])\nprint('home=' + os.environ['HOME'])\n",
        encoding="utf-8",
    )
    packages = build_selftest.packages_dir(root)
    monkeypatch.setattr(build_selftest, "install_argv", lambda r: [sys.executable, "fetch.py", str(packages), words])
    done = build_selftest.install_requirements(root, 60)
    assert done is not None and done.exit_code == 0, done
    assert (packages / "got.txt").read_text(encoding="utf-8") == words
    home = done.output_tail.split("home=")[1].strip()
    assert home and not os.path.exists(home) and not Path(home).is_relative_to(root)


@pytest.mark.parametrize("text", ["", "  \n"])
def test_a_model_file_with_nothing_in_it_starts_nothing(tmp_path, monkeypatch, text):
    from app.factory.build.coder_session import specs_from_models_source
    from app.factory.build.declared_specs import specs_from_product_models

    monkeypatch.setattr(product_process, "run_product", _never)
    assert specs_from_models_source(text) == {} and specs_from_product_models(tmp_path) == {}


def _gate(root, **more):
    from app.factory.build.gates import GateContext
    from app.factory.build.authority import BuildRole

    return GateContext(workspace=root, role=next(iter(BuildRole)), **more)


@pytest.mark.parametrize("tests_folder", [None, "notes.txt"])
def test_a_product_with_no_tests_is_refused_before_anything_is_started(tmp_path, monkeypatch, tests_folder):
    from app.factory.build.gates import gate_suite_green

    (tmp_path / "app").mkdir()
    if tests_folder:
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / tests_folder).write_text("not a test", encoding="utf-8")
    monkeypatch.setattr(product_process, "run_product", _never)
    refused = gate_suite_green(_gate(tmp_path))
    assert (refused.ok, refused.reason) == (False, "no_tests_written")


@pytest.mark.parametrize("words", ["ovens at 220", "books back in 21 days"])
def test_a_tool_of_the_factorys_own_gets_none_of_the_servers_settings(tmp_path, monkeypatch, words):
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRET)
    monkeypatch.setenv("DOCKER_HOST", words)
    done = _gate(tmp_path).run_tool([sys.executable, "-c", "import json, os; print(json.dumps([os.getcwd(), dict(os.environ)]))"])
    where, env = json.loads(done.stdout)
    assert os.path.realpath(where) == os.path.realpath(tmp_path) and env["DOCKER_HOST"] == words and SECRET not in env.values()


@pytest.mark.parametrize("words", ["ovens at 220", "books back in 21 days"])
def test_a_probe_runs_in_the_product_and_answers(tmp_path, words):
    from app.factory.build.payload_helpers import run_probe_source

    (tmp_path / "shop.py").write_text(f"SAID = {words!r}\n", encoding="utf-8")
    done = run_probe_source(_gate(tmp_path), "import shop\nprint(shop.SAID)\n")
    assert (done.returncode, done.stdout.strip()) == (0, words), done.stderr


@pytest.mark.parametrize("product", ["shop", "clinic"])
def test_the_writers_tool_that_is_not_there_is_said_before_anything_starts(tmp_path, monkeypatch, product):
    from app.factory.flow import codewhale_worker as worker

    monkeypatch.setattr(worker, "worker_cli_path", lambda: None)
    monkeypatch.setattr(worker, "_require_bound_tenant", lambda store: None)
    monkeypatch.setattr(worker, "worker_job_slot", _never)
    with pytest.raises(worker.WorkerError, match=worker.WORKER_CLI_MISSING):
        worker.run_worker_job("write it", tmp_path, product_id=product)

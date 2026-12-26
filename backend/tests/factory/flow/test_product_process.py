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
def test_the_products_code_reaches_nothing_of_the_server_or_of_another_customer(tmp_path, way):
    storage = tmp_path / "storage"
    ours, theirs = storage / "sessions" / "s1" / "shop", storage / "sessions" / "s2" / "shop"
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

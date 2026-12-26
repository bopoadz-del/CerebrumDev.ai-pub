"""The finished platform of the new engine, from the run record to the zip.

The live server listed no download for a store-green run, so a finished build
stayed on the server's disk. Here a real product folder (a real order, plan and
run record, with the coder's home, caches and the Factory's own records beside
the product) goes through ``GET /product/package``. Functions named here:
``flow_package.require_store_green``, ``flow_package.ships``,
``session_product._flow_package``, ``zip_generated_product``,
``flow_package.product_files``, ``flow_package.save_to_builds``.
"""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.auth import Principal, require_api_key
from app.factory import flow_package
from app.factory.build import platform_branch
from app.factory.build.platform_identity import branch_of_record, mint_platform_id
from app.factory.flow import flow_run, work_plan
from app.factory.flow.architect_order import write_order
from app.routers import session_product
from tests.factory.flow import test_flow_run_step8_9 as step8_9

#: The Factory's records of the build, and what the coder and its tools leave.
NOT_THE_PRODUCT = (
    "docs/BUILD_BRIEF.md", "docs/FLOW_LEDGER.jsonl", "docs/PLAN_REVIEW.json", "docs/writer_prompt.txt",
    "docs/flow_stops/1.json", ".codewhale-home/.codewhale/sessions/s.json", ".codewhale/state/a.lock",
    ".pytest_cache/README.md", ".testvenv/pyvenv.cfg", ".testvenv/lib/pkg.py", "tools/six-1.17.0.dist-info/METADATA", "tools/six.py", "app/__pycache__/main.cpython-311.pyc", "node_modules/x/index.js",
)
#: What the Writer built beside the planned files.
BUILT = ("README.md", ".github/workflows/ci.yml", "factory_stamped/constraints.txt", "factory_stamped/store_blocks.py",
         "vendor/blocks/b/block.py", "vendor/store/app/data/fees.json", "vendor/store/block_registry/b/block.py")
#: What of it stands on the branch: no workflow of the product's, and the Factory's gate.
PUSHED = (*(rel for rel in BUILT if not rel.startswith(".github/workflows/")), ".github/workflows/store-gate.yml")


def _finished(tmp_path: Path, name: str, planned: tuple, outcome: str = "store_green") -> Path:
    root = tmp_path / "flow_ws"
    order = step8_9.order_for(product_name=name)
    write_order(root, order)
    work_plan.write_plan(root, step8_9.plan_for(extra_files=planned), order)
    for rel in ("server.py", *planned, *BUILT, *NOT_THE_PRODUCT):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel} of {name}\n", encoding="utf-8")
    flow_run.write_flow_run(root, {"build_id": "b" * 32, "outcome": outcome, "steps": [
        {"step": s, "status": st, "files": [{"file": "f", "sha256": "0" * 64}]} for s, st in ((2, "written"), (3, "written"))]})
    return root


def _built(root: Path) -> Path:
    """The same run once the Writer has built."""
    record = flow_run.load_flow_run(root)
    proof = {"files": [{"file": "f", "sha256": "0" * 64}]}
    record["steps"] += [{"step": n, "status": said, **proof} for n, said in ((4, "written"), (5, "approved"), (6, "written"), (7, "BUILT"))]
    flow_run.write_flow_run(root, {k: record[k] for k in ("build_id", "outcome", "steps")})
    return root


def _client(monkeypatch, root, counted: list) -> TestClient:
    state = SimpleNamespace(product_design=SimpleNamespace(generation={"engine": "flow", "output_dir": str(root)}))
    monkeypatch.setattr(session_product, "_require_session", lambda sid, principal: state)
    monkeypatch.setattr(session_product, "_enforce_export_quota", counted.append)
    app = FastAPI()
    app.include_router(session_product.router, prefix="/v1/sessions")
    app.dependency_overrides[require_api_key] = lambda: Principal(kind="user", account_id="acct1")
    return TestClient(app)


@pytest.mark.parametrize(
    "name,planned,filename",
    [("Bakery Orders", ("app/main.py",), "bakery-orders.zip"), ("***", ("docs/GUIDE.md", "data/rates.json"), "platform.zip")],
)
def test_a_store_green_product_is_handed_over_whole_and_without_the_factorys_records(
    tmp_path, monkeypatch, name, planned, filename
):
    root = _finished(tmp_path, name, planned)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
    counted: list = []
    reply = _client(monkeypatch, root, counted).get("/v1/sessions/s1/product/package")
    assert reply.status_code == 200 and filename in reply.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        held = {n: archive.read(n).decode("utf-8") for n in archive.namelist()}
    # Every planned file ships, one under docs/ or data/ too; nothing of the
    # Factory's or the coder's does; the product folder is as it was.
    assert held == {rel: f"{rel} of {name}\n" for rel in ("server.py", *planned, *BUILT)}
    assert counted == ["acct1"]
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == before


@pytest.mark.parametrize("outcome, query", [("running", ""), ("running", "?as_is=1"), ("held_qa", ""), ("not_ready", "")])
def test_a_run_that_is_not_store_green_is_no_finished_platform_and_is_not_counted(tmp_path, monkeypatch, outcome, query):
    root = _finished(tmp_path, "Bakery Orders", ("app/main.py",), outcome)
    monkeypatch.setattr(flow_package, "flow_build_in_flight", lambda workspace: outcome == "running")
    counted: list = []
    reply = _client(monkeypatch, root, counted).get(f"/v1/sessions/s1/product/package{query}")
    assert reply.status_code == 409 and ("still running" if query else "has not passed all its steps") in reply.json()["detail"]
    assert counted == [] and not list(tmp_path.glob("*.zip"))
    with pytest.raises(flow_package.NotStoreGreen):
        flow_package.require_store_green(root)


@pytest.mark.parametrize("outcome", ["held_qa", "not_ready"])
def test_its_user_can_take_a_copy_of_a_build_that_did_not_pass_and_the_copy_says_so(tmp_path, monkeypatch, outcome):
    """The old engine gave it and the new one refused it, so what a held build had made could not be reached."""
    root = _built(_finished(tmp_path, "Bakery Orders", ("app/main.py",), outcome))
    monkeypatch.setattr(flow_package, "flow_build_in_flight", lambda workspace: False)
    counted: list = []
    reply = _client(monkeypatch, root, counted).get("/v1/sessions/s1/product/package?as_is=1")
    assert reply.status_code == 200 and "bakery-orders-not-passed.zip" in reply.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        note = archive.read("NOT-PASSED.md").decode("utf-8")
        assert set(archive.namelist()) == {"NOT-PASSED.md", "server.py", "app/main.py", *BUILT}
    assert outcome in note and "no certificate" in note and counted == ["acct1"]
    assert not (root / "NOT-PASSED.md").exists()


@pytest.mark.parametrize("name", ["PAYMENTS_API_KEY", "DB_PASSWORD"])
def test_a_copy_that_holds_a_secret_of_the_server_is_not_given(tmp_path, monkeypatch, name):
    root = _built(_finished(tmp_path, "Bakery Orders", ("app/main.py",), "held_qa"))
    monkeypatch.setattr(flow_package, "flow_build_in_flight", lambda workspace: False)
    monkeypatch.setenv(name, "a-secret-of-the-server-1")
    (root / "server.py").write_text("KEY = 'a-secret-of-the-server-1'\n", encoding="utf-8")
    counted: list = []
    reply = _client(monkeypatch, root, counted).get("/v1/sessions/s1/product/package?as_is=1")
    assert reply.status_code == 409 and "secret" in reply.json()["detail"] and "a-secret" not in reply.text and counted == []


@pytest.mark.parametrize("missing", ["", "gone"])
def test_a_product_that_is_not_on_disk_is_named_as_missing(tmp_path, monkeypatch, missing):
    root = tmp_path / missing if missing else ""
    reply = _client(monkeypatch, root, []).get("/v1/sessions/s1/product/package")
    assert reply.status_code == 404


# ---- the builds repository ---------------------------------------------------

TOKEN = "builds-token-for-tests-only"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout


@pytest.fixture
def builds(tmp_path, monkeypatch):
    """A bare builds repository with the gate on ``main``, reached through the
    very address the server would use (git rewrites it to the local folder)."""
    bare, seed = tmp_path / "builds.git", tmp_path / "seed"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    _git(tmp_path, "clone", "-q", str(bare), str(seed))
    (seed / ".github" / "workflows").mkdir(parents=True)
    (seed / ".github" / "workflows" / "store-gate.yml").write_text("gate\n", encoding="utf-8")
    (seed / "left_on_main.txt").write_text("another product\n", encoding="utf-8")
    _git(seed, "checkout", "-q", "-B", "main")
    _git(seed, "add", "-A")
    _git(seed, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "main")
    _git(seed, "push", "-q", "origin", "main")
    monkeypatch.chdir(tmp_path)  # git is asked from a plain folder, as on the server
    monkeypatch.setenv("CEREBRUM_BUILDS_GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("CEREBRUM_BUILDS_REPO", "o/builds")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{bare.as_posix()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"https://x-access-token:{TOKEN}@github.com/o/builds.git")
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "core.autocrlf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", "false")
    return bare


def _held(bare: Path, ref: str) -> set:
    return set(_git(bare, "ls-tree", "-r", "--name-only", ref).split("\n")) - {""}


@pytest.mark.parametrize("name,planned", [("Bakery Orders", ("app/main.py",)), ("Yard Book", ("app/a.py", "docs/GUIDE.md"))])
def test_a_finished_product_is_saved_on_its_platforms_branch_and_nothing_else_is(tmp_path, builds, name, planned):
    """A finished build lived on the server's disk alone. The repository can be
    read by anyone: the branch holds the product and the gate, no record of the
    Factory's, none of the coder's sessions, and nothing another build left."""
    root, pid = _finished(tmp_path, name, planned), mint_platform_id()
    said = flow_package.save_to_builds(root, pid)
    branch = branch_of_record(pid)
    assert _held(builds, branch) == {"server.py", *planned, *PUSHED}
    assert said == {"saved": True, "url": f"https://github.com/o/builds/tree/{branch}", "sha": _git(builds, "rev-parse", branch).strip()}
    assert json.loads(flow_package.saved_path(root).read_text(encoding="utf-8")) == said
    assert TOKEN not in json.dumps(said)
    # The same build saved again is one more commit on its branch, whole.
    (root / "server.py").unlink()
    (root / "README.md").write_text("second\n", encoding="utf-8")
    again = flow_package.save_to_builds(root, pid)
    assert again["saved"] and again["url"] == said["url"] and "server.py" not in _held(builds, branch)
    assert "server.py" in _held(builds, f"{branch}~1") and _git(builds, "rev-parse", f"{branch}~1").strip() == said["sha"]
    assert platform_branch.latest_archive_tag(builds.as_posix(), pid) is None
    # The platform's next build replaces the branch whole; this one stays under a tag.
    flow_package.saved_path(root).unlink()
    (root / "README.md").unlink()
    assert flow_package.save_to_builds(root, pid)["saved"] and "README.md" not in _held(builds, branch)
    tag, sha = platform_branch.latest_archive_tag(builds.as_posix(), pid)
    assert sha == again["sha"] and "README.md" in _held(builds, tag)


@pytest.mark.parametrize("name,word", [("Yard Book", "yard-book"), ("Bakery Orders", "bakery-orders")])
def test_the_branch_is_there_from_the_start_and_grows_with_the_build(tmp_path, builds, name, word):
    """The old engine opened the branch at once; the new one had none until the last step."""
    root, pid = _finished(tmp_path, name, ("app/main.py",), "running"), mint_platform_id()
    branch = branch_of_record(pid)
    first = flow_package.save_to_builds(root, pid)
    assert first["saved"] and _held(builds, branch) == {".github/workflows/store-gate.yml"}
    assert flow_package.save_to_builds(root, pid) == first  # picked up again before anything was built: nothing to add
    record = flow_run.load_flow_run(root)
    for step in range(4, 8):
        record["steps"].append({"step": step, "status": "approved" if step == 5 else "BUILT", "files": [{"file": "f", "sha256": "0" * 64}]})
    flow_run.write_flow_run(root, {k: record[k] for k in ("build_id", "outcome", "steps")})
    assert flow_package.save_to_builds(root, pid)["url"] == first["url"]
    assert _held(builds, branch) == {"server.py", "app/main.py", *PUSHED}
    assert _git(builds, "log", "--format=%s", branch).split("\n")[:2] == [f"{word}: not finished: running after step 7", "platform: the build has started"]


@pytest.mark.parametrize("setting,secret,saved", [
    ("SOME_API_KEY", "sk-live-0123456789abcdef", False), ("DATABASE_URL", "postgres://u:p@host/db1", False),
    ("SOME_API_KEY", "short", True), ("PLAIN_SETTING", "sk-live-0123456789abcdef", True),
    ("SMTP_PASS", "hunter2-x", False), ("REDIS_URL", "redis://h:6379/0-prod", False),
    ("QUEUE_ADDRESS", "amqp://user:p%40ssword9@host/v", False), ("PLAIN_ADDRESS", "https://example.org/a", True),
    ("some_apikey", "abcdef123456", False), ("ERRORS_ADDRESS", "https://0123456789abcdef01234567@host/9", False), ("DATABASE_URL", "sqlite:///data/app.db", True),
])
def test_a_product_that_holds_a_secret_of_the_server_is_not_saved(tmp_path, builds, monkeypatch, setting, secret, saved):
    monkeypatch.setenv(setting, secret)
    root, pid = _finished(tmp_path, "Yard Book", ("app/main.py",)), mint_platform_id()
    # an address gives its password away as it is typed
    held = "p@ssword9" if "%40" in secret else "0123456789abcdef01234567" if "@host/9" in secret else secret
    (root / "app" / "main.py").write_text(f"KEY = {held!r}\n", encoding="utf-8")
    said = flow_package.save_to_builds(root, pid)
    assert said["saved"] is saved and secret not in json.dumps(said)
    assert (branch_of_record(pid) in _git(builds, "branch", "--format=%(refname:short)").split()) is saved
    assert saved or said["why"] == "app/main.py holds a secret of the server"


@pytest.mark.parametrize("fault,why", [
    ("no_token", "no builds repository is set up on this server"), ("no_record", "FlowRunNotFound"),
    ("no_repository", "PlatformBranchError"), ("no_platform", "PlatformIdentityError"),
])
def test_a_save_that_cannot_be_made_is_said_and_never_raises(tmp_path, builds, monkeypatch, caplog, fault, why):
    root = _finished(tmp_path, "Yard Book", ("app/main.py",), "store_green")
    if fault == "no_record":
        (root / flow_run.FLOW_RUN_RELPATH).unlink()
    if fault == "no_token":
        monkeypatch.delenv("CEREBRUM_BUILDS_GITHUB_TOKEN")
    if fault == "no_repository":
        monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{(tmp_path / 'gone.git').as_posix()}.insteadOf")
    with caplog.at_level(logging.WARNING, logger="cerebrumdev.factory.flow"):
        said = flow_package.save_to_builds(root, "" if fault == "no_platform" else mint_platform_id())
    assert said == {"saved": False, "why": why}
    # The page gets the error's name; the log says what git said, and never the key.
    assert (why in caplog.text) is why.endswith(("Error", "NotFound")) and TOKEN not in caplog.text
    assert fault != "no_repository" or "gone.git" in caplog.text
    assert _git(builds, "branch", "--format=%(refname:short)").split() == ["main"]


@pytest.mark.parametrize("outcome,step", [("held_qa", 8), ("not_ready", 9), ("owner_stopped", 7), ("running", 7)])
def test_a_build_that_was_held_or_stopped_is_on_its_branch_too_and_says_so(tmp_path, builds, outcome, step):
    """A held build stayed on the server's disk, where nobody could look at what was built."""
    root, pid = _finished(tmp_path, "Yard Book", ("app/main.py",), outcome), mint_platform_id()
    record = flow_run.load_flow_run(root)
    proof = {"files": [{"file": "f", "sha256": "0" * 64}]}
    ends = {8: "HOLD", 9: "NOT_READY"}
    record["steps"] += [{"step": n, "status": "approved" if n == 5 else ends.get(n, "PASS") if n == step else "PASS", **proof} for n in range(4, step + 1)]
    flow_run.write_flow_run(root, {k: record[k] for k in ("build_id", "outcome", "steps")})
    said = flow_package.save_to_builds(root, pid)
    branch = branch_of_record(pid)
    assert said["saved"] is True and said["url"].endswith(branch)
    assert _held(builds, branch) == {"server.py", "app/main.py", *PUSHED}
    assert _git(builds, "log", "-1", "--format=%s", branch).strip() == f"yard-book: not finished: {outcome} after step {step}"
    with pytest.raises(flow_package.NotStoreGreen):  # and it is still no finished platform to download
        flow_package.require_store_green(root)


@pytest.mark.parametrize("secret,name", [("abcd-efgh-9876", "abcd-efgh-9876.txt"), ("zz11yy22xx", "for_zz11yy22xx_only.json")])
def test_a_secret_in_a_files_name_is_not_saved_and_not_repeated(tmp_path, builds, monkeypatch, secret, name):
    monkeypatch.setenv("SOME_API_KEY", secret)
    root = _finished(tmp_path, "Yard Book", ("app/main.py",))
    (root / "app" / name).write_text("x", encoding="utf-8")
    said = flow_package.save_to_builds(root, mint_platform_id())
    assert said == {"saved": False, "why": "a file's name holds a secret of the server"}


@pytest.mark.parametrize("way", ["link", "folder_link", "second_name", "inside_link", "listed_record"])
def test_only_what_lies_in_the_product_itself_goes_to_the_public_branch_and_into_the_zip(tmp_path, builds, monkeypatch, way):
    """The sealed lists, a file of the server and the owner's brief went out through a link."""
    planned = ("app/main.py", "docs/BUILD_BRIEF.md") if way == "listed_record" else ("app/main.py",)
    root = _finished(tmp_path, "Yard Book", planned)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sealed.json").write_text("the sealed list", encoding="utf-8")
    if way == "second_name":
        (root / "app" / "extra.json").hardlink_to(outside / "sealed.json")
    elif way != "listed_record":
        there, name = {"link": (outside / "sealed.json", "extra.json"), "folder_link": (outside, "more"),
                       "inside_link": (root / "docs" / "BUILD_BRIEF.md", "brief.md")}[way]
        try:
            (root / "app" / name).symlink_to(there, target_is_directory=there.is_dir())
        except OSError:
            pytest.skip(reason="this machine makes no links")
    pid, own = mint_platform_id(), {"server.py", "app/main.py", *BUILT}
    said, reply = flow_package.save_to_builds(root, pid), _client(monkeypatch, root, []).get("/v1/sessions/s1/product/package")
    if way != "listed_record":  # it might be a file the product needs: nothing is handed over short of it without a word
        assert said["saved"] is False and "app/" in said["why"] and branch_of_record(pid) not in _git(builds, "branch")
        assert reply.status_code == 409 and "cannot be handed over whole" in reply.json()["detail"]
        return
    assert said["saved"] and _held(builds, branch_of_record(pid)) == {"server.py", "app/main.py", *PUSHED}
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        assert set(archive.namelist()) == own


@pytest.mark.parametrize("blocked", ["a_folder", "no_room"])
def test_where_it_was_saved_cannot_be_written_and_the_build_goes_on(tmp_path, builds, monkeypatch, blocked):
    root, pid = _finished(tmp_path, "Yard Book", ("app/main.py",)), mint_platform_id()
    if blocked == "a_folder":
        flow_package.saved_path(root).mkdir(parents=True)
        assert flow_package.save_to_builds(root, pid)["saved"] is True and flow_package.saved_path(root).is_file()
        return
    else:
        def full(self, *args, **kwargs):
            raise OSError(28, "No space left on device")

        real = Path.write_text
        monkeypatch.setattr(Path, "write_text", lambda self, *a, **k: full(self) if self.name == flow_package.SAVED_FILE else real(self, *a, **k))
    assert flow_package.save_to_builds(root, pid)["saved"] is True
    assert not flow_package.saved_path(root).is_file()


@pytest.mark.skipif(os.name == "nt", reason="this system keeps no mark that a file can be run")
@pytest.mark.parametrize("name, script, plain", [("Bakery Orders", "bin/serve", "app/main.py"), ("Yard Book", "scripts/nightly", "docs/GUIDE.md")])
def test_a_script_that_can_be_run_is_still_one_on_the_branch_and_in_the_zip(tmp_path, builds, monkeypatch, name, script, plain):
    """Both copies lost the mark, so a delivered script did not start."""
    root, pid = _finished(tmp_path, name, (script, plain)), mint_platform_id()
    (root / script).chmod(0o755)
    (root / plain).chmod(0o644)
    assert flow_package.save_to_builds(root, pid)["saved"]
    listed = {line.split("\t")[1]: line.split()[0] for line in _git(builds, "ls-tree", "-r", branch_of_record(pid)).splitlines()}
    assert (listed[script], listed[plain]) == ("100755", "100644")
    reply = _client(monkeypatch, root, []).get("/v1/sessions/s1/product/package")
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        modes = {i.filename: (i.external_attr >> 16) & 0o777 for i in archive.infolist()}
    assert (modes[script], modes[plain]) == (0o755, 0o644)

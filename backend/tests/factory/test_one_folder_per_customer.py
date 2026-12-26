"""The server decides where a build is written, and one customer never reads another's.

The outputs root is one disk for every customer. Requests used to name a folder on it, so a
second account could point its own session at the first one's build and download it. Two
invented accounts, one invented canary: every call of the second is made, and the canary is
looked for in what it can download afterwards.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.factory.paths import (
    UnsafeOutputDir,
    factory_outputs_root,
    is_sessions_own_output,
    session_output_dir,
)

ROOT = Path(__file__).resolve().parents[3]
CANARY = "canary-of-the-first-account-7f3a"
RESEED = {"builds_sha": "a" * 40, "builds_branch": "platform/x", "cli_authored_ids": ["one"]}
BLUEPRINTS = ["blueprints/examples/basic_product.yaml", "blueprints/lettings/residential_lettings.v1.yaml"]


@pytest.fixture()
def world(monkeypatch, tmp_path):
    storage = str(tmp_path / "storage")
    monkeypatch.setenv("STORAGE_PATH", storage)
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("ACCOUNTS_EXPOSE_DEV_TOKENS", "1")
    for name in (
        "FACTORY_OUTPUTS_ROOT", "CEREBRUM_DEV_API_KEY", "ALLOW_ANONYMOUS_DEV", "SMTP_HOST",
        "ACCOUNTS_DB_PATH", "ACCOUNTS_DATABASE_URL", "FACTORY_BUILD_ENGINE",
    ):
        monkeypatch.delenv(name, raising=False)

    import app.core.session_persistence as session_persistence
    import app.factory.build.n3_store_gate as n3
    import app.routers.session_product as sp
    from app.core import session_store
    from app.core.auth import require_api_key
    from app.core.rate_limit import reset_rate_limits
    from app.routers import accounts, deploy, sessions

    monkeypatch.setattr(session_persistence, "STORAGE_PATH", storage)
    session_store._session_store.clear()
    reset_rate_limits()

    # Nothing outside this machine is asked, and no build is run: only where one would go.
    monkeypatch.setattr(n3, "start_n3_ingest_job", lambda *a, **k: None)
    monkeypatch.setattr(
        n3, "ingest_n3_store_gate",
        lambda *a, **k: n3.IngestResult(honesty="waiting", ok=False, pending=True),
    )
    written = []

    def no_build(bp, out, **kwargs):
        written.append(Path(out))
        return {"output_dir": str(out), "product_id": bp.product_id, "inputs_hash": "h",
                "engine": "runner", "canonical_output": None, "build": {}}

    monkeypatch.setattr(sp, "generate_product", no_build)

    app = FastAPI()
    app.include_router(accounts.router, prefix="/v1/auth")
    for router in (sessions.router, sp.router, deploy.router):
        app.include_router(router, prefix="/v1/sessions", dependencies=[Depends(require_api_key)])
    client = TestClient(app)

    def account(name):
        made = client.post(
            "/v1/auth/register", json={"email": f"{name}@example.test", "password": "invented-pass-123"}
        ).json()
        client.post(
            "/v1/auth/verify-email", json={"token": made["verification"]["dev_verification_token"]}
        )
        return {"Authorization": f"Bearer {made['login_token']}"}

    return client, account, written


def _session(client, who, blueprint):
    """A session of this account with an approved blueprint, ready to build."""
    import yaml

    from app.core.session_store import get_session, update_session
    from app.factory.locale_choice import confirm_intake

    sid = client.post("/v1/sessions/", headers=who).json()["session_id"]
    state = get_session(sid)
    pd = state.product_design
    pd.brief = "the same words from both accounts"
    pd.blueprint = yaml.safe_load((ROOT / blueprint).read_text(encoding="utf-8"))
    pd.plan = {"capabilities": []}
    pd.intake_proposal = {"build_level": "prototype"}
    confirm_intake(pd)
    pd.blueprint_approved = True
    update_session(sid, state)
    return sid, pd.blueprint["product_id"]


def _build_with_canary(sid, product_id):
    """A finished build of this session, holding the canary."""
    from app.core.session_store import get_session, update_session

    out = session_output_dir(sid, product_id)
    out.mkdir(parents=True)
    (out / "customer_list.txt").write_text(CANARY, encoding="utf-8")
    state = get_session(sid)
    state.product_design.generation = {
        "output_dir": str(out), "product_id": product_id, "inputs_hash": "h", "engine": "runner",
    }
    update_session(sid, state)
    return out


def _everything_downloadable(client, sid, who):
    """Every byte this account can get for this session, unpacked."""
    got = b""
    for route in ("product/package", "product/package?as_is=true", "deploy/package"):
        answer = client.get(f"/v1/sessions/{sid}/{route}", headers=who)
        got += answer.content
        if answer.status_code == 200 and zipfile.is_zipfile(io.BytesIO(answer.content)):
            with zipfile.ZipFile(io.BytesIO(answer.content)) as z:
                got += b"".join(z.read(n) for n in z.namelist())
    return got.decode("utf-8", "replace")


def test_the_owner_can_download_the_canary_so_the_other_tests_can_find_it(world):
    client, account, _ = world
    first = account("first")
    sid, product = _session(client, first, BLUEPRINTS[0])
    _build_with_canary(sid, product)
    assert CANARY in _everything_downloadable(client, sid, first)


@pytest.mark.parametrize("blueprint", BLUEPRINTS)
@pytest.mark.parametrize(
    "route,body",
    [
        ("product/generate", {}),
        ("product/generate", {"n3_reseed": True, **RESEED}),
        ("product/n3-reseed", RESEED),
    ],
)
def test_a_request_that_names_another_accounts_folder_gets_its_own(world, blueprint, route, body):
    client, account, written = world
    first, second = account("first"), account("second")
    sid_a, product = _session(client, first, blueprint)
    theirs = _build_with_canary(sid_a, product)
    before = {p: p.read_bytes() for p in theirs.rglob("*") if p.is_file()}
    sid_b, _ = _session(client, second, blueprint)

    answer = client.post(
        f"/v1/sessions/{sid_b}/{route}", headers=second, json={**body, "output_dir": str(theirs)}
    )

    assert answer.status_code == 200, answer.text
    from app.core.session_store import get_session

    kept = get_session(sid_b).product_design.generation["output_dir"]
    assert Path(kept) == session_output_dir(sid_b, product)
    assert all(is_sessions_own_output(out, sid_b) for out in written)
    assert CANARY not in _everything_downloadable(client, sid_b, second)
    assert {p: p.read_bytes() for p in theirs.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("blueprint", BLUEPRINTS)
def test_the_same_brief_from_two_accounts_is_two_builds(world, blueprint):
    client, account, written = world
    for name in ("first", "second"):
        who = account(name)
        sid, _ = _session(client, who, blueprint)
        assert client.post(f"/v1/sessions/{sid}/product/generate", headers=who, json={}).status_code == 200
        assert is_sessions_own_output(written[-1], sid)
        _finish(written[-1])
    assert len(set(written)) == 2


def _finish(out):
    """Leave behind what a run that stopped in the Writer leaves: a later run can go on from it."""
    from app.factory.build.authority import BuildRole
    from app.factory.build.ledger import BuildLedger, EventKind
    from app.factory.build_jobs import reattach_point

    (out / "vendor" / "blocks").mkdir(parents=True)
    (out / "blocks.lock.json").write_text("{}", encoding="utf-8")
    ledger = BuildLedger(out / "build_ledger.jsonl")
    ledger.start_run(product_id=out.name, inputs_hash="h")
    for role in (BuildRole.COLLECTOR, BuildRole.CLONER):
        ledger.append(EventKind.PHASE_STARTED, role=role, detail=role.value)
        ledger.append(EventKind.GATE_PASSED, role=role, detail="ok", payload={"gate": "seed"})
    assert reattach_point(out)[0] is not None


@pytest.mark.parametrize("product", ["bakery", "library"])
def test_a_folder_saved_by_an_earlier_request_is_dropped_when_the_session_is_read(world, product):
    client, account, _ = world
    from app.core import session_store

    first, second = account("first"), account("second")
    sid_a, _ = _session(client, first, BLUEPRINTS[0])
    theirs = _build_with_canary(sid_a, product)
    sid_b, _ = _session(client, second, BLUEPRINTS[0])
    state = session_store.get_session(sid_b)
    state.product_design.generation = {"output_dir": str(theirs), "product_id": product, "engine": "runner"}
    session_store.update_session(sid_b, state)

    session_store._session_store.clear()  # a restart: only what was saved is left

    assert CANARY not in _everything_downloadable(client, sid_b, second)
    assert session_store.get_session(sid_b).product_design.generation is None
    assert CANARY in _everything_downloadable(client, sid_a, first)


@pytest.mark.parametrize("deep", [1, 4])
def test_the_package_variant_cannot_climb_out_of_the_sessions_folder(world, tmp_path, deep):
    client, account, _ = world
    who = account("second")
    sid, _ = _session(client, who, BLUEPRINTS[0])
    base = tmp_path / "storage" / "sessions" / sid / "deploy"
    base.mkdir(parents=True)
    target = base
    for _ in range(deep):
        target = target.parent
    with zipfile.ZipFile(target / "theirs.zip", "w") as z:
        z.writestr("x.txt", CANARY)

    answer = client.get(
        f"/v1/sessions/{sid}/deploy/package", headers=who, params={"variant": "../" * deep + "theirs"}
    )

    assert answer.status_code == 422
    assert CANARY not in answer.text


@pytest.mark.parametrize("name", ["", ".", "..", "../sess_other", "a/b", "a\\b", "/abs"])
def test_a_folder_name_is_one_plain_segment(name):
    with pytest.raises(UnsafeOutputDir):
        session_output_dir(name, "product")
    with pytest.raises(UnsafeOutputDir):
        session_output_dir("sess_1", name)
    assert not is_sessions_own_output(factory_outputs_root() / "sessions" / "sess_1" / "p", name)


@pytest.mark.parametrize("sid", ["sess_1", "sess_2"])
def test_only_what_is_inside_the_sessions_folder_is_its_own(sid):
    root = factory_outputs_root()
    assert is_sessions_own_output(session_output_dir(sid, "p"), sid)
    for other in (root, root / "p", root / "sessions" / sid, session_output_dir(sid + "0", "p"),
                  root / "sessions" / sid / ".." / "sess_9" / "p"):
        assert not is_sessions_own_output(other, sid)


@pytest.mark.parametrize("word", ["output_dir", "output_root"])
def test_no_request_body_carries_a_folder(word):
    from app.main import app

    named = {
        name for name, schema in app.openapi()["components"]["schemas"].items()
        if name.endswith("Body") and word in json.dumps(schema.get("properties", {}))
    }
    assert named == set()


@pytest.mark.parametrize("variant", ["edge", "platform"])
def test_a_package_that_only_lies_in_the_sessions_folder_is_found_and_served(world, tmp_path, variant):
    client, account, _ = world
    who = account("first")
    sid, _ = _session(client, who, BLUEPRINTS[0])
    base = tmp_path / "storage" / "sessions" / sid / "deploy"
    base.mkdir(parents=True)
    with zipfile.ZipFile(base / f"{variant}.zip", "w") as z:
        z.writestr("x.txt", variant)
    answer = client.get(f"/v1/sessions/{sid}/deploy/package", headers=who, params={"variant": variant})
    assert answer.status_code == 200
    with zipfile.ZipFile(io.BytesIO(answer.content)) as z:
        assert z.read("x.txt").decode() == variant


@pytest.mark.parametrize("route", ["product/n3-reseed", "product/generate"])
def test_a_build_that_runs_is_not_reseeded(world, monkeypatch, route):
    import app.factory.platform_chat_flow as flow

    client, account, _ = world
    who = account("first")
    sid, _ = _session(client, who, BLUEPRINTS[0])
    monkeypatch.setattr(flow, "has_running_build", lambda state: True)
    answer = client.post(f"/v1/sessions/{sid}/{route}", headers=who, json={"n3_reseed": True, **RESEED})
    assert answer.status_code == 409 and "already in progress" in answer.text


@pytest.mark.parametrize("name", ["bakery", "library"])
def test_only_the_outputs_and_the_temp_folder_may_be_emptied(monkeypatch, tmp_path, name):
    import tempfile

    from app.factory.paths import is_safe_to_clean

    monkeypatch.setenv("FACTORY_OUTPUTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    assert is_safe_to_clean(tmp_path / "outputs" / name)
    assert is_safe_to_clean(tmp_path / "temp" / name)
    assert not is_safe_to_clean(tmp_path / name)


@pytest.mark.parametrize("nothing", [None, "  "])
def test_a_workbench_without_a_folder_is_refused_by_name(nothing):
    from app.factory.paths import UnsafeProductRoot, safe_workbench_product_root

    with pytest.raises(UnsafeProductRoot, match="product_root is required"):
        safe_workbench_product_root(nothing)

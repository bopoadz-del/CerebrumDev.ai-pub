"""Dependency-audit twins: dated note + live constraint, never a bare ignore.

S03. The previous miss was a workplan that invented a ``click`` ceiling.
``gTTS 2.5.4`` really declares ``click<8.2`` — and ``gTTS`` is not a
factory runtime pin. These tests read declared Requires-Dist, not a
scanner blurb.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from datetime import date, timedelta
from importlib import metadata
from pathlib import Path

import pytest
from packaging.version import Version

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "dep_audit.py"
REGISTRY = (
    REPO_ROOT / "docs" / "security" / "dependency-adjudications" / "registry.json"
)
NOTE = (
    REPO_ROOT
    / "docs"
    / "security"
    / "dependency-adjudications"
    / "2026-09-11-chromadb.md"
)
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"
REQ = REPO_ROOT / "backend" / "requirements.txt"
LOCK = REPO_ROOT / "backend" / "requirements.lock"
FRONTEND_LOCK = REPO_ROOT / "frontend" / "package-lock.json"


def _load_script():
    spec = importlib.util.spec_from_file_location("dep_audit", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def audit():
    assert SCRIPT.is_file(), f"missing {SCRIPT}"
    return _load_script()


def _run(*args: str, cwd: Path | None = None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd or REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _ci_jobs():
    return (yaml.safe_load(CI_YML.read_text(encoding="utf-8")).get("jobs") or {})


def _job_runs(job: dict) -> str:
    return "\n".join(str(s.get("run") or "") for s in (job.get("steps") or []))


def _pin(name: str, text: str) -> str:
    key = name.lower().replace("-", "-")
    for line in text.splitlines():
        raw = line.split("#", 1)[0].strip()
        if not raw or "==" not in raw:
            continue
        pkg, ver = raw.split("==", 1)
        if pkg.lower().replace("_", "-") == key:
            return ver
    raise AssertionError(f"{name} pin missing")


# -- registry + notes ------------------------------------------------------


def test_every_registry_row_has_a_dated_note_naming_the_id():
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    rows = registry.get("adjudications") or []
    assert rows, "registry has no adjudications"
    for row in rows:
        date.fromisoformat(row["date"])
        note = REPO_ROOT / row["note"]
        assert note.is_file(), row["note"]
        text = note.read_text(encoding="utf-8")
        assert row["id"] in text
        assert row["date"] in text
        assert row["package"] in text
        assert "accept_until_fix" in row["decision"] or "Decision:" in text


def test_chromadb_note_covers_the_four_linux_ids():
    text = NOTE.read_text(encoding="utf-8")
    for vid in (
        "PYSEC-2026-311",
        "PYSEC-2026-3813",
        "PYSEC-2026-3814",
        "PYSEC-2026-3815",
    ):
        assert f"## {vid}" in text, vid
    assert "2026-09-11" in text
    assert "PersistentClient" in text
    assert "fix_versions" in text


ADJUDICATED = {
    "chromadb": (
        "2026-09-11",
        ["PYSEC-2026-311", "PYSEC-2026-3813", "PYSEC-2026-3814", "PYSEC-2026-3815"],
    ),
    "orjson": (
        "2026-12-11",
        ["PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406"],
    ),
    "pillow": ("2026-12-22", ["CVE-2026-137940"]),
}


def _registry_rows() -> list[dict]:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))["adjudications"]


def _rows_by_package(rows: list[dict] | None = None) -> dict[str, list]:
    if rows is None:
        rows = _registry_rows()
    by_pkg: dict[str, list] = {}
    for r in rows:
        by_pkg.setdefault(r["package"], []).append(r)
    return by_pkg


_ROGUE_ROW = {
    "id": "PYSEC-0000-0",
    "package": "requests",
    "date": "2026-12-11",
    "decision": "accept_risk",
}


@pytest.mark.parametrize(
    "extra_rows, rogue",
    [([], []), ([_ROGUE_ROW], ["requests"])],
    ids=["registry", "registry_plus_rogue_row"],
)
def test_registry_lists_exactly_the_adjudicated_packages(extra_rows, rogue):
    # Exactly these packages remain adjudicated; any other row is a rogue
    # suppression and must fail here. chromadb = the four Linux-resolve ids
    # (no fixed version). orjson = the four 2026-12-11 ids (no fixed version,
    # no unaffected release chromadb accepts). The pillow accept_risk from
    # ORDERS_0400Z is GONE: fastembed 0.9.1 relaxes the transitive constraint
    # to pillow<14, so pillow==13.0.0 ships and clears the 37 image-codec CVEs
    # on merit (guarded by the probe-determinism test). pillow = the one
    # 2026-12-22 id only (no fixed version, every release affected, and no
    # Factory path calls ImageMath). The picomatch row (2026-11-17) was removed on
    # 2026-12-02: its advisory was withdrawn at the source (note
    # 2026-12-02-picomatch-withdrawn.md).
    # Two inputs: the registry file as it stands (no rogue package), and the
    # same rows plus one rogue row, which the check must name.
    by_pkg = _rows_by_package(_registry_rows() + extra_rows)
    assert sorted(set(by_pkg) - set(ADJUDICATED)) == rogue, sorted(by_pkg)
    assert set(ADJUDICATED) <= set(by_pkg), sorted(by_pkg)


@pytest.mark.parametrize("package", sorted(ADJUDICATED))
def test_registry_rows_of_each_package_are_its_ids_on_its_date(package):
    dated, ids = ADJUDICATED[package]
    rows = _rows_by_package()[package]
    assert sorted(r["id"] for r in rows) == sorted(ids)
    assert all(r["date"] == dated for r in rows)
    assert all(r["decision"] == "accept_until_fix" for r in rows)
    assert {r["note"] for r in rows} == {
        f"docs/security/dependency-adjudications/{dated}-{package}.md"
    }


# -- adjudicate against declared metadata, not a scanner summary -----------


def test_fastapi_and_starlette_do_not_ceiling_python_multipart():
    """The six PYSEC rows were upgradeable. A ceiling would have been a lie."""
    for dist in ("fastapi", "starlette"):
        reqs = metadata.requires(dist) or []
        multipart = [r for r in reqs if r.lower().startswith("python-multipart")]
        assert multipart, f"{dist} no longer declares python-multipart"
        for req in multipart:
            assert "<" not in req.split(";")[0], (
                f"{dist} invented a python-multipart ceiling: {req}"
            )
            assert ">=0.0.18" in req


def test_python_multipart_pin_clears_the_highest_published_fix():
    """Highest fix on the Linux resolve was 0.0.31. 0.0.32 is latest."""
    assert Version(_pin("python-multipart", REQ.read_text(encoding="utf-8"))) >= Version(
        "0.0.32"
    )
    assert Version(_pin("python-multipart", LOCK.read_text(encoding="utf-8"))) >= Version(
        "0.0.32"
    )


def test_huggingface_hub_declares_click_below_nine_not_below_eight_two():
    """gTTS 2.5.4 caps click<8.2. That package is not in this graph."""
    reqs = metadata.requires("huggingface_hub") or []
    click_reqs = [r for r in reqs if r.lower().startswith("click")]
    assert click_reqs, "huggingface_hub dropped its click pin"
    joined = " ".join(click_reqs)
    assert "<9.0.0" in joined
    assert ">=8.4.2" in joined
    assert "<8.2" not in joined


def test_factory_runtime_does_not_install_gtts():
    """Store mapping is not a factory pin. Do not inherit gTTS's click cap."""
    with pytest.raises(metadata.PackageNotFoundError):
        metadata.version("gTTS")
    req_text = REQ.read_text(encoding="utf-8").lower()
    assert "gtts" not in req_text
    from app.factory.build.block_obligations import DISTRIBUTIONS

    assert DISTRIBUTIONS["gtts"] == "gTTS"


def test_click_pin_is_already_past_the_real_fix():
    """The real prior fix was 8.3.3, not a ceiling."""
    assert Version(_pin("click", REQ.read_text(encoding="utf-8"))) >= Version("8.3.3")


def test_chromadb_pin_is_the_published_latest_and_embedded_only():
    assert _pin("chromadb", REQ.read_text(encoding="utf-8")) == "1.5.9"
    sources = [
        REPO_ROOT / "backend" / "app" / "core" / "chroma_store.py",
        REPO_ROOT / "backend" / "app" / "core" / "packager.py",
        REPO_ROOT / "backend" / "app" / "core" / "platform_packager.py",
    ]
    joined = "\n".join(p.read_text(encoding="utf-8") for p in sources)
    assert "PersistentClient" in joined
    assert "HttpClient" not in joined
    assert "trust_remote_code" not in joined


# -- pillow 13.0.0: no fixed release; transformers: dropped, nothing used it ---


@pytest.mark.parametrize("module", ["PIL", "transformers", "regex", "safetensors"])
def test_the_factory_backend_imports_none_of_them(module):
    """The exposure claim of the pillow note, and why the transformers pin and
    the two packages only it brought could go."""
    statement = re.compile(rf"^\s*(?:import|from)\s+{module}\b", re.MULTILINE)
    users = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in sorted((REPO_ROOT / "backend" / "app").rglob("*.py"))
        if statement.search(path.read_text(encoding="utf-8-sig"))
    ]
    assert users == []


@pytest.mark.parametrize("package,pin", [("pillow", "13.0.0"), ("transformers", None), ("regex", None), ("safetensors", None)])
def test_the_lock_holds_the_adjudicated_pillow_and_no_transformers(package, pin):
    lines = LOCK.read_text(encoding="utf-8").splitlines()
    assert [ln.split("==")[1] for ln in lines if ln.startswith(f"{package}==")] == ([pin] if pin else [])


@pytest.mark.parametrize("fixes,refused", [((), False), (("13.0.1",), True)])
def test_the_pillow_row_holds_only_while_no_fixed_release_is_known(audit, fixes, refused):
    """The row clears the finding as it stands today; the day a fixed release is
    published the same row is a red check."""
    row = _rows_by_package()["pillow"][0]
    note = (REPO_ROOT / row["note"]).read_text(encoding="utf-8")
    assert all(name in note for name in (row["id"], *row["aliases"], "accept until a fixed pillow exists"))
    finding = audit.Finding(
        ecosystem="pip", package="pillow", version="13.0.0", vuln_id=row["id"], aliases=row["aliases"], fix_versions=fixes
    )
    errors = audit.evaluate([finding], {"adjudications": [row]})
    assert bool(errors) is refused and all("stale adjudication" in e for e in errors)


# -- orjson 3.13.0: no fixed release, no unaffected release installable ------

ORJSON_NOTE = REGISTRY.parent / "2026-12-11-orjson.md"
CHROMA_HTTP_MODULES = {
    "api/fastapi.py",
    "api/async_fastapi.py",
    "api/base_http_client.py",
    "server/fastapi/__init__.py",
}


@pytest.mark.parametrize("vid", ADJUDICATED["orjson"][1])
def test_orjson_note_has_a_section_per_id_with_aliases_and_decision(vid):
    text = ORJSON_NOTE.read_text(encoding="utf-8")
    row = next(r for r in _rows_by_package()["orjson"] if r["id"] == vid)
    section = text.split(f"## {vid}", 1)[1].split("\n## ", 1)[0]
    for alias in row["aliases"]:
        assert alias in section, (vid, alias)
    assert "accept until a fixed orjson exists" in section


@pytest.mark.parametrize("pin_file", [REQ, LOCK], ids=["requirements", "lock"])
def test_orjson_pin_is_the_one_the_note_adjudicates(pin_file):
    assert _pin("orjson", pin_file.read_text(encoding="utf-8")) == "3.13.0"
    assert all(
        r["evidence"]["installed_pin"] == "3.13.0" for r in _rows_by_package()["orjson"]
    )


@pytest.mark.parametrize(
    "dist, runtime_orjson",
    [("chromadb", ["orjson>=3.9.12"]), ("mypy", [])],
)
def test_orjson_runtime_declarers_are_the_ones_the_note_names(dist, runtime_orjson):
    """chromadb is the one runtime declarer; mypy declares it only as an extra."""
    reqs = [
        r.replace(" ", "")
        for r in (metadata.requires(dist) or [])
        if r.lower().startswith("orjson") and "extra" not in r
    ]
    assert reqs == runtime_orjson, reqs


def test_no_unaffected_orjson_release_satisfies_chromadb():
    """4403 affects 2.0.10..3.13.0; chromadb's floor sits inside that range."""
    floor = Version("3.9.12")
    assert Version("2.0.10") <= floor <= Version("3.13.0")
    assert f"orjson>={floor}" in [r.replace(" ", "") for r in metadata.requires("chromadb") or []]


@pytest.mark.parametrize("token", ["import orjson", "from orjson", "ORJSONResponse"])
def test_factory_backend_never_uses_orjson(token):
    app_dir = REPO_ROOT / "backend" / "app"
    hits = [
        str(p.relative_to(app_dir))
        for p in app_dir.rglob("*.py")
        if token in p.read_text(encoding="utf-8", errors="replace")
    ]
    assert hits == [], hits


def test_chromadb_imports_orjson_only_in_its_http_modules():
    chroma = importlib.util.find_spec("chromadb")
    assert chroma and chroma.origin
    root = Path(chroma.origin).parent
    importers = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if not p.relative_to(root).as_posix().startswith("test")
        and any(
            line.strip().startswith(("import orjson", "from orjson"))
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines()
        )
    }
    assert importers and importers <= CHROMA_HTTP_MODULES, sorted(importers)


@pytest.mark.parametrize(
    "docs, metas",
    [
        (["alpha", "beta"], [{"k": "v"}, {"k": "w"}]),
        (["gamma", "delta"], [{"n": 1}, {"n": 2}]),
    ],
)
def test_embedded_chroma_path_makes_no_orjson_call(tmp_path, monkeypatch, docs, metas):
    """The adjudication's exposure claim, run: PersistentClient never calls orjson."""
    import orjson

    calls: list[str] = []
    real_loads, real_dumps = orjson.loads, orjson.dumps
    monkeypatch.setattr(orjson, "loads", lambda *a, **k: calls.append("loads") or real_loads(*a, **k))
    monkeypatch.setattr(orjson, "dumps", lambda *a, **k: calls.append("dumps") or real_dumps(*a, **k))
    monkeypatch.setenv("ANONYMIZED_TELEMETRY", "False")
    chromadb = pytest.importorskip("chromadb")

    client = chromadb.PersistentClient(path=str(tmp_path / "chroma"))
    col = client.get_or_create_collection("probe")
    col.add(ids=["a", "b"], embeddings=[[0.1, 0.2, 0.3], [0.3, 0.2, 0.1]], documents=docs, metadatas=metas)
    hit = col.query(query_embeddings=[[0.1, 0.2, 0.3]], n_results=1)
    col.update(ids=["a"], embeddings=[[0.2, 0.2, 0.2]], documents=[docs[1]])
    col.delete(ids=["b"])

    assert hit["documents"] == [[docs[0]]]
    assert col.count() == 1
    assert calls == []


# -- script mutations (synthetic scanner JSON, no live feed) ---------------


def test_undocumented_finding_exits_1(audit, tmp_path):
    pip = _write_json(
        tmp_path / "pip.json",
        {
            "dependencies": [
                {
                    "name": "demo",
                    "version": "1.0.0",
                    "vulns": [{"id": "PYSEC-2099-1", "fix_versions": ["1.0.1"], "aliases": []}],
                }
            ]
        },
    )
    npm = _write_json(tmp_path / "npm.json", {"vulnerabilities": {}})
    proc = _run("--pip-json", str(pip), "--npm-json", str(npm))
    assert proc.returncode == 1, proc.stderr
    assert "undocumented" in proc.stderr
    assert "PYSEC-2099-1" in proc.stderr
    assert "--ignore-vuln" in proc.stderr


def test_adjudicated_finding_with_empty_fix_exits_0(audit, tmp_path):
    pip = _write_json(
        tmp_path / "pip.json",
        {
            "dependencies": [
                {
                    "name": "chromadb",
                    "version": "1.5.9",
                    "vulns": [
                        {
                            "id": "PYSEC-2026-311",
                            "fix_versions": [],
                            "aliases": ["CVE-2026-45829"],
                        }
                    ],
                }
            ]
        },
    )
    npm = _write_json(tmp_path / "npm.json", {"vulnerabilities": {}})
    proc = _run("--pip-json", str(pip), "--npm-json", str(npm))
    assert proc.returncode == 0, proc.stderr
    assert "ok:" in proc.stdout


def test_stale_adjudication_when_a_fix_appears_exits_1(audit, tmp_path):
    """A dated note is not a forever ignore. A published fix must ship."""
    pip = _write_json(
        tmp_path / "pip.json",
        {
            "dependencies": [
                {
                    "name": "chromadb",
                    "version": "1.5.9",
                    "vulns": [
                        {
                            "id": "PYSEC-2026-311",
                            "fix_versions": ["1.5.10"],
                            "aliases": ["CVE-2026-45829"],
                        }
                    ],
                }
            ]
        },
    )
    npm = _write_json(tmp_path / "npm.json", {"vulnerabilities": {}})
    proc = _run("--pip-json", str(pip), "--npm-json", str(npm))
    assert proc.returncode == 1, proc.stdout
    assert "stale adjudication" in proc.stderr
    assert "1.5.10" in proc.stderr


def test_missing_note_file_exits_1(audit, tmp_path):
    registry = {
        "adjudications": [
            {
                "id": "PYSEC-2099-2",
                "aliases": [],
                "package": "demo",
                "date": "2026-09-11",
                "note": "docs/security/dependency-adjudications/no-such-note.md",
                "decision": "accept_until_fix",
            }
        ]
    }
    reg = _write_json(tmp_path / "registry.json", registry)
    pip = _write_json(tmp_path / "pip.json", {"dependencies": []})
    npm = _write_json(tmp_path / "npm.json", {"vulnerabilities": {}})
    proc = _run(
        "--pip-json",
        str(pip),
        "--npm-json",
        str(npm),
        "--registry",
        str(reg),
        "--repo",
        str(REPO_ROOT),
    )
    assert proc.returncode == 1, proc.stdout
    assert "note missing" in proc.stderr


def test_evaluate_rejects_a_suppress_decision(audit):
    registry = {
        "adjudications": [
            {
                "id": "PYSEC-2099-3",
                "aliases": [],
                "package": "demo",
                "date": "2026-09-11",
                "note": "docs/security/dependency-adjudications/2026-09-11-chromadb.md",
                "decision": "suppress",
            }
        ]
    }
    errors = audit.evaluate([], registry, repo=REPO_ROOT)
    assert any("bare suppression" in e for e in errors)


def test_duplicate_pip_audit_rows_collapse_to_one(audit):
    """PYSEC-2026-311 is emitted twice. That is one advisory, not two."""
    findings = audit.findings_from_pip_audit(
        {
            "dependencies": [
                {
                    "name": "chromadb",
                    "version": "1.5.9",
                    "vulns": [
                        {"id": "PYSEC-2026-311", "fix_versions": [], "aliases": []},
                        {"id": "PYSEC-2026-311", "fix_versions": [], "aliases": []},
                    ],
                }
            ]
        }
    )
    assert len(findings) == 1
    assert findings[0].vuln_id == "PYSEC-2026-311"


# -- CI wiring -------------------------------------------------------------


def test_ci_has_fail_closed_python_and_npm_audit_jobs():
    jobs = _ci_jobs()
    for name in ("backend-dep-audit", "frontend-dep-audit"):
        assert name in jobs, f"ci.yml lost {name}"
        job = jobs[name]
        assert job.get("continue-on-error") in (None, False)
        assert job.get("runs-on") == "ubuntu-latest"
        runs = _job_runs(job)
        assert "dep_audit.py" in runs
        for step in job.get("steps") or []:
            assert step.get("continue-on-error") in (None, False)


def test_wrapper_audits_requirements_txt_not_the_runner_env(audit):
    """GHA's setuptools (PYSEC-2026-3447) is not a factory pin.

    Mutation killed: dropping ``-r requirements.txt`` and scanning the
    local env, then papering over the extra finding with --ignore-vuln.
    """
    argv = audit.pip_audit_argv(REPO_ROOT / "backend" / "requirements.txt")
    joined = " ".join(argv)
    assert "-r" in argv
    assert str(REPO_ROOT / "backend" / "requirements.txt") in argv
    assert "--ignore-vuln" not in joined
    req = REQ.read_text(encoding="utf-8").lower()
    assert "setuptools" not in req


def test_ci_python_job_runs_pip_audit_via_the_wrapper():
    runs = _job_runs(_ci_jobs()["backend-dep-audit"])
    assert "--python" in runs
    assert "dep_audit.py" in runs
    assert "--ignore-vuln" not in runs


def test_ci_npm_job_runs_npm_audit_via_the_wrapper():
    job = _ci_jobs()["frontend-dep-audit"]
    runs = _job_runs(job)
    assert "--npm" in runs
    assert any("npm ci" in str(s.get("run") or "") for s in (job.get("steps") or []))


def test_workflows_have_no_bare_ignore(audit):
    for path in (
        CI_YML,
        REPO_ROOT / ".github" / "workflows" / "dependabot-automerge.yml",
    ):
        hits = audit.workflow_has_bare_ignore(path.read_text(encoding="utf-8"))
        assert hits == [], hits


def test_npm_lockfile_clears_the_three_dev_advisories():
    """The Linux npm resolve had three fixable transitives. Upgrade, don't note."""
    lock = FRONTEND_LOCK.read_text(encoding="utf-8")
    data = json.loads(lock)
    packages = data.get("packages") or {}
    baseline = packages["node_modules/baseline-browser-mapping"]["version"]
    braces = packages["node_modules/brace-expansion"]["version"]
    browsers = packages["node_modules/browserslist"]["version"]
    assert Version(baseline) >= Version("2.11.0")
    assert Version(braces) >= Version("5.0.9")
    assert Version(browsers) >= Version("4.28.7")
    # 2026-12-22: GHSA-wp8c-jm64-5g84 is fixed in 8.1.1.
    assert Version(packages["node_modules/parse5"]["version"]) >= Version("8.1.1")




# -- dated, expiring npm rows: each test builds its own row, note and repo --

FRONTEND_PROD_DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile.prod"

PROD_RUNTIME_COPIES = [
    "/app/dist",
    "/app/serve.mjs",
    "/app/security-headers.json",
    "/app/package.json",
]


def _runtime_stage_ships_only_built_files(text: str) -> bool:
    runtime = text.split("AS runtime", 1)[1]
    copies = [ln.split()[2] for ln in runtime.splitlines() if ln.startswith("COPY ")]
    return (
        "npm " not in runtime
        and "node_modules" not in runtime
        and copies == PROD_RUNTIME_COPIES
    )


_RUNTIME_HEAD = "FROM node:20-alpine AS build\nRUN npm ci\nFROM node:20-alpine AS runtime\n"


@pytest.mark.parametrize(
    "dockerfile, clean",
    [
        (None, True),  # frontend/Dockerfile.prod as committed
        (
            _RUNTIME_HEAD
            + "COPY --from=build /app/dist ./dist\n"
            + "COPY --from=build /app/package.json ./\n"
            + "RUN npm ci --omit=dev\n",
            False,
        ),
        (
            _RUNTIME_HEAD
            + "COPY --from=build /app/dist ./dist\n"
            + "COPY --from=build /app/serve.mjs ./\n"
            + "COPY --from=build /app/security-headers.json ./\n"
            + "COPY --from=build /app/package.json ./\n"
            + "COPY --from=build /app/node_modules ./node_modules\n",
            False,
        ),
    ],
)
def test_prod_image_runtime_stage_installs_no_node_modules(dockerfile, clean):
    text = dockerfile or FRONTEND_PROD_DOCKERFILE.read_text(encoding="utf-8")
    assert _runtime_stage_ships_only_built_files(text) == clean


_NOTE_REL = "docs/security/dependency-adjudications/dated-npm-row.md"


def _npm_repo(tmp_path: Path, vid: str, pkg: str, expires: str | None) -> Path:
    """A throwaway repo: the real ci.yml, one dated npm row and its note.

    ``expires=None`` writes a registry with no row at all.
    """
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text(
        CI_YML.read_text(encoding="utf-8"), encoding="utf-8"
    )
    rows = []
    if expires is not None:
        granted = "2026-01-02"
        note = repo / _NOTE_REL
        note.parent.mkdir(parents=True)
        note.write_text(
            f"# {granted} {pkg}\n\n**Date:** {granted}\n**Expires:** {expires}\n"
            f"**Decision:** accept_until_expiry\n\n## {vid}\n",
            encoding="utf-8",
        )
        rows.append(
            {
                "id": vid,
                "aliases": [],
                "package": pkg,
                "date": granted,
                "expires": expires,
                "note": _NOTE_REL,
                "decision": "accept_until_expiry",
            }
        )
    _write_json(repo / "registry.json", {"adjudications": rows})
    return repo


def _npm_json(vid: str, pkg: str, shape: str) -> dict:
    advisory = {"name": pkg, "url": f"https://github.com/advisories/{vid}", "range": "<=1.0.0"}
    if shape == "direct":
        return {
            "vulnerabilities": {
                pkg: {
                    "range": "*",
                    "via": [advisory],
                    "fixAvailable": {"name": "parent", "version": "0.1.0", "isSemVerMajor": True},
                }
            }
        }
    if shape == "mixed":
        # one ``via`` list holding a bare parent name before the advisory
        return {
            "vulnerabilities": {
                pkg: {"range": "<=1.0.0", "via": ["parent-a", advisory], "fixAvailable": False},
            }
        }
    # npm's transitive report: the advisory on the package, and each parent
    # that pulls it in listed with a bare-name ``via`` and no fix.
    return {
        "vulnerabilities": {
            pkg: {"range": "<=1.0.0", "via": [advisory], "fixAvailable": False},
            "parent-a": {"range": "*", "via": [pkg], "fixAvailable": False},
            "parent-b": {"range": "*", "via": [pkg], "fixAvailable": False},
        }
    }


def _run_npm_repo(tmp_path: Path, repo: Path, npm_payload: dict):
    pip = _write_json(tmp_path / "pip.json", {"dependencies": []})
    npm = _write_json(tmp_path / "npm.json", npm_payload)
    return _run(
        "--pip-json",
        str(pip),
        "--npm-json",
        str(npm),
        "--registry",
        str(repo / "registry.json"),
        "--repo",
        str(repo),
    )


_TODAY = date.today()
_ADVISORIES = [("GHSA-aaaa-bbbb-cccc", "glob-one"), ("GHSA-dddd-eeee-ffff", "glob-two")]


@pytest.mark.parametrize("vid, pkg", _ADVISORIES)
@pytest.mark.parametrize("shape", ["direct", "transitive", "mixed"])
@pytest.mark.parametrize("with_row, code", [(True, 0), (False, 1)])
def test_npm_finding_is_green_only_while_its_row_stands(
    audit, tmp_path, vid, pkg, shape, with_row, code
):
    """Removing a row never hides its advisory: the same scan turns red."""
    expires = (_TODAY + timedelta(days=7)).isoformat() if with_row else None
    repo = _npm_repo(tmp_path, vid, pkg, expires)
    proc = _run_npm_repo(tmp_path, repo, _npm_json(vid, pkg, shape))
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    assert (f"undocumented npm advisory {vid}" in proc.stderr) == (code == 1)


@pytest.mark.parametrize("vid, pkg", _ADVISORIES)
@pytest.mark.parametrize(
    "days, code",
    [
        (-300, 1),  # long past
        (-1, 1),  # yesterday: the first red day
        (0, 0),  # today: the last green day
        (1, 0),  # tomorrow
    ],
)
def test_dated_row_goes_red_the_day_after_it_expires(audit, tmp_path, vid, pkg, days, code):
    expires = (_TODAY + timedelta(days=days)).isoformat()
    repo = _npm_repo(tmp_path, vid, pkg, expires)
    proc = _run_npm_repo(tmp_path, repo, _npm_json(vid, pkg, "direct"))
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    assert (f"{vid}: adjudication expired {expires}" in proc.stderr) == (code == 1)


@pytest.mark.parametrize("vid, pkg", _ADVISORIES)
def test_expired_row_is_red_even_when_the_scan_finds_nothing(audit, tmp_path, vid, pkg):
    """A lapsed row reds the audit whatever the scanner reports."""
    expires = (_TODAY - timedelta(days=1)).isoformat()
    repo = _npm_repo(tmp_path, vid, pkg, expires)
    proc = _run_npm_repo(tmp_path, repo, {"vulnerabilities": {}})
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert f"{vid}: adjudication expired {expires}" in proc.stderr


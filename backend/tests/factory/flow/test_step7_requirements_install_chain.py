"""Step 7's close, then step 8's start, on a product that needs a package the
Factory's own interpreter does not have: the Factory installs the product's
requirements for its own runs of it (beside the product root, never in it),
the self-test and the started product import them, and a failed install is the
red result. The packages here are wheels made in the test: no network."""
from __future__ import annotations

import io
import os
import socket
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from app.factory.flow import build_selftest
from app.factory.flow.build_receipt import load_receipt
from app.factory.flow.build_run import close_build
from app.factory.flow.probe_run import start_product, stop_product
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_run import START, _approve

PACKAGES = [("factory_test_dep_one", "1.0"), ("factory_test_dep_two", "2.3")]


def _wheel(folder: Path, name: str, version: str) -> None:
    """A minimal pure-Python wheel of package ``name`` whose ANSWER is 42."""
    info = f"{name}-{version}.dist-info"
    files = {
        f"{name}/__init__.py": "ANSWER = 42\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in [*files, f"{info}/RECORD"])
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as wheel:
        for path, text in files.items():
            wheel.writestr(path, text)


def _product(tmp_path: Path, name: str, version: str, *, wheel: bool = True) -> Path:
    root = tmp_path / "product"
    root.mkdir()
    make_root(root, ["app/__init__.py"])
    _approve(root)
    (root / "app" / "__init__.py").write_text(f"import {name}\nVALUE = {name}.ANSWER\n", encoding="utf-8")
    (root / "checks").mkdir()
    (root / "checks" / "run.py").write_text("import app, sys\nsys.exit(0 if app.VALUE == 42 else 9)\n", encoding="utf-8")
    if wheel:
        _wheel(tmp_path / "wheels", name, version)
    (tmp_path / "wheels").mkdir(exist_ok=True)
    (root / build_selftest.REQUIREMENTS_NAME).write_text(
        f"--no-index\n--find-links {(tmp_path / 'wheels').as_posix()}\n{name}=={version}\n", encoding="utf-8")
    return root


GREEN = [sys.executable, "checks/run.py"]


@pytest.mark.parametrize("name,version", PACKAGES)
def test_the_close_installs_the_products_requirements_and_the_tester_starts_with_them(tmp_path, name, version):
    with pytest.raises(ImportError):
        __import__(name)  # the Factory's own interpreter does not have it
    root = _product(tmp_path, name, version)
    receipt = close_build(root, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=300)
    assert (receipt.status, receipt.selftest.argv, receipt.selftest.exit_code) == ("BUILT", GREEN, 0)
    assert load_receipt(root) == receipt
    packages = build_selftest.packages_dir(root)
    assert (packages / name / "__init__.py").is_file()
    # beside the product root, never in it: nothing the Factory installed is in the product
    assert packages.parent == root.parent and root not in packages.parents
    assert not [p for p in root.rglob("*") if name in p.name]

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (root / "serve.py").write_text(
        "import app, sys\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.send_header('Content-Length', '2'); self.end_headers()\n"
        "        self.wfile.write(b'{}')\n"
        "HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n", encoding="utf-8")
    start = {"argv": [sys.executable, "serve.py", str(port)], "port": port, "health": "/health"}
    running = start_product(root, tmp_path / "qa", start, "b1", boot_timeout_s=30, http_timeout_s=5)
    try:
        assert running.receipt.booted is True
    finally:
        stop_product(running)

    # when the run ends the packages go, and the same product no longer imports
    build_selftest.remove_packages(root)
    assert not packages.exists()
    again = build_selftest.run_selftest(root, GREEN, 60)
    assert again.exit_code == 1 and name in again.output_tail


@pytest.mark.parametrize("name,version", PACKAGES)
def test_a_failed_install_is_the_red_result_and_the_self_test_is_not_run(tmp_path, name, version):
    root = _product(tmp_path, name, version, wheel=False)
    marker = tmp_path / "the_self_test_ran"
    argv = [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
    receipt = close_build(root, build_id="b1", round=1, start=START, selftest_argv=argv, timeout_s=300)
    assert receipt.status == "NOT_BUILT"
    assert receipt.selftest.argv == build_selftest.install_argv(root) and receipt.selftest.exit_code not in (0, None)
    assert name in receipt.selftest.output_tail
    assert not marker.exists()


@pytest.mark.parametrize("name,version", PACKAGES)
def test_each_close_installs_afresh(tmp_path, name, version):
    """Round 2 may need other packages: what round 1 installed does not stay."""
    root = _product(tmp_path, name, version)
    assert close_build(root, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=300).status == "BUILT"
    packages = build_selftest.packages_dir(root)
    (packages / "left_by_round_one.py").write_text("X = 1\n", encoding="utf-8")
    (root / build_selftest.REQUIREMENTS_NAME).unlink()
    (root / "app" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
    assert build_selftest.install_argv(root) is None
    assert close_build(root, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=300).status == "BUILT"
    assert not packages.exists()


# --- what the product holds cannot steer the install, and the install leaves the product as it was ---


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name,version", PACKAGES)
def test_nothing_in_the_product_stands_in_for_pip_or_configures_it(tmp_path, monkeypatch, name, version):
    """A product folder named ``pip`` does not run in pip's place, the product's
    own pip configuration is not read, and the install changes no file of the
    product."""
    root = _product(tmp_path, name, version)
    (root / "pip").mkdir()
    (root / "pip" / "__init__.py").write_text("raise SystemExit('the product ran in pip\'s place')\n", encoding="utf-8")
    (root / "pip" / "__main__.py").write_text("raise SystemExit('the product ran in pip\'s place')\n", encoding="utf-8")
    (root / ".config" / "pip").mkdir(parents=True)
    (root / ".config" / "pip" / "pip.conf").write_text("[install]\nrequire-hashes = true\n", encoding="utf-8")
    (root / "pip.ini").write_text("[install]\nrequire-hashes = true\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(root))
    handed = {}
    real_run = build_selftest.subprocess.run

    def spy(argv, **kwargs):
        handed.setdefault("env", dict(kwargs["env"]))
        return real_run(argv, **kwargs)

    monkeypatch.setattr(build_selftest.subprocess, "run", spy)
    before = _snapshot(root)
    result = build_selftest.install_requirements(root, 300)
    assert result.exit_code == 0, result.output_tail
    assert _snapshot(root) == before
    assert (build_selftest.packages_dir(root) / name / "__init__.py").is_file()
    env = handed["env"]
    assert "PYTHONPATH" not in env and env["PIP_CONFIG_FILE"] == os.devnull
    for home in (env["HOME"], env["USERPROFILE"]):
        assert root not in Path(home).parents and Path(home) != root and not Path(home).exists()


def _sdist(folder: Path, name: str, version: str) -> None:
    """A source-only package that builds with no network: its own in-tree backend."""
    backend = (
        "import os, zipfile\n"
        f"NAME, VERSION = {name!r}, {version!r}\n"
        "def get_requires_for_build_wheel(config_settings=None):\n    return []\n"
        "def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):\n"
        "    info = f'{NAME}-{VERSION}.dist-info'\n"
        "    files = {f'{NAME}/__init__.py': 'ANSWER = 42\\n',\n"
        "             f'{info}/METADATA': f'Metadata-Version: 2.1\\nName: {NAME}\\nVersion: {VERSION}\\n',\n"
        "             f'{info}/WHEEL': 'Wheel-Version: 1.0\\nGenerator: test\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n'}\n"
        "    files[f'{info}/RECORD'] = ''.join(f'{p},,\\n' for p in [*files, f'{info}/RECORD'])\n"
        "    wheel = f'{NAME}-{VERSION}-py3-none-any.whl'\n"
        "    with zipfile.ZipFile(os.path.join(wheel_directory, wheel), 'w') as z:\n"
        "        for p, text in files.items():\n            z.writestr(p, text)\n"
        "    return wheel\n"
    )
    files = {
        "pyproject.toml": '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
                          f'[project]\nname = "{name}"\nversion = "{version}"\n',
        "backend.py": backend,
        "PKG-INFO": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{name}/__init__.py": "ANSWER = 42\n",
    }
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(folder / f"{name}-{version}.tar.gz", "w:gz") as tar:
        for path, text in files.items():
            data = text.encode("utf-8")
            member = tarfile.TarInfo(f"{name}-{version}/{path}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


@pytest.mark.parametrize("name,version", PACKAGES)
def test_a_package_with_no_built_wheel_is_a_failed_install(tmp_path, name, version):
    """The command line asks pip for built wheels only: a package that exists
    only as source is not built by the Factory, and the close is red."""
    root = _product(tmp_path, name, version, wheel=False)
    _sdist(tmp_path / "wheels", name, version)
    receipt = close_build(root, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=300)
    assert receipt.status == "NOT_BUILT" and receipt.selftest.argv == build_selftest.install_argv(root)
    assert not (build_selftest.packages_dir(root) / name).exists()


@pytest.mark.parametrize("name,version", PACKAGES)
def test_the_factorys_pins_hold_the_install(tmp_path, name, version):
    """The stamped constraints file is part of the install: a pin no package
    meets is a failed install; without the file the same product installs."""
    from app.factory.flow import factory_stamp

    root = _product(tmp_path, name, version)
    (root / build_selftest.REQUIREMENTS_NAME).write_text(
        f"--no-index\n--find-links {(tmp_path / 'wheels').as_posix()}\n{name}\n", encoding="utf-8")
    assert build_selftest.CONSTRAINTS_RELPATH == f"{factory_stamp.STAMPED_RELPATH.as_posix()}/{factory_stamp.CONSTRAINTS_NAME}"
    pins = root / build_selftest.CONSTRAINTS_RELPATH
    pins.parent.mkdir(parents=True, exist_ok=True)
    pins.write_text(f"{name}==99.0\n", encoding="utf-8")
    assert build_selftest.CONSTRAINTS_RELPATH in build_selftest.install_argv(root)
    held = close_build(root, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=300)
    assert held.status == "NOT_BUILT" and held.selftest.argv == build_selftest.install_argv(root)
    pins.unlink()
    assert build_selftest.CONSTRAINTS_RELPATH not in build_selftest.install_argv(root)
    assert close_build(root, build_id="b1", round=1, start=START, selftest_argv=GREEN, timeout_s=300).status == "BUILT"

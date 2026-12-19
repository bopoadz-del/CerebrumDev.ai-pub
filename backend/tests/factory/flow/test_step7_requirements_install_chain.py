"""Step 7's close, then step 8's start, on a product that needs a package the
Factory's own interpreter does not have: the Factory installs the product's
requirements for its own runs of it (beside the product root, never in it),
the self-test and the started product import them, and a failed install is the
red result. The packages here are wheels made in the test: no network."""
from __future__ import annotations

import socket
import sys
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

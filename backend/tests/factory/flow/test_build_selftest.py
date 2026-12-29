"""build_selftest.run_selftest (module app.factory.flow.build_selftest) and minimal_env."""

from __future__ import annotations

import os
import sys

import pytest

from app.factory.flow.build_selftest import minimal_env, packages_dir, run_selftest


def _script(tmp_path, body):
    (tmp_path / "t.py").write_text(body, encoding="utf-8")
    return [sys.executable, "t.py"]


@pytest.mark.parametrize("code", [0, 3])
def test_exit_code_is_a_fact_not_an_exception(tmp_path, code):
    result = run_selftest(tmp_path, _script(tmp_path, f"import sys; print('ran'); sys.exit({code})"), 30)
    assert result.exit_code == code
    assert "ran" in result.output_tail
    assert result.timed_out is False


def test_runs_in_the_root_with_a_minimal_env(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_ROOT_PROBE", "leak-me")
    monkeypatch.setenv("SOME_API_KEY", "k")
    body = "import os; print(os.getcwd()); print(sorted(os.environ))"
    result = run_selftest(tmp_path, _script(tmp_path, body), 30)
    assert os.path.realpath(tmp_path) in os.path.realpath(result.output_tail.splitlines()[0])
    assert "QA_ROOT_PROBE" not in result.output_tail
    assert "SOME_API_KEY" not in result.output_tail


@pytest.mark.parametrize("path_value,other", [("/x", "1"), ("/y/z", "two")])
def test_minimal_env_holds_only_what_a_process_needs(tmp_path, monkeypatch, path_value, other):
    monkeypatch.setenv("PATH", path_value)
    monkeypatch.setenv("OTHER_THING", other)
    env = minimal_env(tmp_path)
    assert env["PATH"] == path_value
    assert "OTHER_THING" not in env
    assert env["HOME"] == str(tmp_path)


@pytest.mark.parametrize("seconds", [0.5, 1.0])
def test_a_timeout_is_a_red_fact(tmp_path, seconds):
    result = run_selftest(tmp_path, _script(tmp_path, "import time; time.sleep(30)"), seconds)
    assert result.timed_out is True
    assert result.exit_code is None


def test_a_command_that_cannot_start_is_a_red_fact(tmp_path):
    result = run_selftest(tmp_path, ["definitely-not-a-program-xyz"], 5)
    assert result.exit_code is None
    assert "could not start" in result.output_tail


@pytest.mark.parametrize("argv,timeout", [([], 5), ([""], 5), (["python"], 0), (["python"], -1)])
def test_malformed_calls_raise(tmp_path, argv, timeout):
    with pytest.raises(ValueError):
        run_selftest(tmp_path, argv, timeout)


def test_a_missing_root_raises(tmp_path):
    with pytest.raises(ValueError):
        run_selftest(tmp_path / "nope", [sys.executable, "-c", "pass"], 5)


def test_only_the_tail_is_kept(tmp_path):
    result = run_selftest(tmp_path, [sys.executable, "-c", "print('x' * 9000 + 'END')"], 30)
    assert len(result.output_tail) <= 4000
    assert result.output_tail.strip().endswith("END")


@pytest.mark.parametrize("package, argv", [("pytest", ["python", "-m", "pytest", "-q"]), ("fastapi", ["python", "check.py"])])
def test_what_the_product_forgot_to_list_is_not_there_when_its_tests_run(tmp_path, package, argv):
    """The Factory's own interpreter has a test runner and a web framework. A product
    that lists neither passed here and failed on every other computer; with the package
    installed as the product's own, the same command finds it."""
    __import__(package)  # the Factory has it: that is what hid it
    root = tmp_path / "product"
    root.mkdir()
    (root / "check.py").write_text(f"import {package}\nprint('found', {package}.ANSWER)\n", encoding="utf-8")
    (root / "test_check.py").write_text("def test_it():\n    pass\n", encoding="utf-8")
    result = run_selftest(root, argv, 60)
    assert result.exit_code not in (0, None) and f"No module named '{package}'" in result.output_tail.replace(f"named {package}", f"named '{package}'")
    assert result.argv == argv
    listed = packages_dir(root) / package
    listed.mkdir(parents=True)
    (listed / "__init__.py").write_text("ANSWER = 42\n", encoding="utf-8")
    (listed / "__main__.py").write_text("print('found 42')\n", encoding="utf-8")
    again = run_selftest(root, argv, 60)
    assert again.exit_code == 0 and "found 42" in again.output_tail


@pytest.mark.parametrize("package, path_of_its_own", [("weblib", "the root"), ("sheetlib", "")])
def test_a_product_test_that_starts_python_with_its_own_path_finds_what_is_installed(tmp_path, package, path_of_its_own):
    """A real pilot was stopped for this: its test started Python with PYTHONPATH set to
    the product root, which works wherever the packages are installed, and here lost them."""
    root = tmp_path / "product"
    root.mkdir()
    (root / "own.py").write_text("NAME = 'own file'\n", encoding="utf-8")
    (root / "check.py").write_text(
        "import os, subprocess, sys\n"
        f"env = {{**os.environ, 'PYTHONPATH': os.getcwd() if {path_of_its_own!r} else ''}}\n"
        f"code = 'import {package}, own; print({package}.ANSWER, own.NAME)'\n"
        "sys.exit(subprocess.run([sys.executable, '-c', code], env=env).returncode)\n", encoding="utf-8")
    missing = run_selftest(root, ["python", "check.py"], 60)
    assert missing.exit_code == 1 and f"No module named '{package}'" in missing.output_tail
    listed = packages_dir(root) / package
    listed.mkdir(parents=True)
    (listed / "__init__.py").write_text(f"ANSWER = 'found {package}'\n", encoding="utf-8")
    found = run_selftest(root, ["python", "check.py"], 60)
    assert found.exit_code == 0 and f"found {package} own file" in found.output_tail


@pytest.mark.skipif(os.name == "nt", reason="a program is started by its first line on the server's system only")
@pytest.mark.parametrize("name", ["runner-one", "checker"])
def test_a_program_the_factory_has_installed_runs_on_the_bare_interpreter_too(tmp_path, monkeypatch, name):
    bin_dir = tmp_path / "factory_bin"
    bin_dir.mkdir()
    program = bin_dir / name
    program.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.prefix, sys.argv[1:])\nimport pytest\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    result = run_selftest(tmp_path, [name, "-q"], 60)
    assert "flow_clean_python_" in result.output_tail and "['-q']" in result.output_tail
    assert result.exit_code == 1 and "No module named 'pytest'" in result.output_tail

"""build_selftest.run_selftest (module app.factory.flow.build_selftest) and minimal_env."""

from __future__ import annotations

import os
import sys

import pytest

from app.factory.flow.build_selftest import minimal_env, run_selftest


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
